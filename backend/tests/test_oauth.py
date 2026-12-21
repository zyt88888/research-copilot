"""扫码登录：就绪判定、票据状态机、身份绑定、强制补资料。

这一套逻辑的失败模式都很"安静"，所以每条都值得单独钉住：

- 就绪判定只看 AppID 时，用户扫完码、授权完，回来换 token 才 400；
- state 不做一次性时，攻击者能拿自己的 code 构造链接让别人点开，
  受害者浏览器被写入攻击者的会话；
- 票据不做条件更新时，连点两下确认会建出两个账号、两个会话；
- `onboarded` 不做强制时，扫码账号能直接调问答，把 LLM 额度花在
  一个连学校都没填的匿名身份上。
"""
from __future__ import annotations

import urllib.parse

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.services import oauth, oauth_demo
from app.settings import SESSION_COOKIE

_TABLES = ("oauth_tickets", "oauth_identities", "sessions", "rate_events",
           "login_attempts", "verification_codes", "papers", "chunks",
           "refs", "translations", "runs", "jobs", "users")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    db.init_db()
    for t in _TABLES:
        db.execute(f"DELETE FROM {t}", ())
    # 演示通道默认关；绝大多数用例需要它开着才能走通流程
    monkeypatch.setattr(oauth_demo, "OAUTH_DEMO_ENABLED", True)
    yield


def _client() -> TestClient:
    return TestClient(app)


def _unbridge(url: str) -> tuple[str, str]:
    """拆开 `/login/done?next=…`：返回 (中转页地址, 被转发的目标)。

    后端所有登录跳转都过这一层，断言时既要知道「交给中转页了」，也要知道
    「本来要去哪」——只断言前者会漏掉目标被转错的可能。
    """
    outer, _, raw = url.partition("next=")
    return outer.rstrip("?&"), urllib.parse.unquote(raw)


def path_of(url: str) -> str:
    return urllib.parse.urlsplit(url).path


def _scan(client: TestClient, nickname: str = "") -> dict:
    """走一遍「出码 → 手机确认 → PC 取走」。"""
    t = client.post("/api/auth/oauth/demo/ticket", json={}).json()
    r = client.post("/api/auth/oauth/demo/confirm",
                    json={"tid": t["tid"], "nickname": nickname})
    assert r.status_code == 200, r.text
    return client.get(
        f"/api/auth/oauth/demo/poll?tid={t['tid']}&claim={t['claim']}").json()


# ---------------------------------------------------------------- 就绪判定
def test_wechat_not_ready_lists_every_missing_item(monkeypatch):
    """填了 AppID 但没填 Secret 也算没开通。

    只判 AppID 的话，授权页能正常打开、用户能正常扫码确认，最后换 token
    那一步才失败——错误发生在用户已经付出动作之后，最伤体验。
    """
    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "")
    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "")
    st = oauth.status("wechat")
    assert st["ready"] is False and len(st["missing"]) == 2
    assert st["authorize_url"] is None

    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "wx_appid_only")
    st = oauth.status("wechat")
    assert st["ready"] is False
    assert any("WECHAT_APP_SECRET" in m for m in st["missing"])

    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "secret")
    assert oauth.status("wechat")["ready"] is True


def test_qq_not_ready_and_ready(monkeypatch):
    monkeypatch.setattr(oauth, "QQ_APP_ID", "")
    monkeypatch.setattr(oauth, "QQ_APP_KEY", "")
    st = oauth.status("qq")
    assert st["ready"] is False and len(st["missing"]) == 2

    monkeypatch.setattr(oauth, "QQ_APP_ID", "100000")
    monkeypatch.setattr(oauth, "QQ_APP_KEY", "key")
    assert oauth.status("qq")["ready"] is True


def test_authorize_url_unconfigured_raises_instead_of_returning_broken_url(monkeypatch):
    """未开通时抛错，不要返回一个"能打开但一定失败"的地址。"""
    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "")
    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "")
    with pytest.raises(oauth.OAuthError) as ei:
        oauth.authorize_url("wechat", "st")
    assert ei.value.code == "CHANNEL_NOT_CONFIGURED"


