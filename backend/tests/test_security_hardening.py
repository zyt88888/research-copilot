"""安全加固验收（对应代码审查 P0/P1 的每一条）。

每一条都先写「改造前的症状」，再用断言把它钉住：

| 用例 | 改造前 |
|---|---|
| CSRF 中间件 | `Origin: https://evil.example.com` 能创建游客、发验证码（全 200） |
| check-account 已删除 | 免鉴权 GET 即可枚举任意邮箱是否注册 |
| 游客频控 | 连点 8 次拿到 8 个账号 |
| XFF 只信反代 | 每次伪造一个 XFF 就能无限撞库 |
| 上传配额 | 无任何篇数/空间上限 |
| 发码顺序 | 发信失败仍落库，用户被自己的失败尝试锁 60 秒 |
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from conftest import login_as, new_user  # noqa: E402
from app import db, settings  # noqa: E402
from app.main import app  # noqa: E402
from app.services import store  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """独立库：限流与配额用例会写 users / rate_events，不能污染共享库。"""
    data = tmp_path / "data"
    (data / "users").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    store.reset_list_cache()
    return data


EVIL = {"Origin": "https://evil.example.com"}


# ---------------------------------------------------------------------------
# 1. CSRF：所有非 GET 的 /api 请求都校验来源
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path,payload", [
    ("/api/auth/guest", {}),
    ("/api/auth/login", {"account": "a@b.com", "password": "Abcd1234!"}),
    ("/api/auth/register", {"account": "13800001009", "password": "Abcd1234!"}),
    ("/api/auth/reset/send", {"account": "a@b.com"}),
])
def test_cross_site_writes_are_rejected(path, payload):
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.post(path, json=payload, headers=EVIL)
    assert r.status_code == 403, f"{path} 没有被 CSRF 中间件拦住：{r.status_code}"
    assert "来源" in r.json()["detail"]


def test_same_origin_writes_still_work():
    """中间件不能把正常请求也拦掉——TestClient 不带 Origin 视为非浏览器客户端。"""
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.post("/api/auth/guest")
    assert r.status_code == 200, r.text


def test_same_host_origin_passes_without_config():
    """同源请求不能依赖白名单配置。

    换端口调试、换域名上线、Caddy 终止 TLS 之后，浏览器发的 Origin 与
    白名单里的值一定对不上；若只认白名单，表现就是登录直接 403，
    而且看不出是 CSRF 校验拦的。
    """
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.post("/api/auth/guest", headers={"Origin": "http://testserver"})
    assert r.status_code == 200, r.text


def test_allowed_origin_passes():
    from fastapi.testclient import TestClient
    origin = settings.CORS_ORIGINS[0]
    c = TestClient(app)
    r = c.post("/api/auth/guest", headers={"Origin": origin})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# 2. 账号枚举接口已删除
# ---------------------------------------------------------------------------
def test_check_account_endpoint_is_gone():
    from fastapi.testclient import TestClient
    r = TestClient(app).get("/api/auth/check-account", params={"account": "a@b.com"})
    assert r.status_code == 404, "check-account 还在，账号枚举口子没关"


def test_phone_registration_does_not_send_codes_or_enable_sms_reset():
    from fastapi.testclient import TestClient
    client = TestClient(app)
    account = "13800001009"
    data = {"account": account, "password": "Abcd1234!"}
    assert client.post("/api/auth/register", json=data).status_code == 200
    assert client.post("/api/auth/verify/send", json={"account": account}).status_code == 404
    assert client.post("/api/auth/reset/send", json={"account": account}).status_code == 400
    assert client.post("/api/auth/reset", json={
        "account": account, "code": "000000", "new_password": "otherpass1",
    }).status_code == 400
    assert not db.query("SELECT 1 FROM verification_codes WHERE account=?", (account,))


def test_phone_registration_is_rate_limited():
    from fastapi.testclient import TestClient
    from app.services import ratelimit
    for _ in range(20):
        assert ratelimit.hit("register:testclient", 20, 3600)[0]
    response = TestClient(app).post("/api/auth/register", json={
        "account": "13800001009", "password": "Abcd1234!",
    })
    assert response.status_code == 429, response.text
    assert int(response.headers["Retry-After"]) > 0


# ---------------------------------------------------------------------------
# 3. 游客频控
# ---------------------------------------------------------------------------
def test_guest_creation_is_rate_limited(monkeypatch):
    from fastapi.testclient import TestClient
    import app.api.auth as auth_api

    monkeypatch.setattr(auth_api, "GUEST_PER_IP_HOUR", 3)
    c = TestClient(app)
    codes = [c.post("/api/auth/guest").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200]
    assert codes[3:] == [429, 429], f"游客频控未生效：{codes}"


# ---------------------------------------------------------------------------
# 4. X-Forwarded-For 只信任反代
# ---------------------------------------------------------------------------
def test_spoofed_xff_cannot_bypass_login_lockout():
    """每次换一个伪造 XFF 连打，仍然要在第 7 次被锁。

    改造前：固定 IP 第 7 次 429，换 XFF 则 10 次全 401（限流被绕过）。
    """
    from fastapi.testclient import TestClient
    new_user("victim@test.local")
    c = TestClient(app)
    codes = [c.post("/api/auth/login",
                    json={"account": "victim@test.local", "password": "Wrong1234"},
                    headers={"X-Forwarded-For": f"198.51.100.{i + 1}"}).status_code
             for i in range(10)]
    assert 429 in codes, f"伪造 XFF 绕过了登录锁定：{codes}"
    assert codes.count(401) <= 6, f"锁得太晚：{codes}"


def test_xff_from_trusted_proxy_is_honoured():
    """来自可信反代的 XFF 仍然要生效，否则上线后所有用户共用一个 IP 限额。"""
    from app.deps import client_ip
    from starlette.requests import Request

    scope = {"type": "http", "client": ("127.0.0.1", 1234),
             "headers": [(b"x-forwarded-for", b"203.0.113.9")],
             "method": "GET", "path": "/api/health", "query_string": b""}
    assert client_ip(Request(scope)) == "203.0.113.9"


# ---------------------------------------------------------------------------
# 5. 上传配额
# ---------------------------------------------------------------------------
def _pdf(name: str = "a.pdf"):
    return {"file": (name, b"%PDF-1.4\n% test\n", "application/pdf")}


def _seed_paper(user_id: str, pid: str, path: str = "") -> None:
    """直接落一条论文行：上传是异步的，等 job 落库再断言会让用例变成竞态。"""
    db.execute(
        "INSERT INTO papers (id,user_id,title,path,status,created_at) "
        "VALUES (?,?,?,?, 'ready','')", (pid, user_id, pid, path))


def test_paper_count_quota(monkeypatch):
    import app.api.papers as papers_api
    user = new_user("quota@test.local")
    c = login_as(user)
    monkeypatch.setattr(papers_api, "MAX_PAPERS_PER_USER", 2)
    # 上传端点会调 _ensure_worker() 拉起进程级单例 worker 线程（不走 lifespan、
    # 起来就不退出）。不屏蔽的话，后续用例（如 test_stage1_jobs）插入的 queued
    # 任务会在断言前被这个线程抢成 running——全量连跑偶红的根因。
    monkeypatch.setattr(papers_api, "_ensure_worker", lambda: None)
    _seed_paper(user["id"], "seed1")
    _seed_paper(user["id"], "seed2")
    r = c.post("/api/papers/upload", files=_pdf())
    assert r.status_code == 413, f"篇数配额没生效：{r.status_code} {r.text}"
    assert "上限" in r.json()["detail"]


def test_paper_count_quota_allows_overwrite(monkeypatch):
    """覆盖上传（重新解析同一篇）不占新额度，不能被配额误伤。"""
    import app.api.papers as papers_api
    user = new_user("overwrite@test.local")
    c = login_as(user)
    monkeypatch.setattr(papers_api, "MAX_PAPERS_PER_USER", 1)
    monkeypatch.setattr(papers_api, "_ensure_worker", lambda: None)  # 同上，别拉起常驻 worker
    _seed_paper(user["id"], "only")
    r = c.post("/api/papers/upload", files=_pdf(),
               data={"overwrite_id": "only"})
    assert r.status_code == 202, r.text


def test_storage_quota(monkeypatch, tmp_path):
    import app.api.papers as papers_api
    user = new_user("storage@test.local")
    c = login_as(user)
    monkeypatch.setattr(papers_api, "MAX_STORAGE_MB_PER_USER", 1)
    monkeypatch.setattr(papers_api, "_ensure_worker", lambda: None)  # 同上，别拉起常驻 worker
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * (2 * 1024 * 1024))     # 2MB，超过 1MB 配额
    _seed_paper(user["id"], "big", str(big))
    r = c.post("/api/papers/upload", files=_pdf())
    assert r.status_code == 413, f"空间配额没生效：{r.status_code} {r.text}"
    assert "存储" in r.json()["detail"]


# ---------------------------------------------------------------------------
# 6. 发码顺序：发信失败不能留下冷却
# ---------------------------------------------------------------------------
def test_failed_send_leaves_no_cooldown(monkeypatch, captured_codes):
    """SMTP 挂掉时不能留下验证码行，否则用户重试会被自己锁 60 秒。"""
    from app.services import mailer, verify

    def boom(*_a, **_k):
        raise mailer.MailerError("发送失败", "test boom")

    monkeypatch.setattr(mailer, "send_code", boom)
    with pytest.raises(verify.VerifyError) as exc:
        verify.issue("fresh@test.local", "register", "1.2.3.4", "any")
    assert exc.value.status == 502
    left = db.query("SELECT COUNT(*) AS n FROM verification_codes "
                    "WHERE account='fresh@test.local'")
    assert int(left[0]["n"]) == 0, "发信失败仍落了库，用户会被冷却锁住"


def test_register_for_existing_account_sends_notice_not_code(monkeypatch):
    """已注册邮箱在发码阶段只收「已注册」提示信，不产生验证码行。"""
    from app.services import mailer, verify
    new_user("taken@test.local")
    sent: list[str] = []
    monkeypatch.setattr(mailer, "send_notice",
                        lambda account, kind="already_registered": sent.append(kind))
    out = verify.issue("taken@test.local", "register", "1.2.3.4", "new")
    assert out["ok"] is True
    assert sent == ["already_registered"]
    rows = db.query("SELECT COUNT(*) AS n FROM verification_codes "
                    "WHERE account='taken@test.local'")
    assert int(rows[0]["n"]) == 0


# ---------------------------------------------------------------------------
# 短信通道开闸位置：配置不全 / SDK 未装都不能报「可用」
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider,patches,expect_missing", [
    ("aliyun", {"SMS_ACCESS_KEY_ID": "", "SMS_ACCESS_KEY_SECRET": ""}, "SMS_ACCESS_KEY_ID"),
    ("aliyun", {"SMS_SIGN_NAME": ""}, "SMS_SIGN_NAME"),
    ("aliyun", {"SMS_TEMPLATE_CODE": ""}, "SMS_TEMPLATE_CODE"),
    ("tencent", {"SMS_APP_ID": ""}, "SMS_APP_ID"),
])
def test_sms_not_ready_when_config_incomplete(monkeypatch, provider, patches, expect_missing):
    """填了 provider 但少填必填项时，channels().sms 必须是 False。

    改造前 verify.sms_configured() 只判 `SMS_PROVIDER in ("aliyun","tencent")`，
    于是「写了 provider、忘了签名」也一样返回 True：前端放开手机号输入框，
    用户收到 400/500，而运维看 /channels 以为通道是通的。
    """
    from app.services import sms
    monkeypatch.setattr(sms, "SMS_PROVIDER", provider)
    monkeypatch.setattr(sms, "SMS_ACCESS_KEY_ID", "ak")
    monkeypatch.setattr(sms, "SMS_ACCESS_KEY_SECRET", "sk")
    monkeypatch.setattr(sms, "SMS_SIGN_NAME", "科研小助手")
    monkeypatch.setattr(sms, "SMS_TEMPLATE_CODE", "SMS_0001")
    monkeypatch.setattr(sms, "SMS_APP_ID", "1400000000")
    for k, v in patches.items():
        monkeypatch.setattr(sms, k, v)
    sms._sdk_ready.cache_clear()
    monkeypatch.setattr(sms, "_sdk_ready", lambda _p: True)

    st = sms.status()
    assert st["ready"] is False
    assert any(expect_missing in m for m in st["missing"]), st["missing"]
    assert sms.is_configured() is False


def test_sms_not_ready_when_sdk_missing(monkeypatch):
    """配置齐全但没装 SDK，同样不能开闸——否则第一次真发送才 ImportError。"""
    from app.services import sms
    monkeypatch.setattr(sms, "SMS_PROVIDER", "aliyun")
    monkeypatch.setattr(sms, "SMS_ACCESS_KEY_ID", "ak")
    monkeypatch.setattr(sms, "SMS_ACCESS_KEY_SECRET", "sk")
    monkeypatch.setattr(sms, "SMS_SIGN_NAME", "科研小助手")
    monkeypatch.setattr(sms, "SMS_TEMPLATE_CODE", "SMS_0001")
    monkeypatch.setattr(sms, "_sdk_ready", lambda _p: False)

    st = sms.status()
    assert st["ready"] is False
    assert any("SDK" in m for m in st["missing"]), st["missing"]
    with pytest.raises(sms.SmsError):
        sms.send_code("13800000000", "123456")


def test_sms_ready_end_to_end(monkeypatch):
    """三项齐全时才是 True，且 channels() 与 sms.status() 结论一致。"""
    from app.services import sms, verify
    monkeypatch.setattr(sms, "SMS_PROVIDER", "aliyun")
    monkeypatch.setattr(sms, "SMS_ACCESS_KEY_ID", "ak")
    monkeypatch.setattr(sms, "SMS_ACCESS_KEY_SECRET", "sk")
    monkeypatch.setattr(sms, "SMS_SIGN_NAME", "科研小助手")
    monkeypatch.setattr(sms, "SMS_TEMPLATE_CODE", "SMS_0001")
    monkeypatch.setattr(sms, "_sdk_ready", lambda _p: True)

    assert sms.is_configured() is True
    assert verify.sms_configured() is True
    ch = verify.channels()
    assert ch["sms"] is True and ch["sms_missing"] == []


# ---------------------------------------------------------------------------
# v4-mapped IPv6 对端地址：可信代理与转发头
# ---------------------------------------------------------------------------
def test_ip_in_handles_v4_mapped_peer():
    """`::ffff:127.0.0.1` 必须被认成 `127.0.0.1`。

    改造前 uvicorn 在 Windows 上报的对端就是 v4-mapped 形式，`ipaddress` 把它
    当 IPv6，与 v4 网段比较只会抛 TypeError / 返回假，于是 TRUSTED_PROXIES
    形同不存在：XFF、X-Forwarded-Host 一概不采信。实测症状是经反代登录恒 403。
    """
    from app.deps import _ip_in
    rules = ("127.0.0.1", "10.0.0.0/8", "::1")
    assert _ip_in("::ffff:127.0.0.1", rules) is True
    assert _ip_in("127.0.0.1", rules) is True
    assert _ip_in("::1", rules) is True
    assert _ip_in("::ffff:10.1.2.3", rules) is True
    # 真正的公网地址与不可解析值都不能被当成可信
    assert _ip_in("8.8.8.8", rules) is False
    assert _ip_in("::ffff:8.8.8.8", rules) is False
    assert _ip_in("not-an-ip", rules) is False


def test_client_ip_prefers_forwarded_from_trusted_proxy():
    """可信代理转发时取 XFF 第一跳；直连时用规整后的 TCP 对端。"""
    from starlette.requests import Request
    from app import deps

    def mk(peer, headers):
        scope = {"type": "http", "client": (peer, 0), "headers":
                 [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
        return Request(scope)

    r = mk("::ffff:127.0.0.1", {"x-forwarded-for": "203.0.113.9, 10.0.0.1"})
    assert deps.client_ip(r) == "203.0.113.9"

    r2 = mk("::ffff:127.0.0.1", {})
    assert deps.client_ip(r2) == "127.0.0.1"

    # 对端不可信时，XFF 一律无视（伪造头换 IP 的路子必须堵死）
    r3 = mk("8.8.8.8", {"x-forwarded-for": "1.2.3.4"})
    assert deps.client_ip(r3) == "8.8.8.8"


def test_same_host_trusts_forwarded_host_only_from_trusted_proxy():
    """反代改写 Host 后，靠 X-Forwarded-Host 认回同源；伪造则不能放行。"""
    from starlette.requests import Request
    from app import deps

    def mk(peer, headers):
        scope = {"type": "http", "client": (peer, 0), "headers":
                 [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
        return Request(scope)

    origin = "http://127.0.0.1:3101"
    ok = mk("::ffff:127.0.0.1", {"host": "127.0.0.1:8020",
                                 "x-forwarded-host": "127.0.0.1:3101",
                                 "origin": origin})
    assert deps.origin_allowed(ok) is True

    # 同一个头，但对端不可信 → 不能因为自己写了个 xfh 就变成同源
    bad = mk("8.8.8.8", {"host": "127.0.0.1:8020",
                         "x-forwarded-host": "127.0.0.1:3101",
                         "origin": origin})
    assert deps.origin_allowed(bad) is False

    # 真跨站请求：origin 与 xfh 都对不上
    evil = mk("::ffff:127.0.0.1", {"host": "127.0.0.1:8020",
                                   "x-forwarded-host": "127.0.0.1:3101",
                                   "origin": "https://evil.example.com"})
    assert deps.origin_allowed(evil) is False
