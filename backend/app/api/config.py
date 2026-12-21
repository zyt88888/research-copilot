"""运行时 AI 配置接口：登录用户可填写自己的 OpenAI 兼容密钥，密钥不回显。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import get_current_user
from ..services import appconfig

router = APIRouter(prefix="/api/config", tags=["config"])


@router.get("/ai")
def ai_config(user: dict = Depends(get_current_user)):
    return appconfig.public_view()


_MODEL_KEYS = ("llm_base_url", "llm_model", "llm_temperature", "llm_max_tokens",
               "embedding_provider", "embedding_api_key", "embedding_base_url",
               "embedding_model")


@router.put("/ai")
def save_ai_config(payload: dict, user: dict = Depends(get_current_user)):
    """保存 AI 配置。

    密钥采用「首次写入 + 持有者才可改」策略：演示环境里任何登录用户都能看到设置页，
    若允许随意覆盖密钥/模型，一次误操作就会让所有人的在线能力全部失效。
    因此：
    - 未配置过密钥时：任何登录用户可首次写入（bootstrap）；
    - 已配置后：只有能提供当前密钥的人才能修改或轮换。
    """
    allowed = {"llm_api_key", "llm_api_key_confirm", *_MODEL_KEYS}
    if not payload or not any(k in payload for k in allowed):
        raise HTTPException(status_code=400, detail="没有可保存的配置项")
    provider = str(payload.get("embedding_provider") or "").strip()
    if provider and provider not in ("auto", "api", "local", "hash"):
        raise HTTPException(status_code=400, detail="embedding_provider 只能是 auto/api/local/hash")

    stored = appconfig.get("llm_api_key")
    confirm = str(payload.get("llm_api_key_confirm") or "").strip()
    new_key = str(payload.get("llm_api_key") or "").strip()
    touched_model = any(k in payload for k in _MODEL_KEYS)
    key_changed = bool(new_key) and new_key != stored

    if stored:
        # 已有密钥：改动模型配置或轮换密钥都需要出示当前密钥
        if (touched_model or key_changed) and confirm != stored:
            raise HTTPException(
                status_code=403,
                detail="AI 配置已存在，请先输入当前密钥再修改（当前密钥由部署方持有）")

    values = {k: payload[k] for k in allowed if k in payload and k != "llm_api_key_confirm"}
    if key_changed:
        values["llm_api_key"] = new_key
    try:
        appconfig.set_many(values)
        if key_changed:
            appconfig.record_setter(user.get("id", ""))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"配置保存失败：{exc}")
    return appconfig.public_view()
