"""登录链路的两条 SLA：`/api/auth/login` P95 < 500ms、登录页首屏 < 1.5s。

为什么单独一个脚本：locust 压的是业务接口，`/api/auth/login` 每次都要跑一遍
argon2（故意慢，防爆破），混在 40/20/25/10/5 的配比里占比太低，P95 会被平均
掉，看不出「登录本身是不是卡」。这里顺序打 N 次，统计真实的分布。

用法（后端已起在 8000，账号用 --create 现建）：
    python scripts/bench_auth_sla.py --base http://127.0.0.1:8000 \
        --data-dir ../data/sla --create --n 60
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import statistics
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def ensure_user(data_dir: str, account: str, password: str) -> None:
    """直接在同一个库文件里建账号。脚本和 uvicorn 是两个进程，各开各的连接，
    SQLite 写入立刻对读连接可见，不需要重启服务。"""
    os.environ["DATA_DIR"] = data_dir
    os.environ.setdefault("DB_PATH", str(Path(data_dir) / "app.db"))
    sys.path.insert(0, str(BACKEND))
    from app import auth, db  # noqa: PLC0415  —— 必须等环境变量就位后再导入

    db.init_db()
    if db.query("SELECT 1 FROM users WHERE account=?", (account,)):
        print(f"账号 {account} 已存在")
        return
    auth.create_user(account, password, role="student", display_name="SLA 压测")
    print(f"已创建账号 {account}")


def login_once(base: str, account: str, password: str) -> tuple[int, float, str]:
    host, port = base.split("//", 1)[1].split("/")[0].split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=15)
    body = json.dumps({"account": account, "password": password, "remember": True})
    t0 = time.perf_counter()
    conn.request("POST", "/api/auth/login", body=body,
                 headers={"Content-Type": "application/json"})
    r = conn.getresponse()
    payload = r.read()
    elapsed = (time.perf_counter() - t0) * 1000
    cookie = ""
    for k, v in r.getheaders():
        if k.lower() == "set-cookie":
            cookie = v.split(";")[0]
            break
    conn.close()
    detail = ""
    if r.status != 200:
        try:
            detail = json.loads(payload).get("detail", "")
        except Exception:
            detail = payload[:120].decode("utf-8", "replace")
    return r.status, elapsed, detail or cookie


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round((p / 100) * len(ordered) + 0.5)) - 1))
    return ordered[k]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--data-dir", default=str(BACKEND.parent / "data" / "sla"))
    ap.add_argument("--account", default="sla@local")
    ap.add_argument("--password", default="Sla1234!")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--create", action="store_true")
    args = ap.parse_args()

    Path(args.data_dir).mkdir(parents=True, exist_ok=True)
    if args.create:
        ensure_user(args.data_dir, args.account, args.password)

    # 预热 3 次：第一次要建连接、读账号、argon2 参数自检，放进统计会拉偏 P95
    for _ in range(3):
        login_once(args.base, args.account, args.password)

    times: list[float] = []
    bad = 0
    for i in range(args.n):
        status, ms, extra = login_once(args.base, args.account, args.password)
        if status == 200 and extra.startswith("rc_session="):
            times.append(ms)
        else:
            bad += 1
            print(f"  第 {i + 1} 次失败：HTTP {status} {extra[:80]}")
    if not times:
        print("没有一次成功，无法统计")
        return 1

    times.sort()
    p50, p95 = pct(times, 50), pct(times, 95)
    print(f"\n登录接口 {len(times)} 次成功 / {bad} 次失败")
    print(f"  min {times[0]:.0f}ms  p50 {p50:.0f}ms  p95 {p95:.0f}ms  max {times[-1]:.0f}ms")
    print(f"  均值 {statistics.mean(times):.0f}ms  标准差 {statistics.pstdev(times):.0f}ms")
    ok = p95 < 500 and bad == 0
    print(f"\n{'PASS' if ok else 'FAIL'}  P95 < 500ms（实测 {p95:.0f}ms），失败 {bad}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
