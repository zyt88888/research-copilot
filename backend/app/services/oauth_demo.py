"""演示扫码通道：本站签发身份的扫码登录。

**为什么要有它。** 微信网站应用与 QQ 互联都要求企业主体 + 已备案回调域名。
评审/离线环境里没有这些资质，如果只实现微信/QQ，那么「扫码登录」在交付物
里就是一段**跑不起来的代码**——只能读，不能验。这个通道让同一条状态机在
本地真实运行：PC 出码 → 手机打开 → 手机确认 → PC 轮询取到结果 → 种会话 →
强制补身份资料。

**它不是「假装登录成功」。** 三条边界写死在实现里：

1. 界面标为「演示通道（本站签发）」，不冒充微信/QQ，也不显示任何厂商 logo；
2. 生产默认关闭（`OAUTH_DEMO_ENABLED` 默认 0）。打开它等于对外开放建号口，
   必须由部署者显式决定；
3. 身份按**设备**签发：手机端第一次打开确认页种一个长期 httpOnly cookie，
   subject = sha256(该 cookie)。同一台手机重复扫码是同一个账号——这是
   openid 的语义，不是每次随机造一个新用户。

状态机（与微信/QQ 共用 oauth_tickets 一张表）：

    pending ──手机确认──> confirmed ──PC 取走──> claimed
       └──────── 超过 TTL ────────> 过期（读取时判定，sweep 兜底清库）

改成 confirmed 与改成 claimed 都走条件 UPDATE + 真实影响行数：手机连点两下
确认只会算一次；PC 端两个标签页同时轮询到结果，只有一个能拿到会话。
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from .. import db
from ..settings import COOKIE_SECURE, OAUTH_DEMO_ENABLED, OAUTH_STATE_TTL

DEVICE_COOKIE = "rc_demo_dev"
# 手机端确认页的有效窗口。比微信的二维码有效期短：出码后走开的人不该还能
# 隔半小时回来把电脑登上。
TICKET_TTL = 180


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(
        timespec="seconds")


def status() -> dict:
    return {
        "ready": bool(OAUTH_DEMO_ENABLED),
        "missing": ([] if OAUTH_DEMO_ENABLED
                    else ["OAUTH_DEMO_ENABLED=1（仅建议演示 / 离线环境开启）"]),
        "note": ("本站签发的演示身份，用于在没有微信 / QQ 资质的环境验证"
                 "扫码登录全链路；不对接任何第三方"),
        "scan_ttl": TICKET_TTL,
    }


def _require_enabled() -> None:
    from .oauth import OAuthError
    if not OAUTH_DEMO_ENABLED:
        raise OAuthError("演示扫码通道未开启", 400, "CHANNEL_NOT_CONFIGURED")


def new_ticket(next_path: str) -> dict:
    """PC 端出码：开一张 pending 票据，返回 id、扫码路径与领取密钥。

    `claim` 是这一张票的取件凭证，只回给出码的那个浏览器。少了它，
    任何**看到**二维码的人（同屏、投屏、拍照）都可以先一步把票据取走：
    他用自己的手机确认，受害者那台电脑轮询到的就是**攻击者的**会话——
    之后受害者传的论文全进攻击者账号。这就是 QRLJacking。
    """
    _require_enabled()
    tid = secrets.token_urlsafe(18)
    claim = secrets.token_urlsafe(24)
    db.execute(
        "INSERT INTO oauth_tickets (id,provider,status,next_path,claim_secret,"
        "created_at,expires_at) VALUES (?,?,?,?,?,?,?)",
        (tid, "demo", "pending", next_path or "/", claim, _now(), _after(TICKET_TTL)))
    return {
        "tid": tid,
        # 相对路径：绝对地址由前端用自己的 origin 拼，避免反向代理、
        # 换端口调试时拼出容器内地址或 localhost。
        "scan_path": f"/o/{tid}",
        "claim": claim,
        "expires_in": TICKET_TTL,
    }


def peek(tid: str) -> dict:
    """手机端打开确认页时读到的信息。不含任何身份，只够渲染「确认登录」。"""
    _require_enabled()
    from .oauth import OAuthError
    rows = db.query("SELECT * FROM oauth_tickets WHERE id=? AND provider='demo'", (tid,))
    if not rows:
        raise OAuthError("二维码已失效，请让电脑上重新生成", 404, "TICKET_UNKNOWN")
    t = dict(rows[0])
    if t["status"] != "pending":
        raise OAuthError("这个二维码已经被使用过了", 410, "TICKET_USED")
    if t["expires_at"] <= _now():
        raise OAuthError("二维码已过期，请让电脑上重新生成", 410, "TICKET_EXPIRED")
    return {"tid": t["id"], "expires_at": t["expires_at"],
            "next_path": t["next_path"]}


def device_identity(subject: str) -> dict:
    """这台设备确认后将以什么身份进入——手机确认页放行前先亮出来。

    查询只认**调用方自己的设备 cookie** 派生的 subject：一个只拿到二维码
    （拍照、投屏）的人来调 peek，看到的是他**自己**设备绑定的账号，
    出码人的任何信息都不会出现在他的响应里。首台设备没有绑定，返回
    known=False，确认页据此提示「将创建新账号」。
    """
    rows = db.query(
        "SELECT u.display_name FROM oauth_identities i "
        "JOIN users u ON u.id = i.user_id "
        "WHERE i.provider='demo' AND i.subject=?", (subject,))
    if not rows:
        return {"known": False, "display_name": ""}
    return {"known": True, "display_name": rows[0]["display_name"] or ""}


def device_subject(request, response) -> str:
    """手机端的设备身份。第一次访问时种 cookie，之后一直复用。

    cookie 里放的是随机种子而不是 hash：subject 由服务端算，
    这样即使 cookie 泄露也只能冒充那一台设备，无法反推别的设备。
    """
    seed = (request.cookies.get(DEVICE_COOKIE) or "").strip()
    if len(seed) >= 24:
        return "dev_" + hashlib.sha256(seed.encode()).hexdigest()[:24]
    seed = secrets.token_urlsafe(24)
    response.set_cookie(
        DEVICE_COOKIE, seed, max_age=365 * 86400, httponly=True,
        samesite="lax",
        # 跟着 COOKIE_SECURE 走：生产必须只走 https。写死 False 会让一台
        # 设备身份在明文链路上可被嗅探，进而被冒用。
        secure=COOKIE_SECURE, path="/")
    return "dev_" + hashlib.sha256(seed.encode()).hexdigest()[:24]


def confirm(tid: str, subject: str, nickname: str = "") -> dict:
    """手机端确认。只有 pending 且未过期的票据能改成 confirmed。

    座位只有一个：连点两下、两个标签页同时点，都只有第一个生效，
    第二个拿到 0 行受影响并被告知「已经确认过」。
    """
    _require_enabled()
    from .oauth import OAuthError
    n = db.execute_rowcount(
        "UPDATE oauth_tickets SET status='confirmed', subject=?, nickname=?, "
        "confirmed_at=? WHERE id=? AND provider='demo' AND status='pending' "
        "AND expires_at > ?",
        (subject, (nickname or "").strip()[:40], _now(), tid, _now()))
    if not n:
        # 区分「已用过」和「不存在/过期」，否则用户只会看到一句含糊的失败
        rows = db.query("SELECT * FROM oauth_tickets WHERE id=?", (tid,))
        if not rows:
            raise OAuthError("二维码已失效，请让电脑上重新生成", 404, "TICKET_UNKNOWN")
        t = dict(rows[0])
        if t["status"] != "pending":
            raise OAuthError("这个二维码已经被使用过了", 410, "TICKET_USED")
        raise OAuthError("二维码已过期，请让电脑上重新生成", 410, "TICKET_EXPIRED")
    return {"ok": True, "tid": tid}


def deny(tid: str) -> dict:
    """手机端拒绝登录。只有 pending 且未过期的票据能被拒。

    拒绝和确认是对称的两个出口：让「不是我」从一句提示语变成一个明确动作。
    已 confirmed 的不能拒（那台电脑可能已经在登录了，拒不拒都改变不了结果，
    拒绝只会给出误导）；票不存在或已过期统一 404。
    denied 票据不再有任何用途，留着只会等 TTL 过期，sweep 会一并清走。
    """
    _require_enabled()
    from .oauth import OAuthError
    n = db.execute_rowcount(
        "UPDATE oauth_tickets SET status='denied' WHERE id=? AND provider='demo' "
        "AND status='pending' AND expires_at > ?",
        (tid, _now()))
    if not n:
        rows = db.query("SELECT status FROM oauth_tickets WHERE id=? AND provider='demo'",
                        (tid,))
        if not rows:
            raise OAuthError("二维码已失效，请让电脑上重新生成", 404, "TICKET_UNKNOWN")
        if rows[0]["status"] == "confirmed":
            raise OAuthError("这个二维码已经确认过了，无需拒绝", 410, "TICKET_USED")
        raise OAuthError("二维码已过期，请让电脑上重新生成", 410, "TICKET_EXPIRED")
    return {"ok": True, "tid": tid}


def poll(tid: str) -> dict:
    """PC 端轮询。只读，绝不推进状态——推进只能靠手机端。"""
    _require_enabled()
    rows = db.query("SELECT * FROM oauth_tickets WHERE id=? AND provider='demo'", (tid,))
    if not rows:
        return {"status": "expired"}
    t = dict(rows[0])
    if t["status"] == "pending" and t["expires_at"] <= _now():
        return {"status": "expired"}
    return {"status": t["status"]}


def claim(tid: str, secret: str = "") -> dict | None:
    """PC 端把 confirmed 票据换成一次性登录结果。

    三重条件缺一不可：票据未过期、状态是 confirmed、**领取密钥对得上**。
    密钥不匹配说明来取件的不是出码的那个浏览器（多半是看到了二维码的人），
    此时什么都不返回，票据留给真正的主人。

    先条件更新再读：`WHERE status='confirmed'` 命中 1 行才说明这次是我取的。
    两个标签页同时轮询时，后到的那次命中 0 行、返回 None，不会重复建号或
    重复种会话。
    """
    _require_enabled()
    n = db.execute_rowcount(
        "UPDATE oauth_tickets SET status='claimed' WHERE id=? AND provider='demo' "
        "AND status='confirmed' AND expires_at > ? AND claim_secret=?",
        (tid, _now(), secret or ""))
    if not n:
        return None
    rows = db.query("SELECT * FROM oauth_tickets WHERE id=?", (tid,))
    if not rows:
        return None
    t = dict(rows[0])
    # 取走即销毁：票据里已经没有任何后续用途，留着只是多一份可泄露的身份映射。
    db.execute("DELETE FROM oauth_tickets WHERE id=?", (tid,))
    return {"subject": t["subject"] or "", "nickname": t["nickname"] or "",
            "avatar": t["avatar"] or "", "next_path": t["next_path"] or "/"}


def sweep() -> int:
    """清掉过期票据。由后台定时任务调用；读取时也会判过期，这里只防堆积。"""
    cutoff = _now()
    rows = db.query(
        "SELECT id FROM oauth_tickets WHERE provider='demo' AND expires_at < ?",
        (cutoff,))
    for r in rows:
        db.execute("DELETE FROM oauth_tickets WHERE id=?", (r["id"],))
    return len(rows)


# 让调用方不必同时记住两个 TTL 常量
def state_ttl() -> int:
    return OAUTH_STATE_TTL
