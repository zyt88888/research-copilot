"""账号安全内核：密码策略、argon2id 哈希、会话 token、账号归一化。

这一层不碰 FastAPI（不读 Request），只做纯函数与 DB 操作，方便单测直接调。
API 层的 `deps.get_current_user()` 负责把 Request 里的 cookie 换成用户行。

为什么 service 层不自己读 cookie：提示词 4.9 要求「所有 service 函数第一参数
是 user_id，由 API 层注入」。service 直接读请求上下文会让后台线程（上传解析、
arXiv 抓取）没有 Request 可用，也会把鉴权逻辑散到十几个模块里。
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from . import db
from .settings import GUEST_TTL_HOURS, SESSION_TTL_DAYS

# 身份枚举：只影响展示与文案，绝不作为数据权限依据（提示词 4.5）
ROLES = ("teacher", "student", "researcher", "engineer", "other")
ROLE_LABELS = {
    "teacher": "教师",
    "student": "学生",
    "researcher": "科研工作者",
    "engineer": "工程师",
    "other": "其他",
}

# argon2id，参数按提示词 5 节的下限起步：time_cost=2 / memory_cost=64MB。
# 压测口径见 README：登录 P95 主要花在这 40-60ms 上，调高会直接击穿 500ms 预算。
_HASHER = PasswordHasher(time_cost=2, memory_cost=64 * 1024, parallelism=2,
                         hash_len=32, salt_len=16)

# ---------------------------------------------------------------- 密码策略
# 与提示词 4.4 完全一致；前端 web/lib/password.ts 必须同步同一份规则。
ALLOWED = re.compile(r"^[A-Za-z0-9!.,?]{8,32}$")
CLASSES = [re.compile(r"[A-Za-z]"), re.compile(r"\d"), re.compile(r"[!.,?]")]

# 常见弱密码。注意：`abc12345` 不在表里——提示词 4.4 把它列为弱密码，
# 但 4.11 的验收样例要求它必须通过（字母+数字）。验收用例优先，这里按验收走，
# 并在 README 里记下这处冲突，避免以后有人「顺手」加回去把验收打穿。
_WEAK = {
    "12345678", "123456789", "1234567890", "11111111", "88888888",
    "password", "password1", "password123", "passw0rd", "p@ssword",
    "qwertyui", "qwerty123", "qwerty12", "abcabcabc", "aaaaaaaa",
    "iloveyou", "admin123", "administrator", "letmein1", "welcome1",
    "1qaz2wsx", "zaq12wsx", "asdfghjk", "abcd1234", "a1234567",
}


def password_strength(pw: str) -> dict:
    """前端实时提示用：三个小圆点（字母/数字/符号）亮两个即可提交。"""
    pw = pw or ""
    flags = [bool(c.search(pw)) for c in CLASSES]
    return {
        "letters": flags[0],
        "digits": flags[1],
        "symbols": flags[2],
        "classes": sum(flags),
        "length_ok": 8 <= len(pw) <= 32,
        "charset_ok": bool(ALLOWED.match(pw)),
    }


def validate_password(pw: str) -> tuple[bool, str]:
    """后端强制校验，绝不依赖前端。返回 (是否通过, 中文原因)。"""
    if not ALLOWED.match(pw or ""):
        return False, "密码只能包含字母、数字和 ! . , ? 四种符号，长度 8-32 位"
    if sum(1 for c in CLASSES if c.search(pw)) < 2:
        return False, "密码需在「字母 / 数字 / 特殊符号」中至少满足两类"
    if pw.lower() in _WEAK:
        return False, "密码过于简单，请换一个"
    return True, ""


def hash_password(pw: str) -> str:
    return _HASHER.hash(pw)


def verify_password(pw: str, stored: str) -> bool:
    """校验密码；hash 损坏或格式不认时一律判失败，不抛异常到调用方。"""
    if not stored:
        return False
    try:
        return _HASHER.verify(stored, pw or "")
    except (VerificationError, InvalidHashError):
        return False
    except Exception:  # 极端情况（内存不足等）也不该让登录 500
        return False


# 没有可用密码的账号（游客、扫码建号）存这个哨兵。
#
# 为什么不用空串：`verify_password` 把空串当「没有哈希」，与「哈希损坏」混在
# 一起就分不清了——而「设置密码」这个动作恰恰需要区分「从没设过」与「设过但
# 坏了」。一个显式的非法哈希让校验稳定失败，同时能被 `has_password` 认出来。
NO_PASSWORD = "!disabled"


def has_password(user: dict | None) -> bool:
    """账号是否有真正可用的密码（游客与扫码建号都没有）。"""
    if not user:
        return False
    return (user.get("password_hash") or "") not in ("", NO_PASSWORD)


def needs_rehash(stored: str) -> bool:
    try:
        return _HASHER.check_needs_rehash(stored)
    except Exception:
        return False


# ---------------------------------------------------------------- 账号归一化
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_PHONE_RE = re.compile(r"^\+?\d{6,20}$")
_MOBILE_RE = re.compile(r"1[3-9][0-9]{9}")


def mobile_account(raw: str) -> str | None:
    """新注册仅接受中国大陆 11 位手机号；只校验格式，不验证归属。"""
    value = raw.strip()
    return value if _MOBILE_RE.fullmatch(value) else None


def normalize_account(raw: str) -> tuple[str, str]:
    """归一化既有账号：邮箱转小写，电话号码去除分隔符。"""
    s = (raw or "").strip()
    if "@" in s:
        return s.lower(), "email"
    digits = re.sub(r"[\s\-()]", "", s)
    if _PHONE_RE.match(digits):
        return digits, "phone"
    return s.lower(), "email"


def account_kind(raw: str) -> str:
    return normalize_account(raw)[1]


# ---------------------------------------------------------------- 时间
def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def iso_after(**delta) -> str:
    return (now_dt() + timedelta(**delta)).isoformat(timespec="seconds")


def is_past(value: str | None) -> bool:
    """ISO 字符串是否已过期。统一 UTC 同格式，字典序比较即时间序。"""
    if not value:
        return False
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt <= now_dt()


# ---------------------------------------------------------------- 会话
def _token_id(token: str) -> str:
    """库里只存 sha256(token)：库被拖走也换不出可用 cookie。"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def create_session(user_id: str, user_agent: str | None = None,
                   ip: str | None = None) -> str:
    """建会话并返回明文 token（只在这一刻存在于内存/响应头，不落库）。"""
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions (id,user_id,created_at,expires_at,user_agent,ip) "
        "VALUES (?,?,?,?,?,?)",
        (_token_id(token), user_id, now(), iso_after(days=SESSION_TTL_DAYS),
         (user_agent or "")[:300], (ip or "")[:64]))
    return token


