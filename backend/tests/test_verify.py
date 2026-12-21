"""验证码规则验收（提示词 4.6）：60s 冷却、5 次作废、过期、复用拦截、IP 限流。

这里**不 mock verify 本身**：冷却/作废/过期全部由真实 SQL 与真实时间比较得出，
只把「发信」这一步换成内存收集（`captured_codes` 夹具），否则测试要连 SMTP。
如果哪天有人把冷却改成内存字典、或把过期判断写成 `>`，这些用例会直接红。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import verify  # noqa: E402


@pytest.fixture()
def vdb(tmp_path, monkeypatch):
    """独立临时库。每个用例一份，限流计数天然隔离。"""
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    return data


def _backdate(account: str, purpose: str = "register", **delta) -> None:
    """把最近一条验证码的 sent_at 往前挪，模拟时间流逝（不 sleep）。

    `iso_after` 是「往后推」，这里要的是「往前」，所以调用方传负值。
    """
    from app.auth import iso_after

    db.execute(
        "UPDATE verification_codes SET sent_at=? WHERE account=? AND purpose=?",
        (iso_after(**delta), account, purpose))


def _expire(account: str, purpose: str = "register") -> None:
    db.execute(
        "UPDATE verification_codes SET expires_at=? WHERE account=? AND purpose=?",
        ("2020-01-01T00:00:00+00:00", account, purpose))


# ------------------------------------------------------------------ 60s 冷却
def test_cooldown_blocks_second_send_within_60s(vdb, captured_codes):
    first = verify.issue("a@test.local", "register", "1.1.1.1")
    assert first["ok"] is True and first["cooldown"] == verify.COOLDOWN_SECONDS

    with pytest.raises(verify.VerifyError) as exc:
        verify.issue("a@test.local", "register", "1.1.1.1")
    assert exc.value.status == 429
    assert exc.value.code == "COOLDOWN"
    assert 0 < exc.value.cooldown <= verify.COOLDOWN_SECONDS
    assert "秒后再试" in exc.value.message


def test_cooldown_expires_after_60s(vdb, captured_codes):
    verify.issue("b@test.local", "register", "1.1.1.1")
    _backdate("b@test.local", seconds=-61)
    assert verify.check_cooldown("b@test.local", "register") == 0
    again = verify.issue("b@test.local", "register", "1.1.1.1")
    assert again["ok"] is True
    # 两次都真的发出去了，且是两条不同的码
    codes = [r["code_hash"] for r in
             db.query("SELECT code_hash FROM verification_codes WHERE account=?",
                      ("b@test.local",))]
    assert len(codes) == 2


def test_cooldown_is_per_account_and_purpose(vdb, captured_codes):
    verify.issue("c@test.local", "register", "1.1.1.1")
    # 换 purpose 不受 register 的冷却影响
    assert verify.issue("c@test.local", "reset", "1.1.1.1")["ok"] is True
    # 换账号也不受影响
    assert verify.issue("d@test.local", "register", "1.1.1.1")["ok"] is True


# ------------------------------------------------------------------ 5 次作废
def test_five_wrong_attempts_kill_the_code(vdb, captured_codes):
    verify.issue("e@test.local", "register", "1.1.1.1")
    right = captured_codes["e@test.local"]

    for i in range(1, verify.MAX_ATTEMPTS):
        with pytest.raises(verify.VerifyError) as exc:
            verify.consume("e@test.local", "register", "000000" if right != "000000"
                           else "111111")
        assert exc.value.code == "CODE_MISMATCH"
        assert f"还可尝试 {verify.MAX_ATTEMPTS - i} 次" in exc.value.message

    # 第 5 次错：直接作废
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("e@test.local", "register", "000000" if right != "000000"
                       else "111111")
    assert exc.value.code == "CODE_DEAD"

    # 作废之后即使拿正确的码也进不来
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("e@test.local", "register", right)
    assert exc.value.code in ("CODE_DEAD", "CODE_EXPIRED")
    # 且必须重新获取才能继续
    assert verify.check_cooldown("e@test.local", "register") > 0


def test_correct_code_after_few_mistakes_still_works(vdb, captured_codes):
    verify.issue("f@test.local", "register", "1.1.1.1")
    right = captured_codes["f@test.local"]
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(verify.MAX_ATTEMPTS - 1):
        with pytest.raises(verify.VerifyError):
            verify.consume("f@test.local", "register", wrong)
    # 第 5 次给对的：still alive
    assert verify.consume("f@test.local", "register", right)


# ------------------------------------------------------------------ 过期
def test_expired_code_is_rejected(vdb, captured_codes):
    verify.issue("g@test.local", "register", "1.1.1.1")
    _expire("g@test.local")
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("g@test.local", "register", captured_codes["g@test.local"])
    assert exc.value.code == "CODE_EXPIRED"
    assert "已过期" in exc.value.message


# ------------------------------------------------------------------ 复用
def test_code_cannot_be_consumed_twice(vdb, captured_codes):
    verify.issue("h@test.local", "register", "1.1.1.1")
    code = captured_codes["h@test.local"]
    assert verify.consume("h@test.local", "register", code)
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("h@test.local", "register", code)
    assert exc.value.code == "CODE_USED"
    assert "已使用" in exc.value.message


def test_concurrent_consume_only_lets_one_through(vdb, captured_codes):
    """同一个码被两个请求同时校验时，只能有一个拿到。

    这是 4.11 第 8 条并发注册暴露出来的：`consume` 原来是「SELECT 未消费行 →
    比对 hash → UPDATE consumed_at」，两个请求都能读到那一行、都能更新成功，
    同一个码就被用了两遍，最后靠 users 的唯一约束才没建出两个账号。
    现在条件写进 UPDATE 的 WHERE，由数据库定胜负。
    """
    import threading

    verify.issue("race@test.local", "register", "1.1.1.1")
    code = captured_codes["race@test.local"]
    ok: list[str] = []
    err: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def one() -> None:
        barrier.wait()          # 四个线程尽量同时进 consume，放大竞态窗口
        try:
            rid = verify.consume("race@test.local", "register", code)
            with lock:
                ok.append(rid)
        except verify.VerifyError as exc:
            with lock:
                err.append(exc.code)

    ts = [threading.Thread(target=one) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(ok) == 1, f"同一个码不该被消费多次，实际 {len(ok)} 次"
    assert err == ["CODE_USED"] * 3


def test_code_is_bound_to_purpose(vdb, captured_codes):
    """注册码不能拿去改密码。"""
    verify.issue("i@test.local", "register", "1.1.1.1")
    code = captured_codes["i@test.local"]
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("i@test.local", "reset", code)
    assert exc.value.code == "NO_CODE"


def test_code_is_bound_to_account(vdb, captured_codes):
    verify.issue("j@test.local", "register", "1.1.1.1")
    code = captured_codes["j@test.local"]
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("k@test.local", "register", code)
    assert exc.value.code == "NO_CODE"


# ------------------------------------------------------------------ 格式
@pytest.mark.parametrize("bad", ["12345", "1234567", "abcdef", "", "12 456"])
def test_non_six_digit_code_rejected(vdb, bad):
    with pytest.raises(verify.VerifyError) as exc:
        verify.consume("z@test.local", "register", bad)
    assert exc.value.code == "BAD_CODE"


def test_code_never_stored_in_plaintext(vdb, captured_codes):
    verify.issue("l@test.local", "register", "1.1.1.1")
    code = captured_codes["l@test.local"]
    row = db.query("SELECT * FROM verification_codes WHERE account=?", ("l@test.local",))[0]
    blob = " ".join(str(v) for v in dict(row).values())
    assert code not in blob, "库里不能出现明文验证码"
    assert len(row["code_hash"]) == 64


def test_hourly_ip_limit(vdb, captured_codes):
    ip = "9.9.9.9"
    for i in range(verify.IP_HOURLY_LIMIT):
        verify.issue(f"ip{i}@test.local", "register", ip)
    with pytest.raises(verify.VerifyError) as exc:
        verify.issue("ip-over@test.local", "register", ip)
    assert exc.value.code == "IP_LIMIT" and exc.value.status == 429
    # 换 IP 仍可发
    assert verify.issue("ip-over@test.local", "register", "8.8.8.8")["ok"] is True


# ------------------------------------------------------------------ 通道
def test_phone_channel_disabled_without_sms_config(vdb, monkeypatch):
    monkeypatch.setattr(verify, "SMS_PROVIDER", "")
    monkeypatch.setattr(settings, "SMS_PROVIDER", "")
    with pytest.raises(verify.VerifyError) as exc:
        verify.issue("13800138000", "register", "1.1.1.1")
    assert exc.value.code == "SMS_DISABLED" and exc.value.status == 400
    assert "短信" in exc.value.message


def test_bad_account_is_rejected(vdb):
    with pytest.raises(verify.VerifyError) as exc:
        verify.issue("not-an-account", "register", "1.1.1.1")
    assert exc.value.code == "BAD_ACCOUNT"


def test_bad_purpose_is_rejected(vdb):
    with pytest.raises(verify.VerifyError) as exc:
        verify.issue("m@test.local", "whatever", "1.1.1.1")
    assert exc.value.code == "BAD_PURPOSE"


def test_send_policy_new_skips_existing_account(vdb, captured_codes):
    """注册场景：账号已存在就不发信（对外仍 200，防探测）。"""
    from app import auth

    auth.create_user("dup@test.local", "abc12345")
    out = verify.issue("dup@test.local", "register", "1.1.1.1", send_policy="new")
    assert out["ok"] is True
    assert "dup@test.local" not in captured_codes, "已存在的账号不应收到注册验证码"


def test_send_policy_existing_skips_unknown_account(vdb, captured_codes):
    """找回密码：账号不存在就不发信（否则等于帮人试探账号是否存在）。"""
    out = verify.issue("ghost@test.local", "reset", "1.1.1.1", send_policy="existing")
    assert out["ok"] is True
    assert "ghost@test.local" not in captured_codes


def test_mask_account_never_logs_full_value():
    assert verify.mask_account("alice@qq.com") == "a***@qq.com"
    assert verify.mask_account("13800138000") == "138****00"
    assert "alice" not in verify.mask_account("alice@qq.com")


def test_purge_old_removes_stale_rows(vdb, captured_codes):
    verify.issue("old@test.local", "register", "1.1.1.1")
    db.execute("UPDATE verification_codes SET sent_at=? WHERE account=?",
               ("2020-01-01T00:00:00+00:00", "old@test.local"))
    assert verify.purge_old(days=3) == 1
    assert db.query("SELECT 1 FROM verification_codes WHERE account=?",
                    ("old@test.local",)) == []
