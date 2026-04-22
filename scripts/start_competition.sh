#!/usr/bin/env bash
##############################################################################
# start_competition.sh — 一键启动竞赛系统
#
# 用法：
#   bash scripts/start_competition.sh           # 启动沙箱 + Web 服务
#   bash scripts/start_competition.sh --start   # 启动后自动启动竞赛调度器
##############################################################################
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${PROJECT_ROOT}"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*" >&2; }

# 激活 Python 虚拟环境
if [[ -f "${PROJECT_ROOT}/.venv/bin/activate" ]]; then
    source "${PROJECT_ROOT}/.venv/bin/activate"
    info "已激活 venv: $(which python3)"
fi

WEB_PORT="${WEB_PORT:-9090}"
POOL_SIZE="${POOL_SIZE:-3}"

# ── Step 1: 启动沙箱容器池 ─────────────────────────────────────
info "Step 1/3: 启动沙箱容器池 (${POOL_SIZE} 个)..."
bash scripts/mcp_container.sh start-pool "${POOL_SIZE}"

# ── Step 2: 等待 MCP 服务就绪 ──────────────────────────────────
info "Step 2/3: 等待 MCP 服务就绪..."
BASE_PORT=8089
ready=0
for attempt in $(seq 1 30); do
    all_ok=true
    for i in $(seq 1 "${POOL_SIZE}"); do
        port=$((BASE_PORT + i - 1))
        code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${port}/mcp/" 2>/dev/null || echo "000")
        if ! [[ "${code}" =~ ^(200|404|405)$ ]]; then
            all_ok=false
            break
        fi
    done
    if ${all_ok}; then
        ready=1
        break
    fi
    sleep 2
done

if [[ ${ready} -eq 1 ]]; then
    info "所有 MCP 服务已就绪 ✅"
else
    warn "部分 MCP 服务未就绪，继续启动 Web（可能需要手动排查）"
    bash scripts/mcp_container.sh pool-status "${POOL_SIZE}"
fi

# ── Step 3: 启动 Web 服务 ──────────────────────────────────────
info "Step 3/3: 启动 Web 服务 (端口 ${WEB_PORT})..."
export WEB_STRICT_STARTUP=0
export PYTHONPATH="${PROJECT_ROOT}"

# 检查端口是否被占用
if ss -tlnp 2>/dev/null | grep -q ":${WEB_PORT} "; then
    warn "端口 ${WEB_PORT} 已被占用，尝试结束旧进程..."
    # 找到占用端口的 PID
    old_pid=$(ss -tlnp 2>/dev/null | grep ":${WEB_PORT} " | grep -oP 'pid=\K[0-9]+' | head -1 || true)
    if [[ -n "${old_pid}" ]]; then
        kill "${old_pid}" 2>/dev/null || true
        sleep 2
    fi
fi

# 后台启动 uvicorn
nohup python3 -m uvicorn src.web.server:app \
    --host 0.0.0.0 \
    --port "${WEB_PORT}" \
    --log-level info \
    > "${PROJECT_ROOT}/data/web_server.log" 2>&1 &

WEB_PID=$!
echo "${WEB_PID}" > "${PROJECT_ROOT}/data/web_server.pid"
sleep 3

if kill -0 "${WEB_PID}" 2>/dev/null; then
    info "Web 服务已启动 ✅ (PID=${WEB_PID})"
    info "Dashboard: http://$(hostname -I | awk '{print $1}'):${WEB_PORT}"
    info "日志: tail -f ${PROJECT_ROOT}/data/web_server.log"
else
    error "Web 服务启动失败，查看日志："
    tail -20 "${PROJECT_ROOT}/data/web_server.log"
    exit 1
fi

# ── 可选: 自动启动竞赛调度器 ──────────────────────────────────
if [[ "${1:-}" == "--start" ]]; then
    info "等待 Web 服务完全就绪..."
    sleep 5
    info "启动 Decision Agent (使用 config.yml 配置)..."
    curl -s -X POST "http://127.0.0.1:${WEB_PORT}/api/decision/start" \
        -H "Content-Type: application/json" \
        -d '{}' | python3 -m json.tool 2>/dev/null || echo "(响应解析失败)"
    info "Decision Agent 已启动，查看状态："
    info "  curl http://127.0.0.1:${WEB_PORT}/api/decision/status"
fi

echo ""
info "=== 竞赛系统启动完成 ==="
info "常用命令："
info "  查看 DA 状态:  curl http://127.0.0.1:${WEB_PORT}/api/decision/status"
info "  启动竞赛:      curl -X POST http://127.0.0.1:${WEB_PORT}/api/decision/start -H 'Content-Type: application/json' -d '{\"target_levels\":[3,4],\"max_parallel\":3}'"
info "  停止竞赛:      curl -X POST http://127.0.0.1:${WEB_PORT}/api/decision/stop"
info "  查看日志:      tail -f ${PROJECT_ROOT}/data/web_server.log"
info "  停止 Web:      kill \$(cat ${PROJECT_ROOT}/data/web_server.pid)"
info "  停止沙箱:      bash scripts/mcp_container.sh stop-pool ${POOL_SIZE}  # 只停止，不删除容器"
