"""通用频控（滑动窗口，DB 落盘）。

为什么不用内存计数器
--------------------
生产是 `uvicorn --workers 2`（PG 模式下还会更多），内存计数器每个 worker 一份，
真实额度会变成「配置值 × worker 数」；重启即清零，攻击者只要等你重启。
落一张 `rate_events` 表，多进程共享同一份额度。

代价是每个受限请求多一次 INSERT + 一次 COUNT，量级在十万行以内可以忽略；
`rate_events` 由 `sweep()` 在每次命中时顺带清理过期行，不需要定时任务。

用法：
    ok, retry = hit(f"guest:{ip}", limit=5, window=3600)
    if not ok:
        raise HTTPException(429, f"请 {retry} 秒后再试")
"""
from __future__ import annotations

import time

from ..db import execute, get_conn, query


def hit(key: str, limit: int, window: int) -> tuple[bool, int]:
    """记一次事件；返回 (是否放行, 还需等待的秒数)。

    `limit <= 0` 表示不限流（配置项留了 0 的语义，便于临时放开）。
    """
    if limit <= 0:
        return True, 0
    now = int(time.time())
    since = now - window
    rows = query(
        "SELECT COUNT(*) AS n, MIN(at) AS oldest FROM rate_events "
        "WHERE key=? AND at>=?", (key, since))
    used = int(rows[0]["n"] or 0) if rows else 0
    if used >= limit:
        oldest = int(rows[0]["oldest"] or now) if rows else now
        return False, max(1, window - (now - oldest))
    execute("INSERT INTO rate_events (key, at) VALUES (?,?)", (key, now))
    # 1/20 的概率顺带清理，避免每次请求都做全表 DELETE
    if now % 20 == 0:
        sweep(window)
    return True, 0


def sweep(max_age: int = 86400) -> int:
    """删掉超过 max_age 的事件行。返回删除条数（日志用）。"""
    cutoff = int(time.time()) - max_age
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM rate_events WHERE at < ?", (cutoff,))
        return cur.rowcount or 0
