"""持久层：PostgreSQL 16 + pgvector 为主，SQLite 作为本地/测试回退。

设计要点（阶段 2）：
- 设置 DATABASE_URL（postgresql://...）→ psycopg 连接池 + pgvector，向量走 vector(384)。
- 未设置 DATABASE_URL → 保留原 sqlite3 实现，本地开发与 pytest 无需 Docker。
- 对外只暴露 get_conn()/query()/execute()/init_db()/row_to_dict()/loads()，
  签名与返回形态保持一致；SQLite 专有写法在适配层翻译，调用方改动最小。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable

from .settings import DB_PATH, EMBEDDING_DIM

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))

# 表主键 / 唯一键映射：用于把 INSERT OR REPLACE / IGNORE 翻译成 PG 的 ON CONFLICT。
_CONFLICT_KEYS = {
    "papers": "id",
    "chunks": "id",
    "translations": "chunk_id, lang",
    "runs": "id",
    "graph_cache": "version",
    "arxiv_tracks": "id",
    "scheduler_lease": "key",
    "jobs": "id",
}
_RE_REPLACE = re.compile(
    r"^INSERT\s+OR\s+REPLACE\s+INTO\s+(\w+)\s*\(([^)]*)\)\s*VALUES",
    re.I | re.S)
_RE_IGNORE = re.compile(r"^INSERT\s+OR\s+IGNORE\s+INTO\s+(\w+)\s*\(([^)]*)\)\s*VALUES",
                        re.I | re.S)

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    authors TEXT DEFAULT '[]',
    year INTEGER,
    venue TEXT,
    abstract TEXT,
    doi TEXT,
    arxiv_id TEXT,
    filename TEXT,
    path TEXT,
    num_pages INTEGER DEFAULT 0,
    content_hash TEXT,
    minhash TEXT,
    status TEXT DEFAULT 'ready',
    meta TEXT DEFAULT '{}',
    category TEXT DEFAULT 'other',
    category_source TEXT DEFAULT 'rule',
    category_confidence REAL DEFAULT 0,
    is_scanned INTEGER DEFAULT 0,
    created_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    page INTEGER,
    bbox TEXT,
    section TEXT,
    level INTEGER DEFAULT 0,
    kind TEXT DEFAULT 'paragraph',
    text TEXT,
    seq INTEGER DEFAULT 0,
    embedding BLOB
);
CREATE TABLE IF NOT EXISTS refs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL,
    raw TEXT,
    title TEXT,
    doi TEXT,
    arxiv_id TEXT,
    year INTEGER,
    matched_paper_id TEXT
);
CREATE TABLE IF NOT EXISTS translations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    lang TEXT NOT NULL,
    text TEXT,
    created_at TEXT DEFAULT '',
    UNIQUE (chunk_id, lang)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    kind TEXT,
    payload TEXT,
    trace TEXT,
    final_text TEXT,
    created_at TEXT DEFAULT '',
    finished_at TEXT DEFAULT '',
    duration_ms INTEGER,
    status TEXT DEFAULT 'done'
);
CREATE TABLE IF NOT EXISTS graph_cache (
    version INTEGER PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS arxiv_tracks (
    id TEXT PRIMARY KEY,
    arxiv_id TEXT,
    title TEXT NOT NULL,
    summary TEXT,
    authors TEXT DEFAULT '[]',
    year INTEGER,
    published TEXT,
    pdf_url TEXT,
    categories TEXT DEFAULT '[]',
    comment TEXT,
    code_repo TEXT,
    code_stars INTEGER,
    code_source TEXT,
    relevance REAL DEFAULT 0,
    reasons TEXT DEFAULT '[]',
    topics TEXT DEFAULT '[]',
    embedding BLOB,
    status TEXT DEFAULT 'new',
    paper_id TEXT,
    fetched_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT 'default',
    target_type TEXT NOT NULL DEFAULT 'track',
    target_id TEXT NOT NULL,
    vote INTEGER NOT NULL,
    created_at TEXT DEFAULT '',
    UNIQUE(user_id, target_type, target_id)
);
CREATE TABLE IF NOT EXISTS track_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    found INTEGER DEFAULT 0,
    added INTEGER DEFAULT 0,
    status TEXT DEFAULT 'running',
    message TEXT
);
CREATE TABLE IF NOT EXISTS scheduler_lease (
    key TEXT PRIMARY KEY,
    owner TEXT,
    expires_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL DEFAULT 'upload',
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT 'uploaded',
    progress REAL NOT NULL DEFAULT 0,
    payload TEXT DEFAULT '{}',
    result TEXT,
    error_code TEXT,
    error_message TEXT,
    worker_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    heartbeat_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_chunks_paper ON chunks(paper_id, seq);
CREATE INDEX IF NOT EXISTS idx_refs_paper ON refs(paper_id);
CREATE INDEX IF NOT EXISTS idx_trans_chunk ON translations(chunk_id, lang);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tracks_rel ON arxiv_tracks(relevance DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_target ON feedback(target_type, target_id);
"""


