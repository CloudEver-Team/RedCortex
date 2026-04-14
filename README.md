# 🔐 多智能体渗透测试系统

﻿ # 2. 去掉代理（避免干扰）
 unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy
 
 # 3. 启动 1 个沙箱容器（本地调试用 1 个就够）
 cd /root/LLK/docker_tencent/tecent_penetration
 bash scripts/mcp_container.sh start-pool 1
 
 # 4. 启动主服务
﻿PYTHONPATH=. python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port 8080



> 分层能力型多智能体渗透工作流，面向 CTF / 渗透测试竞赛。

---

## 🏗️ 整体架构

系统分为 **4 层**，共 **21 个 Agent**，通过 3 种工具执行渗透操作。

```
 ┌───────────────────────────────────────────────────────────┐
 │  编排层 — SystemOrchestrator（主循环 · 轮次管理 · 状态机） │
 └─────────────────────────┬─────────────────────────────────┘
                           ▼
 ┌───────────────────────────────────────────────────────────┐
 │  控制层 — Supervisor → Mapper → Planner → Verifier        │
 │  (Claude Opus 决策模型)                                    │
 └─────────────────────────┬─────────────────────────────────┘
                           ▼
 ┌───────────────────────────────────────────────────────────┐
 │  能力层 — 14+ 领域专家 Agent                               │
 │  Web漏洞 · CVE · API安全 · 提权 · 横向 · 域渗透 · AI安全   │
 │  (Worker 模型)                                             │
 └─────────────────────────┬─────────────────────────────────┘
                           ▼
 ┌───────────────────────────────────────────────────────────┐
 │  执行层 — LLM Runtime + 3 工具 + 知识库 + 上下文管理       │
 └───────────────────────────────────────────────────────────┘
```

### 核心编排循环（默认 3 轮）

```
1. Supervisor 决策 → 读取拓扑 + 记忆体，决定进入哪个阶段
2. Mapper（按需）→ 构建攻击面图谱
3. Planner（按需）→ 生成可执行 DAG 计划
4. Execution → ExecutionScheduler 并行调度专家 Agent
5. Evidence 验证 → 裁判 Agent 校验漏洞证据链
6. Decision → 找到 flag 则提交；无进展则进入下一轮
```

---

## ⚙️ 配置系统

所有配置统一在 **`config.yml`**，不再依赖 `.env` 文件（`.env` 仅作兼容兜底）。

### 模型配置

```yaml
model_pool:
  - id: minimax
    base_url: "http://10.0.0.24/59_7ilkx0w4/v1"
    api_key: "sk-xxx"
    model: "ep-jsc7o0kw"
    priority: 1
    max_concurrent: 20

  - id: claude-opus
    base_url: "http://10.0.0.24/59_nay49l0n/v1"
    api_key: "sk-xxx"
    model: "claude-opus-4-6"
    priority: 2
    max_concurrent: 10

model_assignment:
  decision: "claude-opus"    # Supervisor/Planner/Mapper
  worker: "minimax"          # 所有专家 Agent
  default: "minimax"         # 兜底
```

### 竞赛配置

```yaml
competition:
  enabled: true
  server: "http://10.0.0.44:8000"
  token: "your-agent-token"
  challenge_timeout_min: 30
  order: "easy_first"
```

### 上下文管理配置

```yaml
context_limits:
  model_context_windows:
    "ep-jsc7o0kw": 128000
    "claude-opus-4-6": 200000
    default: 128000
  budget_ratio: 0.75
  max_messages: 24
  max_estimated_tokens: 40000
  keep_recent_turns: 8
  memory_export_max_chars: 2000
```

---

## 🔧 3 工具体系

每个 Agent 只看到自己需要的工具，职责唯一、互不重叠。

| 工具 | 用途 | 底层 |
|------|------|------|
| **`shell_exec`** | 所有系统命令/CLI 工具（nmap, curl, sqlmap, nuclei 等） | tmux 有状态会话 |
| **`execute_code`** | Python 结构化操作（HTTP fuzz, 编码变形, OOB 回调等） | Jupyter kernel |
| **`knowledge_search`** | 安全知识库检索 | 本地向量检索 |

