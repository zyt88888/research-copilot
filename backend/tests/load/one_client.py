"""独立进程串行客户端：用于区分「服务端慢」与「压测客户端自身瓶颈」。

用法：python tests/load/one_client.py http://127.0.0.1:8014 /api/papers 100
"""
import sys
import time

import requests


def main() -> None:
    base, path, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
    sess = requests.Session()
    ts: list[float] = []
    errs = 0
    for _ in range(n):
        t0 = time.time()
        try:
            r = sess.get(base + path, timeout=120)
            if r.status_code != 200:
                errs += 1
        except Exception:
            errs += 1
        ts.append((time.time() - t0) * 1000)
    ts.sort()
    total = sum(ts) / 1000
    print(f"serial n={n} p50={ts[len(ts) // 2]:.0f} p95={ts[int(len(ts) * 0.95) - 1]:.0f} "
          f"err={errs} rps={n / total:.1f}")


if __name__ == "__main__":
    main()
