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

# 每次运行使用独立的项目内目录。保留产物供排查，不在测试期间批量删除。
_RUN_PARENT = Path(__file__).resolve().parents[1] / ".pytest_cache" / "runs"
_RUN_PARENT.mkdir(parents=True, exist_ok=True)
_RUN = Path(tempfile.mkdtemp(prefix="run-", dir=_RUN_PARENT))
_TMP = _RUN / "app"
_TMP.mkdir()


@pytest.fixture
def tmp_path() -> Path:
    """独立用例目录，不创建或重写 pytest 的 `…current` 快捷链接。"""
    return Path(tempfile.mkdtemp(prefix="case-", dir=_RUN))


os.environ["DATA_DIR"] = str(_TMP)
os.environ["DB_PATH"] = str(_TMP / "app.db")
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ.setdefault("LLM_API_KEY", "")
# 阶段 B：SMTP 配上一组假参数，让 verify.email_configured() 为真，注册链路才能
# 走到「发信」这一步（实际发送被 tests 里的 fixture 替换成内存收集，不出网）。
os.environ.setdefault("SMTP_HOST", "smtp.test.local")
os.environ.setdefault("SMTP_PORT", "465")
os.environ.setdefault("SMTP_USER", "noreply@test.local")
os.environ.setdefault("SMTP_PASSWORD", "test-auth-code")
os.environ.setdefault("SMTP_FROM_ADDR", "noreply@test.local")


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


_PG_TABLES = ("sessions", "verification_codes", "login_attempts", "users",
              "jobs", "translations", "refs", "chunks", "papers", "runs",
              "graph_cache", "arxiv_tracks", "feedback", "track_runs",
              "scheduler_lease", "rate_events", "oauth_tickets", "oauth_identities")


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
def _clean_rate_and_oauth():
    """每个测试前清掉限流计数与扫码票据。

    同一轮中有些用例共享默认 SQLite 测试库。不清限流计数，同一个小时内的
    后续用例可能撞上前面留下的游客配额，意外得到 429。

    扫码票据同理：票据按 id 一次性消费，残留行会让「同一张票只能确认一次」
    这类断言失去意义。
    """
    from app import db
    # 老库可能还没建这些表（首次运行时 init_db 由各测试文件自己触发），
    # 缺表就跳过——此时也没有残留可清。
    for table in ("rate_events", "oauth_tickets", "oauth_identities"):
        try:
            db.execute(f"DELETE FROM {table}", ())
        except Exception:
            pass
    yield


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


# ---------------------------------------------------------------------------
# 阶段 B 测试基建：每个测试都得先有「一个用户」，否则拿不到任何业务数据。
# 刻意不用「测试期跳过鉴权」的开关——那会让越权测试失去意义（提示词硬约束 1）。
# ---------------------------------------------------------------------------
_TEST_PASSWORD = "abc12345"


def new_user(account: str = "tester@test.local", role: str = "student",
             password: str = _TEST_PASSWORD, **kwargs) -> dict:
    """在当前测试库里建一个真实用户，返回用户行（含 id）。"""
    from app import auth
    return auth.create_user(account, password, role=role, **kwargs)


def login_as(user: dict, app=None):
    """返回已带会话 cookie 的 TestClient（真写 sessions 表，真种 cookie）。"""
    from fastapi.testclient import TestClient
    from app import auth

    if app is None:
        from app.main import app as _app
        app = _app
    token = auth.create_session(user["id"])
    client = TestClient(app)
    client.cookies.set("rc_session", token)
    return client


def login_new(app=None, **kwargs):
    """建用户 + 登录，一步到位。返回 (client, user)。"""
    user = new_user(**kwargs)
    return login_as(user, app), user


@pytest.fixture()
def user():
    """默认测试用户；不切库的测试直接用。"""
    return new_user()


@pytest.fixture()
def client(user):
    """已登录客户端。"""
    return login_as(user)


@pytest.fixture()
def captured_codes(monkeypatch):
    """把 mailer.send_code 换成内存收集，返回 {邮箱: 验证码}。

    不发真邮件，但**走完整的 verify.issue → 校验 → 消费链路**：这样冷却、
    过期、错 5 次作废这些规则都是被真实执行的，不是被 mock 掉的。
    """
    from app.services import mailer

    store: dict[str, str] = {}

    def fake_send(account: str, code: str, purpose: str = "register") -> None:
        store[account] = code

    monkeypatch.setattr(mailer, "send_code", fake_send)
    return store