def test_wechat_authorize_url_shape(monkeypatch):
    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "wx123")
    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "sec")
    url = oauth.authorize_url("wechat", "state-abc")
    assert url.startswith("https://open.weixin.qq.com/connect/qrconnect?")
    assert url.endswith("#wechat_redirect")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert q["appid"] == ["wx123"]
    assert q["scope"] == ["snsapi_login"]
    assert q["state"] == ["state-abc"]
    assert q["redirect_uri"][0].endswith("/api/auth/oauth/wechat/callback")


def test_qq_authorize_url_uses_pc_qr_entry(monkeypatch):
    """QQ 必须带 which=Login&display=pc，否则拿到的是普通登录页没有二维码。"""
    monkeypatch.setattr(oauth, "QQ_APP_ID", "100000")
    monkeypatch.setattr(oauth, "QQ_APP_KEY", "key")
    url = oauth.authorize_url("qq", "st")
    assert url.startswith("https://graph.qq.com/oauth2.0/show?")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert q["which"] == ["Login"] and q["display"] == ["pc"]
    assert q["client_id"] == ["100000"]


def test_channels_exposes_oauth_matrix_and_demo_respects_switch(monkeypatch):
    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "")
    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "")
    monkeypatch.setattr(oauth, "QQ_APP_ID", "")
    monkeypatch.setattr(oauth, "QQ_APP_KEY", "")
    c = _client()
    d = c.get("/api/auth/channels").json()
    assert set(d["oauth"]) == {"wechat", "qq", "demo"}
    assert d["oauth"]["wechat"]["ready"] is False
    assert d["oauth"]["demo"]["ready"] is True

    monkeypatch.setattr(oauth_demo, "OAUTH_DEMO_ENABLED", False)
    d2 = c.get("/api/auth/channels").json()
    assert d2["oauth"]["demo"]["ready"] is False
    assert any("OAUTH_DEMO_ENABLED" in m for m in d2["oauth"]["demo"]["missing"])


# ---------------------------------------------------------------- state 一次性
def test_state_is_single_use(monkeypatch):
    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "wx")
    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "s")
    t = oauth.new_ticket("wechat", "/library", 600)
    got = oauth.consume_state(t["id"], "wechat")
    assert got["next_path"] == "/library"
    # 同一个 state 第二次必须被拒（这里是「刷新回调页」的真实场景）
    with pytest.raises(oauth.OAuthError) as ei:
        oauth.consume_state(t["id"], "wechat")
    assert ei.value.code == "STATE_UNKNOWN"


def test_state_rejects_wrong_provider(monkeypatch):
    t = oauth.new_ticket("qq", "/", 600)
    with pytest.raises(oauth.OAuthError) as ei:
        oauth.consume_state(t["id"], "wechat")
    assert ei.value.code == "STATE_MISMATCH"


def test_state_expires():
    t = oauth.new_ticket("qq", "/", 600)
    db.execute("UPDATE oauth_tickets SET expires_at=? WHERE id=?",
               ("2000-01-01T00:00:00+00:00", t["id"]))
    with pytest.raises(oauth.OAuthError) as ei:
        oauth.consume_state(t["id"], "qq")
    assert ei.value.code == "STATE_EXPIRED"


# ---------------------------------------------------------------- 票据状态机
def test_ticket_confirm_only_once_and_claim_only_once():
    t = oauth_demo.new_ticket("/x")
    tid, claim = t["tid"], t["claim"]
    subj = "dev_abc"
    assert oauth_demo.poll(tid)["status"] == "pending"

    oauth_demo.confirm(tid, subj, "张三")
    assert oauth_demo.poll(tid)["status"] == "confirmed"

    # 连点第二下：座位只有一个
    with pytest.raises(oauth.OAuthError) as ei:
        oauth_demo.confirm(tid, subj, "张三")
    assert ei.value.status == 410

    first = oauth_demo.claim(tid, claim)
    assert first and first["subject"] == subj and first["nickname"] == "张三"
    # 两个标签页同时轮询时，后到的这个必须拿不到
    assert oauth_demo.claim(tid, claim) is None