def _pg_schema() -> str:
    """PG 版 schema：jsonb / vector(384) / IDENTITY / HNSW / 唯一索引。"""
    dim = int(EMBEDDING_DIM)
    if dim <= 0 or dim > 2000:
        raise RuntimeError(f"EMBEDDING_DIM 非法：{dim}")
    return f"""
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    authors TEXT DEFAULT '[]',
    year INTEGER,
    venue TEXT,
    abstract TEXT,
    doi TEXT,
    arxiv_id TEXT,
    filename TEXT,
    path TEXT,
    num_pages INTEGER DEFAULT 0,
    content_hash TEXT,
    minhash TEXT,
    status TEXT DEFAULT 'ready',
    meta JSONB DEFAULT '{{}}'::jsonb,
    category TEXT DEFAULT 'other',
    category_source TEXT DEFAULT 'rule',
    category_confidence REAL DEFAULT 0,
    is_scanned INTEGER DEFAULT 0,
    created_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    page INTEGER,
    bbox TEXT,
    section TEXT,
    level INTEGER DEFAULT 0,
    kind TEXT DEFAULT 'paragraph',
    text TEXT,
    seq INTEGER DEFAULT 0,
    embedding vector({dim})
);
CREATE TABLE IF NOT EXISTS refs (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    paper_id TEXT NOT NULL,
    raw TEXT,
    title TEXT,
    doi TEXT,
    arxiv_id TEXT,
    year INTEGER,
    matched_paper_id TEXT
);
CREATE TABLE IF NOT EXISTS translations (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    paper_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    lang TEXT NOT NULL,
    text TEXT,
    created_at TEXT DEFAULT '',
    UNIQUE (chunk_id, lang)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    kind TEXT,
    payload JSONB,
    trace JSONB,
    final_text TEXT,
    created_at TEXT DEFAULT '',
    finished_at TEXT DEFAULT '',
    duration_ms INTEGER,
    status TEXT DEFAULT 'done'
);
CREATE TABLE IF NOT EXISTS graph_cache (
    version INTEGER PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS arxiv_tracks (
    id TEXT PRIMARY KEY,
    arxiv_id TEXT,
    title TEXT NOT NULL,
    summary TEXT,
    authors TEXT DEFAULT '[]',
    year INTEGER,
    published TEXT,
    pdf_url TEXT,
    categories TEXT DEFAULT '[]',
    comment TEXT,
    code_repo TEXT,
    code_stars INTEGER,
    code_source TEXT,
    relevance REAL DEFAULT 0,
    reasons JSONB DEFAULT '[]'::jsonb,
    topics JSONB DEFAULT '[]'::jsonb,
    embedding vector({dim}),
    status TEXT DEFAULT 'new',
    paper_id TEXT,
    fetched_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT 'default',
    target_type TEXT NOT NULL DEFAULT 'track',
    target_id TEXT NOT NULL,
    vote INTEGER NOT NULL,
    created_at TEXT DEFAULT '',
    UNIQUE(user_id, target_type, target_id)
);
CREATE TABLE IF NOT EXISTS track_runs (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    started_at TEXT,
    finished_at TEXT,
    found INTEGER DEFAULT 0,
    added INTEGER DEFAULT 0,
    status TEXT DEFAULT 'running',
    message TEXT
);
CREATE TABLE IF NOT EXISTS scheduler_lease (
    key TEXT PRIMARY KEY,
    owner TEXT,
    expires_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL DEFAULT 'upload',
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT 'uploaded',
    progress REAL NOT NULL DEFAULT 0,
    payload JSONB DEFAULT '{{}}'::jsonb,
    result JSONB,
    error_code TEXT,
    error_message TEXT,
    worker_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    heartbeat_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL DEFAULT ''
);
-- content_hash 唯一索引在 init_db() 中按数据现状创建（有历史重复时降级为普通索引）
CREATE UNIQUE INDEX IF NOT EXISTS uq_trans_chunk_lang ON translations(chunk_id, lang);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_chunks_paper ON chunks(paper_id, seq);
CREATE INDEX IF NOT EXISTS idx_chunks_emb ON chunks
    USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64);
CREATE INDEX IF NOT EXISTS idx_refs_paper ON refs(paper_id);
CREATE INDEX IF NOT EXISTS idx_trans_chunk ON translations(chunk_id, lang);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tracks_rel ON arxiv_tracks(relevance DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_target ON feedback(target_type, target_id);
"""


