# 部署指南：多智能体渗透测试系统

## 架构

```
┌─────────────────────────────────────────────┐
│           服务器 (193.112.206.192)            │
│                                             │
│  ┌───────────────────────────────────────┐  │
│  │  宿主机                                │  │
│  │  FastAPI 主应用 (端口 8088)              │  │
│  │  ├─ Web UI / Dashboard                │  │
│  │  ├─ Orchestrator (任务调度)              │  │
│  │  ├─ Decision Agent (比赛调度)           │  │
│  │  ├─ LLM Runtime (模型调用)              │  │
│  │  └─ Competition API (比赛接口)          │  │
│  │         │                              │  │
│  │         │ HTTP (MCP_BASE_URL)          │  │
│  │         ▼                              │  │
│  │  ┌─────────────────────────────────┐  │  │
│  │  │  tpt-kali-sandbox 容器           │  │  │
│  │  │  MCP Server (端口 8089)          │  │  │
│  │  │  ├─ Jupyter Kernel              │  │  │
│  │  │  ├─ Toolset (pentest/terminal)  │  │  │
│  │  │  ├─ nuclei + nuclei-templates   │  │  │
│  │  │  └─ Knowledge Search            │  │  │
│  │  └─────────────────────────────────┘  │  │
│  └───────────────────────────────────────┘  │
└─────────────────────────────────────────────┘
```

## 快速部署（一键脚本）

```bash
# 1. 上传项目到服务器
scp -r /root/tecent_penetration ubuntu@193.112.206.192:~/tecent_penetration

# 2. SSH 登录服务器
ssh ubuntu@193.112.206.192

# 3. 执行部署脚本
cd ~/tecent_penetration
bash scripts/deploy.sh
```

## 手动部署（分步）

### 步骤 1：上传项目

```bash
scp -r /root/tecent_penetration ubuntu@193.112.206.192:~/tecent_penetration
```

### 步骤 2：配置 .env

```bash
cd ~/tecent_penetration
cp .env.example .env
# 编辑 .env，确保以下配置正确：
# MCP_BASE_URL=http://127.0.0.1:8089/
# TOKENHUB_BASE_URL=http://10.0.0.24/59_7ilkx0w4/v1
# COMPETITION_SERVER_URL=http://10.0.0.44:8000
# COMPETITION_AGENT_TOKEN=<your_token>
```

### 步骤 3：启动 MCP 容器

```bash
bash scripts/mcp_container.sh start
bash scripts/mcp_container.sh status
```

### 步骤 4：启动主应用

```bash
pip install -r requirements.txt
export PYTHONPATH=$(pwd):$PYTHONPATH
export MCP_BASE_URL=http://127.0.0.1:8089/
python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port 8088
```

## MCP 容器管理

```bash
bash scripts/mcp_container.sh start    # 启动
bash scripts/mcp_container.sh stop     # 停止
bash scripts/mcp_container.sh restart  # 重启
bash scripts/mcp_container.sh logs     # 查看日志
bash scripts/mcp_container.sh shell    # 进入容器 shell
bash scripts/mcp_container.sh status   # 检查状态
```

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `HOST_PORT` | 8088 | 主应用端口 |
| `MCP_PORT` | 8089 | MCP 服务端口 |
| `MCP_BASE_URL` | `http://127.0.0.1:8089/` | Agent 访问 MCP 的地址 |
| `CONTAINER_NAME` | tpt-kali-sandbox | Docker 容器名 |
| `CONTAINER_IMAGE` | tpt-kali-sandbox:latest | Docker 镜像 |

## 排错

### MCP 连接失败
```bash
bash scripts/mcp_container.sh status
cat data/mcp_server.log
curl http://127.0.0.1:8089/
```

### 容器内工具不可用
```bash
bash scripts/mcp_container.sh shell
python3 -c "import toolset; print('OK')"
which nuclei && nuclei -version
```
