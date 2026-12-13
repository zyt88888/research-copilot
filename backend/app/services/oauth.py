"""扫码登录：微信开放平台 / QQ 互联的 OAuth2 授权码流程。

协议几乎同构，两家都走这三步：

    1. 浏览器 302 到对方授权页；对方页面上的二维码由**对方**签发，
       本站拿不到内容，所以前端只能把它嵌进 iframe，不能自己画一个码。
    2. 用户在手机上确认，对方带 `code` 回到本站回调。
    3. 本站用 `code` 换 `access_token`，再用 token 换 `openid` 与昵称。

三条不能省的实现要求：

**就绪判定必须与真实依赖一致。** 只判 AppID 非空是不够的：缺 AppSecret
一样能拼出授权页，用户扫完、授权完，回来换 token 时才 400，而且报的是
微信的俄语式错误码。这里和 `services/sms.py` 用同一套口径——`status()`
返回 `missing` 列表，未配齐时前端直接不给入口。

**state 必须一次性。** 授权页 URL 里的 `state` 是我们自己发的票据 id；
回调时先把它从库里取出来作废，再换 token。不这么做，攻击者可以拿自己的
code 构造一个回调链接诱导别人点开——受害者浏览器就被写入了攻击者的会话
（登录 CSRF）。

**code 与 access_token 一律不进日志。** 它们在有效期内等价于密码。
"""
from __future__ import annotations

import json
import logging
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from .. import db
from ..settings import (FRONTEND_ORIGIN, OAUTH_REDIRECT_BASE, QQ_APP_ID,
                        QQ_APP_KEY, WECHAT_APP_ID, WECHAT_APP_SECRET)

log = logging.getLogger("oauth")

HTTP_TIMEOUT = 10

# 厂商名与展示名。`demo` 不是厂商，是本项目自签的演示通道（见 oauth_demo.py），
# 放在同一张表里是为了让「票据 → 会话」只有一条代码路径。
PROVIDERS = ("wechat", "qq", "demo")
PROVIDER_LABELS = {"wechat": "微信", "qq": "QQ", "demo": "演示通道"}


