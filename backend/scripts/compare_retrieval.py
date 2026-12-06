"""对比 PG SQL 向量路径与 SQLite 内存向量路径的检索 top-K 重合度。

在两个子进程分别以不同 DATABASE_URL 运行，输出 JSON，再计算交集。
用法：
    python backend/scripts/compare_retrieval.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
QUERIES = [
    "attention mechanism transformer",
    "graph neural network",
    "retrieval augmented generation",
    "contrastive learning",
    "diffusion model sampling",
]
TOP_K = 10
DUMP = """
import json, sys
sys.path.insert(0, r"{backend}")
from app.services import store
out = {{q: [h["chunk_id"] for h in store.hybrid_search(q, None, top_k={k})] for q in {queries}}}
print("###JSON###" + json.dumps(out, ensure_ascii=False))
"""


def dump(mode: str) -> dict[str, list[str]]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND)
    if mode == "pg":
        env["DATABASE_URL"] = os.getenv(
            "DATABASE_URL", "postgresql://research:research@localhost:5432/research")
    else:
        env.pop("DATABASE_URL", None)
        # 用源库的副本做对比，避免测试临时库为空
        env["DATA_DIR"] = str(REPO / "data")
        env["DB_PATH"] = str(REPO / "data" / "app.db")
    code = DUMP.format(backend=str(BACKEND), k=TOP_K, queries=repr(QUERIES))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, env=env, cwd=str(BACKEND))
    if p.returncode != 0:
        raise RuntimeError(f"{mode} 子进程失败：{p.stderr[-1500:]}")
    for line in p.stdout.splitlines():
        if line.startswith("###JSON###"):
            return json.loads(line[len("###JSON###"):])
    raise RuntimeError(f"{mode} 未输出 JSON：{p.stdout[-1000:]}")


def main():
    print(f"对比检索 top-{TOP_K} 重合度（{len(QUERIES)} 个查询）")
    sqlite = dump("sqlite")
    pg = dump("pg")
    overlaps = []
    for q in QUERIES:
        a, b = sqlite.get(q, []), pg.get(q, [])
        common = len(set(a) & set(b))
        overlaps.append(common)
        print(f"  {q[:34]:36s} 重合 {common}/{TOP_K}")
    avg = sum(overlaps) / len(overlaps)
    print(f"\n平均重合：{avg:.1f}/{TOP_K}；最低：{min(overlaps)}/{TOP_K}")
    ok = min(overlaps) >= 8
    print("验收：" + ("通过（每个查询重合 ≥ 8）" if ok
                   else "未通过（存在查询重合 < 8）"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
