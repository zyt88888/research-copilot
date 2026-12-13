"""账号接口：注册 / 登录 / 游客 / 会话 / 密码。

安全口径（提示词 4.2 / 4.4 / 4.6）：
- 密码只以 argon2id 哈希落库，任何响应都不回传 hash；
- 会话值只放 httpOnly cookie，DB 只存 sha256(token)；
- 登录失败提示统一为「账号或密码错误」，不区分账号不存在（防撞库探测）；
- 验证码发送与校验全走 services/verify.py，手机通道未配置时明确 400。
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import auth, db
from ..deps import client_ip, get_current_user, optional_user
from ..services import oauth, oauth_demo, purge, ratelimit, verify
from ..settings import (COOKIE_SECURE, GUEST_PER_IP_HOUR, GUEST_TTL_HOURS,
                        OAUTH_STATE_TTL, SESSION_COOKIE, SESSION_TTL_DAYS)

log = logging.getLogger("auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 登录限流：连续 6 次失败锁 15 分钟（提示词 4.11 第 9 条）
MAX_FAILURES = 6
LOCK_MINUTES = 15


class SendBody(BaseModel):
    account: str
    purpose: str = "register"


class RegisterBody(BaseModel):
    account: str
    code: str
    password: str
    role: str = "other"
    display_name: str = ""
    phone: str | None = None


class LoginBody(BaseModel):
    account: str
    password: str
    remember: bool = True


class PasswordBody(BaseModel):
    # 扫码建号/游客没有可用密码，此时不需要旧密码（那是「设置」而不是「修改」）。
    old_password: str = ""
    new_password: str


class ResetBody(BaseModel):
    account: str
    code: str
    new_password: str


class ProfileBody(BaseModel):
    display_name: str | None = None
    role: str | None = None
    institution: str | None = None
    department: str | None = None
    research_field: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _after(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat(timespec="seconds")


def _set_session(response: Response, user_id: str, request: Request,
                 remember: bool = True) -> None:
    token = auth.create_session(user_id, request.headers.get("user-agent"),
                                client_ip(request))
    max_age = SESSION_TTL_DAYS * 86400 if remember else None
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, httponly=True,
        samesite="lax", secure=COOKIE_SECURE, path="/")


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


# ---------------------------------------------------------------- 限流
def _attempt_keys(account: str, ip: str) -> list[str]:
    keys = [f"acct:{account}"]
    if ip:
        keys.append(f"ip:{ip}")
    return keys


def _locked_until(keys: list[str]) -> str | None:
    for key in keys:
        rows = db.query("SELECT locked_until FROM login_attempts WHERE key=?", (key,))
        if rows and rows[0]["locked_until"] and not auth.is_past(rows[0]["locked_until"]):
            return rows[0]["locked_until"]
    return None


def _bump_failure(keys: list[str]) -> None:
    for key in keys:
        rows = db.query("SELECT failures FROM login_attempts WHERE key=?", (key,))
        failures = (int(rows[0]["failures"]) if rows else 0) + 1
        locked = _after(minutes=LOCK_MINUTES) if failures >= MAX_FAILURES else None
        db.execute(
            "INSERT INTO login_attempts (key,failures,locked_until) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET failures=excluded.failures, "
            "locked_until=excluded.locked_until", (key, failures, locked))


def _clear_failures(keys: list[str]) -> None:
    for key in keys:
        db.execute("DELETE FROM login_attempts WHERE key=?", (key,))


# ---------------------------------------------------------------- 基础信息
@router.get("/channels")
def get_channels():
    """通道就绪矩阵，前端据此决定「哪个入口能点」。

    邮箱/短信两项决定验证码能不能发；`oauth` 三项决定扫码区渲染什么：
    就绪的渲染授权页或二维码，未就绪的显示缺哪一项配置。历史上这里是
    `{email, sms}` 两个布尔，扫码登录加进来后仍然保持「一个通道一句话，
    不猜、不假装」的口径。
    """
    out = verify.channels()
    out["oauth"] = oauth.all_status()
    return out


# 这里曾有 `GET /api/auth/check-account`，注册前查重、免鉴权、无限流。
# 它是本项目最矛盾的一处：登录接口专门用「账号不存在也走一遍 argon2」防枚举
# （见 login()），而它把同一个事实用一个 GET 直接送出去——实测
# `victim@example.com → available:false`、随便编一个 → `available:true`。
# 现在删除：已注册的邮箱在 `verify/send` 阶段会收到一封「该邮箱已注册」的
# 提示信（mailer.send_notice），只有邮箱主人看得到，攻击者拿不到任何信息。


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    """当前用户。游客额外带一条 notice。

    为什么 notice 要放这里而不是只放在 /guest 的响应里：游客登录后只要刷新
    页面，登录时那份响应就没了，顶部提示条会凭空消失。文案必须由后端给
    （提示词 4.6 要求前端不要硬编码保留时长），所以让 /me 每次都带上。
    """
    out: dict = {"user": auth.public_user(user)}
    if int(user.get("is_guest") or 0):
        out["notice"] = f"游客模式 · 数据仅保留 {GUEST_TTL_HOURS} 小时，退出即清除"
    return out


# ---------------------------------------------------------------- 扫码登录
# 出票/拒绝共享一个限流桶。登录页挂载即自动出票，正常访客每打开一次页面
# 就烧一张，所以值要放宽到能覆盖「一个出口 IP 后面一屋子人」的真实场景；
# 票据 180s TTL 兜底，同一 IP 同时存活的票有界。测试一次全量回归约烧
# 45 张（多数来自各用例打开 /login 的自动出票），也在这条约束之内。
TICKET_RATE = 120


class DemoTicketBody(BaseModel):
    next_path: str = "/"


class DemoConfirmBody(BaseModel):
    tid: str
    nickname: str = ""


class DemoDenyBody(BaseModel):
    tid: str


def _safe_next(path: str) -> str:
    """只接受站内路径。

    `next` 会被直接放进 302 的 Location，`//evil.com` 是协议相对 URL，
    浏览器会跳到外站——这是最典型的一处开放重定向。只认「单个 / 开头」，
    和登录页 `page.tsx` 里的校验保持同一条口径。
    """
    p = (path or "/").strip()
    if not p.startswith("/") or p.startswith("//"):
        return "/"
    return p[:200]


def _bridge(target: str) -> str:
    """把「登录之后去哪」交给前端中转页 `/login/done`。

    微信 / QQ 的二维码只能由厂商渲染，所以整个授权页是内嵌在 iframe 里的，
    厂商回调也落在**同一个 iframe** 上。这里如果直接 302 到 `/onboard`，
    跳的只是那个 iframe，顶层窗口不动——用户会看到资料页被塞进一个方框。

    所以回调统一改跳中转页：它在 iframe 里就 postMessage 通知父窗口整页
    跳转，不在 iframe 里（用户在新窗口打开）就自己 replace 过去。
    """
    return f"/login/done?next={quote(target, safe='')}"


def _oauth_fail(message: str) -> RedirectResponse:
    """错误回登录页，交给登录页的提示条展示。

    不用 JSON：这两个地址是浏览器直接跳转进来的（微信/QQ 的回调），
    返回 JSON 会让用户停在白底黑字的 {"detail": ...} 上。
    同样要过中转页——否则错误提示只会显示在 iframe 里。
    """
    return RedirectResponse(_bridge(f"/login?oauth_error={quote(message)}"),
                            status_code=302)


def _link_identity(provider: str, ident: dict, request: Request
                   ) -> tuple[dict, bool]:
    """把第三方身份换成账号。返回 (user, 是否新建)。

    分支只有三条，但每条都被真实场景逼出来过：

    - **已绑定**：直接登那个账号，并把昵称/头像的变化同步过去。
      微信昵称是可改的，不同步的话头像会永远停在第一次扫码那天。
    - **绑定还在、账号没了**：这是删库留了尾巴。把脏绑定清掉、按新身份
      重建，比抛 500 让人卡死在一个永远登不进去的 openid 上要好。
    - **没绑定**：建一个 `onboarded=False` 的账号。这是「扫码之后还要填
      身份信息」的落点——第三方只证明「这个微信是谁」，不知道他是哪个
      学校的研究生。
    """
    subject = ident["subject"]
    nickname = (ident.get("nickname") or "").strip()[:40]
    avatar = (ident.get("avatar") or "").strip()[:500]
    union_id = ident.get("union_id") or ""

    rows = db.query(
        "SELECT * FROM oauth_identities WHERE provider=? AND subject=?",
        (provider, subject))
    if rows:
        link = dict(rows[0])
        user = auth.get_user(link["user_id"])
        if not user:
            db.execute("DELETE FROM oauth_identities WHERE id=?", (link["id"],))
        elif not int(user.get("is_active") or 0):
            raise oauth.OAuthError("该账号已被停用，请联系管理员", 403, "USER_INACTIVE")
        else:
            auth.touch_login(user["id"])
            db.execute(
                "UPDATE oauth_identities SET last_login_at=?, nickname=?, avatar=? "
                "WHERE id=?",
                (_now(), nickname or link.get("nickname") or "",
                 avatar or link.get("avatar") or "", link["id"]))
            # 只补空、不覆盖用户自己改过的昵称：资料页填的名字优先级更高。
            # `LIKE '微信用户%'` 是为了认出「上次扫码自动起的占位名」——
            # 那种名字本来就是从昵称抄的，昵称变了应当跟着变。
            if avatar:
                db.execute("UPDATE users SET avatar=? WHERE id=?",
                           (avatar, user["id"]))
            if nickname:
                placeholder = f"{oauth.PROVIDER_LABELS.get(provider, provider)}用户"
                db.execute(
                    "UPDATE users SET display_name=? WHERE id=? AND "
                    "(display_name='' OR display_name=?)",
                    (nickname, user["id"], placeholder))
            return auth.get_user(user["id"]) or user, False

    label = oauth.PROVIDER_LABELS.get(provider, provider)
    # 账号用 subject 的哈希而不是原文：openid 可能带 `-` `_`，直接当账号名
    # 会把「归一化账号」的边界搞乱；哈希固定 16 位且天然唯一。
    digest = hashlib.sha256(subject.encode()).hexdigest()[:16]
    account = f"{provider}_{digest}@{provider}.local"
    created = False
    got = db.query("SELECT * FROM users WHERE account=?", (account,))
    if got:
        user = dict(got[0])
    else:
        user = auth.create_user(
            account, None, role="other",
            display_name=nickname or f"{label}用户",
            onboarded=False, avatar=avatar)
        created = True
    # 并发首扫时两个请求都会走到这里，靠 (provider,subject) 唯一约束让
    # 后到的那个插入失败——此时绑定已经由先到的建好，读回来即可。
    try:
        db.execute(
            "INSERT INTO oauth_identities (id,provider,subject,user_id,nickname,"
            "avatar,union_id,created_at,last_login_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (secrets.token_hex(12), provider, subject, user["id"], nickname,
             avatar, union_id, _now(), _now()))
    except Exception as exc:
        if not ("unique" in str(exc).lower() or "duplicate" in str(exc).lower()):
            raise
    auth.touch_login(user["id"])
    return auth.get_user(user["id"]) or user, created


def _after_login_target(user: dict, next_path: str) -> str:
    """登录成功后去哪：资料没补完一律先去 /onboard。"""
    if not bool(user.get("onboarded")):
        return f"/onboard?next={next_path}"
    return next_path


@router.get("/oauth/{provider}/start")
def oauth_start(provider: str, request: Request, next: str = "/"):
    """发起扫码：开票据 → 302 到厂商授权页。

    票据 id 同时是 OAuth 的 `state`。前端把整个地址塞进 iframe，用户在
    手机上确认后，厂商会带 code 与 state 回到 callback。
    """
    if provider not in ("wechat", "qq"):
        # 先挡未知通道再开票据：否则会在 oauth_tickets 里留下一行永远
        # 不会被消费的 provider='weibo' 垃圾数据，等 sweep 来清。
        raise HTTPException(status_code=404,
                            detail=f"未知的登录通道：{provider}")
    ok, retry = ratelimit.hit(f"oauthstart:{client_ip(request)}", 60, 3600)
    if not ok:
        raise HTTPException(status_code=429,
                            detail=f"操作过于频繁，请 {retry} 秒后再试")
    target = _safe_next(next)
    try:
        ticket = oauth.new_ticket(provider, target, OAUTH_STATE_TTL)
        return RedirectResponse(
            oauth.authorize_url(provider, ticket["id"]), status_code=302)
    except oauth.OAuthError as exc:
        return _oauth_fail(exc.message)


@router.get("/oauth/{provider}/callback")
def oauth_callback(provider: str, request: Request, code: str = "",
                   state: str = ""):
    """厂商回调：作废 state → 换身份 → 建会话 → 302。

    顺序不能调：先作废 state 再换 token。反过来的话，同一个回调链接被
    刷新两次就会换两次 token，第二次必然拿到「授权码已失效」——用户看到
    的是「明明扫成功了却报错」。
    """
    if provider not in ("wechat", "qq"):
        return _oauth_fail(f"未知的登录通道：{provider}")
    try:
        ticket = oauth.consume_state(state, provider)
        ident = oauth.exchange(provider, code)
        user, _created = _link_identity(provider, ident, request)
    except oauth.OAuthError as exc:
        log.warning("扫码登录失败 provider=%s code=%s msg=%s",
                    provider, exc.code, exc.message)
        return _oauth_fail(exc.message)

    target = _after_login_target(user, _safe_next(ticket.get("next_path") or "/"))
    # 不直接 302 到 target：授权页在 iframe 里，只跳 iframe 顶层窗口不动，
    # 必须经中转页由父窗口完成整页跳转（详见 _bridge 的注释）。
    resp = RedirectResponse(_bridge(target), status_code=302)
    _set_session(resp, user["id"], request)
    return resp


@router.post("/oauth/demo/ticket")
def demo_ticket(body: DemoTicketBody, request: Request,
                response: Response):
    """PC 出码。返回 tid 与扫码路径，前端据此渲染二维码并开始轮询。

    限流值取 120/小时/IP：登录页挂载即自动出票（扫码是默认页签），正常
    访客每打开一次页面就烧一张。一间教室 / 一个办公室共享出口 IP 时，
    40/小时会把第 41 个访客锁在登录页外——限流该防的是恶意刷票，不是
    正常访问。票据 180 秒过期并被 sweep 清走，同一 IP 同时存活的票
    最多约 6 张，DB 压力有界。
    """
    ok, retry = ratelimit.hit(f"oauthticket:{client_ip(request)}", TICKET_RATE, 3600)
    if not ok:
        raise HTTPException(status_code=429,
                            detail=f"生成二维码过于频繁，请 {retry} 秒后再试")
    try:
        return oauth_demo.new_ticket(_safe_next(body.next_path))
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("/oauth/demo/peek/{tid}")
def demo_peek(tid: str, request: Request, response: Response):
    """手机端打开确认页时读票据。

    除票据信息外，按**调用方设备 cookie** 解析出「确认后将进入的身份」
    一并返回——确认页先亮身份再放行，用户看清「这台手机会以谁的身份
    登录」再点确认。首次访问时顺手把设备 cookie 种下，保证 peek 看到的
    身份和稍后 confirm 签发的一致。
    """
    try:
        out = oauth_demo.peek(tid)
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    subject = oauth_demo.device_subject(request, response)
    out["identity"] = oauth_demo.device_identity(subject)
    return out


@router.post("/oauth/demo/confirm")
def demo_confirm(body: DemoConfirmBody, request: Request, response: Response):
    """手机端确认。

    身份按设备签发：第一次打开确认页时种一个长期 cookie，subject 由它派生。
    同一台手机再扫一次还是同一个账号——这是 openid 的语义。没有这个约束，
    每次扫码都会造一个新用户，等于把「建号」做成了无限入口。
    """
    subject = oauth_demo.device_subject(request, response)
    try:
        oauth_demo.confirm(body.tid, subject, body.nickname)
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    return {"ok": True}


@router.post("/oauth/demo/deny")
def demo_deny(body: DemoDenyBody, request: Request):
    """手机端拒绝登录——「不是我」从提示语变成一个明确动作。

    无需鉴权：手机此刻还没登录，这正是扫码流程的起点。任何人都可以拒掉
    一张 pending 票，但拒绝只会阻止登录，不会造成任何损失——出码人看到
    「已拒绝」后重新生成一张即可。与出码同一限流桶，防刷。
    """
    ok, retry = ratelimit.hit(f"oauthticket:{client_ip(request)}", TICKET_RATE, 3600)
    if not ok:
        raise HTTPException(status_code=429,
                            detail=f"操作过于频繁，请 {retry} 秒后再试")
    try:
        oauth_demo.deny(body.tid)
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    return {"ok": True}


@router.get("/oauth/demo/poll")
def demo_poll(tid: str, request: Request, response: Response, claim: str = ""):
    """PC 端轮询。手机确认后这里把票据取走并种会话。

    取走用条件更新 + 领取密钥：两个标签页同时轮询只有一个能拿到会话；
    而拿着 tid 但不是当初出码的那个浏览器（比如看到了二维码的人），
    因为给不出 `claim`，也拿不到会话——否则受害者会被登进对方的账号。

    没拿到的那一方会看到 `claimed_elsewhere`，前端提示「已在另一处完成」，
    而不是两个页面都静默跳走。
    """
    try:
        st = oauth_demo.poll(tid)
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    if st["status"] != "confirmed":
        return st

    claimed = oauth_demo.claim(tid, claim)
    if not claimed:
        return {"status": "claimed_elsewhere"}
    try:
        user, created = _link_identity(
            "demo",
            {"subject": claimed["subject"], "nickname": claimed["nickname"],
             "avatar": claimed["avatar"], "union_id": ""},
            request)
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    _set_session(response, user["id"], request)
    return {
        "status": "confirmed",
        "created": created,
        "user": auth.public_user(user),
        "redirect": _after_login_target(user, _safe_next(claimed["next_path"])),
    }


# ---------------------------------------------------------------- 验证码
@router.post("/verify/send")
async def send_code(body: SendBody, request: Request):
    """发送验证码。

    `run_in_threadpool`：SMTP 是阻塞 IO，直接在这里跑会把事件循环卡住
    SMTP_TIMEOUT 秒，期间所有请求（包括别人在等的问答流式响应）一起停摆。
    """
    account, _ = auth.normalize_account(body.account)
    # 注册场景下「账号已存在」不发信，对外仍是 200（避免被用来探测注册状态）
    policy = {"register": "new", "reset": "existing"}.get(body.purpose, "any")
    try:
        return await run_in_threadpool(verify.issue, account, body.purpose,
                                       client_ip(request), policy)
    except verify.VerifyError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


# ---------------------------------------------------------------- 注册 / 登录
@router.post("/register")
def register(body: RegisterBody, request: Request, response: Response,
             viewer: dict | None = Depends(optional_user)):
    """注册。带游客会话时，新账号直接「接管」游客的数据（4.7 加分项）。

    `viewer` 用 `optional_user` 而不是 `get_current_user`：正常注册是匿名的，
    只有「游客 → 注册」这条路径上才有会话。迁移失败不回滚注册——用户已经等过
    验证码，不该因为搬目录失败而白等；业务行在同一个事务里，失败就一行都没动。
    """
    account, _ = auth.normalize_account(body.account)
    ok, reason = auth.validate_password(body.password)
    if not ok:
        raise HTTPException(status_code=400, detail=reason)
    if body.role not in auth.ROLES:
        raise HTTPException(status_code=400,
                            detail="身份只能是：" + "、".join(auth.ROLES))
    # 先消费验证码，再判断账号是否存在。顺序不能反：先判存在的话，
    # 「这个邮箱注册过没有」就成了一个不需要验证码就能问出来的事实，
    # 等于把刚删掉的 check-account 换个位置又装回来。
    try:
        verify.consume(account, "register", body.code)
    except verify.VerifyError as exc:
        # 并发注册时同一个码只会被一个请求消费掉，另一个会拿到「已使用」。
        # 但对方此刻可能已经把账号建出来了——对调用方来说真因是「已注册」，
        # 报「验证码已使用」会让人以为码过期、再去要一条新码，白绕一圈。
        #
        # 只有 CODE_USED 才做这个翻译：如果对「没有验证码」「验证码错误」也
        # 返回 409，等于把「这个邮箱注册过没有」变成一个不需要验证码就能问出
        # 来的事实——正是刚删掉的 check-account。
        if getattr(exc, "code", "") == "CODE_USED" and \
                db.query("SELECT 1 FROM users WHERE account=?", (account,)):
            raise HTTPException(status_code=409,
                                detail="该账号已注册，请直接登录") from exc
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    try:
        user = auth.create_user(account, body.password, role=body.role,
                                display_name=body.display_name, phone=body.phone)
    except Exception as exc:  # 并发注册由唯一约束兜底
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise HTTPException(status_code=409, detail="该账号已注册，请直接登录") from exc
        raise
    # 游客 → 注册：把这批数据整体挂到新账号，然后删掉游客行
    adopted = None
    if viewer and int(viewer.get("is_guest") or 0):
        try:
            adopted = purge.transfer_user(viewer["id"], user["id"])
        except Exception:
            log.exception("游客数据迁移失败 guest=%s", viewer.get("id"))
    auth.touch_login(user["id"])
    _set_session(response, user["id"], request)
    out = {"user": auth.public_user(user)}
    if adopted and adopted.get("moved"):
        # 前端据此提示「已接管 N 篇文献」，也方便验收脚本断言
        out["adopted"] = adopted
    return out


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    account, _ = auth.normalize_account(body.account)
    ip = client_ip(request)
    keys = _attempt_keys(account, ip)
    locked = _locked_until(keys)
    if locked:
        raise HTTPException(status_code=429,
                            detail=f"尝试次数过多，请 {LOCK_MINUTES} 分钟后再试")
    rows = db.query("SELECT * FROM users WHERE account=?", (account,))
    user = dict(rows[0]) if rows else None
    # 账号不存在也走一遍哈希校验的分支，避免响应时间差泄露账号是否存在
    stored = user["password_hash"] if user else auth.hash_password("!timing")
    passed = auth.verify_password(body.password, stored) if user else False
    if not user or not passed or not int(user.get("is_active") or 0):
        _bump_failure(keys)
        raise HTTPException(status_code=401, detail="账号或密码错误")
    _clear_failures(keys)
    if auth.needs_rehash(user["password_hash"]):
        db.execute("UPDATE users SET password_hash=? WHERE id=?",
                   (auth.hash_password(body.password), user["id"]))
    auth.touch_login(user["id"])
    # 轮换 token：登录前那个（可能是攻击者预置的）会话直接作废
    auth.drop_session(request.cookies.get(SESSION_COOKIE))
    _set_session(response, user["id"], request, remember=body.remember)
    return {"user": auth.public_user(auth.get_user(user["id"]))}


@router.post("/guest")
def guest(request: Request, response: Response):
    """游客：24h 后自动过期清理，数据与会话同生命周期。

    带 IP 频控：改造前实测连点 8 次拿到 8 个游客账号，配合「游客也能上传」
    等于无限磁盘 + 无限 LLM 额度。默认每小时 5 个，正常用户一次也用不到第二个。
    """
    ok, retry = ratelimit.hit(f"guest:{client_ip(request)}",
                              GUEST_PER_IP_HOUR, 3600)
    if not ok:
        raise HTTPException(status_code=429,
                            detail=f"游客账号创建过于频繁，请 {retry} 秒后再试")
    account = f"guest_{secrets.token_hex(6)}@guest.local"
    user = auth.create_user(account, None, role="other",
                            display_name="游客", is_guest=True)
    _set_session(response, user["id"], request)
    return {"user": auth.public_user(user),
            "notice": f"游客模式 · 数据仅保留 {GUEST_TTL_HOURS} 小时，退出即清除"}


@router.post("/logout")
def logout(request: Request, response: Response,
           user: dict | None = Depends(optional_user)):
    token = request.cookies.get(SESSION_COOKIE)
    purged = None
    if user and int(user.get("is_guest") or 0):
        purged = purge.purge_user(user["id"])
    auth.drop_session(token)
    _clear_cookie(response)
    return {"ok": True, "purged": purged}


@router.patch("/password")
def change_password(body: PasswordBody, request: Request, response: Response,
                    user: dict = Depends(get_current_user)):
    if int(user.get("is_guest") or 0):
        raise HTTPException(status_code=403, detail="游客账号没有密码，请先注册")
    # 扫码建出来的账号存的是不可用哨兵，用户根本不知道「旧密码」是什么，
    # 这时要求旧密码等于把这批人永久锁在门外（找回密码又依赖邮件通道）。
    # 所以没有可用密码时按「设置」处理，只校验新密码强度。
    # 哈希本身不进会话（resolve_session 会 pop 掉），要验旧密码必须回表取。
    rows = db.query("SELECT password_hash FROM users WHERE id=?", (user["id"],))
    stored = (rows[0]["password_hash"] if rows else "") or ""
    had = stored not in ("", auth.NO_PASSWORD)
    if had and not auth.verify_password(body.old_password, stored):
        raise HTTPException(status_code=400, detail="原密码不正确")
    ok, reason = auth.validate_password(body.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail=reason)
    db.execute("UPDATE users SET password_hash=? WHERE id=?",
               (auth.hash_password(body.new_password), user["id"]))
    # 改完密码踢掉其它会话，只留当前这一个
    auth.drop_user_sessions(user["id"], keep_token=request.cookies.get(SESSION_COOKIE))
    # had=False 时前端说的是「已设置登录密码」，文案不一样
    return {"ok": True, "was_set": not had}


# ---------------------------------------------------------------- 第三方账号
@router.get("/identities")
def list_identities(user: dict = Depends(get_current_user)):
    """已绑定的微信 / QQ / 演示身份。

    用户换微信号之后，旧身份会永远挂在账号上；扫码建号且没设密码的人更是
    只有这一条进站路径。所以设置页要能看到「绑了谁」，并且能在设过密码之后
    解绑——解绑本身不删账号，只断开这层映射。
    """
    rows = db.query(
        "SELECT provider, nickname, avatar, created_at, last_login_at "
        "FROM oauth_identities WHERE user_id=? ORDER BY created_at",
        (user["id"],))
    return {
        "identities": [
            {
                "provider": r["provider"],
                "label": oauth.PROVIDER_LABELS.get(r["provider"], r["provider"]),
                "nickname": r["nickname"] or "",
                "avatar": r["avatar"] or "",
                "created_at": r["created_at"],
                "last_login_at": r["last_login_at"],
            }
            for r in rows
        ],
        # 解绑按钮是否可用由前端据此与上面的条数算：没有密码又只剩一条绑定时
        # 解绑等于把账号锁死，服务端也会拒（409）。
        "has_password": bool(user.get("has_password")),
    }


@router.delete("/identities/{provider}")
def unbind_identity(provider: str, user: dict = Depends(get_current_user)):
    if provider not in oauth.PROVIDERS:
        raise HTTPException(status_code=404, detail="未知的登录通道")
    row = db.query(
        "SELECT id FROM oauth_identities WHERE user_id=? AND provider=?",
        (user["id"], provider))
    if not row:
        raise HTTPException(status_code=404, detail="该通道尚未绑定")
    if not bool(user.get("has_password")):
        left = db.query(
            "SELECT COUNT(*) c FROM oauth_identities WHERE user_id=?",
            (user["id"],))[0]["c"]
        if int(left) <= 1:
            # 409 而不是 400：请求本身合法，只是当前状态不允许——
            # 解绑后这个账号再没有任何登录方式。
            raise HTTPException(
                status_code=409,
                detail="这是该账号唯一的登录方式，请先设置登录密码再解绑")
    db.execute("DELETE FROM oauth_identities WHERE id=?", (row[0]["id"],))
    return {"ok": True}


def _profile_complete(user: dict) -> bool:
    """资料是否够「算填过」。

    只卡三项文本：称呼、学校/机构、院系/专业。`role` 不参与判定——它的默认
    值是 `other`，与用户主动选了「其他」无法区分；前端在资料页强制选择，
    服务端不拿一个无法证伪的字段当门槛，否则选了「其他」的正常用户会被
    永远挡在门外。
    """
    return all((user.get(k) or "").strip()
               for k in ("display_name", "institution", "department"))


@router.patch("/profile")
def update_profile(body: ProfileBody, user: dict = Depends(get_current_user)):
    """昵称、身份与学术资料可改；身份只影响文案，不影响任何数据权限。

    扫码账号的 `onboarded` 由这里翻牌：三项文本补齐即置 1，随后
    问答 / 上传 / 代码执行才放行（`deps.require_onboarded` 拦 428）。
    """
    sets, params = [], []
    if body.display_name is not None:
        v = body.display_name.strip()[:40]
        if not v:
            # 空串不能当合法昵称：public_user 会原样返回，前端顶栏就显示
            # 成账号名（一串邮箱），看着像系统坏了而不是用户设置的。
            raise HTTPException(status_code=400, detail="昵称不能为空")
        sets.append("display_name=?")
        params.append(v)
    if body.role is not None:
        if body.role not in auth.ROLES:
            raise HTTPException(status_code=400,
                                detail="身份只能是：" + "、".join(auth.ROLES))
        sets.append("role=?")
        params.append(body.role)
    if body.institution is not None:
        sets.append("institution=?")
        params.append(body.institution.strip()[:80])
    if body.department is not None:
        sets.append("department=?")
        params.append(body.department.strip()[:80])
    if body.research_field is not None:
        sets.append("research_field=?")
        params.append(body.research_field.strip()[:120])
    if sets:
        db.execute(f"UPDATE users SET {','.join(sets)} WHERE id=?",
                   (*params, user["id"]))
    fresh = auth.get_user(user["id"]) or user
    if not bool(fresh.get("onboarded")) and _profile_complete(fresh):
        db.execute("UPDATE users SET onboarded=? WHERE id=?",
                   (db.as_bool(True), fresh["id"]))
        fresh = auth.get_user(fresh["id"]) or fresh
    return {"user": auth.public_user(fresh)}


# ---------------------------------------------------------------- 找回密码
@router.post("/reset/send")
async def reset_send(body: SendBody, request: Request):
    account, _ = auth.normalize_account(body.account)
    try:
        return await run_in_threadpool(verify.issue, account, "reset",
                                       client_ip(request), "existing")
    except verify.VerifyError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.post("/reset")
def reset(body: ResetBody):
    account, _ = auth.normalize_account(body.account)
    ok, reason = auth.validate_password(body.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail=reason)
    try:
        verify.consume(account, "reset", body.code)
    except verify.VerifyError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    rows = db.query("SELECT id FROM users WHERE account=?", (account,))
    if not rows:
        raise HTTPException(status_code=404, detail="账号不存在")
    db.execute("UPDATE users SET password_hash=? WHERE id=?",
               (auth.hash_password(body.new_password), rows[0]["id"]))
    auth.drop_user_sessions(rows[0]["id"])
    return {"ok": True}
