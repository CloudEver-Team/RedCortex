# tecent_penetration_simple

这是一个围绕“全局拓扑文件 + 单节点信息文件”运行的精简版多智能体渗透工作流。

主流程是：读取 `topology.md` 和节点 Markdown -> 调用多个 Claude/Anthropic 兼容 agent -> 将有效信息回写到拓扑文件或节点文件 -> 在 Web UI 里实时查看节点状态、日志和文件内容。

## 工作流概览

- `information-gathering-main`：信息收集主 agent，负责判断“继续派发子任务”还是“保存已有发现”。
- `IG-01 ~ IG-05`：信息收集子 agent，分别做资产发现、协议分析、日志取证、配置审计、威胁情报整理。
- `path-planner`：根据当前拓扑和节点事实规划下一步攻击路径。
- `exploitation-main`：漏洞利用主 agent，负责任务分解与结果汇总。
- `EX-01 ~ EX-05`：漏洞利用子 agent，分别面向 Web/API、认证绕过、云容器、横向提权、初始访问/C2。
- `context-summarizer`：压缩拓扑和节点上下文，只保留后续轮次真正有用的信息。

## Docker 容器启动

下面是带参数注释的容器启动示例。出于安全考虑，`ANTHROPIC_AUTH_TOKEN` 不要把真实 Key 直接写进 README 或提交到 Git，运行前替换成你自己的环境变量或临时密钥。

```bash
docker run -d \
  -v /root/LLK/docker_tencent/tecent_penetration_simple:/opt/tecent_penetration \
  -v /root/LLK/docker_tencent/workspace:/home/ubuntu/Workspace \
  -e ANTHROPIC_BASE_URL="https://api.deepseek.com/anthropic" \
  -e ANTHROPIC_AUTH_TOKEN="sk-b99ee47da34c41009f659a019ac86184"  \
  -e ANTHROPIC_MODEL="deepseek-chat" \
  -e CLAUDE_CONFIG_DIR="/home/ubuntu/Workspace/.claude-runtime" \
  -e NO_CODESERVER="true" \
  -p 5901:5901 \
  tinyctfer/sandbox
```

参数说明：

- `-d`：后台启动容器。
- `-v /root/LLK/docker_tencent/tecent_penetration_simple:/opt/tecent_penetration`：把宿主机项目目录挂载到容器内 `/opt/tecent_penetration`，容器内改代码会直接落到宿主机该目录。
- `-v /root/LLK/docker_tencent/workspace:/home/ubuntu/Workspace`：把宿主机 workspace 挂载到容器内 Ubuntu 用户工作目录，用于保存 MCP 执行产物和 Claude 运行时状态。
- `-e ANTHROPIC_BASE_URL="https://api.deepseek.com/anthropic"`：指定 DeepSeek 的 Anthropic 兼容接口地址。
- `-e ANTHROPIC_AUTH_TOKEN="sk-你的DeepSeek_API_KEY"`：指定 Anthropic 兼容接口鉴权 Token，建议用临时环境变量注入，不要在文档和仓库里写真实 Key。
- `-e ANTHROPIC_MODEL="deepseek-chat"`：指定工作流调用的模型名称。
- `-e CLAUDE_CONFIG_DIR="/home/ubuntu/Workspace/.claude-runtime"`：指定容器内 Claude 运行时配置目录，建议放在已挂载的 `/home/ubuntu/Workspace` 下，方便持久化。
- `-e NO_CODESERVER="true"`：关闭 code-server，只保留容器内其他服务。
- `-p 5901:5901`：映射 VNC 端口，宿主机通过 5901 访问容器内 VNC 服务。
- `tinyctfer/sandbox`：使用的容器镜像。

容器启动后，如果需要在容器内直接改挂载进来的项目源码，先补一下目录权限：

```bash
sudo chmod -R 777 /opt/tecent_penetration
```

## 目录结构

```text
.
├── main.py                       # CLI 启动入口
├── requirements.txt              # Python 依赖
├── src/
│   ├── agents/                   # 各类 agent 封装与 system prompt
│   ├── core/                     # 工作流调度、日志格式化、任务状态管理
│   ├── data_structures/          # 预留的 NetworkGraph/PathGraph 图数据模型，当前主链路未接入
│   ├── web/
│   │   ├── server.py             # FastAPI Web 服务
│   │   └── static/
│   │       └── task_dashboard.html
│   └── file/
│       ├── topology.md           # CLI 模式默认拓扑主文件
│       └── target-01.md          # CLI 模式默认目标节点文件
├── runtime/                      # 每个 agent 的 Claude 项目配置、skills、MCP 配置
├── data/
│   ├── graphs/                   # CLI 模式生成的拓扑快照
│   ├── tasks/                    # Web UI 每个任务的独立工作目录
│   │   └── task_index.json       # Web UI 任务索引
└── logs/
    ├── system.log                # 系统流程日志
    └── agent_output.log          # agent 原始输出日志
```

