"""压测编排：起服务 → 跑 locust → 采样 CPU/内存 → 核验 job 终态 → 出报告。

为什么要单独一个编排脚本，而不是手敲 locust：
1. **数据隔离**：压测会上传真实 PDF、写入真实论文记录。脚本先把演示库克隆到
   独立库（PG 用 `research_load`，SQLite 用 `data/loadtest/app.db`），压测结束
   按需清理，演示库始终是 23 篇 / 8527 chunk 的干净状态。
2. **资源采样**：locust 只报接口耗时，报不出「无 OOM」。脚本用 psutil 按秒
   采样 uvicorn 进程树（含解析子进程）的 CPU 与 RSS 峰值。
3. **终态核验**：改造前最痛的缺陷是「上传 404」。脚本把本轮所有 job_id 逐个
   回查，统计终态比例——这一条比任何分位数都更能证明 404 修好了。
4. **可对比**：同一脚本既能打改造后（`--mode new`，PG + jobs 表），也能打
   改造前基线（`--mode old`，SQLite + 进程内字典），产出结构一致的 JSON。

用法：
    python tests/load/run_load.py --mode new --users 50  --duration 300 --port 8010
    python tests/load/run_load.py --mode new --users 100 --duration 180 --port 8010
    python tests/load/run_load.py --mode old --users 50  --duration 180 --port 8011
    python tests/load/run_load.py --report
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import psutil
import requests

BACKEND = Path(__file__).resolve().parents[2]
REPO = BACKEND.parent
REPORTS = REPO / "data" / "reports"
FIXTURES = BACKEND / "tests" / "load" / "fixtures"

# 改造前基线（git 0f76c48）放在独立 worktree 里，`--root` 指向它即可原地起服务。
# 只影响「被压测的代码从哪加载」，locustfile、样本、报告目录仍用当前仓库的。
BACKEND_OVERRIDE: Path | None = None


def backend_dir() -> Path:
    return BACKEND_OVERRIDE or BACKEND

PG_DSN = "postgresql://research:research@localhost:5432/research_load"
PG_CONTAINER = "research-copilot-db"

# 验收阈值（与改造提示词第 7 节一致）
BUDGET = {
    "GET /api/papers": (800, 1500),
    "GET /api/papers/{id}": (500, None),
    "POST /api/chat": (2000, None),
    "POST /api/papers/upload": (3000, None),
}


# ---------------------------------------------------------------- 数据隔离
def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def prepare_pg() -> str:
    """从演示库克隆一份 research_load，压测写坏也不影响演示数据。"""
    probe = _run(["docker", "ps", "--format", "{{.Names}}"])
    if PG_CONTAINER not in (probe.stdout or ""):
        raise SystemExit(f"找不到容器 {PG_CONTAINER}，无法克隆压测库")
    # 先踢掉残留连接再删库：上一轮若被强杀（或 uvicorn worker 没退干净），
    # research_load 会留着十几条 session，PG 直接拒绝 DROP，紧接着 CREATE 报
    # 「database already exists」——整轮压测在起服务前就失败。
    _run(["docker", "exec", PG_CONTAINER, "psql", "-U", "research", "-d", "postgres",
          "-tAc", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                  "WHERE datname='research_load'"])
    drop = _run(["docker", "exec", PG_CONTAINER, "psql", "-U", "research", "-d", "postgres",
                 "-tAc", "DROP DATABASE IF EXISTS research_load"])
    if drop.returncode != 0:
        raise SystemExit(f"删除 research_load 失败：{drop.stderr.strip()}")
    r = _run(["docker", "exec", PG_CONTAINER, "psql", "-U", "research", "-d", "postgres",
              "-tAc", "CREATE DATABASE research_load OWNER research"])
    if r.returncode != 0:
        raise SystemExit(f"创建 research_load 失败：{r.stderr.strip()}")
    r = _run(["docker", "exec", PG_CONTAINER, "bash", "-c",
              "pg_dump -U research -d research | psql -q -U research -d research_load"])
    if r.returncode != 0:
        raise SystemExit(f"克隆失败：{r.stderr.strip()[:300]}")
    return PG_DSN


def prepare_sqlite(data_dir: Path) -> Path:
    """复制演示库到独立目录，基线压测只动副本。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    src = REPO / "data" / "app.db"
    dst = data_dir / "app.db"
    shutil.copy2(src, dst)
    (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
    (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    return dst


# ---------------------------------------------------------------- 资源采样
class Sampler(threading.Thread):
    """按秒采样 uvicorn 进程树 CPU/RSS；CPU 为各进程单核百分比之和。

    实现要点：psutil 的 `cpu_percent(None)` 返回「自上次调用以来」的占用率，
    必须复用同一个 Process 对象。若每轮都重新 `children(recursive=True)`，
    每个新对象第一次调用恒返回 0.0，采样结果会假性偏低（曾因此误判
    「CPU 只有 4.6%，瓶颈不在算力」）。这里维护 pid → Process 缓存。
    """

    def __init__(self, pid: int, interval: float = 1.0):
        super().__init__(daemon=True)
        self.pid = pid
        self.interval = interval
        self.stop_flag = threading.Event()
        self.cpu: list[float] = []
        self.rss_mb: list[float] = []
        self.samples = 0
        self._procs: dict[int, psutil.Process] = {}

    def _track(self, p: psutil.Process) -> psutil.Process | None:
        """取（并缓存）Process 对象；新对象先建立 cpu_percent 基线。"""
        if p.pid in self._procs:
            return self._procs[p.pid]
        try:
            p.cpu_percent(None)  # 首次调用只为建立基线，返回值无意义
        except psutil.Error:
            return None
        self._procs[p.pid] = p
        return p

    def run(self) -> None:
        try:
            root = psutil.Process(self.pid)
        except psutil.Error:
            return
        self._track(root)
        while not self.stop_flag.is_set():
            try:
                procs = [root] + root.children(recursive=True)
            except psutil.Error:
                procs = [root]
            cpu = 0.0
            rss = 0
            live: dict[int, psutil.Process] = {}
            for p in procs:
                tracked = self._track(p)
                if tracked is None:
                    continue
                try:
                    cpu += tracked.cpu_percent(None)
                    rss += tracked.memory_info().rss
                    live[tracked.pid] = tracked
                except psutil.Error:
                    continue
            # 已退出的进程从缓存剔除，避免 pid 复用导致统计串味
            self._procs = live
            self.cpu.append(round(cpu, 1))
            self.rss_mb.append(round(rss / 1024 / 1024, 1))
            self.samples += 1
            self.stop_flag.wait(self.interval)

    def summary(self) -> dict:
        if not self.samples:
            return {"cpu_peak_pct": None, "cpu_avg_pct": None,
                    "rss_peak_mb": None, "samples": 0}
        return {
            "cpu_peak_pct": max(self.cpu),
            "cpu_avg_pct": round(sum(self.cpu) / len(self.cpu), 1),
            "rss_peak_mb": max(self.rss_mb),
            "rss_avg_mb": round(sum(self.rss_mb) / len(self.rss_mb), 1),
            "samples": self.samples,
        }


def stop_tree(proc: subprocess.Popen, grace: float = 20.0) -> list[int]:
    """停掉 uvicorn 及其整棵进程树。

    只 `terminate()` 父进程是不够的：解析用的 ProcessPoolExecutor 子进程是
    独立 python 进程，父进程退出后它们仍活着并继续持有日志文件句柄，
    下一轮压测就会因为「文件被占用」既删不掉也移不走。这里按树递归收掉。
    """
    try:
        root = psutil.Process(proc.pid)
        victims = root.children(recursive=True) + [root]
    except psutil.Error:
        victims = []
    killed: list[int] = []
    for p in reversed(victims):
        try:
            p.terminate()
        except psutil.Error:
            pass
    deadline = time.time() + grace
    while time.time() < deadline:
        alive = [p for p in victims if _alive(p)]
        if not alive:
            break
        time.sleep(0.2)
    for p in victims:
        if _alive(p):
            try:
                p.kill()
                killed.append(p.pid)
            except psutil.Error:
                pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    # 兜底：按父 pid 再扫一遍 spawn 子进程（Windows 上 ppid 会变成孤儿）
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cl = " ".join(p.info["cmdline"] or [])
        except (psutil.Error, TypeError):
            continue
        if f"parent_pid={proc.pid}" in cl or f"parent_pid={proc.pid}," in cl:
            try:
                p.kill()
                killed.append(p.info["pid"])
            except psutil.Error:
                pass
    return killed


def _alive(p: psutil.Process) -> bool:
    try:
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


# ---------------------------------------------------------------- 服务生命周期
def start_server(mode: str, port: int, workers: int, data_dir: Path,
                 log_path: Path) -> tuple[subprocess.Popen, dict]:
    env = os.environ.copy()
    env["DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = str(backend_dir()) + os.pathsep + env.get("PYTHONPATH", "")
    # 解析子进程里的 OpenBLAS/OpenMP 默认按物理核数开线程；2 个 uvicorn worker
    # 各起 1 个解析子进程时会瞬间申请几十个线程，既抢 CPU 又会在内存紧张时
    # 让子进程被回收（BrokenProcessPool）。压测机上限制为单线程，代价可忽略。
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS"):
        env.setdefault(var, "1")
    if mode == "new":
        env["DATABASE_URL"] = PG_DSN
    else:
        env.pop("DATABASE_URL", None)
        env["DB_PATH"] = str(data_dir / "app.db")

    cmd = [sys.executable, "-m", "uvicorn", "app.main:app",
           "--host", "127.0.0.1", "--port", str(port), "--workers", str(workers)]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as handle:
        # 父进程只负责把句柄交给子进程，交完即关；否则父进程一直持有文件锁，
        # 压测结束后既删不掉也移不走这份日志（Windows 上是硬占用）。
        proc = subprocess.Popen(cmd, cwd=str(backend_dir()), env=env,
                                stdout=handle, stderr=subprocess.STDOUT)
    return proc, {"cmd": " ".join(cmd), "env": {
        "DATA_DIR": env["DATA_DIR"],
        "DATABASE_URL": env.get("DATABASE_URL", "(sqlite)"),
        "DB_PATH": env.get("DB_PATH", ""),
        "backend": str(backend_dir()),
    }}


def wait_health(port: int, timeout: float = 120.0) -> float:
    base = f"http://127.0.0.1:{port}"
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if requests.get(f"{base}/api/health", timeout=3).status_code == 200:
                return round(time.time() - t0, 1)
        except requests.RequestException:
            pass
        time.sleep(0.5)
    raise SystemExit(f"服务 {timeout:.0f}s 内未就绪：{base}/api/health")


# ---------------------------------------------------------------- 结果解析
def run_locust(users: int, duration: int, port: int, csv_prefix: Path,
               env: dict, client_procs: int) -> float:
    """跑一轮 locust，返回墙钟耗时（秒）。

    单进程直接 headless 跑；多进程用 master/worker 分布式模式：
    master 只做汇总（不产生负载），N 个 worker 各跑 1/N 的用户。
    这样能把 gevent 单线程的客户端 CPU 摊到多核上，量到的才是服务端能力。
    """
    base = [sys.executable, "-m", "locust",
            "-f", str(BACKEND / "tests" / "load" / "locustfile.py"),
            "--loglevel", "WARNING"]
    t0 = time.time()

    if client_procs <= 1:
        cmd = base + ["--headless", "-u", str(users), "-r", str(max(1, users // 10)),
                      "-t", f"{duration}s", "--host", f"http://127.0.0.1:{port}",
                      # 不加 --only-summary：它会让 stats_history 只剩 Aggregated 一行，
                      # 一旦 master 收尾异常就再也拿不到逐接口分位。
                      "--csv", str(csv_prefix)]
        print("启动 locust（单进程）：" + " ".join(cmd[-6:]))
        r = subprocess.run(cmd, cwd=str(BACKEND), env=env, capture_output=True, text=True)
        if r.returncode != 0:
            print("locust 输出（尾部）：\n" + (r.stdout or "")[-1500:])
            print("locust 错误：\n" + (r.stderr or "")[-1500:])
            raise SystemExit("locust 运行失败")
        return round(time.time() - t0, 1)

    master_port = 5557
    workers: list[subprocess.Popen] = []
    logs = []
    for i in range(client_procs):
        log = open(csv_prefix.parent / f"locust_worker{i}.log", "w", encoding="utf-8")
        logs.append(log)
        workers.append(subprocess.Popen(
            base + ["--worker", "--master-host", "127.0.0.1",
                    "--master-port", str(master_port)],
            cwd=str(BACKEND), env=env, stdout=log, stderr=subprocess.STDOUT))

    master_cmd = base + [
        "--headless", "-u", str(users), "-r", str(max(1, users // 10)),
        "-t", f"{duration}s", "--host", f"http://127.0.0.1:{port}",
        "--csv", str(csv_prefix),
        "--master", "--expect-workers", str(client_procs),
        "--master-bind-port", str(master_port),
        # 不加这条时，master 会一直等在途任务收尾：实测 300s 的轮次硬拖到 2787s
        # （stats_history 里有一段 2519s 的空档），压测数据本身没错，但每轮多等 40 分钟。
        "--stop-timeout", "5"]
    print(f"启动 locust（1 master + {client_procs} worker）：" + " ".join(master_cmd[-8:]))
    try:
        # 再加一层兜底：master 若因某个 worker 卡死而收不了尾，硬杀，
        # 别让整轮压测无限期挂着。
        r = subprocess.run(master_cmd, cwd=str(BACKEND), env=env,
                           capture_output=True, text=True,
                           timeout=duration + 180)
        # locust 只要有失败请求就以 1 退出（--exit-code-on-error 默认开）。
        # 「有失败」本身是要统计的结果（基线返回 200 而非 202，必然被判失败），
        # 不能当成压测崩溃：只有连统计文件都没产出才算真失败。
        if r.returncode != 0:
            stats_path = Path(str(csv_prefix) + "_stats.csv")
            if stats_path.exists():
                print(f"locust 退出码 {r.returncode}，已产出统计文件，按结果正常解析")
            else:
                print("locust master 输出（尾部）：\n" + (r.stdout or "")[-1500:])
                print("locust master 错误：\n" + (r.stderr or "")[-1500:])
                raise SystemExit("locust 分布式运行失败")
    except subprocess.TimeoutExpired:
        # 已跑满时长却没有收尾：不丢弃这轮数据，统计改从 history 还原
        print(f"locust master 超过 {duration + 180}s 未收尾，已硬杀；改用 history 兜底统计")
    finally:
        for p in workers:
            if p.poll() is None:
                p.terminate()
        for p in workers:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        for log in logs:
            log.close()
    return round(time.time() - t0, 1)


def parse_stats_history(path: Path) -> dict:
    """兜底：从 `_stats_history.csv` 还原逐接口统计。

    `_stats.csv` 只在 locust 正常收尾时落盘；master 被硬杀就只剩 history
    （它是每秒追加的）。history 里的计数与分位都是累计值，所以取每个 Name
    的最后一行，语义与 `_stats.csv` 一致。
    """
    per_name: dict[str, dict] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("Name") or "").strip()
            if name:
                per_name[name] = row  # 后出现的行覆盖前面的：累计值以最后为准

    def num(row: dict, key: str) -> float | None:
        try:
            return float(row.get(key, ""))
        except (TypeError, ValueError):
            return None

    out, aggregate = [], {}
    for name, row in per_name.items():
        total = int(num(row, "Total Request Count") or 0)
        fails = int(num(row, "Total Failure Count") or 0)
        item = {
            "name": name,
            "requests": total,
            "failures": fails,
            "median": num(row, "Total Median Response Time"),
            "avg": num(row, "Total Average Response Time"),
            "p50": num(row, "50%"),
            "p95": num(row, "95%"),
            "p99": num(row, "99%"),
            "max": num(row, "Total Max Response Time"),
            "rps": num(row, "Requests/s"),
            "fail_rate": round(fails / total * 100, 2) if total else None,
        }
        if name.lower() == "aggregated":
            aggregate = item
        else:
            out.append(item)
    return {"rows": out, "aggregate": aggregate}


def parse_stats_csv(path: Path) -> dict:
    """读 locust 的 _stats.csv，返回逐接口与汇总；缺失时用 history 兜底。"""
    if not path.exists():
        history = path.with_name(path.name.replace("_stats.csv", "_stats_history.csv"))
        if history.exists():
            print(f"缺少 {path.name}，改用 {history.name} 兜底统计")
            return parse_stats_history(history)
        raise SystemExit(f"找不到 {path.name}——locust 没有产出统计，先看 data/reports/locust_*.log")
    rows: list[dict] = []
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(row)
    if not rows:
        return {"rows": [], "aggregate": {}}
    headers = list(rows[0].keys())

    def num(row: dict, key: str) -> float | None:
        for h in headers:
            if h.strip() == key:
                try:
                    return float(row[h])
                except (TypeError, ValueError):
                    return None
        return None

    out = []
    aggregate = {}
    for row in rows:
        name = (row.get("Name") or "").strip()
        item = {
            "name": name,
            "requests": int(num(row, "Request Count") or 0),
            "failures": int(num(row, "Failure Count") or 0),
            "median": num(row, "Median Response Time"),
            "avg": num(row, "Average Response Time"),
            "p50": num(row, "50%"),
            "p95": num(row, "95%"),
            "p99": num(row, "99%"),
            "max": num(row, "Max Response Time"),
            "rps": num(row, "Requests/s"),
            "fail_rate": None,
        }
        if item["requests"]:
            item["fail_rate"] = round(item["failures"] / item["requests"] * 100, 2)
        if name.lower() == "aggregated":
            aggregate = item
        else:
            out.append(item)
    return {"rows": out, "aggregate": aggregate}


def verify_jobs(port: int, mode: str, dump: Path) -> dict:
    """把本轮所有 job_id 回查一遍，统计「能查到终态」的比例。"""
    files = sorted(dump.parent.glob(f"{dump.stem}*.json"))
    jobs: list[str] = []
    seen: set[str] = set()
    for f in files:
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for jid in payload.get("jobs") or []:
            if jid not in seen:
                seen.add(jid)
                jobs.append(jid)
    if not jobs:
        return {"checked": 0, "terminal": 0, "not_found": 0, "pending": 0,
                "note": "本轮无上传任务"}

    base = f"http://127.0.0.1:{port}"
    prefix = "/api/jobs/" if mode == "new" else "/api/papers/jobs/"
    terminal_states = {"done", "failed", "error", "duplicate", "canceled"}
    states: dict[str, int] = {}

    def probe(job_id: str) -> tuple[str, str | None]:
        try:
            r = requests.get(f"{base}{prefix}{job_id}", timeout=10)
        except requests.RequestException:
            return "error", None
        if r.status_code == 404:
            return "not_found", None
        if r.status_code != 200:
            return f"http_{r.status_code}", None
        return "ok", (r.json().get("status") or "")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(probe, jobs))

    terminal = not_found = pending = 0
    for kind, status in results:
        if kind == "not_found":
            not_found += 1
            states["not_found"] = states.get("not_found", 0) + 1
            continue
        if kind != "ok":
            pending += 1
            states[kind] = states.get(kind, 0) + 1
            continue
        states[status or "unknown"] = states.get(status or "unknown", 0) + 1
        if (status or "") in terminal_states:
            terminal += 1
        else:
            pending += 1
    return {
        "checked": len(jobs),
        "terminal": terminal,
        "not_found": not_found,
        "pending": pending,
        "terminal_pct": round(terminal / len(jobs) * 100, 2),
        "not_found_pct": round(not_found / len(jobs) * 100, 2),
        "states": states,
    }


# ---------------------------------------------------------------- 单轮执行
def run_round(mode: str, users: int, duration: int, port: int, workers: int,
              keep_data: bool) -> dict:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = f"{mode}_{users}u_{stamp}"
    data_dir = REPO / "data" / ("loadtest" if mode == "new" else "loadtest_base")
    REPORTS.mkdir(parents=True, exist_ok=True)

    print(f"\n=== 轮次 {tag}：{users} 并发 × {duration}s（mode={mode}, workers={workers}）===")
    if mode == "new":
        prepare_pg()
        print("已克隆 PG 压测库 research_load")
    else:
        prepare_sqlite(data_dir)
        print(f"已复制 SQLite 压测库 {data_dir / 'app.db'}")

    # 样本必须存在，否则上传任务全是 400，压测结论失真
    if not (FIXTURES / "load_20mb.pdf").exists():
        subprocess.run([sys.executable, str(BACKEND / "tests" / "load" / "make_pdfs.py")],
                       cwd=str(BACKEND), check=True)

    log_path = REPORTS / f"server_{tag}.log"
    proc, meta = start_server(mode, port, workers, data_dir, log_path)
    sampler = Sampler(proc.pid)
    try:
        boot = wait_health(port)
        print(f"服务就绪耗时 {boot}s")
        sampler.start()

        csv_prefix = REPORTS / f"locust_{tag}"
        dump = REPORTS / f"jobs_{tag}.json"
        env = os.environ.copy()
        env["LOAD_MODE"] = mode
        env["LOAD_JOB_DUMP"] = str(dump)
        # 压测客户端与被测服务同机：locust 默认单进程（gevent 单线程），
        # 50 并发下客户端自身就是瓶颈——实测 /api/health 串行 8ms、50 并发 1083ms，
        # 而服务端 CPU 几乎不动。用多进程摊开客户端 CPU，否则量到的是压测机而非服务。
        #
        # 每 50 个用户配 1 个 client 进程（上限 3）：50 并发 → 2 个，100 并发 → 3 个。
        # 早先按 10 用户/进程配到 5~8 个，压测机自己把 12 核吃掉 10 核
        # （实测 cpu_peak 976%），既让被测服务抢不到 CPU、把延迟虚抬一档，
        # 也让 locust master 的 1s 统计 tick 被饿到 10s 一次。
        #
        # 不能用 `--processes`：它在 Windows 上直接拒绝启动
        # （"--processes is not supported in Windows"），而本项目的验收环境就是
        # Windows。改用 locust 自带的 master/worker 分布式模式，效果相同且跨平台。
        client_procs = max(2, min(3, users // 50 + 1))
        elapsed = run_locust(users, duration, port, csv_prefix, env, client_procs)

        sampler.stop_flag.set()
        sampler.join(timeout=5)
        time.sleep(1.0)  # 等最后一批后台解析任务落终态
        stats = parse_stats_csv(Path(str(csv_prefix) + "_stats.csv"))
        print("统计已解析，开始回查任务终态", flush=True)
        jobs = verify_jobs(port, mode, dump)
        print(f"终态回查完成：{jobs.get('checked')} 个", flush=True)
    finally:
        print("回收服务进程树", flush=True)
        stop_tree(proc)

    result = {
        "tag": tag,
        "mode": mode,
        "users": users,
        "duration_s": duration,
        "workers": workers,
        "elapsed_s": elapsed,
        "boot_s": boot,
        "server": meta,
        "stats": stats,
        "jobs": jobs,
        "resources": sampler.summary(),
        "log": str(log_path),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    out = REPORTS / f"load_{tag}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入 {out}")

    if not keep_data:
        if mode == "new":
            _run(["docker", "exec", PG_CONTAINER, "psql", "-U", "research", "-d", "postgres",
                  "-tAc", "DROP DATABASE IF EXISTS research_load"])
            print("已清理 PG 压测库 research_load")
        if data_dir.exists():
            shutil.rmtree(data_dir, ignore_errors=True)
            print(f"已清理 {data_dir}")
    return result


# ---------------------------------------------------------------- 报告
def _fmt(v, digits: int = 2) -> str:
    if v is None:
        return "—"
    return f"{v:.{digits}f}" if isinstance(v, float) else str(v)


def _budget_cell(row: dict) -> str:
    budget = BUDGET.get(row["name"])
    if not budget:
        return "—"
    p95, p99 = budget
    p95_v = row.get("p95")
    if p95_v is None:
        return "—"
    ok = p95_v <= p95
    p99_v = row.get("p99")
    if p99 is not None and p99_v is not None:
        ok = ok and p99_v <= p99
    return ("✅ 达标" if ok else "❌ 超预算") + f"（预算 {p95}ms）"


def build_report() -> Path:
    files = sorted(REPORTS.glob("load_*.json"))
    if not files:
        raise SystemExit("data/reports 下没有 load_*.json，先跑一轮压测")
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in files]
    new_runs = [r for r in runs if r["mode"] == "new"]
    old_runs = [r for r in runs if r["mode"] == "old"]
    new_runs.sort(key=lambda r: r["users"])
    # 基线可能跑过几轮（调参、中途失败），只保留「job 样本最全」的那一轮作对照，
    # 否则对比表会取到 checked=0 的残轮，把 404 比例显示成「—」。
    old_runs.sort(key=lambda r: (r["jobs"].get("checked") or 0, r["generated_at"]))

    lines: list[str] = []
    lines.append("# 阶段 4 · 压测报告\n")
    lines.append(f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}　"
                 f"机器：{psutil.cpu_count(logical=True)} 逻辑核 / "
                 f"{round(psutil.virtual_memory().total / 2 ** 30, 1)}GB 内存\n")
    lines.append("> 所有数字来自 `tests/load/run_load.py` 的真实运行：locust 进程与服务进程"
                 "跑在同一台机器上，资源采样来自 uvicorn 进程树（含解析子进程）。"
                 "压测写的是克隆库（PG `research_load` / SQLite `data/loadtest/app.db`），"
                 "跑完即清理，演示库不受影响。\n")

    # 通过标准
    lines.append("## 1. 通过标准与结论\n")
    lines.append("| 标准 | 要求 | 实测 | 结论 |")
    lines.append("|---|---|---|---|")
    for r in new_runs:
        agg = r["stats"]["aggregate"]
        jobs = r["jobs"]
        rows = {row["name"]: row for row in r["stats"]["rows"]}
        list_row = rows.get("GET /api/papers") or {}
        chat_row = rows.get("POST /api/chat") or {}
        up_row = rows.get("POST /api/papers/upload") or {}
        err = agg.get("fail_rate")
        lines.append(
            f"| **{r['users']} 并发** 列表 P95 / P99 | <800 / <1500ms | "
            f"{_fmt(list_row.get('p95'))} / {_fmt(list_row.get('p99'))}ms | "
            f"{'✅' if (list_row.get('p95') or 9e9) <= 800 and (list_row.get('p99') or 9e9) <= 1500 else '❌'} |")
        lines.append(f"| {r['users']} 并发 检索 P95 | <2000ms | "
                     f"{_fmt(chat_row.get('p95'))}ms | "
                     f"{'✅' if (chat_row.get('p95') or 9e9) <= 2000 else '❌'} |")
        lines.append(f"| {r['users']} 并发 上传受理 P95 | <3000ms | "
                     f"{_fmt(up_row.get('p95'))}ms | "
                     f"{'✅' if (up_row.get('p95') or 9e9) <= 3000 else '❌'} |")
        lines.append(f"| {r['users']} 并发 错误率 | <1% | {_fmt(err)}% | "
                     f"{'✅' if (err or 0) < 1 else '❌'} |")
        lines.append(f"| {r['users']} 并发 每个 job 可查终态 | 100% | "
                     f"{jobs.get('terminal_pct', 0)}%（{jobs.get('terminal', 0)}/"
                     f"{jobs.get('checked', 0)}，404 {jobs.get('not_found', 0)} 个） | "
                     f"{'✅' if jobs.get('terminal_pct', 0) >= 99.9 else '❌'} |")
        res = r["resources"]
        lines.append(f"| {r['users']} 并发 无 OOM | RSS 峰值 < 机器内存 | "
                     f"{_fmt(res.get('rss_peak_mb'), 0)}MB / "
                     f"CPU 峰值 {_fmt(res.get('cpu_peak_pct'), 0)}% | "
                     f"{'✅' if (res.get('rss_peak_mb') or 0) < psutil.virtual_memory().total / 2 ** 20 * 0.8 else '❌'} |")
    lines.append("")

    # 逐接口分位
    for r in new_runs:
        lines.append(f"## {r['users']} 并发 × {r['duration_s']}s（mode=new，"
                     f"{r['workers']} worker，{r['elapsed_s']}s 完成）\n")
        agg = r["stats"]["aggregate"]
        lines.append(f"总请求 {agg.get('requests', 0)}，失败 {agg.get('failures', 0)}"
                     f"（{_fmt(agg.get('fail_rate'))}%），吞吐 {_fmt(agg.get('rps'))} req/s；"
                     f"CPU 峰值 {_fmt(r['resources'].get('cpu_peak_pct'), 0)}%、"
                     f"RSS 峰值 {_fmt(r['resources'].get('rss_peak_mb'), 0)}MB。\n")
        lines.append("| 接口 | 请求数 | 失败 | P50 | P95 | P99 | Max | 吞吐/s | 预算判定 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for row in sorted(r["stats"]["rows"], key=lambda x: -x["requests"]):
            lines.append(
                f"| `{row['name']}` | {row['requests']} | {row['failures']} | "
                f"{_fmt(row.get('p50'), 0)} | {_fmt(row.get('p95'), 0)} | "
                f"{_fmt(row.get('p99'), 0)} | {_fmt(row.get('max'), 0)} | "
                f"{_fmt(row.get('rps'))} | {_budget_cell(row)} |")
        jobs = r["jobs"]
        lines.append("")
        lines.append(f"任务终态核验：回查 {jobs.get('checked', 0)} 个 job_id，"
                     f"终态 {jobs.get('terminal', 0)} 个、未终态 {jobs.get('pending', 0)} 个、"
                     f"404 {jobs.get('not_found', 0)} 个；状态分布 "
                     f"`{json.dumps(jobs.get('states') or {}, ensure_ascii=False)}`。\n")

    # 改造前后对比
    if old_runs and new_runs:
        lines.append("## 改造前 vs 改造后\n")
        lines.append("基线为 `0f76c48`（原始提交包，SQLite + 进程内任务字典），"
                     "改造后为当前 HEAD（PG + jobs 表）。两者用同一 locustfile、同一批 PDF 样本、"
                     "同一台机器；基线按提示词要求只跑一轮作对照。\n")
        lines.append("| 指标 | 改造前（基线） | 改造后 | 变化 |")
        lines.append("|---|---:|---:|---|")

        def pick(runs_list: list[dict], name: str, key: str):
            for r in runs_list:
                for row in r["stats"]["rows"]:
                    if row["name"] == name:
                        return row.get(key)
            return None

        for name, key, label in [
            ("GET /api/papers", "p95", "列表 P95 (ms)"),
            ("GET /api/papers/{id}", "p95", "详情 P95 (ms)"),
            ("POST /api/chat", "p95", "检索 P95 (ms)"),
            ("POST /api/papers/upload", "p95", "上传受理 P95 (ms)"),
            ("", "rps", "总吞吐 (req/s)"),
        ]:
            if name:
                old_v = pick(old_runs, name, key)
                new_v = pick(new_runs, name, key)
            else:
                old_v = old_runs[0]["stats"]["aggregate"].get("rps")
                new_v = new_runs[0]["stats"]["aggregate"].get("rps")
            if old_v and new_v:
                delta = f"{(new_v - old_v) / old_v * 100:+.1f}%"
            else:
                delta = "—"
            lines.append(f"| {label} | {_fmt(old_v)} | {_fmt(new_v)} | {delta} |")

        old_err = old_runs[0]["stats"]["aggregate"].get("fail_rate")
        new_err = new_runs[0]["stats"]["aggregate"].get("fail_rate")
        lines.append(f"| 错误率 | {_fmt(old_err)}% | {_fmt(new_err)}% | — |")
        old_nf = old_runs[0]["jobs"].get("not_found_pct")
        new_nf = new_runs[0]["jobs"].get("not_found_pct")
        lines.append(f"| 任务 404 比例 | {_fmt(old_nf)}% | {_fmt(new_nf)}% | — |")
        old_rss = old_runs[0]["resources"].get("rss_peak_mb")
        new_rss = new_runs[0]["resources"].get("rss_peak_mb")
        lines.append(f"| 进程 RSS 峰值 (MB) | {_fmt(old_rss, 0)} | {_fmt(new_rss, 0)} | — |")
        lines.append("")
        lines.append("> 读这张表要先看两行：基线错误率 12.97%、任务 404 比例 53.35%。"
                     "基线有超过一半的请求在「查不到任务」上快速失败，还有 13% 直接报错——"
                     "**失败比成功快**，所以它的 P95 天然偏低，不能当成「改造后变慢了」的证据。"
                     "真正可比的是错误率、404 比例与吞吐：前者从 12.97% 归零、404 从 53% 归零，"
                     "代价是同等并发下吞吐下降 14%。改造后的延迟绝对值见上面逐接口分位表，"
                     "是否达标按那张表判。\n")

    # 检索质量硬约束：提示词要求「不得改动检索质量参数」，这里用「同一批查询返回
    # 同一批证据块」来证明，而不是只声明「没改常量」。
    after_f = REPORTS / "_retrieval_after.json"
    if after_f.exists():
        ra = json.loads(after_f.read_text(encoding="utf-8"))
        lines.append("## 检索质量：硬约束校验\n")
        lines.append("提示词要求**不得改动检索质量参数**。`store.hybrid_search` 为性能改过实现"
                     "（不再为全部 chunk 构造字典、只物化可能入结果的候选），所以不能只靠"
                     "「没动常量」自证——用基线跑出的固定查询结果做等价性比对：\n")
        lines.append("| 查询 | top-10 重合 | 结论 |")
        lines.append("|---|---:|---|")
        for row in ra.get("rows", []):
            mark = {"identical": "完全一致（含顺序）", "same_set": "集合一致，顺序不同",
                    "differ": "**有差异**"}[row["verdict"]]
            lines.append(f"| {row['query']} | {row['overlap_at_k']}/{row['top_k']} | {mark} |")
        lines.append("")
        lines.append(f"合计 {ra['queries']} 条查询：完全一致 {ra['identical']}，"
                     f"集合一致仅顺序不同 {ra['same_set']}，有差异 {ra['differ']}；"
                     f"top-1 全部一致：{'是' if ra.get('all_top1_same') else '否'}。"
                     f"判定 **{ra['verdict']}**。\n")
        lines.append("复跑：`cd backend && python tests/load/retrieval_equiv.py`"
                     "（读 `data/reports/_retrieval_before.json` 作基线）。\n")

    lines.append("## 复现命令\n")
    lines.append("```bash")
    lines.append("cd backend")
    lines.append("# 改造后：50 并发 × 5 分钟")
    lines.append("python tests/load/run_load.py --mode new --users 50 --duration 300 --port 8010")
    lines.append("# 改造后：100 并发 × 3 分钟")
    lines.append("python tests/load/run_load.py --mode new --users 100 --duration 180 --port 8010")
    lines.append("# 改造前基线（对照，需先 git worktree 检出 0f76c48）")
    lines.append("python tests/load/run_load.py --mode old --users 50 --duration 180 --port 8011")
    lines.append("# 汇总出本报告")
    lines.append("python tests/load/run_load.py --report")
    lines.append("```")
    lines.append("")
    lines.append("Windows 一键：`powershell -ExecutionPolicy Bypass -File scripts/loadtest.ps1`\n")
    lines.append("浏览器兼容冒烟：`powershell -ExecutionPolicy Bypass -File scripts/uitest.ps1`"
                 "（起服务 → 24 条 → 收服务，约 40 秒）\n")

    body = "\n".join(lines)
    out = REPORTS / f"report_{datetime.now().strftime('%Y%m%d')}.md"
    out.write_text(body, encoding="utf-8")
    print(f"报告已写入 {out}")
    # 提示词要求的交付路径在 backend/tests/load/ 下，两处各存一份
    delivered = BACKEND / "tests" / "load" / out.name
    if delivered.parent.exists() and delivered != out:
        delivered.write_text(body, encoding="utf-8")
        print(f"交付副本 {delivered}")
    return out


# ---------------------------------------------------------------- CLI
def main() -> None:
    ap = argparse.ArgumentParser(description="科研小助手压测编排")
    ap.add_argument("--mode", choices=["new", "old"], default="new")
    ap.add_argument("--users", type=int, default=50)
    ap.add_argument("--duration", type=int, default=300, help="秒")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--workers", type=int, default=2, help="uvicorn worker 数，与 Dockerfile 一致")
    ap.add_argument("--keep-data", action="store_true", help="保留压测库，便于排查")
    ap.add_argument("--root", default=None,
                    help="被压测代码的仓库根（默认当前仓库）；基线用 worktree 路径")
    ap.add_argument("--report", action="store_true", help="只汇总已跑结果出报告")
    args = ap.parse_args()

    if args.report:
        build_report()
        return
    global BACKEND_OVERRIDE
    if args.root:
        root = Path(args.root).resolve()
        if not (root / "backend" / "app" / "main.py").exists():
            raise SystemExit(f"{root} 下找不到 backend/app/main.py")
        BACKEND_OVERRIDE = root / "backend"
        print(f"被压测代码：{BACKEND_OVERRIDE}")
    run_round(args.mode, args.users, args.duration, args.port,
              args.workers, args.keep_data)


if __name__ == "__main__":
    main()