# --------------------------------------------------------------------------
# PG 连接池（延迟初始化：未配置 DATABASE_URL 时不连接）
# --------------------------------------------------------------------------
_pool = None
_pool_lock = threading.Lock()


def close_pool() -> None:
    """显式关闭连接池（脚本退出时调用，避免工作线程未回收警告）。"""
    global _pool
    if _pool is not None:
        try:
            _pool.close()
        finally:
            _pool = None


def _get_pool():
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is None:
            from psycopg_pool import ConnectionPool
            from psycopg.rows import dict_row
            from pgvector.psycopg import register_vector

            def configure(conn):
                conn.row_factory = dict_row
                register_vector(conn)

            _pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=8,
                                   configure=configure, open=True)
        return _pool


def _pg_translate(sql: str, params: Iterable[Any]):
    """把 SQLite 方言 SQL 翻译为 PG：占位符 + OR REPLACE/IGNORE → ON CONFLICT。"""
    params = tuple(params)
    tail = ""

    def conflict(match, action):
        table, cols = match.group(1), match.group(2)
        key = _CONFLICT_KEYS.get(table)
        if not key:  # 无映射时保守退回普通 INSERT，避免整句失败
            return sql
        head = f"INSERT INTO {table} ({cols}) VALUES " + sql[match.end():]
        if action == "nothing":
            return head + f" ON CONFLICT ({key}) DO NOTHING"
        names = [c.strip() for c in cols.split(",")]
        key_parts = {k.strip().lower() for k in key.split(",")}
        updates = ", ".join(f"{c}=EXCLUDED.{c}" for c in names
                            if c.lower() not in key_parts)
        return head + f" ON CONFLICT ({key}) DO UPDATE SET {updates}"

    m = _RE_REPLACE.match(sql)
    if m:
        sql = conflict(m, "update")
    else:
        m = _RE_IGNORE.match(sql)
        if m:
            sql = conflict(m, "nothing")
    # 先转义字面 %（如 LIKE '%hnsw%'），再放占位符；已存在的 %s 不重复转义
    out, i = [], 0
    while i < len(sql):
        if sql[i] == "?":
            out.append("%s")
            i += 1
        elif sql[i] == "%":
            # psycopg 占位符只认 %s/%b/%t；其余 % 字面量需写成 %%
            if i + 1 < len(sql) and sql[i + 1] == "%":
                out.append("%%")
                i += 2
            elif i + 1 < len(sql) and sql[i + 1] in "sbt":
                out.append(sql[i:i + 2])
                i += 2
            else:
                out.append("%%")
                i += 1
        else:
            out.append(sql[i])
            i += 1
    return "".join(out), params