## 新手快速启动

### 1. 准备 Python 环境

推荐使用 **Python 3.12.3**，当前项目已在 **Python 3.12.3** 下验证通过。

先确认本机 Python 版本：

```bash
python3 --version
python3.12 --version
```

```bash
cd <项目根目录>
python3.12 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

如果你的机器没有 `python3.12` 这个命令，但 `python3 --version` 显示的就是 `Python 3.12.3`，那也可以继续用 `python3 -m venv .venv`。

### 2. 配置模型 Key

项目会基于源码位置自动识别项目根目录，并优先读取 `<项目根目录>/.env`。

如果你是从旧仓库平移过来的环境，也会兼容读取“当前项目同级目录下的 `tecent_penetration/.env`”。

如需手动覆盖项目根目录识别结果，可以设置：

```bash
export TECENT_PENETRATION_SIMPLE_ROOT="<项目根目录>"
```

如果你使用 DeepSeek 的 Anthropic 兼容接口，直接在 `.env` 写：

```bash
DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxx
```

代码会在检测到 `DEEPSEEK_API_KEY` 后自动补这几个默认值：

```bash
ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic
ANTHROPIC_AUTH_TOKEN=$DEEPSEEK_API_KEY
ANTHROPIC_MODEL=deepseek-chat
```

如果你不用 DeepSeek，也可以直接在 `.env` 显式配置 Anthropic 兼容参数：

```bash
ANTHROPIC_BASE_URL=https://your-anthropic-compatible-endpoint
ANTHROPIC_AUTH_TOKEN=your_token
ANTHROPIC_MODEL=your_model_name
```

### 3. 检查 MCP 工具服务

多个子 agent 的 `runtime/claude_code_*/.mcp.json` 默认都指向：

```text
http://127.0.0.1:8000/mcp
```

这意味着：如果你要让子 agent 正常调用 sandbox/浏览器/终端等 MCP 工具，需要先保证这个 MCP 服务已经在本机 8000 端口启动；如果你的 MCP 服务不是这个地址，就修改对应的 `runtime/claude_code_*/.mcp.json`。

如果你只是先看 Web UI 和历史任务，不立刻跑新任务，可以先不启动 MCP；但一旦新建任务，子 agent 调工具时连不上 MCP 就会报错。

### 4. 启动 Web UI

建议 Web UI 不要占用 8000 端口，因为 8000 默认留给 MCP 服务；可以用 8088：

```bash
cd <项目根目录>
source .venv/bin/activate
python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port 8088
```

然后在浏览器打开：

```text
http://127.0.0.1:8088/
```

页面左侧可以新建任务、切换历史任务、终止/删除任务；右侧可以点某个 agent 节点查看该节点输出，再点拓扑/节点文件查看当前 Markdown 内容。

Web UI 每新建一个任务，都会自动创建独立工作目录：

```text
data/tasks/{task_id}/files/      # 该任务自己的 topology.md 和节点文件
data/tasks/{task_id}/graphs/     # 该任务自己的拓扑快照
data/tasks/{task_id}/logs/       # 该任务自己的 system.log 和 agent_output.log
data/tasks/{task_id}/runtime/    # 从 runtime/ 复制出来的该任务专属 agent 运行目录
data/tasks/{task_id}/run_state.json
```

### 5. 命令行启动

如果你不需要 Web 页面，只想直接跑主链：

```bash
cd <项目根目录>
source .venv/bin/activate
python3 main.py 10.50.1.182:40291
```

也可以显式指定输入目录：

```bash
python3 main.py 10.50.1.182 --input-dir ./src/file
```

注意：`main.py` 的位置参数是目标 IP 或 `IP:Port`，不要传本地文件路径；如果你想用已有拓扑文件，应该通过 `--input-dir` 指到包含 `topology.md` 的目录。

## 输入/输出文件约定

### CLI 模式

- 默认拓扑主文件是 `src/file/topology.md`。
- 默认目标节点文件是 `src/file/target-01.md`。
- 如果这两个文件不存在，`SystemOrchestrator` 会根据你传入的 target 自动创建初始版本。
- 如果文件已经存在，工作流会在原文件基础上继续追加/更新内容，所以多次 CLI 运行可能会复用上一次的上下文；如果你想干净重跑，先备份或清理 `src/file/topology.md` 和相关节点文件。

### Web UI 模式

- 每个任务都有独立目录 `data/tasks/{task_id}/files/`，不会直接复用 `src/file/` 里的 CLI 文件。
- 每个任务自己的流程日志和 agent 原始输出会额外落到 `data/tasks/{task_id}/logs/`；项目根目录 `logs/` 仍保留全局总日志。
- 任务状态、节点输出、文件列表和最终结果会持久化在 `data/tasks/{task_id}/run_state.json`。
- 任务列表索引保存在 `data/tasks/task_index.json`。

## 节点输出展示规则

节点详情里的 agent 输出会先由 `src/core/query_runner.py` 做 pretty-print：

- 普通字符串按原样展示。
- 如果某个字段值本身是 JSON 对象/数组字符串，会先尝试 `json.loads()` 解析，再递归展开展示，所以 `code`、`text`、`tool_use_result` 这类字段里的 `\n` 能按真实换行显示。
- `code`、`script`、`command`、`stdout`、`stderr`、`output` 这些字段会强制按块状多行样式展示。
- 这个格式化逻辑对新产生的节点输出立即生效；历史任务里已经落盘的旧 `message` 仍保留旧格式。

## 如何适配到自己的环境

### 1. 换模型或网关

优先改 `.env`；如果你想调整默认模型兜底逻辑，再看 `src/agents/explorer.py`、`src/agents/path_planner.py`、`src/agents/exploiter.py`、`src/agents/summarizer.py`、`src/agents/verifier.py` 里对 `DEEPSEEK_API_KEY` 和 `ANTHROPIC_*` 的处理。

### 2. 换 MCP 工具地址

修改 `runtime/claude_code_*/.mcp.json` 里的 `sandbox.url`，然后新建 Web 任务即可生效；因为 Web 任务会从 `runtime/` 复制一份独立运行目录，已存在的旧任务不会自动吃到你后续对 `runtime/` 的修改。

### 3. 改 agent 提示词或最大轮数

- 主/子 agent 的 system prompt 在 `src/agents/*.py`。
- 默认 `max_turns` 在各 agent 文件里的 `DEFAULT_MAX_TURNS`。
- 各子 agent 的 Claude 项目配置和 skills 在 `runtime/claude_code_*`。

### 4. 改工作流编排和落盘规则

- 主链编排入口：`src/core/orchestrator.py`
- 信息收集/漏洞利用多轮循环逻辑：`src/core/workflows.py`
- Web 任务状态、SSE 事件、持久化：`src/core/run_events.py`
- Web API：`src/web/server.py`
- 当前实际运行链路以 `topology.md` 和节点 Markdown 为准，`src/data_structures/` 里的 `NetworkGraph/PathGraph` 暂时只是预留数据模型，没有接到主流程里。

## 常见问题

### 1. `RuntimeError: claude_agent_sdk is required ...`

说明依赖没装成功，重新执行：

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. agent 一启动就报鉴权/模型错误

优先检查 `.env` 里有没有可用的 `DEEPSEEK_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN`，以及 `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` 是否和你的网关兼容。

### 3. 子 agent 调工具时报 MCP 连接失败

检查 `runtime/claude_code_*/.mcp.json` 指向的 `http://127.0.0.1:8000/mcp` 是否真的有服务在跑；如果没有，要么启动对应 MCP 服务，要么把 `.mcp.json` 改成你自己的地址。

### 4. Web UI 能打开，但新任务一直失败

看这两个日志文件：

```bash
tail -f logs/system.log
tail -f logs/agent_output.log
```

`logs/system.log` 更适合看工作流阶段、异常堆栈；`logs/agent_output.log` 更适合看某个 agent 实际收到了什么消息、工具调用返回了什么。

### 5. 端口 8000 冲突

不要把 Web UI 也开在 8000 上，因为默认 `runtime/claude_code_*/.mcp.json` 已经把 8000 当 MCP 服务地址了。Web UI 建议用 8088 或其它空闲端口。

## Markdown 输入格式

`topology.md` 建议写全局视角的节点关系和节点文件路径，单节点细节写在对应 `{node_id}.md` 里。

例如 `src/file/topology.md`：

```md
# Target Topology

- target: http://10.50.1.182:40291/
- target_node_file: target-01.md
```

例如 `src/file/target-01.md`：

```md
# Node: target-01

- node_name: target-01
- target: http://10.50.1.182:40291/
```
