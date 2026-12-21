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
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    account TEXT NOT NULL UNIQUE,
    account_type TEXT NOT NULL DEFAULT 'email',
    phone TEXT,
    phone_verified INTEGER NOT NULL DEFAULT 0,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'other',
    password_hash TEXT NOT NULL,
    is_guest INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    -- 扫码登录只证明「这个微信/QQ 是本人」，拿不到学校、院系、身份。
    -- 所以扫码建出来的账号一律 onboarded=0，必须补完资料才能用会耗资源的
    -- 接口；老账号与邮箱注册默认 1，升级后不会被弹到资料页。
    onboarded INTEGER NOT NULL DEFAULT 1,
    institution TEXT NOT NULL DEFAULT '',
    department TEXT NOT NULL DEFAULT '',
    research_field TEXT NOT NULL DEFAULT '',
    avatar TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    last_login_at TEXT,
    expires_at TEXT
);
-- 第三方身份与本地账号的绑定关系。provider+subject 唯一：同一个微信 openid
-- 只能绑一个本地账号，重复扫码走进「已有绑定 → 直接登它」而不是建新号。
CREATE TABLE IF NOT EXISTS oauth_identities (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    subject TEXT NOT NULL,
    user_id TEXT NOT NULL,
    nickname TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    union_id TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    last_login_at TEXT,
    UNIQUE (provider, subject)
);
-- 扫码票据：PC 端出码后轮询的就是这一行。status 由 pending 变 confirmed
-- 只有手机端确认这一条路径能改，PC 端只能读，不会自己给自己发通行证。
CREATE TABLE IF NOT EXISTS oauth_tickets (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    subject TEXT,
    nickname TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    next_path TEXT NOT NULL DEFAULT '/',
    -- 领取密钥：只发给发起出码的那个浏览器。没有它，任何人只要看到二维码
    -- 就能先一步取走会话，让受害者登进攻击者的账号（QRLJacking）。
    claim_secret TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    user_agent TEXT,
    ip TEXT
);
CREATE TABLE IF NOT EXISTS login_attempts (
    key TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT
);
CREATE TABLE IF NOT EXISTS rate_events (
    key TEXT NOT NULL,
    at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS verification_codes (
    id TEXT PRIMARY KEY,
    account TEXT NOT NULL,
    purpose TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    consumed_at TEXT,
    ip TEXT
);
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT '',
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
    subcategory TEXT DEFAULT '',
    category_source TEXT DEFAULT 'rule',
    category_confidence REAL DEFAULT 0,
    is_scanned INTEGER DEFAULT 0,
    created_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT '',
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
    user_id TEXT NOT NULL DEFAULT '',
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
    user_id TEXT NOT NULL DEFAULT '',
    paper_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    lang TEXT NOT NULL,
    text TEXT,
    created_at TEXT DEFAULT '',
    UNIQUE (chunk_id, lang)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT '',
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
    user_id TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL,
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS arxiv_tracks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT '',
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
    user_id TEXT NOT NULL DEFAULT '',
    target_type TEXT NOT NULL DEFAULT 'track',
    target_id TEXT NOT NULL,
    vote INTEGER NOT NULL,
    created_at TEXT DEFAULT '',
    UNIQUE(user_id, target_type, target_id)
);
CREATE TABLE IF NOT EXISTS track_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT '',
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
    user_id TEXT NOT NULL DEFAULT '',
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
-- 运行时 AI 配置：密钥只存在于服务端数据库，前端只拿到脱敏视图。
-- 这样演示环境不再写死 LLM_API_KEY=""，填写密钥后无需改代码/重启即可启用。
CREATE TABLE IF NOT EXISTS app_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_chunks_paper ON chunks(paper_id, seq);
CREATE INDEX IF NOT EXISTS idx_refs_paper ON refs(paper_id);
CREATE INDEX IF NOT EXISTS idx_trans_chunk ON translations(chunk_id, lang);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tracks_rel ON arxiv_tracks(relevance DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_target ON feedback(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_vcodes_lookup ON verification_codes(account, purpose, sent_at DESC);
"""


def _pg_schema() -> str:
    """PG 版 schema：jsonb / vector(384) / IDENTITY / HNSW / 唯一索引。"""
    dim = int(EMBEDDING_DIM)
    if dim <= 0 or dim > 2000:
        raise RuntimeError(f"EMBEDDING_DIM 非法：{dim}")
    return f"""
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    account TEXT NOT NULL UNIQUE,
    account_type TEXT NOT NULL DEFAULT 'email',
    phone TEXT,
    phone_verified BOOLEAN NOT NULL DEFAULT FALSE,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'other',
    password_hash TEXT NOT NULL,
    is_guest BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    -- 扫码登录拿不到学术身份，建出来的账号 onboarded=FALSE，必须补资料
    onboarded BOOLEAN NOT NULL DEFAULT TRUE,
    institution TEXT NOT NULL DEFAULT '',
    department TEXT NOT NULL DEFAULT '',
    research_field TEXT NOT NULL DEFAULT '',
    avatar TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    last_login_at TEXT,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS oauth_identities (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    subject TEXT NOT NULL,
    user_id TEXT NOT NULL,
    nickname TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    union_id TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    last_login_at TEXT,
    UNIQUE (provider, subject)
);
CREATE TABLE IF NOT EXISTS oauth_tickets (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    subject TEXT,
    nickname TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    next_path TEXT NOT NULL DEFAULT '/',
    created_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    user_agent TEXT,
    ip TEXT
);
CREATE TABLE IF NOT EXISTS login_attempts (
    key TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT
);
CREATE TABLE IF NOT EXISTS rate_events (
    key TEXT NOT NULL,
    at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS verification_codes (
    id TEXT PRIMARY KEY,
    account TEXT NOT NULL,
    purpose TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    consumed_at TEXT,
    ip TEXT
);
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
    subcategory TEXT DEFAULT '',
    category_source TEXT DEFAULT 'rule',
    category_confidence REAL DEFAULT 0,
    is_scanned INTEGER DEFAULT 0,
    created_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    paper_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    lang TEXT NOT NULL,
    text TEXT,
    created_at TEXT DEFAULT '',
    UNIQUE (chunk_id, lang)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
    user_id TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL,
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS arxiv_tracks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
    user_id TEXT NOT NULL DEFAULT '',
    target_type TEXT NOT NULL DEFAULT 'track',
    target_id TEXT NOT NULL,
    vote INTEGER NOT NULL,
    created_at TEXT DEFAULT '',
    UNIQUE(user_id, target_type, target_id)
);
CREATE TABLE IF NOT EXISTS track_runs (
    id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT '',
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
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
-- 运行时 AI 配置（与 SQLite 版一致）
CREATE TABLE IF NOT EXISTS app_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_vcodes_lookup ON verification_codes(account, purpose, sent_at DESC);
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
                # 两级分类：一级（学科）落 category，二级（方向）落 subcategory。
                # 老库只有一级，补列后由 migrate_taxonomy.py 回填；空串表示
                # 「只有学科、没有方向」，不是「未分类」——未分类是 category='other'。
                "ALTER TABLE papers ADD COLUMN subcategory TEXT DEFAULT ''",
                "ALTER TABLE papers ADD COLUMN category_source TEXT DEFAULT 'rule'",
                "ALTER TABLE papers ADD COLUMN category_confidence REAL DEFAULT 0",
                "ALTER TABLE papers ADD COLUMN is_scanned INTEGER DEFAULT 0",
                # 扫码登录：老库建表语句里没有这四列，CREATE TABLE IF NOT EXISTS
                # 不会补。default 1 是刻意的——存量账号都是邮箱注册的完整账号，
                # 升级后不该被弹到资料完善页。
                "ALTER TABLE users ADD COLUMN onboarded INTEGER NOT NULL DEFAULT 1",
                "ALTER TABLE users ADD COLUMN institution TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE users ADD COLUMN department TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE users ADD COLUMN research_field TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE oauth_tickets ADD COLUMN claim_secret TEXT NOT NULL DEFAULT ''",
                # 任务表从「上传专用」扩成通用队列时换了列：老库只有 message，
                # 新代码读写 error_message / attempts / heartbeat_at。CREATE TABLE
                # IF NOT EXISTS 不会给老表补列，启动时的 recover_lost() 第一件事
                # 就是查 heartbeat_at——不补就 UndefinedColumn 崩溃循环。
                "ALTER TABLE jobs ADD COLUMN type TEXT NOT NULL DEFAULT 'upload'",
                "ALTER TABLE jobs ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'",
                "ALTER TABLE jobs ADD COLUMN error_code TEXT",
                "ALTER TABLE jobs ADD COLUMN error_message TEXT",
                "ALTER TABLE jobs ADD COLUMN worker_id TEXT",
                "ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE jobs ADD COLUMN started_at TEXT",
                "ALTER TABLE jobs ADD COLUMN heartbeat_at TEXT",
                "ALTER TABLE jobs ADD COLUMN finished_at TEXT",
                # 阶段 B：所有业务表加归属。默认 '' 是刻意的 fail-closed——
                # 老库里的存量行在 migrate_add_users.py 跑之前不属于任何人，
                # 任何带 user_id 过滤的查询都看不到它们，不会有数据外泄。
                *[f"ALTER TABLE {t} ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
                  for t in ("papers", "chunks", "refs", "translations", "runs",
                            "graph_cache", "arxiv_tracks", "jobs", "track_runs")],
            ):
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError:
                    pass
            # 索引必须在补列之后建：老库的 papers 还没有 category / user_id 列，
            # 把这两条写进 SCHEMA_SQLITE 会在 executescript 阶段就报 no such column。
            for stmt in (
                "CREATE INDEX IF NOT EXISTS idx_papers_category ON papers(category)",
                "CREATE INDEX IF NOT EXISTS idx_papers_user_created "
                "ON papers(user_id, created_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_papers_user_category "
                "ON papers(user_id, category)",
                # 二级筛选（学科内的方向）单独一条索引：`user_id + category +
                # subcategory` 三列覆盖「选中学学科再点方向」的主路径，
                # 比只建 (user_id, subcategory) 少一次回表过滤。
                "CREATE INDEX IF NOT EXISTS idx_papers_user_cat_sub "
                "ON papers(user_id, category, subcategory)",
                "CREATE INDEX IF NOT EXISTS idx_chunks_user_paper "
                "ON chunks(user_id, paper_id, seq)",
                "CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id, created_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_runs_user ON runs(user_id, created_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_tracks_user_rel "
                "ON arxiv_tracks(user_id, relevance DESC)",
                "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)",
                "CREATE INDEX IF NOT EXISTS idx_vcodes_lookup "
                "ON verification_codes(account, purpose, sent_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_rate_key_at ON rate_events(key, at)",
                # 扫码票据按过期时间清理（sweep），绑定关系按 user_id 反查
                "CREATE INDEX IF NOT EXISTS idx_oauth_tickets_exp "
                "ON oauth_tickets(expires_at)",
                "CREATE INDEX IF NOT EXISTS idx_oauth_identity_user "
                "ON oauth_identities(user_id)",
            ):
                conn.execute(stmt)
            # content_hash 唯一约束改成 (user_id, content_hash)：两个用户各自上传
            # 同一篇论文是合法场景，旧的全局唯一索引会直接把第二个人的入库打回。
            #
            # 老库里已有重复时降级为普通索引，去重后再启动会自动升级。这里必须
            # 同时捕获 IntegrityError：存量库里同一个 user_id 下确实存在重复
            # content_hash（历史重复上传），CREATE UNIQUE INDEX 会直接抛完整性
            # 错误而不是 OperationalError——只捕前者会让启动/迁移整个挂掉。
            try:
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_papers_user_content_hash "
                    "ON papers(user_id, content_hash) "
                    "WHERE content_hash IS NOT NULL AND content_hash <> ''")
            except (sqlite3.OperationalError, sqlite3.IntegrityError):
                # 半途失败可能留下一个残缺索引，先清掉再建普通索引
                conn.execute("DROP INDEX IF EXISTS uq_papers_user_content_hash")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_papers_user_content_hash "
                    "ON papers(user_id, content_hash)")
            conn.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
            _migrate_legacy_categories(conn)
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
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS subcategory TEXT DEFAULT ''",
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS category_source TEXT DEFAULT 'rule'",
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS category_confidence REAL DEFAULT 0",
            "ALTER TABLE papers ADD COLUMN IF NOT EXISTS is_scanned INTEGER DEFAULT 0",
            # 扫码登录新增列（老库补列；新库上面 CREATE TABLE 已带）
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarded BOOLEAN NOT NULL DEFAULT TRUE",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS institution TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS department TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS research_field TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE oauth_tickets ADD COLUMN IF NOT EXISTS claim_secret TEXT NOT NULL DEFAULT ''",
            # 任务表通用队列化的新列：老库只有 message；recover_lost() 启动即查
            # heartbeat_at / attempts，缺列会让容器在健康检查前崩溃循环。
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS type TEXT NOT NULL DEFAULT 'upload'",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS payload JSONB DEFAULT '{}'::jsonb",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS error_code TEXT",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS error_message TEXT",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS worker_id TEXT",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS started_at TEXT",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS heartbeat_at TEXT",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS finished_at TEXT",
            # 阶段 B：老库补归属列。新库的 CREATE TABLE 已带 REFERENCES，
            # 这里刻意不带外键约束——给存量行加 FK 要求被引用的 users 行已存在，
            # 而存量归属要等 migrate_add_users.py 才确定。级联清理由应用层负责
            # （services/purge.py），不依赖数据库级 ON DELETE。
            *[f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT ''"
              for t in ("papers", "chunks", "refs", "translations", "runs",
                        "graph_cache", "arxiv_tracks", "jobs", "track_runs")],
        ):
            conn.raw.execute(stmt)
        # 分类筛选条按 category 过滤，文库上百篇时也不该全表扫
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_category ON papers(category)")
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_user_created "
            "ON papers(user_id, created_at DESC)")
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_user_category "
            "ON papers(user_id, category)")
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_papers_user_cat_sub "
            "ON papers(user_id, category, subcategory)")
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_rate_key_at ON rate_events(key, at)")
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_oauth_tickets_exp "
            "ON oauth_tickets(expires_at)")
        conn.raw.execute(
            "CREATE INDEX IF NOT EXISTS idx_oauth_identity_user "
            "ON oauth_identities(user_id)")
        # content_hash 唯一索引从「全局」改成「按用户」：多租户下两个用户可以
        # 各自上传同一篇论文，旧的全局唯一索引会误伤第二个人（提示词 4.1 明确要求）。
        # 按数据现状自适应：已有重复就降级成普通索引，去重后重启自动升级。
        dup = conn.raw.execute(
            "SELECT COUNT(*) AS n FROM (SELECT user_id, content_hash FROM papers "
            "WHERE content_hash IS NOT NULL AND content_hash <> '' "
            "GROUP BY user_id, content_hash HAVING COUNT(*) > 1) d").fetchone()["n"]
        want = ("uq_papers_user_content_hash" if not dup
                else "idx_papers_user_content_hash")
        existing = {r["indexname"] for r in conn.raw.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename='papers'").fetchall()}
        # 已经是目标索引就什么都不做：DROP + CREATE 每次启动都取排他锁，
        # 既阻塞并发查询，也让两个 worker 有互相死锁的机会。
        if want not in existing:
            conn.raw.execute(f"DROP INDEX IF EXISTS {want}")
            if dup:
                conn.raw.execute(
                    "CREATE INDEX idx_papers_user_content_hash "
                    "ON papers(user_id, content_hash)")
            else:
                conn.raw.execute(
                    "CREATE UNIQUE INDEX uq_papers_user_content_hash "
                    "ON papers(user_id, content_hash) "
                    "WHERE content_hash IS NOT NULL AND content_hash <> ''")
        # 旧的全局唯一索引必须拆掉，否则「B 上传 A 已传过的同一篇」会撞唯一约束
        conn.raw.execute("DROP INDEX IF EXISTS uq_papers_content_hash")
        conn.raw.execute("DROP INDEX IF EXISTS idx_papers_content_hash")
        _migrate_legacy_categories(conn)


def _migrate_legacy_categories(conn) -> None:
    """把改造前的 7 个大类就地降级为「计算机科学」下的二级方向。

    为什么放在 init_db 而不是只做成脚本：升级包直接覆盖上去、老库还在的时候，
    如果不迁移，`?category=cs` 会一篇都筛不到——用户看到的是「文库空了」，
    比报错更难排查。这两条 UPDATE 幂等（迁移后 category 已经是 'cs'，
    不会再命中 IN 列表），所以每次启动跑一遍没有副作用。

    `other` 保持 `other`，subcategory 留空——「未分类」和「计算机科学 ·
    某个方向」是两件事，不能因为都是兜底值就合并。
    """
    legacy = ("ai_ml", "cv", "nlp", "systems", "data", "hci")
    marks = ",".join("?" for _ in legacy)
    conn.execute(
        f"UPDATE papers SET subcategory=category, category='cs' "
        f"WHERE category IN ({marks}) "
        f"AND (subcategory IS NULL OR subcategory='')", legacy)
    conn.execute(
        "UPDATE papers SET subcategory='' "
        "WHERE category='other' AND subcategory IS NULL")


def query(sql: str, params: Iterable[Any] = ()) -> list[Any]:
    with get_conn() as conn:
        return conn.execute(sql, params).fetchall()


def execute(sql: str, params: Iterable[Any] = ()) -> None:
    with get_conn() as conn:
        conn.execute(sql, params)


def execute_rowcount(sql: str, params: Iterable[Any] = ()) -> int:
    """执行并返回受影响行数。

    专门给「条件更新抢占唯一一次机会」用（扫码票据 confirmed → claimed、
    游客数据接管等）。先 SELECT 再 UPDATE 会有竞态：两个请求同时读到同一
    状态，两个都会继续往下走；`UPDATE ... WHERE status='x'` 配合真实影响
    行数才是原子的，命中 0 行的那个必须停手。
    """
    with get_conn() as conn:
        cur = conn.execute(sql, params)
        try:
            n = cur.rowcount
        except Exception:  # pragma: no cover - 驱动差异，宁可保守认为没命中
            return 0
        return n if isinstance(n, int) and n > 0 else 0


def row_to_dict(row: Any) -> dict:
    return {k: row[k] for k in row.keys()}


def as_bool(value: Any) -> Any:
    """布尔列的写库参数：PG 是 BOOLEAN（要 True/False），SQLite 是 INTEGER（要 1/0）。

    psycopg 不会把 int 1 自动转成 boolean（会报 column is of type boolean
    but expression is of type integer），所以写库必须过这一层；
    读库方向不用转——两种后端读出来的值 `int(x or 0)` 都能安全处理。
    """
    return bool(value) if IS_PG else (1 if value else 0)


def bool_sql(column: str, truthy: bool = True) -> str:
    """生成布尔列的 SQL 片段：PG 用 `col`/`NOT col`，SQLite 用 `col=1`/`col=0`。"""
    if IS_PG:
        return column if truthy else f"NOT {column}"
    return f"{column}={'1' if truthy else '0'}"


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