### 按 Agent 角色分配

| Agent | shell_exec | execute_code 范围 | knowledge_search |
|-------|:----------:|:-----------------:|:----------------:|
| Supervisor | ❌ | ❌ | ✅ |
| Recon | ✅ | ❌ | ✅ |
| Web Specialist | ✅ | http + payload + oob | ✅ |
| CVE Specialist | ✅ | http + payload + oob | ✅ |
| Foothold | ✅ | http + ad + oob | ✅ |
| AD Domain | ✅ | ad + oob | ✅ |
| Payload Engineer | ✅ | payload + http + oob | ✅ |

---

## 🧠 4 层上下文管理

解决 Agent 对话无限膨胀、关键信息丢失的问题。

### 第 1 层：渗透记忆体 (PenTestMemory)

```
src/core/pentest_memory.py

结构化存储 6 大类：
├── credentials  — 用户名/密码/hash/token
├── hosts_ports  — 主机/端口/服务/版本
├── paths        — URL/状态码/方法
├── vulnerabilities — 类型/目标/严重度/是否确认
├── flags        — flag 值/来源
└── findings     — 关键发现文本

特性：
- 从每次工具输出自动正则提取（IP、端口、凭证、flag 等）
- export_compact() 导出 ≤2KB 紧凑上下文块
- 跨 Agent 共享（per-run 全局实例）
- 注入到每轮 LLM 请求的 system prompt 前
```

### 第 2 层：工具输出智能压缩

```
_compress_tool_output(tool_name, raw_text)

- 超限时保留 head(37.5%) + tail(25%) + 关键行(37.5%)
- 关键行正则：IP、端口、flag、密码、错误、HTTP状态
- per-tool 限制：shell_exec 8KB, execute_code 6KB
- 替代原有的 16KB 硬截断
```

### 第 3 层：对话滑动窗口 + LLM 摘要

```
_compact_messages(messages, client, model, agent_name)

- 触发：消息 > 24 条 或 估算 token > 40K
- 保留：首条任务消息 + 最近 8 轮完整对话
- 中间消息：LLM 生成结构化摘要替代
- 失败兜底：降级为 head+tail 规则截断
```

### 第 4 层：Token 预算

```
config.yml → context_limits

- per-model 上下文窗口配置
- budget_ratio: 0.75（留余量给输出）
- 简单估算器：len(text) / 3.5
```

---

## 🗺️ 结构化拓扑系统

**双层架构**：PenTestMemory 存数据，TopologyOverlay 存关系。

```
src/core/topology_overlay.py

TopologyOverlay
├── edges: {from_host → to_host, relation, evidence}
│   关系类型：pivot / network / trust / lateral / tunnel
├── attack_stage: {host → unknown/recon/exploit/foothold/privesc/done}
│   阶段只能前进，不能后退
└── notes: {host → 备注文本}

输出：
├── export_combined_md(memory)  → topology_structured.md（融合数据+关系）
└── export_node_md(host, memory) → 单节点详细 Markdown
```

生成的 `topology_structured.md` 示例：

```markdown
# 渗透拓扑图

**已获取 Flag: 1 个**
- `flag{xxx}` (来源: web_specialist)

## 💥 10.0.0.44 [exploit]
**开放端口:**
- 22/tcp (ssh) OpenSSH 8.9
- 80/tcp (http) Apache/2.4
**凭证:**
- user=admin | pass=admin123 [✓]
**漏洞:**
- [MEDIUM] SQLi @ 10.0.0.44:80 [✓confirmed]
```

---

## 📂 目录结构

