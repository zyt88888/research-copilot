"""游客数据清理：真删，不是打标记（提示词 4.7 与硬约束 7）。

三处触发：
1. `POST /api/auth/logout` 时游客主动退出；
2. 应用启动时扫一次过期游客；
3. 每 10 分钟的后台线程再扫一次（用户直接关浏览器不发登出请求时兜底）。

清理顺序是「先数据行、后磁盘目录」：先删行的话，即使后面 rmtree 失败，最坏也只是
留下一个没人引用的孤儿目录（运维可手动删）；反过来先删文件、后删行，中途失败就会
留下指向不存在文件的论文行——那才是用户能看到、又打不开的脏数据。

`track_runs` 也必须删：它记的是 arXiv 追踪的每轮运行日志，带 user_id，漏掉就等于
把游客的检索主题留在了库里。
"""
from __future__ import annotations

import logging
import shutil
import threading

from .. import db
from ..auth import is_past
from ..settings import user_dir

log = logging.getLogger("purge")

# 游客名下的所有业务表。顺序无关（没有外键依赖），但写全才不会漏。
_TABLES = ("chunks", "refs", "translations", "papers", "runs", "jobs",
           "arxiv_tracks", "track_runs", "feedback", "graph_cache")

_started = False
_lock = threading.Lock()
_INTERVAL_S = 600


def purge_user(user_id: str, drop_user_row: bool = True) -> dict:
    """清空一个用户的全部数据：磁盘目录 + 业务表 + 会话 + 用户行。"""
    if not user_id:
        return {"papers": 0, "chunks": 0, "files": False}
    counts: dict[str, int] = {}
    with db.get_conn() as conn:
        for table in _TABLES:
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
            counts[table] = cur.rowcount or 0
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        if drop_user_row:
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    # 磁盘：整个 data/users/{id} 目录（含 uploads / thumbnails / figures）
    removed = False
    try:
        d = user_dir(user_id)
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            removed = not d.exists()
    except OSError as exc:
        log.warning("清理用户目录失败 user=%s detail=%s", user_id, exc)

    # 进程内缓存必须一起失效，否则「删完还能搜到」——缓存里存的是别人的正文
    from . import store
    store.forget_user(user_id)
    log.info("已清理用户数据 user=%s papers=%s chunks=%s dir_removed=%s",
             user_id, counts.get("papers", 0), counts.get("chunks", 0), removed)
    return {"papers": counts.get("papers", 0), "chunks": counts.get("chunks", 0),
            "files": removed}


def purge_expired_guests() -> int:
    """扫过期游客并清理，返回清理个数。"""
    # is_guest 在 PG 是 BOOLEAN、在 SQLite 是 INTEGER，写成 `is_guest=1` 在 PG 会报
    # operator does not exist: boolean = integer，必须按后端拼
    rows = db.query("SELECT id, expires_at FROM users WHERE "
                    + db.bool_sql("is_guest"))
    n = 0
    for row in rows:
        # db.query 在 SQLite 下返回 sqlite3.Row（没有 .get），PG 下返回 dict；
        # 统一转 dict 再取值，否则这条清理在 SQLite 上会直接 AttributeError。
        item = dict(row)
        uid = item["id"]
        if is_past(item.get("expires_at")):
            try:
                purge_user(uid)
                n += 1
            except Exception:  # 单个失败不该拖垮整轮扫描
                log.exception("清理过期游客失败 user=%s", uid)
    if n:
        log.info("本轮清理过期游客 %d 个", n)
    return n


def _loop() -> None:
    import time
    while True:
        time.sleep(_INTERVAL_S)
        try:
            purge_expired_guests()
        except Exception:
            log.exception("过期游客扫描失败")


def start_scheduler() -> None:
    """启动兜底清理线程（多 worker 下会各跑一份，DELETE 幂等，不影响正确性）。"""
    global _started
    if _started:
        return
    with _lock:
        if _started:
            return
        _started = True
        purge_expired_guests()
        threading.Thread(target=_loop, name="guest-purge", daemon=True).start()