def resolve_session(token: str | None) -> dict | None:
    """token → 用户行。会话过期、用户停用、游客超时都返回 None。"""
    if not token:
        return None
    sid = _token_id(token)
    rows = db.query(
        "SELECT u.*, s.expires_at AS session_expires FROM sessions s "
        "JOIN users u ON u.id = s.user_id WHERE s.id = ?", (sid,))
    if not rows:
        return None
    user = dict(rows[0])
    if is_past(user.get("session_expires")):
        drop_session(token)
        return None
    if not int(user.get("is_active") or 0):
        return None
    if int(user.get("is_guest") or 0) and is_past(user.get("expires_at")):
        return None
    # `password_hash` 一律不往下传，但「有没有密码」这个判断要留给调用方：
    # 扫码建号的人要能设置密码（没有旧密码可填），而已经设过密码的人改密码
    # 必须验旧密码。pop 掉之后再判只会永远得到「没有密码」——那是个能把
    # 任何人绕过旧密码校验的洞。
    user["has_password"] = has_password(user)
    user.pop("password_hash", None)
    user["is_guest"] = bool(int(user.get("is_guest") or 0))
    user["is_active"] = bool(int(user.get("is_active") or 0))
    return user


def drop_session(token: str | None) -> None:
    if token:
        db.execute("DELETE FROM sessions WHERE id=?", (_token_id(token),))