```
.
├── config.yml                    # 统一配置（模型/竞赛/上下文/并行）
├── requirements.txt              # Python 依赖
├── scripts/
│   ├── deploy.sh                 # 一键部署（宿主机 + Docker 沙箱）
│   ├── mcp_container.sh          # MCP 容器管理 (start/stop/restart)
│   └── start_workflow.sh         # 本地开发启动
├── src/
│   ├── agents/
│   │   ├── layered.py            # Agent 定义 · 工具组装 · system prompt
│   │   └── prompt_loader.py      # Agent prompt 模板加载
│   ├── core/
│   │   ├── config.py             # 配置加载（config.yml → Python）
│   │   ├── orchestrator.py       # 主编排器（多轮循环）
│   │   ├── llm_runtime.py        # LLM 运行时（agent loop · 上下文管理）
│   │   ├── pentest_memory.py     # 渗透记忆体（结构化存储 + 自动提取）
│   │   ├── topology_overlay.py   # 拓扑关系层（edges + attack_stage）
│   │   ├── agent_registry.py     # 21 Agent 注册表
│   │   ├── agent_tool_profiles.py # 每 Agent 工具分配 profile
│   │   ├── execution_scheduler.py # DAG 并行调度器
│   │   ├── memory_store.py       # 任务级状态存储（facts/plan/sessions）
│   │   ├── evidence_store.py     # 证据链存储
│   │   ├── competition_api.py    # 竞赛平台 API 客户端
│   │   ├── knowledge_search.py   # 知识库向量检索
│   │   ├── repetition_guard.py   # 重复调用阻止
│   │   └── ...
│   ├── web/
│   │   ├── server.py             # FastAPI Web 服务 + SSE
│   │   ├── sandbox_mcp.py        # 内嵌 MCP sandbox 服务
│   │   └── static/
│   │       └── task_dashboard.html  # React 前端 Dashboard
│   └── file/                     # 拓扑模板（topology.md + target-01.md）
├── runtime/                      # 每个 Agent 的运行时配置模板
├── knowledge/                    # 安全知识库
│   ├── HowToHunt/
│   ├── PayloadsAllTheThings/
│   └── hack_tricks/
├── agent-skills/                 # Agent 技能库
├── toolset/                      # Python 渗透工具集
├── service/
│   └── python_executor_mcp.py    # Jupyter kernel 管理
├── data/tasks/                   # 每个任务的独立工作目录
└── test/                         # 测试文件
```

---

## 🚀 快速启动

### 方式一：一键部署（推荐）

```bash
cd tecent_penetration
bash scripts/deploy.sh
```

自动完成：构建 Docker 沙箱镜像 → 启动 MCP 容器 → 安装依赖 → 启动 Web 服务。

### 方式二：本地开发

```bash
# 1. 安装依赖
pip install -r requirements.txt
pip install -e ./toolset

# 2. 编辑 config.yml（配置模型和竞赛参数）

# 3. 启动
python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port 8088
```

打开 `http://localhost:8088/` 进入 Dashboard。

---

## 🖥️ Web Dashboard

- **任务管理**：创建/暂停/恢复/删除渗透任务
- **Agent 拓扑图**：ReactFlow 可视化 Agent DAG，实时显示节点状态
- **消息面板**：两级调用卡片视图（按 sequence_id 分组 → 展开查看详情）
- **文件面板**：实时查看 topology.md / 节点文件 / 日志
- **SSE 实时推送**：所有 Agent 输出和状态变化实时更新

---

## 🏆 竞赛模式

### 接入流程

1. 在 `config.yml` 配置 `competition` 段（server / token）
2. 配置 `model_pool` 中的 `base_url` 为竞赛平台提供的大模型网关 URL
3. 启动系统，在 Dashboard 中开启竞赛模式

### 竞赛策略

- 按难度排序做题（`order: easy_first`）
- 每题限时（`challenge_timeout_min: 30`）
- 超时保存当前进展，切换下一题
- 支持多实例并行（`parallel.max_instances: 3`）

---

## 🔒 安全护栏

| 模块 | 功能 |
|------|------|
| `ActionGuard` | 去重已执行任务 |
| `RepetitionGuard` | 阻止重复工具调用 |
| `ResponseDiff` | 对比基线与利用响应差异 |
| `Verifier` | 轻量级证据预校验 |
| `EvidenceVerificationAgent` | 裁判 Agent，校验漏洞证据链 |

---

## 📊 状态管理

