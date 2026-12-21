"""阶段 3 接口预算实测（改造提示词 5.2）。

用法：
    cd research-copilot/backend
    python scripts/bench_stage3.py                 # 默认连真实 SQLite 演示库
    DATABASE_URL=postgresql://... python scripts/bench_stage3.py   # 连 PG 再测一次

数字全部来自真实运行：用 TestClient 打真实 ASGI 路由 + 真实数据库，
不 mock、不估算。每个接口预热后测 N 次，报告 P50/P95/P99，
并内联跑一次「改造前」的 stats 逐篇循环算法做前后对比。
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services import store  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
REPORT_DIR = REPO_DIR / "data" / "reports"

BUDGET_MS = {  # 改造提示词 5.2 的 P95 预算
    "GET /api/papers": 800,
    "GET /api/papers/stats": 300,
    "GET /api/papers/{id}": 500,
    "检索 /api/chat": 2000,
    "POST /api/agent/run": 1000,
    "POST /api/papers/upload": 3000,
}


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round(q * len(s))) - 1))
    return round(s[idx], 2)


def measure(name: str, fn, n: int = 50, warmup: int = 3) -> dict:
    for _ in range(warmup):
        try:
            fn()
        except Exception:
            pass
    values: list[float] = []
    errors = 0
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            fn()
        except Exception:
            errors += 1
        values.append((time.perf_counter() - t0) * 1000)
    return {"name": name, "n": n, "errors": errors,
            "p50": pct(values, 0.50), "p95": pct(values, 0.95),
            "p99": pct(values, 0.99), "avg": round(statistics.mean(values), 2),
            "max": round(max(values), 2)}


def main() -> None:
    init_db()
    backend = "postgresql" if db.IS_PG else "sqlite"
    client = TestClient(app)
    # /api/agent/run 的 SSE 受理会写一条 status=running 的 runs 记录；
    # 压测只测响应头、不消费完整推理流，结束后按这个时间点清理未终态记录。
    run_started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # 找一个真实论文 id 与一个真实 PDF（用于详情 / 上传受理）
    papers = client.get("/api/papers").json()["papers"]
    if not papers:
        raise SystemExit("文库为空，无法做接口预算实测")
    pid = papers[0]["id"]
    uploads = REPO_DIR / "data" / "uploads"
    pdf = next((p for p in sorted(uploads.glob("*.pdf"))
                if p.stat().st_size < 1024 * 1024), None)
    if pdf is None:
        pdf = next(iter(sorted(uploads.glob("*.pdf"))), None)

    # 上传受理只测「校验 → 落盘 → 插 job → 202」，不启动消费线程真解析
    from app.api import papers as papers_api
    papers_api._ensure_worker = lambda: None
    created_jobs: list[str] = []

    def upload_once():
        with pdf.open("rb") as f:
            r = client.post("/api/papers/upload",
                            files={"file": (pdf.name, f, "application/pdf")})
        if r.status_code == 202:
            created_jobs.append(r.json()["job_id"])
        return r

    def agent_once():
        # SSE 流接口：只测「受理」——拿到响应头即计时结束，不消费完整推理流
        with client.stream("POST", "/api/agent/run",
                           json={"task": "列出文库主题"}) as r:
            return r.status_code

    rows = [
        measure("GET /api/papers", lambda: client.get("/api/papers"), 50),
        measure("GET /api/papers/stats", lambda: client.get("/api/papers/stats"), 50),
        measure("GET /api/papers/{id}", lambda: client.get(f"/api/papers/{pid}"), 50),
        measure("GET /api/health/deep", lambda: client.get("/api/health/deep"), 30),
        measure("检索 /api/chat",
                lambda: client.post("/api/chat", json={"query": "attention mechanism",
                                                       "top_k": 8}), 15),
        measure("POST /api/agent/run", agent_once, 8),
        measure("POST /api/papers/upload", upload_once, 20),
    ]

    # 内联「改造前」stats 算法：逐篇把全部 chunk 读进 Python 再计数 + 全量索引统计
    def old_stats():
        ps = store.list_papers()
        ids = [p["id"] for p in ps]
        _ = sum(1 for x in ids for _ in store.chunks_of(x))
        _ = store.index_stats()

    old = measure("改造前 stats（逐篇 chunks_of + index_stats）", old_stats, 20)
    new_api = next(r for r in rows if r["name"] == "GET /api/papers/stats")

    # 清理本次压测自造数据：上传 job + 临时 PDF + agent 受理的未终态 runs
    for jid in created_jobs:
        try:
            client.delete(f"/api/jobs/{jid}?purge=true")
        except Exception:
            pass
    db.execute(
        "DELETE FROM runs WHERE kind='agent' AND status='running' "
        "AND created_at >= ?", (run_started_at,))

    for r in rows:
        budget = BUDGET_MS.get(r["name"])
        r["budget_ms"] = budget
        r["pass"] = (budget is None) or (r["p95"] <= budget and r["errors"] == 0)

    lines = [
        f"# 阶段 3 接口预算实测报告（{backend}）",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 后端：`{backend}`；数据：{len(papers)} 篇论文 / 真实 chunks 表",
        "- 方法：FastAPI TestClient 打真实 ASGI 路由 + 真实数据库，预热 3 次后测 N 次；"
        "数字为 `time.perf_counter()` 实测，无 mock、无估算。",
        "- 上传测的是**受理**（校验→落盘→插 job→202），不等待 PDF 解析；"
        "测后已清理自造 job、临时 PDF 与 `/api/agent/run` 受理产生的未终态 runs 记录。",
        "",
        "## 接口 P95 对照预算表",
        "",
        "| 接口 | N | P50(ms) | P95(ms) | P99(ms) | 平均(ms) | 最大(ms) | 预算P95 | 结论 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|:---:|",
    ]
    for r in rows:
        b = f"≤ {r['budget_ms']}ms" if r.get("budget_ms") else "—"
        verdict = "✅ 达标" if r["pass"] else "❌ 超预算"
        if r["errors"]:
            verdict += f"（{r['errors']} 次异常）"
        lines.append(f"| `{r['name']}` | {r['n']} | {r['p50']} | {r['p95']} | "
                     f"{r['p99']} | {r['avg']} | {r['max']} | {b} | {verdict} |")
    lines += [
        "",
        "> 说明：`POST /api/agent/run` 为 SSE 流接口，用 `client.stream()` 测到"
        "「响应头建立」即受理时间，不消费完整推理流；完整推理耗时不计入受理预算。"
        "检索 `/api/chat` 在离线模式下走本地 BM25 + 向量融合，不调用外部 LLM。",
        "",
        "## 改造前 vs 改造后：stats 单条 SQL",
        "",
        "| 版本 | 做法 | N | P50(ms) | P95(ms) | 平均(ms) |",
        "|---|---|---:|---:|---:|---:|",
        f"| 改造前 | 逐篇 `chunks_of()` 全量读入 Python + `index_stats()` | "
        f"{old['n']} | {old['p50']} | {old['p95']} | {old['avg']} |",
        f"| 改造后 | 单条聚合 SQL（COUNT/GROUP BY，零行读入内存） | "
        f"{new_api['n']} | {new_api['p50']} | {new_api['p95']} | {new_api['avg']} |",
    ]
    if old["avg"] and new_api["avg"]:
        lines.append("")
        lines.append(f"- 平均耗时下降 **{round((1 - new_api['avg'] / old['avg']) * 100, 1)}%**"
                     f"（{old['avg']}ms → {new_api['avg']}ms）。")
    lines += [
        "",
        "## 复现命令",
        "",
        "```bash",
        "cd research-copilot/backend",
        "python scripts/bench_stage3.py",
        "# PG 路径：",
        "DATABASE_URL=postgresql://research:research@localhost:5432/research "
        "python scripts/bench_stage3.py",
        "```",
        "",
    ]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    suffix = "pg" if db.IS_PG else "sqlite"
    out = REPORT_DIR / f"stage3_perf_{stamp}_{suffix}.md"
    out.write_text("\n".join(lines), encoding="utf-8")

    print(f"后端={backend} 报告={out}")
    for r in rows:
        print(f"  {r['name']:<42} P50={r['p50']:>8}ms P95={r['p95']:>8}ms "
              f"P99={r['p99']:>8}ms {'PASS' if r['pass'] else 'FAIL'}")
    print(f"  stats 改造前 P95={old['p95']}ms → 改造后 P95={new_api['p95']}ms")

    # 同时写一份机器可读 JSON，便于后续阶段 4 压测对比
    (REPORT_DIR / f"stage3_perf_{stamp}_{suffix}.json").write_text(
        json.dumps({"backend": backend, "rows": rows, "old_stats": old,
                    "budgets": BUDGET_MS}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    # 显式关池，避免脚本退出时连接池工作线程回收告警
    db.close_pool()


if __name__ == "__main__":
    main()
