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


def transfer_user(from_id: str, to_id: str) -> dict:
    """把游客名下的全部数据整体转给新注册账号（提示词 4.7 的加分项）。

    为什么不「复制一份」：复制要处理论文去重、翻译缓存、向量索引的重复写入，
    任何一处算错都会留下两份互相打架的数据。这里直接改 `user_id` + 搬目录，
    原游客行最后删掉——迁移是原子语义上的「改名」，不是「拷贝」。

    失败处理：业务行的事放在一个事务里（SQLite/PG 都支持），要么全转要么不动；
    文件搬失败不回滚数据库——文件是附属物，论文行还在新账号名下，最坏情况是
    封面/PDF 打不开，用户重传即可。日志里把失败目录打出来，比回滚掉整个注册
    流程更合理（用户已经输了验证码、等了 60 秒，不该因为一张缩略图失败而白等）。
    """
    if not from_id or not to_id or from_id == to_id:
        return {"papers": 0, "chunks": 0, "files": False, "moved": False}
    counts: dict[str, int] = {}
    with db.get_conn() as conn:
        # 目标账号是刚注册的，理论上没有 graph_cache；显式清一次，
        # 避免 PG 下 (user_id, version) 主键在 UPDATE 时撞车
        conn.execute("DELETE FROM graph_cache WHERE user_id=?", (to_id,))
        for table in _TABLES:
            cur = conn.execute(
                f"UPDATE {table} SET user_id=? WHERE user_id=?", (to_id, from_id))
            counts[table] = cur.rowcount or 0
        conn.execute("DELETE FROM sessions WHERE user_id=?", (from_id,))
    moved = _move_dir(user_dir(from_id), user_dir(to_id))
    with db.get_conn() as conn:
        conn.execute("DELETE FROM users WHERE id=?", (from_id,))
    from . import store
    store.forget_user(from_id)
    store.forget_user(to_id)
    log.info("游客数据已迁移 from=%s to=%s papers=%s chunks=%s files=%s",
             from_id, to_id, counts.get("papers", 0), counts.get("chunks", 0), moved)
    return {"papers": counts.get("papers", 0), "chunks": counts.get("chunks", 0),
            "files": moved, "moved": True}


def _move_dir(src: Path, dst: Path) -> bool:
    """把 src 整棵目录搬到 dst；dst 已存在时逐项合并。

    为什么不用 `shutil.move` 一步到位：目标目录在「游客先上传、再注册」的路径上
    通常不存在，但用户可能先注册过一次（目录已建）、游客数据里只有 uploads，
    这时 `move` 到已存在目录会把 src 塞成 dst/src 的子目录，路径全错。
    """
    if not src.exists():
        return True
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        try:
            shutil.move(str(src), str(dst))
            return True
        except OSError as exc:
            log.error("用户目录搬迁失败 src=%s dst=%s err=%r", src, dst, exc)
            return False
    ok = True
    try:
        for item in list(src.iterdir()):
            target = dst / item.name
            if item.is_dir() and target.is_dir():
                for sub in list(item.iterdir()):
                    shutil.move(str(sub), str(target / sub.name))
                item.rmdir()
            else:
                shutil.move(str(item), str(target))
        src.rmdir()
    except OSError as exc:
        log.error("用户目录合并失败 src=%s dst=%s err=%r", src, dst, exc)
        ok = False
    return ok


def _loop() -> None:
    import time
    while True:
        time.sleep(_INTERVAL_S)
        try:
            purge_expired_guests()
        except Exception:
            log.exception("过期游客扫描失败")
        # 扫码票据顺带清一遍：它和游客会话一样是「过点就没用」的短命行。
        # 读取时也会判过期（poll 返回 expired），这里只防表无限增长。
        try:
            from . import oauth, oauth_demo
            oauth.sweep()
            oauth_demo.sweep()
        except Exception:
            log.exception("过期扫码票据清理失败")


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
