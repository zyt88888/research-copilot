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

# ---- 扫码登录（微信开放平台 · 网站应用 / QQ 互联）----
# 两组凭据都需要企业主体与已备案的回调域名，申请入口见 README 6.13。
# 未填时对应通道在 /api/auth/channels 里是 ready:false 并列出缺哪几项，
# 前端不渲染入口——不做「能点但一定失败」的按钮。
WECHAT_APP_ID = os.getenv("WECHAT_APP_ID", "").strip()
WECHAT_APP_SECRET = os.getenv("WECHAT_APP_SECRET", "").strip()
QQ_APP_ID = os.getenv("QQ_APP_ID", "").strip()
QQ_APP_KEY = os.getenv("QQ_APP_KEY", "").strip()
# 回调地址前缀，必须与平台后台登记的域名逐字一致（含端口）。
# 留空时退回 FRONTEND_ORIGIN；不能用请求 Host 推导：反代后面会推成容器内地址。
OAUTH_REDIRECT_BASE = os.getenv("OAUTH_REDIRECT_BASE", "").strip()
# 票据有效期：授权页停留太久（扫码后又走开）就不该还能换 token。
OAUTH_STATE_TTL = int(os.getenv("OAUTH_STATE_TTL", "600"))
# 演示通道：本站自己签发的扫码身份，用来在没有微信/QQ 资质的环境里
# 把「出码→手机确认→PC 登录→补资料」整条链路跑通并被自动化测试覆盖。
# 生产环境必须显式打开（默认关闭），因为它等价于「点一下就能建号」。
OAUTH_DEMO_ENABLED = os.getenv("OAUTH_DEMO_ENABLED", "0") == "1"

# ---- 反向代理与配额 ----
# 只有来自这些地址的请求才相信 X-Forwarded-For。默认包含回环与私有网段：
# docker-compose 里后端只在内网、由 web 容器（同网段）转发，属于这个范围。
# 若把后端直接暴露到公网，必须把这里收窄成实际的反代地址，否则攻击者
# 每次伪造一个 XFF 就能绕过所有按 IP 的限流（这是改造前实测能绕过的点）。
TRUSTED_PROXIES = tuple(
    p.strip() for p in os.getenv(
        "TRUSTED_PROXIES",
        "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16").split(",")
    if p.strip())

# 配额（0 表示不限）。默认值按「一个人正常科研用量」留足余量，
# 目的是拦住「无限注册游客 → 无限上传 → 磁盘打满」这类滥用，不是卡正常用户。
GUEST_PER_IP_HOUR = int(os.getenv("GUEST_PER_IP_HOUR", "5"))
MAX_PAPERS_PER_USER = int(os.getenv("MAX_PAPERS_PER_USER", "500"))
MAX_STORAGE_MB_PER_USER = int(os.getenv("MAX_STORAGE_MB_PER_USER", "5000"))
CODE_RUNS_PER_HOUR = int(os.getenv("CODE_RUNS_PER_HOUR", "60"))
CHAT_PER_MINUTE = int(os.getenv("CHAT_PER_MINUTE", "30"))
