"""并发探针：不用 locust，直接用 httpx 打指定并发，用来区分「服务端慢」和「压测客户端慢」。

locust 的 `wait_time` 会在每个任务之间插入 1–3s 思考时间，50 个用户实际同时在飞的
请求只有个位数，量出来的是「用户感知延迟」，不是「服务端吞吐上限」。这个探针
每个并发位都持续压满，测的是服务端在 N 个请求同时在飞时的真实分位。

用法（服务已在 8020 端口跑起来）：
    python tests/load/probe.py --port 8020 --concurrency 50 --seconds 15
    python tests/load/probe.py --port 8020 --concurrency 50 --seconds 15 --only chat
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time

import httpx

QUERY = {"query": "Transformer 的注意力机制怎么计算", "top_k": 8}


async def one(client: httpx.AsyncClient, kind: str, base: str,
              paper_id: str | None) -> tuple[int, float]:
    t0 = time.perf_counter()
    if kind == "list":
        r = await client.get(f"{base}/api/papers")
    elif kind == "chat":
        r = await client.post(f"{base}/api/chat", json=QUERY)
    elif kind == "detail":
        r = await client.get(f"{base}/api/papers/{paper_id}")
    else:
        raise ValueError(kind)
    return r.status_code, (time.perf_counter() - t0) * 1000


async def worker(client, kind, base, paper_id, deadline, sink: list) -> None:
    while time.perf_counter() < deadline:
        try:
            code, ms = await one(client, kind, base, paper_id)
        except httpx.HTTPError:
            code, ms = 0, 0.0
        sink.append((code, ms))


def pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    vals = sorted(vals)
    idx = min(len(vals) - 1, int(round((len(vals) - 1) * q)))
    return round(vals[idx], 1)


async def probe(base: str, kind: str, concurrency: int, seconds: int) -> dict:
    limits = httpx.Limits(max_connections=concurrency + 10,
                          max_keepalive_connections=concurrency + 10)
    async with httpx.AsyncClient(timeout=60, limits=limits,
                                 headers={"Accept-Encoding": "gzip"}) as client:
        paper_id = None
        if kind == "detail":
            r = await client.get(f"{base}/api/papers")
            paper_id = (r.json().get("papers") or [{}])[0].get("id")
        sink: list[tuple[int, float]] = []
        deadline = time.perf_counter() + seconds
        t0 = time.perf_counter()
        await asyncio.gather(*[worker(client, kind, base, paper_id, deadline, sink)
                               for _ in range(concurrency)])
        wall = time.perf_counter() - t0
    lat = [ms for code, ms in sink if code == 200]
    bad = sum(1 for code, _ in sink if code != 200)
    return {
        "kind": kind,
        "concurrency": concurrency,
        "seconds": seconds,
        "requests": len(sink),
        "ok": len(lat),
        "bad": bad,
        "rps": round(len(sink) / wall, 1),
        "p50": pct(lat, 0.50),
        "p95": pct(lat, 0.95),
        "p99": pct(lat, 0.99),
        "avg": round(statistics.fmean(lat), 1) if lat else 0.0,
        "max": round(max(lat), 1) if lat else 0.0,
    }


async def main_async(args) -> None:
    base = f"http://127.0.0.1:{args.port}"
    kinds = ["list", "detail", "chat"] if args.only == "all" else [args.only]
    out = []
    for kind in kinds:
        for c in args.concurrency:
            res = await probe(base, kind, c, args.seconds)
            out.append(res)
            print(f"{kind:7s} c={c:3d}  {res['requests']:6d} req  {res['rps']:7.1f} req/s  "
                  f"p50={res['p50']:7.1f}  p95={res['p95']:7.1f}  "
                  f"p99={res['p99']:7.1f}  max={res['max']:7.1f}  bad={res['bad']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"写入 {args.json}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8020)
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 10, 50])
    ap.add_argument("--seconds", type=int, default=15)
    ap.add_argument("--only", choices=["all", "list", "detail", "chat"], default="all")
    ap.add_argument("--json", default=None)
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
