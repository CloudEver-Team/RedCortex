#!/usr/bin/env bash
##############################################################################
# start.sh — 统一启动入口
#
# 用法:
#   bash scripts/start.sh               # 调试模式（手动创建任务）
#   bash scripts/start.sh competition   # 赛题模式（自动启动竞赛调度）
#
# 两种模式都会:
#   1. 启动 MCP 容器（mcp-sandbox）
#   2. 启动宿主机多智能体系统（FastAPI）
#
# 赛题模式额外:
#   3. 自动启动竞赛调度器（参数读自 config.yml competition 节）
##############################################################################
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
MODE="${1:-debug}"
HOST_PORT="8088"
MCP_PORT="8089"

# 清除代理设置，避免本地服务请求被代理拦截
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY no_proxy NO_PROXY 2>/dev/null || true

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*" >&2; }

if [[ "${MODE}" != "debug" && "${MODE}" != "competition" ]]; then
    echo "用法: $0 [debug|competition]"
    exit 1
fi

info "模式: ${MODE}"

# ── Step 1: 启动 MCP 容器 ──────────────────────────────────────

info "启动 MCP 容器..."
bash "${SCRIPT_DIR}/mcp_container.sh" start

# ── Step 2: 等待 MCP 服务就绪 ──────────────────────────────────

info "等待 MCP 服务就绪 (端口 ${MCP_PORT})..."
for i in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${MCP_PORT}/" 2>/dev/null || echo "000")
    if [[ "${code}" =~ ^(200|404|405)$ ]]; then
        info "MCP 服务已就绪"
        break
    fi
    if [[ $i -eq 30 ]]; then
        error "MCP 服务启动超时，请检查日志: bash scripts/mcp_container.sh logs"
        exit 1
    fi
    sleep 2
done

# ── Step 3: 启动主服务 ─────────────────────────────────────────

cd "${PROJECT_ROOT}"

if [[ "${MODE}" == "competition" ]]; then
    info "赛题模式: 后台启动主服务..."
    bash "${SCRIPT_DIR}/start_workflow.sh" &
    WORKFLOW_PID=$!

    # 等待 FastAPI 就绪
    info "等待主服务就绪 (端口 ${HOST_PORT})..."
    for i in $(seq 1 60); do
        code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${HOST_PORT}/" 2>/dev/null || echo "000")
        if [[ "${code}" =~ ^(200|404|405)$ ]]; then
            info "主服务已就绪"
            break
        fi
        if [[ $i -eq 60 ]]; then
            error "主服务启动超时"
            exit 1
        fi
        sleep 2
    done

    # ── Step 4: 启动竞赛调度器 ────────────────────────────────
    info "启动竞赛调度器 (参数读自 config.yml)..."
    python3 "${SCRIPT_DIR}/run_competition.py" start --follow

    # 竞赛结束后等待主服务
    wait "${WORKFLOW_PID}" 2>/dev/null || true
else
    info "调试模式: 前台启动主服务..."
    info "Web UI:  http://127.0.0.1:${HOST_PORT}/"
    info "MCP 服务: http://127.0.0.1:${MCP_PORT}/"
    info "按 Ctrl+C 停止主服务（MCP 容器继续运行）"
    exec bash "${SCRIPT_DIR}/start_workflow.sh"
fi