def drop_user_sessions(user_id: str, keep_token: str | None = None) -> int:
    """踢掉该用户的全部会话（改密码后调用）；keep_token 用于保留当前这一个。"""
    with db.get_conn() as conn:
        if keep_token:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND id<>?",
                               (user_id, _token_id(keep_token)))
        else:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return cur.rowcount or 0


def purge_expired_sessions() -> int:
    with db.get_conn() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
        return cur.rowcount or 0


# ---------------------------------------------------------------- 用户查询
def get_user(user_id: str) -> dict | None:
    rows = db.query("SELECT * FROM users WHERE id=?", (user_id,))
    return dict(rows[0]) if rows else None


def find_by_account(account: str) -> dict | None:
    rows = db.query("SELECT * FROM users WHERE account=?", (normalize_account(account)[0],))
    return dict(rows[0]) if rows else None


def public_user(user: dict | None) -> dict | None:
    """给前端的用户视图：绝不带 password_hash。"""
    if not user:
        return None
    return {
        "id": user["id"],
        "account": user["account"],
        "account_type": user.get("account_type") or "email",
        "display_name": user.get("display_name") or "",
        "role": user.get("role") or "other",
        "role_label": ROLE_LABELS.get(user.get("role") or "other", "其他"),
        "phone": user.get("phone"),
        "phone_verified": bool(int(user.get("phone_verified") or 0)),
        "is_guest": bool(int(user.get("is_guest") or 0)),
        # 扫码登录建出来的账号是 False：前端据此把用户送去 /onboard，
        # 后端对消耗资源的接口据此返回 428。老账号一律 True。
        "onboarded": bool(int(user.get("onboarded") if user.get("onboarded")
                              is not None else 1)),
        "institution": user.get("institution") or "",
        "department": user.get("department") or "",
        "research_field": user.get("research_field") or "",
        # 前端据它决定密码卡片显示「设置」还是「修改」：扫码建出来的账号
        # 存的是 !disabled 哨兵，用户自己都不知道密码是什么，不能要旧密码。
        # resolve_session 已经把这个判断算好了；直接传裸 row 的调用方现算。
        "has_password": bool(user["has_password"]) if "has_password" in user
        else has_password(user),
        "avatar": user.get("avatar") or "",
        "created_at": user.get("created_at"),
        "last_login_at": user.get("last_login_at"),
        "expires_at": user.get("expires_at") if int(user.get("is_guest") or 0) else None,
    }


def create_user(account: str, password: str | None, role: str = "other",
                display_name: str = "", phone: str | None = None,
                is_guest: bool = False, is_active: bool = True,
                user_id: str | None = None, onboarded: bool = True,
                avatar: str = "", institution: str = "",
                department: str = "", research_field: str = "") -> dict:
    """建用户行。密码可为 None（游客/系统账号/扫码账号），此时 password_hash 存不可用哨兵。

    `onboarded=False` 只给扫码登录用：第三方只告诉我们「这个微信是谁」，
    拿不到学校、院系、身份，所以账号先建出来、会话先种上，但资料页必须补完
    才能用会消耗资源的接口。手机号密码注册默认 True。
    """
    norm, kind = normalize_account(account)
    if role not in ROLES:
        role = "other"
    uid = user_id or ("guest_" + secrets.token_hex(8) if is_guest
                      else secrets.token_hex(16))
    expires = iso_after(hours=GUEST_TTL_HOURS) if is_guest else None
    db.execute(
        "INSERT INTO users (id,account,account_type,phone,phone_verified,display_name,"
        "role,password_hash,is_guest,is_active,onboarded,avatar,institution,"
        "department,research_field,created_at,expires_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, norm, kind, phone or None, db.as_bool(False),
         (display_name or "").strip()[:40] or
         (norm.split("@")[0] if kind == "email" else norm)[:40],
         role, hash_password(password) if password else NO_PASSWORD,
         db.as_bool(is_guest), db.as_bool(is_active), db.as_bool(onboarded),
         (avatar or "")[:500], (institution or "")[:80],
         (department or "")[:80], (research_field or "")[:120], now(), expires))
    user = get_user(uid)
    return user or {}


def touch_login(user_id: str) -> None:
    db.execute("UPDATE users SET last_login_at=? WHERE id=?", (now(), user_id))