def test_claim_requires_the_secret_held_by_the_issuing_browser():
    """知道 tid 不足以取走会话。

    这就是 QRLJacking 的防线：二维码在屏幕上，同屋/投屏/拍照的人都能拿到
    tid 并抢先确认。若取件只看 tid，受害者那台电脑轮询到的会是**对方**的
    会话——他之后传的论文全进对方账号。`claim` 只在出码的浏览器里。
    """
    t = oauth_demo.new_ticket("/")
    tid = t["tid"]
    oauth_demo.confirm(tid, "dev_attacker", "攻击者")

    # 伪造/缺失密钥都取不走，且票据不被消耗
    assert oauth_demo.claim(tid, "") is None
    assert oauth_demo.claim(tid, "not-the-secret") is None
    assert oauth_demo.poll(tid)["status"] == "confirmed"

    # 真正的出码方才拿得到
    got = oauth_demo.claim(tid, t["claim"])
    assert got and got["subject"] == "dev_attacker"


def test_poll_api_rejects_wrong_claim():
    c = _client()
    t = c.post("/api/auth/oauth/demo/ticket", json={}).json()
    c.post("/api/auth/oauth/demo/confirm", json={"tid": t["tid"]})
    bad = c.get(f"/api/auth/oauth/demo/poll?tid={t['tid']}&claim=wrong").json()
    assert bad["status"] == "claimed_elsewhere"
    # 会话没种上：/me 仍然 401
    assert c.get("/api/auth/me").status_code == 401
    ok = c.get(f"/api/auth/oauth/demo/poll?tid={t['tid']}&claim={t['claim']}").json()
    assert ok["status"] == "confirmed"


def test_expired_ticket_is_reported_not_silently_pending():
    tid = oauth_demo.new_ticket("/")["tid"]
    db.execute("UPDATE oauth_tickets SET expires_at=? WHERE id=?",
               ("2000-01-01T00:00:00+00:00", tid))
    assert oauth_demo.poll(tid)["status"] == "expired"
    with pytest.raises(oauth.OAuthError) as ei:
        oauth_demo.confirm(tid, "dev_x")
    assert ei.value.status == 410


def test_confirm_on_unknown_ticket_is_404():
    with pytest.raises(oauth.OAuthError) as ei:
        oauth_demo.peek("no-such-ticket")
    assert ei.value.status == 404


def test_demo_channel_refuses_when_switched_off(monkeypatch):
    monkeypatch.setattr(oauth_demo, "OAUTH_DEMO_ENABLED", False)
    c = _client()
    r = c.post("/api/auth/oauth/demo/ticket", json={})
    assert r.status_code == 400
    assert "未开启" in r.json()["detail"]


# ---------------------------------------------------------------- 身份绑定
def test_first_scan_creates_account_that_must_complete_profile():
    c = _client()
    d = _scan(c, "张三")
    assert d["status"] == "confirmed" and d["created"] is True
    assert d["user"]["onboarded"] is False
    # 资料没补完 → 先去资料页，而不是直接进站
    assert d["redirect"].startswith("/onboard?next=")
    assert c.get("/api/auth/me").json()["user"]["display_name"] == "张三"


def test_second_scan_from_same_device_reuses_account():
    """同一个手机再扫一次，应该是同一个账号。

    这是 openid 语义：身份按设备签发，不是每次随机造一个新用户。
    做不到这点，扫码就成了一个「无限建号」的入口。
    """
    c = _client()
    _scan(c, "李四")
    n1 = db.query("SELECT COUNT(*) c FROM users")[0]["c"]
    d2 = _scan(c, "李四")
    n2 = db.query("SELECT COUNT(*) c FROM users")[0]["c"]
    assert n1 == n2 == 1
    assert d2["created"] is False


def test_user_edited_nickname_is_not_overwritten_by_scan():
    """用户自己在资料页改的名字，不能被下一次扫码的昵称盖回去。"""
    c = _client()
    _scan(c, "微信昵称")
    c.patch("/api/auth/profile",
            json={"display_name": "我要叫这个", "institution": "X 大学",
                  "department": "Y 学院"})
    d = _scan(c, "微信昵称改了")
    assert d["user"]["display_name"] == "我要叫这个"


# ---------------------------------------------------------------- 强制补资料
@pytest.mark.parametrize("path,body", [
    ("/api/chat", {"query": "hi"}),
    ("/api/code/run", {"code": "print(1)"}),
])
def test_consuming_endpoints_require_completed_profile(path, body):
    c = _client()
    _scan(c, "王五")
    r = c.post(path, json=body)
    assert r.status_code == 428, r.text
    assert "完善身份" in r.json()["detail"]