class _Conn:
    """统一连接包装器：SQLite 原样透传，PG 做方言翻译。"""

    def __init__(self, raw, pg: bool):
        self.raw = raw
        self.pg = pg

    def execute(self, sql: str, params: Iterable[Any] = ()):
        if self.pg:
            sql, params = _pg_translate(sql, params)
        return self.raw.execute(sql, tuple(params))

    def executemany(self, sql: str, seq):
        if self.pg:
            sql, _ = _pg_translate(sql, ())
            with self.raw.cursor() as cur:
                return cur.executemany(sql, list(seq))
        return self.raw.executemany(sql, list(seq))

    def executescript(self, script: str):
        return self.raw.executescript(script)

    def __getattr__(self, name):
        return getattr(self.raw, name)


@contextmanager
def get_conn():
    if not IS_PG:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        wrapped = _Conn(conn, pg=False)
        try:
            yield wrapped
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        with _get_pool().connection() as raw:
            try:
                yield _Conn(raw, pg=True)
                raw.commit()
            except Exception:
                raw.rollback()
                raise


def init_db() -> None:
    if not IS_PG:
        with get_conn() as conn:
            conn.executescript(SCHEMA_SQLITE)
            for stmt in (
                "ALTER TABLE runs ADD COLUMN final_text TEXT",
                "ALTER TABLE runs ADD COLUMN finished_at TEXT",
                "ALTER TABLE runs ADD COLUMN duration_ms INTEGER",
                "ALTER TABLE runs ADD COLUMN status TEXT DEFAULT 'done'",
                # 阶段 A（用户体系与文库改造）：分类三列 + 扫描页标记。
                # is_scanned 以前只能从 meta.page_flags 推导，列表接口为了它
                # 得把整份页面几何读出来——落成独立列后列表不再碰 meta。
                "ALTER TABLE papers ADD COLUMN category TEXT DEFAULT 'other'",
                "ALTER TABLE papers ADD COLUMN category_source TEXT DEFAULT 'rule'",
                "ALTER TABLE papers ADD COLUMN category_confidence REAL DEFAULT 0",
                "ALTER TABLE papers ADD COLUMN is_scanned INTEGER DEFAULT 0",
            ):
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError:
                    pass
            # 索引必须在补列之后建：老库的 papers 还没有 category 列，
            # 把这条写进 SCHEMA_SQLITE 会在 executescript 阶段就报 no such column。
            conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_category "
                         "ON papers(category)")
            conn.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
        return

    pool = _get_pool()
    # 多 worker 同时启动时，每个进程都会跑一遍 init_db。DDL 会取
    # AccessExclusiveLock，两个进程对同一张表「先 DROP 再 CREATE」会互相
    # 等对方的锁，PostgreSQL 直接判死锁——压测里 2 个 worker 因此死掉 1 个，
    # 所有数字都是在单 worker 下测的。用会话级 advisory lock 串行化整个
    # 初始化过程：后启动的 worker 等前一个提交完再检查，不再抢锁。
    with pool.connection() as lock_conn:
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (_INIT_LOCK_KEY,))
        try:
            _init_pg_schema(pool)
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (_INIT_LOCK_KEY,))


_INIT_LOCK_KEY = 918273645