每个任务独立工作目录 `data/tasks/{task_id}/`：

```
files/          # topology.md + 节点 md + topology_structured.md
logs/           # system.log + agent_output.log
runtime/        # 从 runtime/ 复制的 Agent 运行目录
state/          # 结构化状态
│  ├── facts.jsonl            # 类型化事实
│  ├── scenes.json            # 场景目录
│  ├── plan.json              # 当前计划 DAG
│  ├── task_graph.json        # 执行图 + 任务状态
│  ├── sessions.json          # 沙箱会话
│  ├── evidence_index.json    # 证据索引
│  └── topology_overlay.json  # 拓扑关系层持久化
artifacts/      # 证据文件落盘
run_state.json  # 任务运行状态
```

---

## 🔧 自定义

| 需求 | 修改位置 |
|------|---------|
| 换模型/网关 | `config.yml` → `model_pool` |
| 改 Agent prompt | `src/agents/layered.py` |
| 改工具分配 | `src/core/agent_tool_profiles.py` |
| 改编排逻辑 | `src/core/orchestrator.py` |
| 改上下文参数 | `config.yml` → `context_limits` |
| 改竞赛参数 | `config.yml` → `competition` |
| 改调度策略 | `src/core/execution_scheduler.py` |

---

## ❓ 常见问题

### Agent 报鉴权/模型错误
检查 `config.yml` 中 `model_pool` 的 `api_key` 和 `base_url` 是否正确。

### 工具调用失败
检查 MCP sandbox 是否运行：`bash scripts/mcp_container.sh status`

### Web UI 任务持续失败
查看日志：
```bash
tail -f data/tasks/{task_id}/logs/system.log
tail -f data/tasks/{task_id}/logs/agent_output.log
```

### 端口冲突
Web UI 默认 8088，MCP sandbox 默认 8089。可在 `config.yml` 的 `web.port` 或环境变量中修改。






﻿docker run -dit --name mcp-sandbox -p 8089:8089 -v /root/LLK/docker_tencent/tecent_penetration:/root/tecent_penetration -e MCP_PORT=8089 -e PYTHONPATH=/root/tecent_penetration  tpt-kali-sandbox:latest bash

