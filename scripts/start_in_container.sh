#!/usr/bin/env bash
##############################################################################
# start_in_container.sh — 容器内一键启动多智能体渗透测试系统
#
# 启动内容:
#   1. FastAPI 主应用 (含嵌入式 MCP)  — 端口 8088
#   2. 浏览器服务 (可选)              — 端口 9222
#
# 用法:
#   bash scripts/start_in_container.sh           # 启动全部
#   bash scripts/start_in_container.sh --no-browser  # 不启动浏览器
#
# 启动后:
#   - Web UI:  http://127.0.0.1:8088/
#   - MCP:     http://127.0.0.1:8088/mcp/
#   - 通过 Web UI 或 API 创建任务
##############################################################################
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PORT:-8088}"
BROWSER_PORT="${BROWSER_PORT:-9222}"
START_BROWSER=true

for arg in "$@"; do
    case "$arg" in
        --no-browser) START_BROWSER=false ;;
        --port=*)     PORT="${arg#*=}" ;;
        *)            echo "未知参数: $arg"; exit 1 ;;
    esac
done

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'
info()  { echo -e "${GREEN}[✓]${NC} $*"; }
warn()  { echo -e "${YELLOW}[!]${NC} $*"; }

cd "${PROJECT_ROOT}"

# ── 激活 venv ──────────────────────────────────────────
if [[ -f /opt/venv/bin/activate ]]; then
    source /opt/venv/bin/activate
    info "已激活 /opt/venv"
fi

# ── 安装依赖 ───────────────────────────────────────────
info "安装依赖..."
pip install -q -r requirements.txt 2>/dev/null || python3 -m pip install -q -r requirements.txt
pip install -q -e ./toolset 2>/dev/null || python3 -m pip install -q -e ./toolset
pip install -q ipykernel fastapi "fastmcp>=2.13.0.2" "jupyter-client>=8.6.3" "nbformat>=5.10.4" 2>/dev/null || true
python3 -m ipykernel install --user --name python3 --display-name "Python 3" 2>/dev/null || true
info "依赖安装完成"

# ── 环境变量 ───────────────────────────────────────────
export PYTHONPATH="${PROJECT_ROOT}:${PYTHONPATH:-}"
export MCP_BASE_URL="http://127.0.0.1:${PORT}/mcp/"
export BROWSER_PORT
export BROWSER_CDP_URL="${BROWSER_CDP_URL:-http://127.0.0.1:${BROWSER_PORT}}"

mkdir -p "${PROJECT_ROOT}/data/tasks"

# ── 清理函数 ───────────────────────────────────────────
BROWSER_PID=""
cleanup() {
    if [[ -n "${BROWSER_PID}" ]] && kill -0 "${BROWSER_PID}" 2>/dev/null; then
        info "停止浏览器服务 (pid=${BROWSER_PID})"
        kill "${BROWSER_PID}" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

# ── 启动浏览器服务 ─────────────────────────────────────
if [[ "${START_BROWSER}" == "true" ]] && [[ -f "${PROJECT_ROOT}/service/browser.py" ]]; then
    python3 service/browser.py --port "${BROWSER_PORT}" &
    BROWSER_PID=$!
    info "浏览器服务已启动 (端口 ${BROWSER_PORT})"
fi

# ── 启动信息 ───────────────────────────────────────────
echo ""
echo -e "${GREEN}════════════════════════════════════════${NC}"
echo -e "${GREEN}  多智能体渗透测试系统${NC}"
echo -e "${GREEN}════════════════════════════════════════${NC}"
echo -e "  Web UI:  http://0.0.0.0:${PORT}/"
echo -e "  MCP:     http://127.0.0.1:${PORT}/mcp/"
echo -e "  浏览器:  ${BROWSER_CDP_URL}"
echo -e "${GREEN}════════════════════════════════════════${NC}"
echo ""

# ── 启动主应用 ─────────────────────────────────────────
exec python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port "${PORT}"
