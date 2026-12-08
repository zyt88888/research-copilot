"""全局配置：全部通过环境变量注入，密钥不落库、不进代码。"""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent

if load_dotenv:
    load_dotenv(REPO_DIR / ".env")
    load_dotenv(BACKEND_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", REPO_DIR / "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
CACHE_DIR = DATA_DIR / "cache"
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "app.db"))

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ---- LLM：任意 OpenAI 兼容网关（DeepSeek / Qwen / OpenAI / 本地 vLLM 均可）----
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat")
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.2"))
LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT", "120"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "2048"))

# ---- Embedding：auto=有 API Key 走 API，否则本地哈希（离线可用）----
EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "auto")  # auto|api|local|hash
EMBEDDING_BASE_URL = os.getenv("EMBEDDING_BASE_URL", LLM_BASE_URL).rstrip("/")
EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", LLM_API_KEY)
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")
EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "384"))

# ---- 检索与 RAG ----
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "900"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "120"))
RETRIEVE_TOP_K = int(os.getenv("RETRIEVE_TOP_K", "8"))
DUP_THRESHOLD = float(os.getenv("DUP_THRESHOLD", "0.45"))
REF_MATCH_THRESHOLD = float(os.getenv("REF_MATCH_THRESHOLD", "0.72"))

# ---- OCR：可选依赖，未安装时扫描页会被标记而非静默失败 ----
OCR_ENABLED = os.getenv("OCR_ENABLED", "1") != "0"
OCR_LANG = os.getenv("OCR_LANG", "ch")
# 单篇 PDF 最多 OCR 的页数。PaddleOCR 约 3–5s/页（150dpi），整本扫描教材
# （几百页）若不设上限会连续识别十几分钟；超出部分标记为待识别，
# 已识别的页仍可正常检索。
OCR_MAX_PAGES = int(os.getenv("OCR_MAX_PAGES", "40"))

# 3000 是 `npm run dev` / 生产 web 容器的端口；3100 是 Playwright 兼容测试
# 专用的开发端口（web/playwright.config.ts）。浏览器直连 8000，必须放行。
CORS_ORIGINS = [o.strip() for o in os.getenv(
    "CORS_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000,"
    "http://localhost:3100,http://127.0.0.1:3100",
).split(",") if o.strip()]

OFFLINE_MODE = not bool(LLM_API_KEY)

# ---- 用户体系（阶段 B）----
# 会话有效期；Cookie 名与用户数据根目录都集中在这里，deps/auth/store 共用。
SESSION_TTL_DAYS = int(os.getenv("SESSION_TTL_DAYS", "7"))
GUEST_TTL_HOURS = int(os.getenv("GUEST_TTL_HOURS", "24"))
SESSION_COOKIE = os.getenv("SESSION_COOKIE", "rc_session")
# 生产必须开 Secure（只走 https）；本地 http 调试默认关闭，否则浏览器不回收 cookie。
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
# 前端地址（登录后回跳 / Origin 校验白名单）；与 CORS_ORIGINS 同源。
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", (CORS_ORIGINS[0] if CORS_ORIGINS else
                                                "http://localhost:3000"))
USERS_DIR = DATA_DIR / "users"


def user_dir(user_id: str) -> Path:
    """每个用户独立的文件根目录：uploads / thumbnails / figures 都挂在下面。

    文件系统层面就按用户分目录，比「全局目录 + 查库校验归属」少一层出错机会：
    即使某个接口忘了校验，路径里也没有别人的文件。
    """
    d = USERS_DIR / (user_id or "_anonymous")
    return d


def user_subdir(user_id: str, kind: str) -> Path:
    d = user_dir(user_id) / kind
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- 邮件验证码（默认主通道；未配置时注册链路直接报配置错误，不假装成功）----
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")   # 邮箱授权码，不是登录密码
SMTP_FROM_NAME = os.getenv("SMTP_FROM_NAME", "科研小助手")
SMTP_FROM_ADDR = os.getenv("SMTP_FROM_ADDR", SMTP_USER).strip()
SMTP_TIMEOUT = int(os.getenv("SMTP_TIMEOUT", "10"))

# ---- 短信通道（代码写全，资质未开通时明确拒绝）----
SMS_PROVIDER = os.getenv("SMS_PROVIDER", "").strip().lower()   # aliyun|tencent|""
SMS_SIGN_NAME = os.getenv("SMS_SIGN_NAME", "").strip()
SMS_TEMPLATE_CODE = os.getenv("SMS_TEMPLATE_CODE", "").strip()
SMS_APP_ID = os.getenv("SMS_APP_ID", "").strip()
SMS_ACCESS_KEY_ID = os.getenv("SMS_ACCESS_KEY_ID", "").strip()
SMS_ACCESS_KEY_SECRET = os.getenv("SMS_ACCESS_KEY_SECRET", "").strip()
SMS_REGION = os.getenv("SMS_REGION", "ap-guangzhou")