def test_profile_completion_unlocks_and_is_not_partial():
    c = _client()
    _scan(c, "王五")

    # 只填称呼不算填完
    c.patch("/api/auth/profile", json={"display_name": "王五"})
    assert c.get("/api/auth/me").json()["user"]["onboarded"] is False
    assert c.post("/api/chat", json={"query": "hi"}).status_code == 428

    # 三项文本齐了才翻牌
    r = c.patch("/api/auth/profile", json={
        "institution": "某大学", "department": "某学院"})
    u = r.json()["user"]
    assert u["onboarded"] is True and u["institution"] == "某大学"
    assert c.post("/api/chat", json={"query": "hi"}).status_code != 428


def test_email_registered_accounts_are_onboarded_by_default():
    """存量与邮箱注册账号不能被弹到资料页——升级不该打扰正常用户。"""
    from app import auth
    u = auth.create_user("plain@test.local", "abc12345")
    assert bool(u["onboarded"]) is True


# ---------------------------------------------------------------- 开放重定向
@pytest.mark.parametrize("evil", ["//evil.com", "https://evil.com",
                                  "\\evil.com", "", None])
def test_next_path_cannot_leave_the_site(evil):
    from app.api.auth import _safe_next
    assert _safe_next(evil) == "/"


def test_next_path_keeps_internal_paths():
    from app.api.auth import _safe_next
    assert _safe_next("/library?x=1") == "/library?x=1"


def test_ticket_stores_sanitized_next():
    c = _client()
    tid = c.post("/api/auth/oauth/demo/ticket",
                 json={"next_path": "//evil.com"}).json()["tid"]
    assert db.query("SELECT next_path FROM oauth_tickets WHERE id=?",
                    (tid,))[0]["next_path"] == "/"


# ---------------------------------------------------------------- 未开通通道
def test_start_on_unconfigured_provider_redirects_with_reason(monkeypatch):
    monkeypatch.setattr(oauth, "WECHAT_APP_ID", "")
    monkeypatch.setattr(oauth, "WECHAT_APP_SECRET", "")
    c = TestClient(app, follow_redirects=False)
    r = c.get("/api/auth/oauth/wechat/start?next=/library")
    assert r.status_code == 302
    # 经由中转页：授权页在 iframe 里，直接 302 到 /login 只会跳那个框
    outer, inner = _unbridge(r.headers["location"])
    assert path_of(outer) == "/login/done"
    assert inner.startswith("/login?oauth_error=")
    assert "WECHAT_APP_ID" in inner


def test_callback_navigates_through_bridge_so_top_window_follows(monkeypatch):
    """真实通道回调不能直接 302 到 /onboard。

    授权页是内嵌的，厂商回调也落在 iframe 里；若这里直接 302，跳的只是
    那个 iframe，顶层窗口停在登录页不动，用户会看到资料表单被塞进方框。
    """
    monkeypatch.setattr(oauth, "consume_state",
                        lambda state, provider: {"next_path": "/library"})
    monkeypatch.setattr(oauth, "exchange",
                        lambda provider, code: {"subject": "sub-bridge-1",
                                                "nickname": "王小明",
                                                "avatar": ""})
    c = TestClient(app, follow_redirects=False)
    r = c.get("/api/auth/oauth/wechat/callback?code=the-code&state=the-state")
    assert r.status_code == 302
    outer, inner = _unbridge(r.headers["location"])
    assert path_of(outer) == "/login/done"
    assert inner.startswith("/onboard?next=")
    # 会话在回调这一步就种下了：中转页只是一次跳转，不再发请求
    assert SESSION_COOKIE in "; ".join(r.headers.get_list("set-cookie"))


def test_bridge_escapes_the_target_so_query_stays_intact():
    """`/onboard?next=/library` 塞进 next 参数后必须原样还原。"""
    from app.api.auth import _bridge
    outer, inner = _unbridge(_bridge("/onboard?next=/library&x=1"))
    assert path_of(outer) == "/login/done"
    assert inner == "/onboard?next=/library&x=1"


