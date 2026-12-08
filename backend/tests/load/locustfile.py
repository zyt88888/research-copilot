"""科研小助手压测场景（locust）。

流量配比（按任务权重实现，与改造提示词第 7 节一致）：
    列表 40% / 详情 20% / 检索 25% / 上传 10% / 进度轮询 5%

两种压测口径，用环境变量 LOAD_MODE 区分：

1. `LOAD_MODE=new`（默认）：打改造后的接口。
   - 上传走 `POST /api/papers/upload`，读 202 里的 `status_url`；
   - 进度轮询走 `GET /api/jobs/{job_id}`（跨 worker 可查，验证 404 已修）。
2. `LOAD_MODE=old`：打改造前基线（git 0f76c48），用于「改造前 vs 改造后」对比。
   - 上传仍走 `POST /api/papers/upload`，但基线只返回 `job_id`；
   - 进度轮询走 `GET /api/papers/jobs/{job_id}`（基线路径）。

上传样本：`tests/load/fixtures/` 下的 1/5/20MB 三个 PDF，按 6:3:1 随机取，
避免压测把 OCR 拖进关键路径（样本只有 1–2 页正文）。

用法：
    locust -f tests/load/locustfile.py --headless -u 50 -r 10 -t 5m \
           --host http://127.0.0.1:8010 --csv data/reports/locust_50

注意：上传会产生真实论文记录，压测请指向独立数据库（脚本 `run_load.py`
会先克隆一份 `research_load` 库并清理现场），不要直接打演示库。
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
from pathlib import Path

from locust import HttpUser, between, events, task

MODE = os.getenv("LOAD_MODE", "new").strip().lower()
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
UPLOAD_SPECS = [("load_1mb.pdf", 6), ("load_5mb.pdf", 3), ("load_20mb.pdf", 1)]

SEARCH_QUERIES = [
    "Transformer 的注意力机制怎么计算",
    "BERT 预训练用了哪些任务",
    "对比学习为什么需要负样本",
    "How does LoRA reduce trainable parameters",
    "扩散模型的采样加速方法",
    "大模型上下文长度如何扩展",
]

# 上传后产生的 job_id 汇总，供 run_load.py 做「每个 job 都能查到终态」核验
_JOBS: list[str] = []
_JOBS_LOCK = threading.Lock()
_STATE: dict[str, object] = {"papers": [], "loaded_at": 0.0}


_BLOB_CACHE: dict[str, bytes] = {}


def _fixture_bytes(name: str) -> bytes:
    """读样本 PDF，进程内缓存。

    上传是 10% 的流量、单次最大 20MB，若不缓存每个请求都要读盘 20MB，
    客户端 CPU/IO 会先于服务端饱和——量到的是压测机的磁盘而不是接口耗时。
    """
    if name in _BLOB_CACHE:
        return _BLOB_CACHE[name]
    path = FIXTURE_DIR / name
    if not path.exists():
        from tests.load.make_pdfs import ensure_fixtures
        ensure_fixtures()
    blob = path.read_bytes()
    _BLOB_CACHE[name] = blob
    return blob


def _pick_upload() -> tuple[str, bytes]:
    names = [n for n, w in UPLOAD_SPECS for _ in range(w)]
    name = random.choice(names)
    return name, _fixture_bytes(name)


def _refresh_papers(client) -> None:
    """缓存论文 id 列表，供详情/检索用；过期 60s 重取，避免每请求都打列表。"""
    now = time.time()
    if _STATE["papers"] and now - float(_STATE["loaded_at"]) < 60:
        return
    with client.get("/api/papers", name="GET /api/papers (seed)",
                    catch_response=True) as r:
        if r.status_code == 200:
            items = r.json().get("papers") or []
            ids = [p.get("id") for p in items if isinstance(p, dict) and p.get("id")]
            if ids:
                _STATE["papers"] = ids
                _STATE["loaded_at"] = now


class ResearchUser(HttpUser):
    """按 40/20/25/10/5 配比混合打五类请求。"""

    wait_time = between(1, 3)

    def on_start(self) -> None:
        _refresh_papers(self.client)

    # ---- 40% 列表 ----
    @task(40)
    def list_papers(self) -> None:
        with self.client.get("/api/papers", name="GET /api/papers",
                             catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")
                return
            try:
                data = r.json()
            except json.JSONDecodeError:
                r.failure("响应不是 JSON")
                return
            items = data.get("papers") if isinstance(data, dict) else data
            if not items:
                r.failure("列表为空（演示库应有 23 篇）")

    # ---- 20% 详情 ----
    @task(20)
    def paper_detail(self) -> None:
        ids = _STATE["papers"] or []
        if not ids:
            _refresh_papers(self.client)
            ids = _STATE["papers"] or []
        if not ids:
            return
        pid = random.choice(ids)  # type: ignore[arg-type]
        with self.client.get(f"/api/papers/{pid}", name="GET /api/papers/{id}",
                             catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")

    # ---- 25% 检索 ----
    @task(25)
    def search(self) -> None:
        payload = {"query": random.choice(SEARCH_QUERIES), "top_k": 8}
        with self.client.post("/api/chat", json=payload, name="POST /api/chat",
                              catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")
                return
            body = r.json()
            if "answer" not in body:
                r.failure("响应缺少 answer 字段")

    # ---- 10% 上传（只测受理，不等解析）----
    @task(10)
    def upload(self) -> None:
        name, blob = _pick_upload()
        files = {"file": (name, blob, "application/pdf")}
        with self.client.post("/api/papers/upload", files=files,
                              name="POST /api/papers/upload",
                              catch_response=True) as r:
            # 先落 job_id 再判状态码：基线接口返回 200（不是 202），若先判后取，
            # 这一轮就一个 job_id 都留不下，"任务能否查到终态"这条基线指标没法量。
            try:
                body = r.json()
            except ValueError:
                body = {}
            job_id = (body or {}).get("job_id")
            if job_id:
                with _JOBS_LOCK:
                    _JOBS.append(job_id)
                _dump_jobs()  # 每受理一个就落盘：worker 被 master 强杀也不会丢样本
            if r.status_code != 202:
                r.failure(f"期望 202，实得 {r.status_code}")
                return
            if not job_id:
                r.failure("202 响应缺少 job_id")
                return
            if MODE == "new" and not body.get("status_url"):
                r.failure("202 响应缺少 status_url")
                return

    # ---- 5% 进度轮询 ----
    @task(5)
    def poll_job(self) -> None:
        with _JOBS_LOCK:
            job_id = _JOBS[-1] if _JOBS else None
        if not job_id:
            return
        path = (f"/api/jobs/{job_id}" if MODE == "new"
                else f"/api/papers/jobs/{job_id}")
        name = "GET /api/jobs/{id}" if MODE == "new" else "GET /api/papers/jobs/{id}"
        with self.client.get(path, name=name, catch_response=True) as r:
            if r.status_code == 404:
                r.failure("任务查不到（404 未修好）")
            elif r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")


def _dump_jobs() -> None:
    """把当前进程持有的 job_id 落盘（按 pid 分文件，避免多 worker 互相覆盖）。

    在每次上传受理后调用，而不是只在 `test_stop` 时写：分布式模式下 master
    到点退出后会 terminate worker，worker 的 test_stop 事件不一定来得及触发，
    于是「回查 0 个 job」被误读成「任务查不到」。增量落盘保证样本完整。
    """
    out = os.getenv("LOAD_JOB_DUMP")
    if not out:
        return
    with _JOBS_LOCK:
        ids = list(_JOBS)
    base = Path(out)
    target = base.with_name(f"{base.stem}.{os.getpid()}{base.suffix}")
    target.write_text(json.dumps({"mode": MODE, "pid": os.getpid(), "jobs": ids},
                                 ensure_ascii=False), encoding="utf-8")


@events.test_stop.add_listener
def _dump_jobs_on_stop(environment, **_kwargs) -> None:
    _dump_jobs()