def _init_pg_schema(pool) -> None:
    with pool.connection() as raw:
        raw.execute("CREATE EXTENSION IF NOT EXISTS vector")
        raw.commit()
    # psycopg 一次执行一条语句；按分号拆分（跳过空语句与纯注释）
    for stmt in _pg_schema().split(";"):
        stmt = stmt.strip()
        if not stmt or stmt.startswith("--"):
            continue
        with get_conn() as conn:
            conn.raw.execute(stmt)
    with get_conn() as conn:
        conn.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
        # 阶段 A 新增列：老库要补列，新库 CREATE TABLE 里已有，IF NOT EXISTS 幂等。
        for stmt in (
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS category TEXT DEFAULT 'other'",
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS category_source TEXT DEFAULT 'rule'",
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS category_confidence REAL DEFAULT 0",
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS is_scanned INTEGER DEFAULT 0",
        ):
            conn.raw.execute(stmt)
        # 分类筛选条按 category 过滤，文库上百篇时也不该全表扫
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_category ON papers(category)")
        # content_hash 索引：按数据现状自适应。历史重复库用普通索引（去重后
        # 重新 init_db 会自动升级为唯一索引），无重复则建唯一索引防再次污染。
        dup = conn.raw.execute(
            "SELECT COUNT(*) AS n FROM (SELECT content_hash FROM papers "
            "WHERE content_hash IS NOT NULL AND content_hash <> '' "
            "GROUP BY content_hash HAVING COUNT(*) > 1) d").fetchone()["n"]
        want = ("uq_papers_content_hash" if not dup else "idx_papers_content_hash")
        drop = ("idx_papers_content_hash" if not dup else "uq_papers_content_hash")
        existing = {r["indexname"] for r in conn.raw.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename='papers'").fetchall()}
        # 已经是目标索引就什么都不做：DROP + CREATE 每次启动都取排他锁，
        # 既阻塞并发查询，也让两个 worker 有互相死锁的机会。
        if want not in existing:
            conn.raw.execute(f"DROP INDEX IF EXISTS {drop}")
            if dup:
                conn.raw.execute(
                    "CREATE INDEX idx_papers_content_hash ON papers(content_hash) "
                    "WHERE content_hash IS NOT NULL AND content_hash <> ''")
            else:
                conn.raw.execute(
                    "CREATE UNIQUE INDEX uq_papers_content_hash ON papers(content_hash) "
                    "WHERE content_hash IS NOT NULL AND content_hash <> ''")


def query(sql: str, params: Iterable[Any] = ()) -> list[Any]:
    with get_conn() as conn:
        return conn.execute(sql, params).fetchall()


def execute(sql: str, params: Iterable[Any] = ()) -> None:
    with get_conn() as conn:
        conn.execute(sql, params)


def row_to_dict(row: Any) -> dict:
    return {k: row[k] for k in row.keys()}


def loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):  # jsonb 列读出来已是对象
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


# --------------------------------------------------------------------------
# 向量编解码：调用方不感知后端差异
# --------------------------------------------------------------------------
def encode_vector(arr: Any) -> Any:
    """把 float32 数组编码为当前后端的存储格式。"""
    if arr is None:
        return None
    import numpy as np
    a = np.asarray(arr, dtype=np.float32)
    return a if IS_PG else a.tobytes()


def decode_vector(value: Any) -> Any:
    """把库里的向量解码为 numpy.float32 数组。"""
    if value is None:
        return None
    import numpy as np
    if IS_PG:
        if hasattr(value, "to_numpy"):  # pgvector.Vector
            return np.asarray(value.to_numpy(), dtype=np.float32)
        return np.asarray(value, dtype=np.float32)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return np.frombuffer(value, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


# 中文字形判定：SQLite 用 GLOB，PG 用正则（range 由 ASCII 构造，避免源码字符类差异）
_HAS_CJK_PG = "text ~ '[" + chr(0x4E00) + "-" + chr(0x9FFF) + "]'"
HAS_CJK_SQL = _HAS_CJK_PG if IS_PG else "text GLOB '*[一-龥]*'"
# 带 t. 表别名的版本：单条 SQL 里做 EXISTS 子查询时用，避免列名歧义
_HAS_CJK_PG_T = "t.text ~ '[" + chr(0x4E00) + "-" + chr(0x9FFF) + "]'"
HAS_CJK_SQL_T = _HAS_CJK_PG_T if IS_PG else "t.text GLOB '*[一-龥]*'"