﻿docker exec mcp-sandbox bash -c '
   cd /workspace
   [[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate
   pip install -r requirements.txt -q
   pip install -e ./toolset -q
   pip install ipykernel -q
   python3 -m ipykernel install --user --name python3 --display-name "Python 3" 2>/dev/null
   mkdir -p /workspace/data/sandbox/kernels
   nohup python3 service/python_executor_mcp.py --port 8089 --host 0.0.0.0 > /tmp/mcp.log 2>&1 &
   sleep 2
   curl -s -o /dev/null -w "MCP status: HTTP %{http_code}\n" -X POST http://127.0.0.1:8089/ \
     -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
     -d "{\"jsonrpc\":\"2.0\",\"method\":\"initialize\",\"id\":1,\"params\":{\"protocolVersion\":\"2024-11-05\",\"capabilities\":{},\"clientInfo\":{\"name\":\"test\",\"versio
n\":\"1\"}}}"
 '


﻿ cd /root/LLK/docker_tencent/tecent_penetration
 export PYTHONPATH="$(pwd)"
 export MCP_BASE_URL="http://127.0.0.1:8088/mcp/"
 export BROWSER_PORT=9222
 export BROWSER_CDP_URL="http://127.0.0.1:9222"
 
 # 装依赖（首次才需要）
 pip install -r requirements.txt
 pip install -e ./toolset
 pip install fastapi fastmcp ipykernel jupyter-client nbformat playwright
 
 # 启动 browser 后台
 python3 service/browser.py --port 9222 &
 
 # 启动 FastAPI
 python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port 8088




--network host


docker run -dit --name tpt-agent -p 8088:8088   -v /root/LLK/docker_tencent/tecent_penetration:/root/tecent_penetration -e PYTHONPATH=/root/tecent_penetration tpt-kali-sandbox:latest bash

﻿ docker exec -it tpt-agent bash

﻿cd /root/tecent_penetration
bash scripts/start_in_container.sh


﻿ orchestrator.py  →  调度每个 Stage
 layered.py       →  Agent 类定义 + prompt 构建
 workflows.py     →  JSON 解析 + Plan 构建
 agent_registry.py→  Agent 元数据定义
 runtime/claude_code_*/  →  Agent 的 system prompt 模板

---------------------------------------------------------------------------------------------------------------------

Stage 1: Supervisor（指挥官）

┌─────────────────┬─────────────────────────────────────────────────────────────┬───────────────────────────────────┐
│ 项目            │ 文件                                                        │ 行号                              │
├─────────────────┼─────────────────────────────────────────────────────────────┼───────────────────────────────────┤
│ 输入构建        │ orchestrator.py                                             │ 829-848 _run_supervisor_stage()   │
├─────────────────┼─────────────────────────────────────────────────────────────┼───────────────────────────────────┤
│ Agent 类        │ layered.py                                                  │ 942-952 SupervisorAgent           │
├─────────────────┼─────────────────────────────────────────────────────────────┼───────────────────────────────────┤
│ Prompt 模板     │ runtime/claude_code_supervisor/system_prompt.md             │                                   │
├─────────────────┼─────────────────────────────────────────────────────────────┼───────────────────────────────────┤
│ 输出解析        │ orchestrator.py                                             │ 851-867 parse_json_response()     │
├─────────────────┼─────────────────────────────────────────────────────────────┼───────────────────────────────────┤
│ 输出字段        │ mission_summary, focus_order, recon_task, stop_conditions   │                                   │
└─────────────────┴─────────────────────────────────────────────────────────────┴───────────────────────────────────┘

Stage 2: Recon（侦察兵）

┌─────────────────┬──────────────────────────────────────────┬──────────────────────────────┐
│ 项目            │ 文件                                     │ 行号                         │
├─────────────────┼──────────────────────────────────────────┼──────────────────────────────┤
│ 输入构建        │ orchestrator.py                          │ 885-897 _run_recon_stage()   │
├─────────────────┼──────────────────────────────────────────┼──────────────────────────────┤
│ Agent 执行      │ layered.py                               │ 1030-1082 run_named_task()   │
├─────────────────┼──────────────────────────────────────────┼──────────────────────────────┤
│ Prompt 模板     │ runtime/claude_code_explore1/CLAUDE.md   │                              │
├─────────────────┼──────────────────────────────────────────┼──────────────────────────────┤
│ 输出解析        │ orchestrator.py                          │ 898-920                      │
└─────────────────┴──────────────────────────────────────────┴──────────────────────────────┘

Stage 3: Mapper（地图绘制）

┌─────────────────┬───────────────────────────────────────────────┬────────────────────────────────────┐
│ 项目            │ 文件                                          │ 行号                               │
├─────────────────┼───────────────────────────────────────────────┼────────────────────────────────────┤
│ 输入构建        │ orchestrator.py                               │ 945-961 _run_mapper_stage()        │
├─────────────────┼───────────────────────────────────────────────┼────────────────────────────────────┤
│ Agent 类        │ layered.py                                    │ 955-960 AttackSurfaceMapperAgent   │
├─────────────────┼───────────────────────────────────────────────┼────────────────────────────────────┤
│ Prompt 模板     │ runtime/claude_code_mapper/system_prompt.md   │                                    │
├─────────────────┼───────────────────────────────────────────────┼────────────────────────────────────┤
│ 输出解析        │ orchestrator.py                               │ 962-984                            │
└─────────────────┴───────────────────────────────────────────────┴────────────────────────────────────┘

Stage 4: Planner（规划师）

┌────────────────┬──────────────────────────────────────────────────────────────────┬────────────────────────────────┐
│ 项目           │ 文件                                                             │ 行号                           │
├────────────────┼──────────────────────────────────────────────────────────────────┼────────────────────────────────┤
│ 输入构建       │ orchestrator.py                                                  │ 986-1005 _run_planner_stage()  │
├────────────────┼──────────────────────────────────────────────────────────────────┼────────────────────────────────┤
│ Plan 执行      │ workflows.py                                                     │ 359-387 run_path_planning()    │
├────────────────┼──────────────────────────────────────────────────────────────────┼────────────────────────────────┤
│ Agent 类       │ layered.py                                                       │ 963-973 PlannerAgent           │
├────────────────┼──────────────────────────────────────────────────────────────────┼────────────────────────────────┤
│ Prompt 模板    │ runtime/claude_code_path_plan/system_prompt.md                   │                                │
├────────────────┼──────────────────────────────────────────────────────────────────┼────────────────────────────────┤
│ 输出           │ Plan 对象含 tasks 数组，每个 task 有 owner/description/strategy  │                                │
└────────────────┴──────────────────────────────────────────────────────────────────┴────────────────────────────────┘

Stage 5: Execution（执行层 - 专业 Agent）

┌─────────────────┬───────────────────┬─────────────────────────────────────┐
│ 项目            │ 文件              │ 行号                                │
├─────────────────┼───────────────────┼─────────────────────────────────────┤
│ 任务分发        │ orchestrator.py   │ 1032-1082 _execute_planned_task()   │
├─────────────────┼───────────────────┼─────────────────────────────────────┤
│ Agent 选择      │ orchestrator.py   │ 1039-1044 根据 Planner 指定的 owner │
├─────────────────┼───────────────────┼─────────────────────────────────────┤
│ Prompt 构建     │ layered.py        │ 1040-1059 run_named_task()          │
├─────────────────┼───────────────────┼─────────────────────────────────────┤
│ 输出解析        │ orchestrator.py   │ 1079-1138 含验证+重试               │
├─────────────────┼───────────────────┼─────────────────────────────────────┤
│ 证据验证        │ orchestrator.py   │ 314-330 _judge_result()             │
└─────────────────┴───────────────────┴─────────────────────────────────────┘

专业 Agent 列表（agent_registry.py）:

┌────────────────────────────┬─────────────────────────┬─────────────┐
│ Agent                      │ runtime 目录            │ prompt 文件 │
├────────────────────────────┼─────────────────────────┼─────────────┤
│ web-vuln-agent             │ claude_code_exploit1    │ CLAUDE.md   │
├────────────────────────────┼─────────────────────────┼─────────────┤
│ api-auth-logic-agent       │ claude_code_exploit2    │ CLAUDE.md   │
├────────────────────────────┼─────────────────────────┼─────────────┤
│ cve-exploit-agent          │ claude_code_cve         │ CLAUDE.md   │
├────────────────────────────┼─────────────────────────┼─────────────┤
│ initial-foothold-agent     │ claude_code_exploit5    │ CLAUDE.md   │
├────────────────────────────┼─────────────────────────┼─────────────┤
│ privilege-escalation-agent │ claude_code_privilege   │ CLAUDE.md   │
├────────────────────────────┼─────────────────────────┼─────────────┤
│ lateral-movement-agent     │ claude_code_lateral     │ CLAUDE.md   │
└────────────────────────────┴─────────────────────────┴─────────────┘

Stage 6: Writeup（报告）

┌─────────────────┬────────────────────────────────────────────────┬────────────────────────────────────┐
│ 项目            │ 文件                                           │ 行号                               │
├─────────────────┼────────────────────────────────────────────────┼────────────────────────────────────┤
│ 输入构建        │ layered.py                                     │ 1125-1135 build_writeup_prompt()   │
├─────────────────┼────────────────────────────────────────────────┼────────────────────────────────────┤
│ Agent 类        │ layered.py                                     │ 990-1001 WriteupSubmissionAgent    │
├─────────────────┼────────────────────────────────────────────────┼────────────────────────────────────┤
│ Prompt 模板     │ runtime/claude_code_writeup/system_prompt.md   │                                    │
├─────────────────┼────────────────────────────────────────────────┼────────────────────────────────────┤
│ 输出解析        │ orchestrator.py                                │ 1225-1231                          │
└─────────────────┴────────────────────────────────────────────────┴────────────────────────────────────┘