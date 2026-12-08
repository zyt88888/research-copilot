"""短信通道：阿里云 / 腾讯云分派，未配置时明确报错。

现状（提示词 4.6 的现实约束）：中国大陆短信签名需要运营商实名报备，个人
主体拿不到「自用」签名，腾讯云自 2025-09-18 起不再接受个人自用签名，阿里云
同样只对企业资质开放报备。所以本模块**代码写全但不假装可用**：
`SMS_PROVIDER` 未配置时 `is_configured()` 为 False，前端把手机号选项置灰，
后端收到 phone 直接 400「短信通道未开通，请使用邮箱」。

SDK 用延迟导入：没装依赖时不会在 import 阶段把整个应用带崩，只在实际发送
时抛 SmsError。
"""
from __future__ import annotations

import logging

from ..settings import (SMS_ACCESS_KEY_ID, SMS_ACCESS_KEY_SECRET, SMS_APP_ID,
                        SMS_PROVIDER, SMS_REGION, SMS_SIGN_NAME, SMS_TEMPLATE_CODE)

log = logging.getLogger("sms")


class SmsError(Exception):
    def __init__(self, user_message: str, log_reason: str):
        super().__init__(user_message)
        self.user_message = user_message
        self.log_reason = log_reason


def is_configured() -> bool:
    """就绪判定：provider 与对应必填项齐全才算开通。"""
    if SMS_PROVIDER == "aliyun":
        return bool(SMS_ACCESS_KEY_ID and SMS_ACCESS_KEY_SECRET
                    and SMS_SIGN_NAME and SMS_TEMPLATE_CODE)
    if SMS_PROVIDER == "tencent":
        return bool(SMS_ACCESS_KEY_ID and SMS_ACCESS_KEY_SECRET
                    and SMS_APP_ID and SMS_SIGN_NAME and SMS_TEMPLATE_CODE)
    return False


def send_code(phone: str, code: str) -> None:
    if not is_configured():
        raise SmsError("短信通道未开通，请使用邮箱", "provider not configured")
    if SMS_PROVIDER == "aliyun":
        _send_aliyun(phone, code)
    elif SMS_PROVIDER == "tencent":
        _send_tencent(phone, code)
    else:
        raise SmsError("短信通道未开通，请使用邮箱", f"unknown provider {SMS_PROVIDER}")


def _send_aliyun(phone: str, code: str) -> None:
    """阿里云 dysmsapi 2017-05-25。模板变量必须是 6 位纯数字。"""
    try:
        from alibabacloud_dysmsapi20170525.client import Client
        from alibabacloud_dysmsapi20170525 import models as dysms_models
        from alibabacloud_tea_openapi import models as open_api_models
    except ImportError as exc:
        raise SmsError("短信通道未开通，请使用邮箱", f"aliyun sdk missing: {exc}") from exc
    import json

    config = open_api_models.Config(access_key_id=SMS_ACCESS_KEY_ID,
                                    access_key_secret=SMS_ACCESS_KEY_SECRET)
    config.endpoint = "dysmsapi.aliyuncs.com"
    client = Client(config)
    req = dysms_models.SendSmsRequest(
        phone_numbers=phone, sign_name=SMS_SIGN_NAME,
        template_code=SMS_TEMPLATE_CODE, template_param=json.dumps({"code": code}))
    try:
        resp = client.send_sms(req)
    except Exception as exc:
        log.error("阿里云短信发送失败 detail=%s", exc)
        raise SmsError("验证码发送失败，请稍后重试", f"aliyun: {exc}") from exc
    body = getattr(resp, "body", None)
    log.info("阿里云短信返回 code=%s message=%s",
             getattr(body, "code", None), getattr(body, "message", None))
    if getattr(body, "code", "") != "OK":
        raise SmsError("验证码发送失败，请稍后重试",
                       f"aliyun code={getattr(body, 'code', '')}")


def _send_tencent(phone: str, code: str) -> None:
    """腾讯云 sms v20210111；手机号必须带 +86 区号。"""
    try:
        from tencentcloud.common import credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.sms.v20210111 import models as sms_models
        from tencentcloud.sms.v20210111 import sms_client
    except ImportError as exc:
        raise SmsError("短信通道未开通，请使用邮箱", f"tencent sdk missing: {exc}") from exc

    cred = credential.Credential(SMS_ACCESS_KEY_ID, SMS_ACCESS_KEY_SECRET)
    http_profile = HttpProfile(endpoint="sms.tencentcloudapi.com")
    client_profile = ClientProfile(httpProfile=http_profile)
    client = sms_client.SmsClient(cred, SMS_REGION, client_profile)
    number = phone if phone.startswith("+") else f"+86{phone}"
    req = sms_models.SendSmsRequest(
        SmsSdkAppId=SMS_APP_ID, SignName=SMS_SIGN_NAME,
        TemplateId=SMS_TEMPLATE_CODE, TemplateParamSet=[code],
        PhoneNumberSet=[number])
    try:
        resp = client.SendSms(req)
    except Exception as exc:
        log.error("腾讯云短信发送失败 detail=%s", exc)
        raise SmsError("验证码发送失败，请稍后重试", f"tencent: {exc}") from exc
    status = getattr(resp, "SendStatusSet", None) or []
    first = status[0] if status else None
    log.info("腾讯云短信返回 code=%s message=%s",
             getattr(first, "Code", None), getattr(first, "Message", None))
    if not first or getattr(first, "Code", "") != "Ok":
        raise SmsError("验证码发送失败，请稍后重试",
                       f"tencent code={getattr(first, 'Code', '')}")