def test_unknown_provider_is_404_and_leaves_no_ticket():
    c = TestClient(app, follow_redirects=False)
    assert c.get("/api/auth/oauth/weibo/start").status_code == 404
    assert db.query("SELECT COUNT(*) c FROM oauth_tickets")[0]["c"] == 0


# ---------------------------------------------------------------- 第三方账号管理
def test_bound_identity_is_listed_with_label_and_login_time():
    """设置页要能说清「绑的是哪个微信」，所以列表得带标签与最近使用时间。"""
    c = _client()
    _scan(c, "王五")

    d = c.get("/api/auth/identities").json()
    assert d["has_password"] is False
    assert len(d["identities"]) == 1
    it = d["identities"][0]
    assert it["provider"] == "demo"
    assert it["label"] == "演示通道"
    assert it["nickname"] == "王五"
    assert it["last_login_at"]


def test_unbinding_the_only_identity_without_password_is_refused():
    """扫码建号且没设密码时，解绑等于把账号锁死——必须 409。

    409 而不是 400：请求本身没毛病，只是当前状态不允许；前端据它给
    「先设置密码」的提示，而不是一句「参数错误」。
    """
    c = _client()
    _scan(c, "赵六")

    r = c.delete("/api/auth/identities/demo")
    assert r.status_code == 409
    assert "唯一的登录方式" in r.json()["detail"]
    # 拒绝之后绑定还在，账号仍能用
    assert len(c.get("/api/auth/identities").json()["identities"]) == 1


def test_set_password_works_for_scan_account_and_then_can_unbind():
    """扫码账号的「旧密码」是不存在的，设置密码不能要旧密码，之后才允许解绑。"""
    c = _client()
    _scan(c, "孙七")
    account = c.get("/api/auth/me").json()["user"]["account"]
    assert account.endswith("@demo.local")

    # 只填新密码也应当成功（has_password=False → 按「设置」处理）
    r = c.patch("/api/auth/password",
                json={"new_password": "Abc12345"})
    assert r.status_code == 200, r.text
    assert r.json()["was_set"] is True
    assert c.get("/api/auth/me").json()["user"]["has_password"] is True

    # 能用「账号 + 新密码」登录：这是解绑之后唯一的进站方式
    fresh = _client()
    assert fresh.post("/api/auth/login",
                      json={"account": account, "password": "Abc12345"}
                      ).status_code == 200

    # 有密码了，解绑放行
    assert c.delete("/api/auth/identities/demo").status_code == 200
    assert c.get("/api/auth/identities").json()["identities"] == []
    # 解绑不删账号，会话照旧可用
    assert c.get("/api/auth/me").status_code == 200


def test_change_password_still_requires_the_old_one_when_there_is_one():
    """已经设过密码的账号不能靠「省略旧密码」绕过校验。"""
    c = _client()
    _scan(c, "周八")
    assert c.patch("/api/auth/password",
                   json={"new_password": "Abc12345"}).status_code == 200

    r = c.patch("/api/auth/password", json={"new_password": "Zzz99999"})
    assert r.status_code == 400
    assert "原密码" in r.json()["detail"]
    assert c.patch("/api/auth/password",
                   json={"old_password": "Abc12345", "new_password": "Zzz99999"}
                   ).status_code == 200


def test_unbind_unknown_or_unbound_provider_is_404():
    c = _client()
    _scan(c, "吴九")
    assert c.delete("/api/auth/identities/weibo").status_code == 404
    assert c.delete("/api/auth/identities/wechat").status_code == 404


# ---------------------------------------------------------------- 拒绝登录
def test_deny_from_pending_and_poll_reports_denied():
    """「不是我」要有明确动作：拒绝后 PC 端轮询拿到 denied 并停止等待。"""
    c = _client()
    t = c.post("/api/auth/oauth/demo/ticket", json={}).json()
    assert c.post("/api/auth/oauth/demo/deny",
                  json={"tid": t["tid"]}).json()["ok"] is True
    poll = c.get(f"/api/auth/oauth/demo/poll?tid={t['tid']}&claim={t['claim']}").json()
    assert poll["status"] == "denied"


