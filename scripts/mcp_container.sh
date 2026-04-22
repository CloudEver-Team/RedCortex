#!/usr/bin/env bash
##############################################################################
# mcp_container.sh — 单独管理 MCP 容器的工具脚本
#
# 用法：
#   bash scripts/mcp_container.sh start    # 启动容器 + MCP
#   bash scripts/mcp_container.sh stop     # 停止容器（保留容器和已安装依赖）
#   bash scripts/mcp_container.sh restart  # 重启
#   bash scripts/mcp_container.sh logs     # 查看 MCP 日志
#   bash scripts/mcp_container.sh shell    # 进入容器 shell
#   bash scripts/mcp_container.sh status   # 检查状态
##############################################################################
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MCP_PORT="${MCP_PORT:-8089}"
CONTAINER_NAME="${CONTAINER_NAME:-mcp-sandbox}"
CONTAINER_IMAGE="${CONTAINER_IMAGE:-tpt-kali-sandbox:latest}"
CONTAINER_WORKDIR="/root/RedCortex"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*" >&2; }

container_exists() {
    local name="$1"
    docker ps -aq --filter "name=^${name}$" | grep -q .
}

container_running() {
    local name="$1"
    docker ps -q --filter "name=^${name}$" | grep -q .
}

container_runtime_ready() {
    local name="$1"
    docker exec -w / "${name}" bash -lc "
        [[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate
        python3 -c 'import mcp, ipykernel, jupyter_client, nbformat' >/dev/null 2>&1 &&
        python3 -m jupyter kernelspec list 2>/dev/null | grep -q 'python3'
    " >/dev/null 2>&1
}

bootstrap_container_deps() {
    local name="$1"
    docker exec -w / "${name}" bash -s <<EOF
set -e
cd ${CONTAINER_WORKDIR}
[[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate

run_install() {
    local seconds="\$1"
    local command="\$2"
    if command -v timeout >/dev/null 2>&1; then
        timeout "\${seconds}" bash -lc "\${command}"
    else
        bash -lc "\${command}"
    fi
}

if python3 -c "import mcp, ipykernel, jupyter_client, nbformat" >/dev/null 2>&1; then
    echo "[INFO] Python MCP dependencies already available"
else
    run_install 240 "pip install -r requirements.txt -q 2>/dev/null || python3 -m pip install -r requirements.txt -q"
fi

run_install 120 "pip install -e ./toolset -q 2>/dev/null || python3 -m pip install -e ./toolset -q"

if python3 -c "import ipykernel" >/dev/null 2>&1; then
    echo "[INFO] ipykernel already available"
else
    run_install 240 "pip install ipykernel -q 2>/dev/null || python3 -m pip install ipykernel -q"
fi

python3 -m ipykernel install --user --name python3 --display-name 'Python 3' 2>/dev/null || true
python3 -m jupyter kernelspec list 2>/dev/null | grep -q 'python3'
mkdir -p ${CONTAINER_WORKDIR}/data/sandbox/kernels
EOF
}

start_mcp_process() {
    local name="$1"
    local port="$2"
    docker exec -w / -d "${name}" bash -c "
        cd ${CONTAINER_WORKDIR}
        [[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate
        export PYTHONPATH=${CONTAINER_WORKDIR}
        nohup python3 service/python_executor_mcp.py --host 0.0.0.0 --port ${port} \
            > ${CONTAINER_WORKDIR}/data/mcp_server_${name}.log 2>&1 &
        echo \$! > ${CONTAINER_WORKDIR}/data/mcp_server_${name}.pid
    "
}

cmd_start() {
    info "启动 MCP 容器..."

    if container_running "${CONTAINER_NAME}"; then
        warn "容器已在运行"
        if ! container_runtime_ready "${CONTAINER_NAME}"; then
            warn "容器运行时不完整，补装 MCP/Jupyter 依赖..."
            bootstrap_container_deps "${CONTAINER_NAME}"
        fi
        cmd_status
        return
    fi

    if container_exists "${CONTAINER_NAME}"; then
        info "发现已存在的停止容器 ${CONTAINER_NAME}，直接启动并保留已有依赖..."
        docker start "${CONTAINER_NAME}" >/dev/null
        bootstrap_container_deps "${CONTAINER_NAME}"
    else
        docker run -dit \
            --name "${CONTAINER_NAME}" \
            -w "${CONTAINER_WORKDIR}" \
            -p "${MCP_PORT}:${MCP_PORT}" \
            -v "${PROJECT_ROOT}:${CONTAINER_WORKDIR}" \
            -e "PYTHONPATH=${CONTAINER_WORKDIR}" \
            -e "MCP_PORT=${MCP_PORT}" \
            "${CONTAINER_IMAGE}" \
            bash

        info "容器已创建，正在安装依赖..."
        bootstrap_container_deps "${CONTAINER_NAME}"
    fi

    info "启动 MCP 服务 (端口 ${MCP_PORT})..."

    start_mcp_process "${CONTAINER_NAME}" "${MCP_PORT}"
    docker exec -w / "${CONTAINER_NAME}" bash -c "cp ${CONTAINER_WORKDIR}/data/mcp_server_${CONTAINER_NAME}.pid ${CONTAINER_WORKDIR}/data/mcp_server.pid 2>/dev/null || true"

    sleep 3
    cmd_status
}

cmd_stop() {
    info "停止 MCP 容器（保留容器和已安装依赖）..."
    docker stop "${CONTAINER_NAME}" 2>/dev/null || true
    info "容器已停止但未删除"
}

cmd_restart() {
    cmd_stop
    sleep 1
    cmd_start
}

cmd_logs() {
    local log_file="${PROJECT_ROOT}/data/mcp_server.log"
    if [[ -f "${log_file}" ]]; then
        tail -f "${log_file}"
    else
        warn "日志文件不存在: ${log_file}"
        warn "尝试查看容器日志..."
        docker logs -f "${CONTAINER_NAME}" 2>/dev/null || error "容器不存在"
    fi
}

cmd_shell() {
    info "进入容器 shell..."
    docker exec -w / -it "${CONTAINER_NAME}" bash -c "
        [[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate
        cd ${CONTAINER_WORKDIR}
        export PYTHONPATH=${CONTAINER_WORKDIR}
        exec bash
    "
}

cmd_status() {
    echo ""
    # 容器状态
    if container_running "${CONTAINER_NAME}"; then
        info "容器: ${GREEN}运行中${NC}"
    elif container_exists "${CONTAINER_NAME}"; then
        warn "容器: 已停止（未删除，可用 start 复用）"
        return 1
    else
        error "容器: 不存在"
        return 1
    fi

    # MCP 进程
    local mcp_pid
    mcp_pid=$(docker exec -w / "${CONTAINER_NAME}" cat ${CONTAINER_WORKDIR}/data/mcp_server.pid 2>/dev/null || echo "")
    if [[ -n "${mcp_pid}" ]] && docker exec -w / "${CONTAINER_NAME}" kill -0 "${mcp_pid}" 2>/dev/null; then
        info "MCP 进程: ${GREEN}运行中${NC} (PID=${mcp_pid})"
    else
        warn "MCP 进程: 未运行"
    fi

    # HTTP 健康检查
    local http_code
    http_code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${MCP_PORT}/mcp/" 2>/dev/null || echo "000")
    if [[ "${http_code}" =~ ^(200|404|405)$ ]]; then
        info "MCP HTTP: ${GREEN}可达${NC} (端口 ${MCP_PORT}, HTTP ${http_code})"
    else
        warn "MCP HTTP: 不可达 (端口 ${MCP_PORT}, HTTP ${http_code})"
    fi
    echo ""
}

cmd_start_pool() {
    local count="${1:-3}"
    local base_port="${MCP_PORT}"
    info "启动 ${count} 个沙箱容器池..."

    for i in $(seq 1 "${count}"); do
        local name="mcp-sandbox-${i}"
        local port=$((base_port + i - 1))

        if container_running "${name}"; then
            info "容器 ${name} 已在运行 (端口 ${port})，确保 MCP 服务启动..."
            local force_restart=0
            if ! container_runtime_ready "${name}"; then
                warn "  容器 ${name} 缺少 MCP/Jupyter 运行时，补装依赖..."
                bootstrap_container_deps "${name}"
                force_restart=1
            fi
            # 尝试启动/重启 MCP（进程可能已死）
            local existing_pid
            existing_pid=$(docker exec -w / "${name}" cat ${CONTAINER_WORKDIR}/data/mcp_server_${name}.pid 2>/dev/null || echo "")
            if [[ "${force_restart}" -eq 0 && -n "${existing_pid}" ]] && docker exec -w / "${name}" kill -0 "${existing_pid}" 2>/dev/null; then
                info "  MCP 进程已在运行 (PID=${existing_pid})"
            else
                if [[ -n "${existing_pid}" ]]; then
                    docker exec -w / "${name}" kill "${existing_pid}" 2>/dev/null || true
                    sleep 1
                fi
                info "  MCP 进程未运行，重新启动..."
                start_mcp_process "${name}" "${port}"
                info "  ✅ MCP 已重启"
            fi
            continue
        fi

        if container_exists "${name}"; then
            info "容器 ${name} 已存在但未运行，直接启动并保留已有依赖..."
            docker start "${name}" >/dev/null
            bootstrap_container_deps "${name}"
        else
            docker run -dit \
                --name "${name}" \
                -w "${CONTAINER_WORKDIR}" \
                -p "${port}:${port}" \
                -v "${PROJECT_ROOT}:${CONTAINER_WORKDIR}" \
                -e "PYTHONPATH=${CONTAINER_WORKDIR}" \
                -e "MCP_PORT=${port}" \
                "${CONTAINER_IMAGE}" \
                bash

            info "容器 ${name} 已创建，安装依赖..."
            bootstrap_container_deps "${name}"
        fi

        info "启动 MCP 服务 ${name} (端口 ${port})..."
        start_mcp_process "${name}" "${port}"

        info "✅ ${name} 就绪 (端口 ${port})"
    done

    sleep 3
    cmd_pool_status "${count}"
}

cmd_stop_pool() {
    local count="${1:-3}"
    info "停止 ${count} 个沙箱容器（保留容器和已安装依赖）..."
    for i in $(seq 1 "${count}"); do
        local name="mcp-sandbox-${i}"
        docker stop "${name}" 2>/dev/null || true
    done
    info "容器池已停止但未删除"
}

cmd_pool_status() {
    local count="${1:-3}"
    local base_port="${MCP_PORT}"
    echo ""
    for i in $(seq 1 "${count}"); do
        local name="mcp-sandbox-${i}"
        local port=$((base_port + i - 1))
        if container_running "${name}"; then
            local http_code
            http_code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${port}/mcp/" 2>/dev/null || echo "000")
            if [[ "${http_code}" =~ ^(200|404|405)$ ]]; then
                info "${name}: ${GREEN}运行中${NC} (端口 ${port}, MCP ${GREEN}可达${NC})"
            else
                warn "${name}: 运行中 (端口 ${port}, MCP 不可达)"
            fi
        elif container_exists "${name}"; then
            warn "${name}: 已停止（未删除，可用 start-pool 复用）"
        else
            error "${name}: 不存在"
        fi
    done
    echo ""
}

case "${1:-help}" in
    start)      cmd_start ;;
    stop)       cmd_stop ;;
    restart)    cmd_restart ;;
    logs)       cmd_logs ;;
    shell)      cmd_shell ;;
    status)     cmd_status ;;
    start-pool) cmd_start_pool "${2:-3}" ;;
    stop-pool)  cmd_stop_pool "${2:-3}" ;;
    pool-status) cmd_pool_status "${2:-3}" ;;
    *)
        echo "用法: $0 {start|stop|restart|logs|shell|status|start-pool|stop-pool|pool-status} [count]"
        exit 1
        ;;
esac
