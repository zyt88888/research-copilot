"""测试环境隔离：把 DATA_DIR / DB_PATH 指到临时目录，避免污染演示库。

PG 模式（DATABASE_URL 已设置）下，把库名切换为 research_test 并在会话开始时
TRUNCATE 所有表，确保测试不触碰迁移后的演示数据。

必须在导入 app.* 之前设置，因此放在 conftest 里（pytest 会先加载它）。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

_TMP = Path(tempfile.gettempdir()) / "research_copilot_test_data"
_TMP.mkdir(parents=True, exist_ok=True)

os.environ["DATA_DIR"] = str(_TMP)
os.environ["DB_PATH"] = str(_TMP / "app.db")
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ.setdefault("LLM_API_KEY", "")


def _pg_test_url(url: str) -> str:
    """把 postgresql://.../research 换成 .../research_test。"""
    parts = urlsplit(url)
    dbname = (parts.path or "/research").lstrip("/") or "research"
    if dbname.endswith("_test"):
        return url
    return urlunsplit((parts.scheme, parts.netloc, "/" + dbname + "_test",
                       parts.query, parts.fragment))


def _ensure_pg_test_db() -> None:
    """用同一连接参数连 postgres 库，确保 research_test 存在。"""
    import psycopg
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        return
    test_url = _pg_test_url(url)
    parts = urlsplit(url)
    admin_url = urlunsplit((parts.scheme, parts.netloc, "/postgres", "", ""))
    dbname = urlsplit(test_url).path.lstrip("/")
    try:
        conn = psycopg.connect(admin_url, autocommit=True)
    except Exception:
        return  # 无管理员权限时退回：由使用者预先建库
    try:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname=%s",
                              (dbname,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{dbname}"')
    finally:
        conn.close()
    os.environ["DATABASE_URL"] = test_url
    # 测试库必须已有 vector 扩展，否则连接池 configure 的 register_vector 会失败
    try:
        import psycopg as _pg
        c = _pg.connect(test_url, autocommit=True)
        c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        c.close()
    except Exception:
        pass


_ensure_pg_test_db()


_PG_TABLES = ("jobs", "translations", "refs", "chunks", "papers", "runs",
              "graph_cache", "arxiv_tracks", "feedback", "track_runs", "scheduler_lease")


@pytest.fixture(scope="session", autouse=True)
def _pg_schema_once():
    """PG 模式：会话开始时建测试库 schema，结束时关池。"""
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        yield
        return
    from app import db
    db.init_db()
    yield
    db.close_pool()


@pytest.fixture(autouse=True)
def _clean_pg_tables():
    """PG 模式下每个测试前清空测试库，保证隔离（SQLite 由 DB_PATH 隔离）。"""
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        yield
        return
    from app import db
    with db.get_conn() as conn:
        conn.raw.execute(
            "TRUNCATE TABLE " + ", ".join(_PG_TABLES) + " RESTART IDENTITY CASCADE")
    yield
