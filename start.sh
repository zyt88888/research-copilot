#!/bin/sh
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"

# 选择可用的 Python 命令
if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi

# ---- 依赖自举（沙箱里不保证预装，缺什么装什么）----
cd "$ROOT/backend"
if ! "$PY" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  "$PY" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  "$PY" -m pip install --quiet -r requirements.txt || true
fi

cd "$ROOT/web"
if [ ! -d node_modules ]; then
  npm install --no-audit --no-fund || true
fi

# ---- 前端一次性构建 ----
# 平台可能复用沙箱里的旧 .next；固定一个新 distDir，确保这次源码一定被重新构建。
cd "$ROOT/web"
export NEXT_DIST_DIR=".next-v43"
if [ ! -f "$NEXT_DIST_DIR/BUILD_ID" ]; then
  NEXT_TELEMETRY_DISABLED=1 npx next build
fi

# ---- 后端 ----
cd "$ROOT/backend"
export DATA_DIR="$ROOT/data"
export DB_PATH="$ROOT/data/app.db"
export DATABASE_URL=""
# 运行时密钥由服务端配置库提供；若平台注入环境变量则优先沿用。
export LLM_API_KEY="${LLM_API_KEY:-}"
export EMBEDDING_API_KEY=""
export EMBEDDING_PROVIDER="${EMBEDDING_PROVIDER:-hash}"
export COOKIE_SECURE=0
export NEXT_TELEMETRY_DISABLED=1
export OAUTH_DEMO_ENABLED=0
export DEMO_PROXY=1
export TRUSTED_PROXIES="127.0.0.1,::1"
export BACKEND_INTERNAL="http://127.0.0.1:8000"
export GUEST_PER_IP_HOUR=100000
export PORT="${PORT:-3000}"

"$PY" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 &
BACK_PID=$!

# 等待后端就绪（最多 120s）
i=0
while [ "$i" -lt 60 ]; do
  if "$PY" -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=2).status==200 else 1)" >/dev/null 2>&1; then
    break
  fi
  i=$((i+1))
  sleep 2
done

cd "$ROOT/web"
npx next start -p "$PORT" -H 0.0.0.0 &
WEB_PID=$!

trap 'kill $BACK_PID $WEB_PID 2>/dev/null || true' TERM INT
wait -n 2>/dev/null || wait $WEB_PID
