"""账号接口：注册 / 登录 / 游客 / 会话 / 密码。

安全口径（提示词 4.2 / 4.4 / 4.6）：
- 密码只以 argon2id 哈希落库，任何响应都不回传 hash；
- 会话值只放 httpOnly cookie，DB 只存 sha256(token)；
- 登录失败提示统一为「账号或密码错误」，不区分账号不存在（防撞库探测）；
- 验证码发送与校验全走 services/verify.py，手机通道未配置时明确 400。
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import auth, db
from ..deps import client_ip, get_current_user, optional_user
from ..services import purge, ratelimit, verify
from ..settings import (COOKIE_SECURE, GUEST_PER_IP_HOUR, GUEST_TTL_HOURS,
                        SESSION_COOKIE, SESSION_TTL_DAYS)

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
    old_password: str
    new_password: str


class ResetBody(BaseModel):
    account: str
    code: str
    new_password: str


class ProfileBody(BaseModel):
    display_name: str | None = None
    role: str | None = None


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
    """前端据此决定手机号选项能不能点：{email:true, sms:false}。"""
    return verify.channels()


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
    if not auth.verify_password(body.old_password, user["password_hash"]):
        raise HTTPException(status_code=400, detail="原密码不正确")
    ok, reason = auth.validate_password(body.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail=reason)
    db.execute("UPDATE users SET password_hash=? WHERE id=?",
               (auth.hash_password(body.new_password), user["id"]))
    # 改完密码踢掉其它会话，只留当前这一个
    auth.drop_user_sessions(user["id"], keep_token=request.cookies.get(SESSION_COOKIE))
    return {"ok": True}


@router.patch("/profile")
def update_profile(body: ProfileBody, user: dict = Depends(get_current_user)):
    """昵称与身份可改；身份只影响文案，不影响任何数据权限。"""
    sets, params = [], []
    if body.display_name is not None:
        sets.append("display_name=?")
        params.append(body.display_name.strip()[:40])
    if body.role is not None:
        if body.role not in auth.ROLES:
            raise HTTPException(status_code=400,
                                detail="身份只能是：" + "、".join(auth.ROLES))
        sets.append("role=?")
        params.append(body.role)
    if sets:
        db.execute(f"UPDATE users SET {','.join(sets)} WHERE id=?",
                   (*params, user["id"]))
    return {"user": auth.public_user(auth.get_user(user["id"]))}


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