def test_denied_ticket_cannot_become_confirmed_or_claimed():
    """拒绝是终态：之后确认要 410，也不会有任何会话被种下。"""
    c = _client()
    t = c.post("/api/auth/oauth/demo/ticket", json={}).json()
    c.post("/api/auth/oauth/demo/deny", json={"tid": t["tid"]})

    r = c.post("/api/auth/oauth/demo/confirm", json={"tid": t["tid"]})
    assert r.status_code == 410
    poll = c.get(f"/api/auth/oauth/demo/poll?tid={t['tid']}&claim={t['claim']}").json()
    assert poll["status"] == "denied"


def test_deny_after_confirm_is_410_not_404():
    """确认和拒绝是对称出口：先确认后拒绝不是「票不存在」，要说清已经确认过。"""
    c = _client()
    t = c.post("/api/auth/oauth/demo/ticket", json={}).json()
    c.get(f"/api/auth/oauth/demo/peek/{t['tid']}")  # 种设备 cookie
    assert c.post("/api/auth/oauth/demo/confirm",
                  json={"tid": t["tid"]}).status_code == 200
    r = c.post("/api/auth/oauth/demo/deny", json={"tid": t["tid"]})
    assert r.status_code == 410
    assert "确认过" in r.json()["detail"]


def test_deny_unknown_ticket_is_404():
    c = _client()
    assert c.post("/api/auth/oauth/demo/deny",
                  json={"tid": "does-not-exist"}).status_code == 404


# ---------------------------------------------------------------- 先亮身份
def test_peek_first_visit_plants_device_cookie_and_reports_new_account():
    """首次打开确认页：种设备 cookie，亮「将创建新账号」。

    peek 时就种 cookie 是刻意的：这样「亮出来的身份」和稍后 confirm
    签发的 subject 一定来自同一颗种子，不会出现「看到的和登进去的
    不是同一个账号」。
    """
    c = _client()
    t = c.post("/api/auth/oauth/demo/ticket", json={}).json()
    out = c.get(f"/api/auth/oauth/demo/peek/{t['tid']}").json()
    assert out["identity"] == {"known": False, "display_name": ""}
    assert c.cookies.get(oauth_demo.DEVICE_COOKIE), "peek 没种设备 cookie"

    # 同一个浏览器接着确认 → 再开一张票 peek，亮的就是刚建的身份
    assert c.post("/api/auth/oauth/demo/confirm",
                  json={"tid": t["tid"], "nickname": "王五"}).status_code == 200
    c.get(f"/api/auth/oauth/demo/poll?tid={t['tid']}&claim={t['claim']}")
    t2 = c.post("/api/auth/oauth/demo/ticket", json={}).json()
    ident = c.get(f"/api/auth/oauth/demo/peek/{t2['tid']}").json()["identity"]
    assert ident["known"] is True
    assert ident["display_name"] == "王五"


def test_peek_identity_follows_device_cookie_not_ticket():
    """同一张票，谁 peek 就亮谁的身份——只拍到二维码的人看不到出码人的账号。

    身份查询只认调用方自己的设备 cookie 派生的 subject。若按票据查，
    拿到二维码照片的攻击者就能探测「这台电脑的主人是谁」，亮身份
    反而变成泄密口。
    """
    owner = _client()      # 出码人：之前扫码建过号
    _scan(owner, "李老师")
    stranger = _client()   # 只拿到二维码的人：自己的设备没绑定过
    t = owner.post("/api/auth/oauth/demo/ticket", json={}).json()
    got_owner = owner.get(
        f"/api/auth/oauth/demo/peek/{t['tid']}").json()["identity"]
    got_stranger = stranger.get(
        f"/api/auth/oauth/demo/peek/{t['tid']}").json()["identity"]
    assert got_owner == {"known": True, "display_name": "李老师"}
    assert got_stranger == {"known": False, "display_name": ""}


def test_display_name_cannot_be_cleared_to_empty():
    """空串昵称会让顶栏退回显示账号名（一串邮箱），像系统坏了，必须 400。"""
    c = _client()
    _scan(c, "郑十")
    r = c.patch("/api/auth/profile", json={"display_name": "   "})
    assert r.status_code == 400
    assert "昵称不能为空" in r.json()["detail"]
    # 拒绝之后原昵称原封不动
    assert c.get("/api/auth/me").json()["user"]["display_name"] == "郑十"
