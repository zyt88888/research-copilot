"""运行时 AI 配置：密钥存服务端 DB，前端只读脱敏视图。

线上部署原先在 start.sh 里写死 LLM_API_KEY=""，导致普通用户（包括演示账号）
无法自行启用在线模型。这里把配置迁移到数据库：
- 只有登录用户能改；密钥不回显，只返回 configured=true 与掩码；
- llm / embeddings 每次调用都读这里，改完立即生效，无需改代码或重启；
- 环境变量优先级更高：部署平台若注入了 LLM_API_KEY，仍按平台配置运行。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

from .. import db
from ..settings import (EMBEDDING_API_KEY, EMBEDDING_BASE_URL, EMBEDDING_DIM,
                        EMBEDDING_MODEL, EMBEDDING_PROVIDER, LLM_API_KEY,
                        LLM_BASE_URL, LLM_MAX_TOKENS, LLM_MODEL, LLM_TEMPERATURE)

_CACHE: dict[str, str] = {}
_LOCK = threading.Lock()
_DEFAULTS = {
    "llm_api_key": LLM_API_KEY,
    "llm_base_url": LLM_BASE_URL,
    "llm_model": LLM_MODEL,
    "llm_temperature": str(LLM_TEMPERATURE),
    "llm_max_tokens": str(LLM_MAX_TOKENS),
    "embedding_provider": EMBEDDING_PROVIDER,
    "embedding_api_key": EMBEDDING_API_KEY,
    "embedding_base_url": EMBEDDING_BASE_URL,
    "embedding_model": EMBEDDING_MODEL,
    "embedding_dim": str(EMBEDDING_DIM),
}
_SECRET_KEYS = {"llm_api_key", "embedding_api_key"}


def _reload() -> dict[str, str]:
    try:
        with db.get_conn() as conn:
            rows = conn.execute("SELECT key, value FROM app_config").fetchall()
        return {r["key"]: r["value"] for r in rows}
    except Exception:
        return {}


def get(key: str, default: str = "") -> str:
    with _LOCK:
        if key not in _CACHE:
            _CACHE.clear()
            _CACHE.update(_reload())
        return _CACHE.get(key) or _DEFAULTS.get(key, default)


def effective() -> dict[str, str]:
    with _LOCK:
        if not _CACHE:
            _CACHE.update(_reload())
        merged = dict(_DEFAULTS)
        merged.update(_CACHE)
        return merged


def record_setter(user_id: str) -> None:
    """记录密钥由谁在什么时候写入（只留用户 id，不留个人信息）。"""
    with db.get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_config (key, value) VALUES (?, ?)",
            ("llm_api_key_set_at", datetime.now(timezone.utc).isoformat()))
        conn.execute(
            "INSERT OR REPLACE INTO app_config (key, value) VALUES (?, ?)",
            ("llm_api_key_set_by", str(user_id or "")))


def set_many(values: dict[str, str]) -> None:
    """写入非空字段；传空字符串表示清除该项。"""
    allowed = set(_DEFAULTS)
    clean = {k: str(v or "").strip() for k, v in values.items() if k in allowed}
    with db.get_conn() as conn:
        for k, v in clean.items():
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value) VALUES (?,?)", (k, v))
    with _LOCK:
        _CACHE.clear()


def public_view() -> dict:
    cfg = effective()
    out: dict = {}
    for k, v in cfg.items():
        if k in _SECRET_KEYS:
            out[k] = bool(v)
            out[k + "_mask"] = (v[:4] + "****" + v[-4:]) if len(v) > 10 else ("****" if v else "")
        elif k == "embedding_dim":
            out[k] = int(v or 384)
        elif k in ("llm_temperature", "llm_max_tokens"):
            out[k] = float(v) if k == "llm_temperature" else int(v)
        else:
            out[k] = v
    out["llm_enabled"] = bool(cfg.get("llm_api_key"))
    out["embedding_effective"] = (
        "api" if cfg.get("embedding_provider") == "auto" and cfg.get("embedding_api_key")
        else cfg.get("embedding_provider"))
    return out
