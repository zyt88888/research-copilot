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


class ResearchUser(HttpUser):
    """按 40/20/25/10/5 配比混合打五类请求。

    每个虚拟用户在 `on_start` 里先拿一个会话，否则 77 个业务接口全部 401，
    压出来的是「鉴权中间件有多快」，不是业务有多快。

    两种取会话方式：
    - 配了 `LOAD_ACCOUNT` / `LOAD_PASSWORD`：走真实登录，顺带把 argon2 校验
      这个 CPU 热点压进去（这也是 `/api/auth/login` P95 的来源）；
    - 没配：`POST /api/auth/guest`。游客与注册用户权限相同，且天然隔离——
      每个虚拟用户一份数据，列表/详情不会互相踩。
    """

    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.papers: list[str] = []
        self.loaded_at = 0.0
        # 自己上传的任务。不能共用全局 _JOBS：别人的 job 按隔离规则就是 404，
        # 会把「隔离正常」记成「任务查不到」——上一轮 14 条失败全是这么来的。
        self.jobs: list[str] = []
        account = os.getenv("LOAD_ACCOUNT", "").strip()
        password = os.getenv("LOAD_PASSWORD", "").strip()
        if account and password:
            with self.client.post("/api/auth/login", name="POST /api/auth/login (setup)",
                                  json={"account": account, "password": password},
                                  catch_response=True) as r:
                if r.status_code != 200:
                    r.failure(f"登录失败 HTTP {r.status_code}")
                    return
        else:
            with self.client.post("/api/auth/guest", name="POST /api/auth/guest (setup)",
                                  catch_response=True) as r:
                if r.status_code != 200:
                    r.failure(f"游客创建失败 HTTP {r.status_code}")
                    return
        # 会话确认：拿不到 cookie 时后续全是 401，早点报出来比看一堆红字省事
        with self.client.get("/api/auth/me", name="GET /api/auth/me (setup)",
                             catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"会话没建起来 HTTP {r.status_code}")
        self._refresh_papers()

    def _refresh_papers(self) -> None:
        """缓存自己的论文 id，60s 过期。必须挂在实例上：跨用户共享会拿到别人的 id，
        后续详情请求全 404，看起来像接口坏了。"""
        now = time.time()
        if self.papers and now - self.loaded_at < 60:
            return
        with self.client.get("/api/papers", name="GET /api/papers (seed)",
                             catch_response=True) as r:
            if r.status_code == 200:
                items = r.json().get("papers") or []
                ids = [p.get("id") for p in items if isinstance(p, dict) and p.get("id")]
                if ids:
                    self.papers = ids
                    self.loaded_at = now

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
            # 新游客列表本来就是空的，不能判失败；只校验结构
            if not isinstance(data, dict) or "papers" not in data:
                r.failure("响应缺少 papers 字段")

    # ---- 20% 详情 ----
    @task(20)
    def paper_detail(self) -> None:
        if not self.papers:
            self._refresh_papers()
        if not self.papers:
            # 还没上传过论文，详情请求无处可打；跳过而不是记一次「空跑」
            return
        pid = random.choice(self.papers)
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
                self.jobs.append(job_id)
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
            # 新论文要等解析完才进列表；把缓存标记为过期，下一次详情任务会重取，
            # 否则这个虚拟用户全程只有空列表，20% 的详情流量一条都打不出去
            self.loaded_at = 0.0

    # ---- 5% 进度轮询 ----
    @task(5)
    def poll_job(self) -> None:
        job_id = self.jobs[-1] if self.jobs else None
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
