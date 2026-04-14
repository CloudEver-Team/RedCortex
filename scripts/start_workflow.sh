#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="8088"
BROWSER_PORT="${BROWSER_PORT:-9222}"
BROWSER_PID=""

# 清除代理设置，避免本地服务请求被代理拦截
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY no_proxy NO_PROXY 2>/dev/null || true

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 not found. Please install Python 3 first." >&2
  exit 1
fi

cd "${PROJECT_ROOT}"

if [[ ! -f "${PROJECT_ROOT}/.env" ]]; then
  cp "${PROJECT_ROOT}/.env.example" "${PROJECT_ROOT}/.env"
  echo "[info] .env not found. Copied from .env.example"
fi

echo "[info] Installing dependencies with python3"
python3 -m pip install --upgrade pip
python3 -m pip install -r requirements.txt
python3 -m pip install -e ./toolset
python3 -m pip install \
  "fastapi>=0.121.0" \
  "fastmcp>=2.13.0.2" \
  "ipykernel>=6.29.5" \
  "jupyter-client>=8.6.3" \
  "nbformat>=5.10.4" \
  "playwright>=1.55.0"

echo "[info] Registering Jupyter kernel for python3"
python3 -m ipykernel install --user --name python3 --display-name "Python 3"

mkdir -p "${PROJECT_ROOT}/data/tasks"

export PYTHONPATH="${PROJECT_ROOT}:${PYTHONPATH:-}"
export MCP_BASE_URL="http://127.0.0.1:${PORT}/mcp/"
export BROWSER_PORT
export BROWSER_CDP_URL="${BROWSER_CDP_URL:-http://127.0.0.1:${BROWSER_PORT}}"

cleanup() {
  if [[ -n "${BROWSER_PID}" ]] && kill -0 "${BROWSER_PID}" >/dev/null 2>&1; then
    echo "[info] Stopping browser service pid=${BROWSER_PID}"
    kill "${BROWSER_PID}" >/dev/null 2>&1 || true
  fi
}

trap cleanup EXIT INT TERM

echo "[info] Starting browser service on port ${BROWSER_PORT}"
python3 service/browser.py --port "${BROWSER_PORT}" &
BROWSER_PID=$!

echo "[info] Project root: ${PROJECT_ROOT}"
echo "[info] Python: $(command -v python3)"
echo "[info] Web UI: http://127.0.0.1:${PORT}/"
echo "[info] MCP service: ${MCP_BASE_URL}"
echo "[info] Browser CDP: ${BROWSER_CDP_URL}"
echo "[info] Starting FastAPI app"

python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port "${PORT}"
