"""密码策略验收（提示词 4.4 规则 + 4.11 第 6 条的样例）。

前端 `web/lib/password.ts` 必须与这里同一份规则：前端只做实时提示，
真正的门在这里——绕过前端直接打接口也得按这套规则拦。

样例来源（4.11 第 6 条原文）：
    abc12345  ✅（字母+数字）
    abcdefg!  ✅（字母+符号）
    12345678  ❌（只有数字）
    abc123@x  ❌（非法符号）
    ab1!      ❌（太短）
    password  ❌（弱密码）
另外补两组边界：32 位上限、含空格。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import auth  # noqa: E402

# (密码, 是否通过, 失败原因关键词)
SAMPLES = [
    ("abc12345", True, ""),
    ("abcdefg!", True, ""),
    ("12345678", False, "至少满足两类"),
    ("abc123@x", False, "只能包含"),
    ("ab1!", False, "8-32"),
    ("password", False, "两类"),
    # 边界补充
    ("a1" + "x" * 30, True, ""),          # 恰好 32 位
    ("a1" + "x" * 31, False, "8-32"),     # 33 位超长
    ("abc 1234", False, "只能包含"),       # 含空格
    ("", False, "8-32"),                  # 空
]


@pytest.mark.parametrize("password,ok,reason", SAMPLES)
def test_password_policy_samples(password, ok, reason):
    passed, message = auth.validate_password(password)
    assert passed is ok, f"{password!r} 期望 {'通过' if ok else '拒绝'}，实际 {message!r}"
    if not ok:
        assert reason in message, f"{password!r} 拒绝原因应包含 {reason!r}，实际 {message!r}"


def test_weak_password_list_does_not_contain_accepted_sample():
    """4.4 把 abc12345 列为弱密码，4.11 又要求它能通过。

    这处冲突按验收走（验收优先），但必须锁住：弱密码表里不能有它，
    否则有人「顺手」加回去就会把 4.11 第 6 条打穿而没人发现。
    """
    assert "abc12345" not in auth._WEAK
    assert auth.validate_password("abc12345")[0] is True
    # 反过来，弱密码表本身必须非空且真的拦得住
    assert "password" in auth._WEAK
    assert auth.validate_password("password123")[0] is False


def test_password_strength_flags_match_rules():
    strong = auth.password_strength("abc12345")
    assert strong["letters"] and strong["digits"] and not strong["symbols"]
    assert strong["classes"] == 2 and strong["length_ok"] and strong["charset_ok"]

    symbol = auth.password_strength("abcdefg!")
    assert symbol["symbols"] and not symbol["digits"]
    assert symbol["classes"] == 2

    short = auth.password_strength("ab1!")
    assert short["length_ok"] is False

    illegal = auth.password_strength("abc123@x")
    assert illegal["charset_ok"] is False


def test_hash_is_argon2id_and_verifies():
    stored = auth.hash_password("abc12345")
    assert stored.startswith("$argon2id$")
    # 明文绝不能出现在哈希串里
    assert "abc12345" not in stored
    assert auth.verify_password("abc12345", stored) is True
    assert auth.verify_password("abc1234", stored) is False
    # 同一密码两次哈希必须不同（每次随机 salt）
    assert auth.hash_password("abc12345") != stored


def test_verify_password_never_raises_on_broken_hash():
    """库里的 hash 坏掉时登录要判失败，不能 500。"""
    for broken in ("", "not-a-hash", "!disabled", "$argon2id$broken"):
        assert auth.verify_password("abc12345", broken) is False


def test_account_normalization():
    assert auth.normalize_account("  Alice@Example.COM ") == ("alice@example.com", "email")
    assert auth.normalize_account("138-0013-8000") == ("13800138000", "phone")
    assert auth.normalize_account("+86 13800138000") == ("+8613800138000", "phone")


def test_session_token_is_stored_hashed(tmp_path, monkeypatch):
    """会话表里只能是 sha256(token)，明文 token 绝不落库。"""
    from app import db, settings

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()

    user = auth.create_user("sess@test.local", "abc12345")
    token = auth.create_session(user["id"])

    rows = db.query("SELECT * FROM sessions WHERE user_id=?", (user["id"],))
    assert len(rows) == 1
    stored_id = rows[0]["id"]
    assert stored_id != token, "session id 不能是明文 token"
    assert len(stored_id) == 64 and all(c in "0123456789abcdef" for c in stored_id)

    got = auth.resolve_session(token)
    assert got and got["id"] == user["id"]
    assert "password_hash" not in got, "会话里解析出的用户行不能带哈希"

    # 伪造 token 一律解析失败
    assert auth.resolve_session(token + "x") is None
    # 登出后立即失效
    auth.drop_session(token)
    assert auth.resolve_session(token) is None


def test_session_survives_and_then_expires(tmp_path, monkeypatch):
    from app import db, settings

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()

    user = auth.create_user("exp@test.local", "abc12345")
    token = auth.create_session(user["id"])
    # 手动把过期时间改到过去，模拟 7 天后
    db.execute("UPDATE sessions SET expires_at=? WHERE user_id=?",
               ("2020-01-01T00:00:00+00:00", user["id"]))
    assert auth.resolve_session(token) is None
    # 过期会话应被顺手清掉，不留垃圾行
    assert db.query("SELECT 1 FROM sessions WHERE user_id=?", (user["id"],)) == []


def test_inactive_user_session_is_rejected(tmp_path, monkeypatch):
    """被停用的账号（含 legacy@local 系统账号）即使有有效会话也进不来。"""
    from app import db, settings

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()

    user = auth.create_user("off@test.local", "abc12345", is_active=False)
    token = auth.create_session(user["id"])
    assert auth.resolve_session(token) is None


def test_public_user_never_leaks_hash(tmp_path, monkeypatch):
    from app import db, settings

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()

    user = auth.create_user("pub@test.local", "abc12345", role="student",
                            display_name="小明")
    view = auth.public_user(user)
    assert "password_hash" not in view
    assert view["role_label"] == "学生"
    assert view["is_guest"] is False
    assert view["expires_at"] is None
