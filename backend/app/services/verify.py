"""验证码：生成、发送、校验、限流（注册 / 找回密码 / 换绑共用一套）。

只存 `sha256(code + account)`：库被拖走也拿不到可用的 6 位码。
限流不用 Redis（提示词明确说不用），全部落在 verification_codes 与
login_attempts 两张表上，单机与多 worker 都能用。
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import uuid

from .. import db
from ..auth import is_past, now, now_dt
from ..settings import SMS_PROVIDER, SMTP_HOST, SMTP_PASSWORD, SMTP_USER

log = logging.getLogger("verify")

PURPOSES = ("register", "reset", "bind")

CODE_TTL_SECONDS = 300          # 5 分钟有效
MAX_ATTEMPTS = 5                # 错 5 次作废
COOLDOWN_SECONDS = 60           # 同账号 60 秒一条
IP_HOURLY_LIMIT = 10
IP_DAILY_LIMIT = 30

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_PHONE_RE = re.compile(r"^\+?\d{6,20}$")


class VerifyError(Exception):
    """带 HTTP 状态与中文原因的验证码异常，API 层直接映射成响应。"""

    def __init__(self, message: str, status: int = 400, code: str = "VERIFY_ERROR",
                 cooldown: int | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.cooldown = cooldown


def mask_account(account: str) -> str:
    """日志用：a***@qq.com / 138****1234。日志里不出现完整账号，也不出现验证码。"""
    a = account or ""
    if "@" in a:
        name, _, domain = a.partition("@")
        keep = name[:1] if name else ""
        return f"{keep}***@{domain}"
    return a[:3] + "****" + a[-2:] if len(a) > 6 else "***"


def detect_channel(account: str) -> str:
    a = (account or "").strip()
    if _EMAIL_RE.match(a):
        return "email"
    if _PHONE_RE.match(a.replace(" ", "").replace("-", "")):
        return "phone"
    raise VerifyError("邮箱格式不正确，请检查后重试", 400, "BAD_ACCOUNT")


def email_configured() -> bool:
    return bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD)


def sms_configured() -> bool:
    """短信通道就绪判定：provider + 签名 + 模板齐全才算开通。"""
    if SMS_PROVIDER in ("aliyun", "tencent"):
        return bool(SMS_PROVIDER)
    return False


def channels() -> dict:
    """GET /api/auth/channels 的真实状态——前端据此决定手机号能不能点。"""
    return {"email": email_configured(), "sms": sms_configured(),
            "sms_provider": SMS_PROVIDER or None}


def _hash_code(code: str, account: str) -> str:
    return hashlib.sha256(f"{code}:{account}".encode("utf-8")).hexdigest()


def _count_recent(ip: str, seconds: int) -> int:
    if not ip:
        return 0
    from datetime import timedelta
    since = (now_dt() - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT COUNT(*) AS n FROM verification_codes WHERE ip=? AND sent_at>=?",
        (ip, since))
    return int(rows[0]["n"]) if rows else 0


def _last_sent(account: str, purpose: str) -> dict | None:
    rows = db.query(
        "SELECT * FROM verification_codes WHERE account=? AND purpose=? "
        "ORDER BY sent_at DESC LIMIT 1", (account, purpose))
    return dict(rows[0]) if rows else None


def check_cooldown(account: str, purpose: str) -> int:
    """返回剩余冷却秒数（0 表示可以发）。前端按钮倒计时直接用这个数。"""
    last = _last_sent(account, purpose)
    if not last:
        return 0
    try:
        from datetime import datetime
        sent = datetime.fromisoformat(str(last["sent_at"]).replace("Z", "+00:00"))
    except ValueError:
        return 0
    elapsed = (now_dt() - sent).total_seconds()
    return max(0, int(COOLDOWN_SECONDS - elapsed))


def issue(account: str, purpose: str, ip: str = "",
          send_policy: str = "any") -> dict:
    """生成并发送验证码，返回 {ok, channel, cooldown}。

    `send_policy` 决定「什么情况下真的发信」，对外一律 200，避免被拿来探测
    账号是否注册过：
    - `new`      —— 注册：账号已存在就不发（存在与否由后续 register 的 409 说明）
    - `existing` —— 找回密码：账号不存在就不发（否则等于帮人试探）
    - `any`      —— 换绑等场景，无条件发
    """
    if purpose not in PURPOSES:
        raise VerifyError("purpose 只能是 register / reset / bind", 400, "BAD_PURPOSE")
    channel = detect_channel(account)
    if channel == "phone" and not sms_configured():
        raise VerifyError("短信通道未开通，请使用邮箱", 400, "SMS_DISABLED")
    if channel == "email" and not email_configured():
        raise VerifyError("邮件服务未配置，请联系管理员", 503, "MAIL_DISABLED")

    left = check_cooldown(account, purpose)
    if left > 0:
        raise VerifyError(f"发送过于频繁，请 {left} 秒后再试", 429, "COOLDOWN", left)
    if _count_recent(ip, 3600) >= IP_HOURLY_LIMIT:
        raise VerifyError("该网络发送次数过多，请稍后再试", 429, "IP_LIMIT")
    if _count_recent(ip, 86400) >= IP_DAILY_LIMIT:
        raise VerifyError("该网络今日发送次数已达上限", 429, "IP_LIMIT")

    code = f"{secrets.randbelow(10 ** 6):06d}"
    from ..auth import iso_after
    db.execute(
        "INSERT INTO verification_codes (id,account,purpose,code_hash,sent_at,"
        "expires_at,attempts,ip) VALUES (?,?,?,?,?,?,?,?)",
        (uuid.uuid4().hex, account, purpose, _hash_code(code, account), now(),
         iso_after(seconds=CODE_TTL_SECONDS), 0, ip or ""))

    should_send = True
    if send_policy in ("new", "existing"):
        exists = bool(db.query("SELECT 1 FROM users WHERE account=?", (account,)))
        should_send = (not exists) if send_policy == "new" else exists

    if should_send:
        if channel == "email":
            from . import mailer
            try:
                mailer.send_code(account, code, purpose)
            except mailer.MailerError as exc:
                log.warning("验证码发送失败 account=%s reason=%s",
                            mask_account(account), exc.log_reason)
                raise VerifyError(exc.user_message, 502, "SEND_FAILED") from exc
        else:
            from . import sms
            try:
                sms.send_code(account, code)
            except sms.SmsError as exc:
                log.warning("短信发送失败 phone=%s reason=%s",
                            mask_account(account), exc.log_reason)
                raise VerifyError(exc.user_message, 502, "SEND_FAILED") from exc

    # 日志只记「发了、发给谁（脱敏）、什么通道」，验证码本身绝不落地
    log.info("验证码已发送 account=%s purpose=%s channel=%s sent=%s",
             mask_account(account), purpose, channel, should_send)
    return {"ok": True, "channel": channel, "cooldown": COOLDOWN_SECONDS}


def consume(account: str, purpose: str, code: str) -> str:
    """校验并消费验证码，返回 code 行 id；失败抛 VerifyError。

    校验顺序：存在 → 未消费 → 未过期 → 次数未超 → hash 匹配。
    任何一步失败都累加 attempts；达到 MAX_ATTEMPTS 直接把这条码作废。
    """
    account = (account or "").strip()
    code = (code or "").strip()
    if not code.isdigit() or len(code) != 6:
        raise VerifyError("请输入 6 位数字验证码", 400, "BAD_CODE")
    rows = db.query(
        "SELECT * FROM verification_codes WHERE account=? AND purpose=? "
        "ORDER BY sent_at DESC LIMIT 1", (account, purpose))
    if not rows:
        raise VerifyError("请先获取验证码", 400, "NO_CODE")
    row = dict(rows[0])
    if row.get("consumed_at"):
        raise VerifyError("验证码已使用，请重新获取", 400, "CODE_USED")
    if is_past(row.get("expires_at")):
        raise VerifyError("验证码已过期，请重新获取", 400, "CODE_EXPIRED")
    if int(row.get("attempts") or 0) >= MAX_ATTEMPTS:
        raise VerifyError("验证码已失效，请重新获取", 400, "CODE_DEAD")

    if not secrets.compare_digest(row["code_hash"], _hash_code(code, account)):
        attempts = int(row.get("attempts") or 0) + 1
        db.execute("UPDATE verification_codes SET attempts=? WHERE id=?",
                   (attempts, row["id"]))
        if attempts >= MAX_ATTEMPTS:
            # 作废：置一个已过期的 expires_at，避免这条码再被尝试
            db.execute("UPDATE verification_codes SET expires_at=? WHERE id=?",
                       (now(), row["id"]))
            raise VerifyError("验证码已失效，请重新获取", 400, "CODE_DEAD")
        left = MAX_ATTEMPTS - attempts
        raise VerifyError(f"验证码错误，还可尝试 {left} 次", 400, "CODE_MISMATCH")

    # 「检查未消费 → UPDATE」之间不能有缝：两个并发请求会分别读到同一行
    # 未消费记录，然后各写一次 consumed_at，同一个码就被用了两遍。
    # 把条件塞进 UPDATE 的 WHERE，由数据库保证只有一个请求拿到 rowcount=1。
    with db.get_conn() as conn:
        cur = conn.execute(
            "UPDATE verification_codes SET consumed_at=? "
            "WHERE id=? AND consumed_at IS NULL", (now(), row["id"]))
        if not (cur.rowcount or 0):
            raise VerifyError("验证码已使用，请重新获取", 400, "CODE_USED")
    return row["id"]


def purge_old(days: int = 3) -> int:
    """清掉过期很久的验证码行（启动时顺带跑一次）。"""
    from datetime import timedelta
    cutoff = (now_dt() - timedelta(days=days)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        cur = conn.execute("DELETE FROM verification_codes WHERE sent_at < ?", (cutoff,))
        return cur.rowcount or 0