class OAuthError(Exception):
    """携带对外可展示的文案与 HTTP 状态；不透传厂商原始错误码给前端。"""

    def __init__(self, message: str, status: int = 400, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(
        timespec="seconds")


# ---------------------------------------------------------------- 就绪判定
def _wechat_missing() -> list[str]:
    missing = []
    if not WECHAT_APP_ID:
        missing.append("WECHAT_APP_ID（微信开放平台 · 网站应用 AppID）")
    if not WECHAT_APP_SECRET:
        missing.append("WECHAT_APP_SECRET（同一应用的 AppSecret）")
    return missing


def _qq_missing() -> list[str]:
    missing = []
    if not QQ_APP_ID:
        missing.append("QQ_APP_ID（QQ 互联 · 网站应用 APP ID）")
    if not QQ_APP_KEY:
        missing.append("QQ_APP_KEY（同一应用的 APP Key）")
    return missing


def _missing(provider: str) -> list[str]:
    if provider == "wechat":
        return _wechat_missing()
    if provider == "qq":
        return _qq_missing()
    if provider == "demo":
        # 演示通道只需开关，不看第三方凭据；开关在 oauth_demo 里判
        return []
    raise OAuthError(f"未知的登录通道：{provider}", 404, "UNKNOWN_PROVIDER")


def redirect_base() -> str:
    """回调地址的前缀。

    必须显式配置或用 FRONTEND_ORIGIN：微信/QQ 都要求 redirect_uri 与备案域名
    完全一致，从请求 Host 推导会被 Host 头污染，也会在反代后面推成容器内地址。
    """
    return (OAUTH_REDIRECT_BASE or FRONTEND_ORIGIN).rstrip("/")


def redirect_uri(provider: str) -> str:
    return f"{redirect_base()}/api/auth/oauth/{provider}/callback"


def status(provider: str) -> dict:
    """单一通道的就绪状态。前端据此决定「渲染授权页 / 显示缺什么」。"""
    if provider not in PROVIDERS:
        raise OAuthError(f"未知的登录通道：{provider}", 404, "UNKNOWN_PROVIDER")
    if provider == "demo":
        from . import oauth_demo
        st = oauth_demo.status()
        return {"provider": provider, "label": PROVIDER_LABELS[provider],
                "kind": "demo", **st}
    missing = _missing(provider)
    return {
        "provider": provider,
        "label": PROVIDER_LABELS[provider],
        "kind": "oauth",
        "ready": not missing,
        "missing": missing,
        # 授权页 URL 只在就绪时给出。前端拿它去 iframe；未就绪时给 null，
        # 避免出现「能加载出一个报错的官方页面」这种半死状态。
        "authorize_url": None,
        "doc": ("https://developers.weixin.qq.com/doc/oplatform/Website_App/"
                "Wechat_Login/Wechat_Login.html" if provider == "wechat"
                else "https://wiki.connect.qq.com/"),
    }


def all_status() -> dict:
    return {p: status(p) for p in PROVIDERS}


# ---------------------------------------------------------------- 票据与 state
def new_ticket(provider: str, next_path: str, ttl: int) -> dict:
    """开一张登录票据。`id` 同时充当 OAuth 的 state。

    放在同一张表里而不是两张：微信/QQ 的 state 与演示通道的 tid 生命周期
    完全一致（发出去 → 最多 ttl 秒内被确认一次 → 作废），合并后只有一条
    状态机，不会出现「一边清了一边没清」。
    """
    tid = secrets.token_urlsafe(24)
    db.execute(
        "INSERT INTO oauth_tickets (id,provider,status,next_path,created_at,expires_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, provider, "pending", next_path or "/", _now(), _after(ttl)))
    row = db.query("SELECT * FROM oauth_tickets WHERE id=?", (tid,))
    return dict(row[0]) if row else {}


def get_ticket(tid: str) -> dict | None:
    rows = db.query("SELECT * FROM oauth_tickets WHERE id=?", (tid,))
    return dict(rows[0]) if rows else None


def consume_state(state: str, provider: str) -> dict:
    """取出并作废 state。过期、通道不符、已用过，一律拒绝。

    调用点必须在换 token **之前**：先作废再花一次网络往返，重复点击
    浏览器的「刷新」也不会让同一个 code 被换两次。
    """
    if not state:
        raise OAuthError("缺少 state，请重新扫码", 400, "STATE_MISSING")
    ticket = get_ticket(state)
    if not ticket:
        raise OAuthError("登录请求已失效，请重新扫码", 400, "STATE_UNKNOWN")
    if ticket["provider"] != provider:
        raise OAuthError("登录请求与通道不匹配，请重新扫码", 400, "STATE_MISMATCH")
    if ticket["status"] != "pending":
        raise OAuthError("登录请求已被使用，请重新扫码", 400, "STATE_USED")
    # expires_at 是 UTC ISO 字符串，字典序即时间序
    if ticket["expires_at"] <= _now():
        db.execute("DELETE FROM oauth_tickets WHERE id=?", (state,))
        raise OAuthError("登录请求已过期，请重新扫码", 400, "STATE_EXPIRED")
    db.execute("DELETE FROM oauth_tickets WHERE id=?", (state,))
    return ticket


def sweep(ttl_grace: int = 3600) -> int:
    """清理过期票据。调用方是后台定时任务，失败不影响请求。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=ttl_grace)).isoformat(
        timespec="seconds")
    rows = db.query("SELECT id FROM oauth_tickets WHERE expires_at < ?", (cutoff,))
    for r in rows:
        db.execute("DELETE FROM oauth_tickets WHERE id=?", (r["id"],))
    return len(rows)


# ---------------------------------------------------------------- HTTP
def _get_json(url: str, what: str) -> dict:
    """GET 一个 JSON 接口。厂商的错误体五花八门，统一收敛成 OAuthError。

    微信成功与失败都回 200，靠 `errcode` 区分，所以不能只看 HTTP 状态码。
    """
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise OAuthError(f"{what}失败（HTTP {exc.code}），请稍后重试", 502,
                         "UPSTREAM_HTTP") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise OAuthError(f"{what}超时或网络不可达，请稍后重试", 502,
                         "UPSTREAM_UNREACHABLE") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        # QQ 的旧接口在不带 fmt=json 时回 querystring；这里只在带 fmt 的情况
        # 调用，收到非 JSON 说明网关被替换或拦截了，不能当成登录成功。
        raise OAuthError(f"{what}返回了非 JSON 响应", 502, "UPSTREAM_BAD_BODY") from exc
    if isinstance(data, dict) and data.get("errcode"):
        # 40163 = code 已被使用；40029 = 非法 code
        msg = data.get("errmsg") or "未知错误"
        code = str(data.get("errcode"))
        if code in ("40163", "40029"):
            raise OAuthError("授权码已失效，请重新扫码", 400, "CODE_INVALID")
        raise OAuthError(f"{what}失败：{msg}（{code}）", 502, "UPSTREAM_ERROR")
    if isinstance(data, dict) and data.get("ret") not in (None, 0):
        raise OAuthError(f"{what}失败：{data.get('msg') or '未知错误'}", 502,
                         "UPSTREAM_ERROR")
    return data


# ---------------------------------------------------------------- 微信
def wechat_authorize_url(state: str) -> str:
    """网站应用扫码登录的官方入口，页面自带二维码。"""
    params = {
        "appid": WECHAT_APP_ID,
        "redirect_uri": redirect_uri("wechat"),
        "response_type": "code",
        "scope": "snsapi_login",
        "state": state,
    }
    return ("https://open.weixin.qq.com/connect/qrconnect?"
            + urllib.parse.urlencode(params) + "#wechat_redirect")


def _wechat_exchange(code: str) -> dict:
    token_url = ("https://api.weixin.qq.com/sns/oauth2/access_token?"
                 + urllib.parse.urlencode({
                     "appid": WECHAT_APP_ID,
                     "secret": WECHAT_APP_SECRET,
                     "code": code,
                     "grant_type": "authorization_code",
                 }))
    tok = _get_json(token_url, "微信换取令牌")
    access_token = tok.get("access_token")
    openid = tok.get("openid")
    if not access_token or not openid:
        raise OAuthError("微信未返回 openid，无法完成登录", 502, "UPSTREAM_BAD_BODY")
    info = {}
    try:
        info_url = ("https://api.weixin.qq.com/sns/userinfo?"
                    + urllib.parse.urlencode({
                        "access_token": access_token, "openid": openid,
                        "lang": "zh_CN"}))
        info = _get_json(info_url, "微信获取用户信息")
    except OAuthError as exc:
        # 昵称头像拿不到不该阻断登录——身份（openid）已经拿到了。
        # 2021 年后微信对部分场景的昵称做了脱敏，这里按「尽力而为」处理。
        log.warning("微信 userinfo 获取失败，降级只用 openid：%s", exc.message)
    return {
        "subject": openid,
        "union_id": info.get("unionid") or tok.get("unionid") or "",
        "nickname": (info.get("nickname") or "").strip()[:40],
        "avatar": (info.get("headimgurl") or "").strip(),
    }


# ---------------------------------------------------------------- QQ
def qq_authorize_url(state: str) -> str:
    """QQ 互联的 PC 扫码入口（which=Login&display=pc 才会渲染二维码）。"""
    params = {
        "which": "Login",
        "display": "pc",
        "response_type": "code",
        "client_id": QQ_APP_ID,
        "redirect_uri": redirect_uri("qq"),
        "state": state,
        "scope": "get_user_info",
    }
    return "https://graph.qq.com/oauth2.0/show?" + urllib.parse.urlencode(params)


def _qq_exchange(code: str) -> dict:
    token_url = ("https://graph.qq.com/oauth2.0/token?"
                 + urllib.parse.urlencode({
                     "grant_type": "authorization_code",
                     "client_id": QQ_APP_ID,
                     "client_secret": QQ_APP_KEY,
                     "code": code,
                     "redirect_uri": redirect_uri("qq"),
                     "fmt": "json",
                 }))
    tok = _get_json(token_url, "QQ 换取令牌")
    access_token = tok.get("access_token")
    if not access_token:
        raise OAuthError("QQ 未返回 access_token，无法完成登录", 502,
                         "UPSTREAM_BAD_BODY")
    me_url = ("https://graph.qq.com/oauth2.0/me?"
              + urllib.parse.urlencode({"access_token": access_token, "fmt": "json"}))
    me = _get_json(me_url, "QQ 获取 openid")
    openid = me.get("openid")
    if not openid:
        raise OAuthError("QQ 未返回 openid，无法完成登录", 502, "UPSTREAM_BAD_BODY")
    info = {}
    try:
        info_url = ("https://graph.qq.com/user/get_user_info?"
                    + urllib.parse.urlencode({
                        "access_token": access_token,
                        "oauth_consumer_key": QQ_APP_ID,
                        "openid": openid,
                        "fmt": "json",
                    }))
        info = _get_json(info_url, "QQ 获取用户信息")
    except OAuthError as exc:
        log.warning("QQ userinfo 获取失败，降级只用 openid：%s", exc.message)
    avatar = (info.get("figureurl_qq_2") or info.get("figureurl_qq_1")
              or info.get("figureurl_2") or "").strip()
    return {
        "subject": openid,
        "union_id": (me.get("unionid") or info.get("unionid") or ""),
        "nickname": (info.get("nickname") or "").strip()[:40],
        "avatar": avatar,
    }


# ---------------------------------------------------------------- 统一入口
def authorize_url(provider: str, state: str) -> str:
    """就绪时返回授权页 URL；未就绪抛 400 而不是返回一个会 404 的地址。"""
    missing = _missing(provider)
    if missing:
        raise OAuthError(
            f"{PROVIDER_LABELS.get(provider, provider)}登录通道未开通，缺少："
            + "、".join(missing), 400, "CHANNEL_NOT_CONFIGURED")
    if provider == "wechat":
        return wechat_authorize_url(state)
    if provider == "qq":
        return qq_authorize_url(state)
    raise OAuthError(f"{provider} 不需要授权页", 400, "NO_AUTHORIZE_PAGE")


def exchange(provider: str, code: str) -> dict:
    """用授权码换身份。返回 {subject, union_id, nickname, avatar}。"""
    if not code:
        raise OAuthError("缺少授权码", 400, "CODE_MISSING")
    missing = _missing(provider)
    if missing:
        # 回调进来才发现没配，说明有人手工拼了这个地址；按不可用处理，
        # 不要用空 appid 去请求厂商接口（会得到一个莫名其妙的错误码）。
        raise OAuthError(
            f"{PROVIDER_LABELS.get(provider, provider)}登录通道未开通", 400,
            "CHANNEL_NOT_CONFIGURED")
    if provider == "wechat":
        return _wechat_exchange(code)
    if provider == "qq":
        return _qq_exchange(code)
    raise OAuthError(f"{provider} 不走授权码流程", 400, "BAD_PROVIDER")
