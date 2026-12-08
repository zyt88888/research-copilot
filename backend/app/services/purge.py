"""游客数据清理：真删，不是打标记（提示词 4.7 与硬约束 7）。

三处触发：
1. `POST /api/auth/logout` 时游客主动退出；
2. 应用启动时扫一次过期游客；
3. 每 10 分钟的后台线程再扫一次（用户直接关浏览器不发登出请求时兜底）。

清理顺序是「业务行 → 磁盘目录 → 用户行」：业务行先删（用户立刻看不到任何数据），
然后删文件，最后才删用户行。用户行留到最后是为了「文件没删干净」时还能知道那个
目录属于谁——下一轮扫描会再试，删早了就只剩一个无人认领的孤儿目录。
反过来先删文件后删行的话，中途失败会留下指向不存在文件的论文行，那是用户能看到
又打不开的脏数据，比孤儿目录更糟。

`track_runs` 也必须删：它记的是 arXiv 追踪的每轮运行日志，带 user_id，漏掉就等于
把游客的检索主题留在了库里。
"""
from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path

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


def _rmtree_with_retry(d: Path, delays: tuple[float, ...] = (0.0, 0.2, 0.5, 1.0)) -> bool:
    """删整个目录，带退避重试，返回是否删干净。

    为什么要重试：`rmtree` 失败并不都是「权限配错了」，更多是一次性占位——
    上传的原件可能刚被解析子进程的 PyMuPDF 句柄放掉、杀软正在扫描、或者
    目录里刚写进一个缩略图。这类情况退避重试几次就能过。

    这里刻意不用 `ignore_errors=True`：它会把「为什么没删掉」一起吞掉，只剩
    一个 `files:false` 让人猜。改为逐次捕获并把最后一次异常打出来——排查时
    能直接看到是 WinError 32（占用）还是 EACCES（权限）。
    """
    import time

    last: OSError | None = None
    for wait in delays:
        if wait:
            time.sleep(wait)
        if not d.exists():
            return True
        try:
            shutil.rmtree(d)
        except OSError as exc:
            last = exc
    if d.exists():
        log.error("目录删除失败 dir=%s err=%r", d, last)
        return False
    return True


def purge_user(user_id: str, drop_user_row: bool = True) -> dict:
    """清空一个用户的全部数据：业务表 + 会话 + 磁盘目录 + 进程内缓存。

    `drop_user_row=False` 用于「文件没删干净」的情形：保留用户行并把它标成
    已过期，下一轮 `purge_expired_guests()` 会再试一次。行删早了就再也没人
    知道那个目录属于谁了。
    """
    if not user_id:
        return {"papers": 0, "chunks": 0, "files": False}
    counts: dict[str, int] = {}
    with db.get_conn() as conn:
        for table in _TABLES:
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
            counts[table] = cur.rowcount or 0
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    # 磁盘：整个 data/users/{id} 目录（含 uploads / thumbnails / figures / artifacts）
    removed = False
    try:
        d = user_dir(user_id)
        removed = _rmtree_with_retry(d)
        if not removed:
            log.error("用户目录未能删净（可能有进程仍持有文件句柄）user=%s dir=%s",
                      user_id, d)
    except OSError as exc:
        log.warning("清理用户目录失败 user=%s detail=%s", user_id, exc)

    if drop_user_row:
        with db.get_conn() as conn:
            if removed:
                conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            else:
                # 留着行、把过期时间打到过去：靠后台扫描再试，而不是留下孤儿目录
                conn.execute(
                    "UPDATE users SET expires_at=?, is_active=? WHERE id=?",
                    ("2020-01-01T00:00:00+00:00", db.as_bool(False), user_id))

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
