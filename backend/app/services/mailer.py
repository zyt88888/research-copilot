"""邮件验证码发送：标准库 smtplib + EmailMessage，纯文本与极简 HTML 双版。

刻意不引第三方包（提示词 4.6 明确要求）：`smtplib` 足够，且少一个依赖就少
一处部署风险。SMTP 是阻塞 IO，调用方必须放在线程池里（api/auth.py 用
`run_in_threadpool`），不要直接在事件循环里 await。
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from ..settings import (SMTP_FROM_ADDR, SMTP_FROM_NAME, SMTP_HOST, SMTP_PASSWORD,
                        SMTP_PORT, SMTP_TIMEOUT, SMTP_USER)

log = logging.getLogger("mailer")

_TITLES = {"register": "注册", "reset": "重置密码", "bind": "绑定"}


class MailerError(Exception):
    """user_message 给前端看；log_reason 只进日志，不返回给前端。"""

    def __init__(self, user_message: str, log_reason: str):
        super().__init__(user_message)
        self.user_message = user_message
        self.log_reason = log_reason


def is_configured() -> bool:
    return bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD)


def _build(account: str, code: str, purpose: str) -> EmailMessage:
    title = _TITLES.get(purpose, "验证")
    msg = EmailMessage()
    msg["Subject"] = f"【{SMTP_FROM_NAME}】验证码 {code}（5 分钟内有效）"
    msg["From"] = formataddr((SMTP_FROM_NAME, SMTP_FROM_ADDR or SMTP_USER))
    msg["To"] = account
    text = (
        f"您好，\n\n"
        f"您正在{title}科研小助手，验证码是：{code}\n\n"
        f"验证码 5 分钟内有效，只能使用一次。\n"
        f"如非本人操作请忽略本邮件，您的账号不会有任何变化。\n\n"
        f"未收到验证码时请检查垃圾邮件文件夹——QQ 邮箱与 163 邮箱互发时\n"
        f"经常被判定为推广邮件，这是正常现象。\n\n"
        f"—— 科研小助手（本邮件由系统自动发出，请勿直接回复）\n")
    html = (
        "<div style=\"font-family:-apple-system,'Segoe UI','PingFang SC',sans-serif;"
        "max-width:520px;margin:24px auto;padding:24px;border:1px solid #e5e7eb;"
        "border-radius:16px;color:#111827\">"
        f"<p style=\"margin:0 0 4px;font-size:13px;color:#6b7280\">科研小助手 · {title}验证</p>"
        "<p style=\"margin:0 0 16px;font-size:20px;font-weight:600\">您的验证码</p>"
        "<div style=\"font-size:34px;letter-spacing:8px;font-weight:700;"
        "background:#f3f4f6;border-radius:12px;padding:14px 0;text-align:center;"
        f"font-family:ui-monospace,Menlo,Consolas,monospace\">{code}</div>"
        "<p style=\"margin:16px 0 0;font-size:13px;color:#4b5563\">"
        "验证码 5 分钟内有效，只能使用一次。如非本人操作请忽略本邮件。</p>"
        "<p style=\"margin:8px 0 0;font-size:12px;color:#9ca3af\">"
        "未收到请检查垃圾邮件文件夹；QQ 与 163 邮箱互发时容易进垃圾箱。</p>"
        "</div>")
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    return msg


_NOTICE = {
    "already_registered": (
        "该邮箱已注册",
        "你正在注册科研小助手，但这个邮箱已经注册过了，无需重复注册。\n\n"
        "直接登录即可；忘记密码可以在登录页点「忘记密码？」重置。\n\n"
        "如果这不是你本人的操作，可以忽略本邮件——你的账号没有任何变化。\n",
    ),
}


def _build_notice(account: str, kind: str) -> EmailMessage:
    title, body = _NOTICE[kind]
    msg = EmailMessage()
    msg["Subject"] = f"【{SMTP_FROM_NAME}】{title}"
    msg["From"] = formataddr((SMTP_FROM_NAME, SMTP_FROM_ADDR or SMTP_USER))
    msg["To"] = account
    msg.set_content(f"您好，\n\n{body}\n—— 科研小助手（本邮件由系统自动发出）\n")
    return msg


def send_notice(account: str, kind: str = "already_registered") -> None:
    """发送非验证码类通知（目前只有「该邮箱已注册」）。

    为什么不直接回「已注册」给前端：那等于给了一个免费账号枚举接口
    （改造前 `/api/auth/check-account` 就是这个洞）。把真相放进邮箱，
    只有邮箱主人才看得到，攻击者拿不到任何信息。
    """
    if not is_configured():
        raise MailerError("邮件服务未配置，请联系管理员", "smtp not configured")
    if kind not in _NOTICE:
        raise MailerError("未知通知类型", f"unknown notice {kind}")
    _deliver(_build_notice(account, kind))


def send_code(account: str, code: str, purpose: str = "register") -> None:
    """同步发送；失败统一转成 MailerError（原始 SMTP 报文只写日志）。"""
    if not is_configured():
        raise MailerError("邮件服务未配置，请联系管理员", "smtp not configured")
    _deliver(_build(account, code, purpose))


def _deliver(msg: EmailMessage) -> None:
    """真正建连发送。验证码与通知共用，避免两份 SMTP 分支各写一遍。"""
    try:
        if SMTP_PORT == 465:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT,
                                  context=ssl.create_default_context()) as s:
                s.login(SMTP_USER, SMTP_PASSWORD)
                s.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as s:
                s.ehlo()
                s.starttls(context=ssl.create_default_context())
                s.ehlo()
                s.login(SMTP_USER, SMTP_PASSWORD)
                s.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        # 授权码错 / 未开启 SMTP 服务：这是配置问题，不是用户操作问题
        log.error("SMTP 认证失败 host=%s user=%s detail=%s",
                  SMTP_HOST, SMTP_USER, exc)
        raise MailerError("邮件服务配置错误，请联系管理员", f"auth: {exc}") from exc
    except (smtplib.SMTPException, OSError) as exc:
        log.error("SMTP 发送失败 host=%s port=%s detail=%s", SMTP_HOST, SMTP_PORT, exc)
        raise MailerError("验证码发送失败，请稍后重试", f"smtp: {exc}") from exc
