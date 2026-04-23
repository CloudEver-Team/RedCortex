<p align="center">
  <img src="assets/7e9075482fa319bb9af22957a52aced7.png" width="960" alt="腾讯云智能渗透挑战赛参赛作品">
</p>

<p align="center">
  <strong>本项目为第二届腾讯云智能渗透挑战赛参赛作品，最终成绩为第 19 名</strong>
</p>

<p align="center">
  <img src="assets/redcortex-logo.svg" width="148" alt="RedCortex logo">
</p>

<h1 align="center">RedCortex: Autonomous Stage Routing over Fixed Penetration Workflow Graphs with Multi-Expert Agents and Persistent Topology-Node Memory</h1>

<p align="center">
  <strong>一个面向授权 CTF、靶场、实验室与竞赛环境的多智能体渗透系统：决策 agent 在固定流程图上自主选路，多个专家 agent 负责节点执行，状态持续写入 <code>topology.md</code> 与 <code>nodes/*.md</code></strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-blue" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/API-FastAPI-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/Sandbox-Docker%20MCP-2496ED" alt="Docker MCP sandbox">
  <img src="https://img.shields.io/badge/Workflow-Layered%20Multi--Agent-6A5ACD" alt="Layered multi-agent workflow">
  <img src="https://img.shields.io/badge/State-Run%20State%20%2B%20Topology-8B4513" alt="Run state and topology">
  <img src="https://img.shields.io/badge/Tests-pytest-green" alt="pytest">
</p>

> 仅用于**明确授权**的安全测试环境。系统默认启用 `scope guard`，拒绝公网目标和未显式授权资产，避免自动化工作流误触真实系统。

## 项目定位

**RedCortex** 的核心不是让单个大模型从头到尾自由发挥，而是把能力拆成四层：**固定主流程 + 决策路由 + 专家执行 + 文件化状态**。

- 系统维护一张**固定流程图（fixed workflow graph）**，主干阶段为 `supervisor -> recon -> mapper -> planner -> execution -> compaction -> writeup`。
- 每一轮并非强制从头走到尾，而是由 `supervisor-orchestrator` 这个**决策 agent**判断当前应从 `recon`、`mapper`、`planner` 中的哪个节点继续推进。
- 执行层采用**多专家 agent 池**，由 planner 将任务分配给 `web-vuln-agent`、`api-auth-logic-agent`、`cve-exploit-agent`、`ad-domain-agent` 等不同专家。
- 状态不依赖临时上下文，而是显式写入 **`topology.md` + `nodes/*.md`**：前者描述全局关系和边，后者记录节点级资产、漏洞、利用结果与 flag 线索。

因此，它更接近一个**带显式流程图和持久化节点记忆的多智能体渗透编排器**，而不是依赖临时上下文驱动的通用对话式 agent。

## 当前项目亮点

- **Autonomous Routing on a Fixed Workflow Graph**：系统不是动态生成流程，而是在固定宏观流程上运行；`supervisor` 每轮只做一项关键决策：判断本轮应从 `recon`、`mapper` 还是 `planner` 继续推进。
- **Multi-Expert Specialist Execution**：进入执行阶段后，任务会被分发给多个专家 agent，而不是让单个 agent 同时承担侦察、Web、CVE、域渗透和 payload 工程。专家分工清晰，职责边界稳定。
- **Persistent Topology-Node Memory**：`topology.md` 维护全局攻击面、关系边与推进主线；`nodes/*.md` 维护单节点资产、漏洞、利用结果和 flag 线索。这是项目最关键的显式状态载体。
- **Planner -> Scheduler -> Specialist Closed Loop**：planner 负责把当前上下文转成任务 DAG，scheduler 负责按依赖与并发限制执行，specialist 负责完成各自节点，降低单体 agent 承担过多职责带来的不稳定性。
- **1:1 Sandbox Pool with Queueing**：`SandboxPool` 给每个任务分配独占容器，容器不够时自动排队；这让每条攻击链都有自己独立的执行现场和 MCP 会话。
- **Capability-Aware Tool Profiles**：不同专家 agent 只拿到自己需要的 `tool profile`，例如 Web 专家具备 `http_ops/payload_ops/oob_ops`，域专家具备 `ad_ops`，而不是向所有角色暴露同一套全量工具。
- **Real-Time Workflow Operations**：Web 端可以直接查看任务图、SSE 增量事件、节点状态、文件预览和知识检索页，便于排查当前阶段选择与节点推进逻辑。
- **Pause / Resume / Restore**：长时任务支持安全点暂停与恢复；`run_state.json` 能让服务重启后继续浏览历史轨迹。
- **Competition Scheduler as Outer Loop**：在竞赛模式下，`DecisionAgent` 作为外层调度器处理题目拉取、实例起停、超时切换与 flag 提交；内层节点推进仍由 `supervisor` 决定。

## 架构总览

### 分层架构

| 层                 | 组件                                                                                               | 作用                                           |
| ------------------ | -------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| Presentation Plane | FastAPI Web、Dashboard、Knowledge Search、SSE                                                      | 管理任务、展示当前流程节点、预览文件、暴露 API |
| Decision Plane     | `supervisor-orchestrator`                                                                        | 在固定流程图上决定下一轮从哪个阶段节点开始     |
| Analysis Plane     | `recon-agent`、`attack-surface-mapper-agent`、`planner-agent`                                | 侦察、攻击面建模、任务规划与 owner 分配        |
| Specialist Plane   | Web / API / CVE / Cloud / AI / Foothold / Privesc / Lateral / AD / Persistence / Payload / Writeup | 多专家节点执行与结果汇总                       |
| Execution Plane    | Docker Sandbox Pool、`python_executor_mcp.py`、`toolset`、capability router                    | 提供可隔离、可授权、可限制能力的执行环境       |
| State Plane        | `topology.md`、`nodes/*.md`、`run_state.json`、`artifacts/`、`logs/`                     | 存储全局拓扑、节点状态、运行快照和结果产物     |

### 高层数据流

<p align="center">
  <img src="assets/redcortex-framework.png" alt="RedCortex multi-agent framework diagram" width="960">
</p>

```mermaid
flowchart TD
    A["User / Competition API"] --> B["FastAPI Web Server"]
    B --> C["Scope Guard<br/>目标授权校验"]
    C --> D["Task Workspace Init<br/>data/tasks/<run_id>"]
    D --> E["Sandbox Pool<br/>1 task : 1 container"]

    subgraph Workflow["Fixed Workflow Graph"]
        S["Supervisor / Stage Router"]
        R0["Recon"]
        M["Mapper"]
        P["Planner"]
        X0["Specialist Execution"]
        C0["Context Compaction"]
        W0["Writeup"]
        S -- start_from=recon --> R0 --> M --> P --> X0 --> C0 --> W0
        S -- start_from=mapper --> M
        S -- start_from=planner --> P
    end

    subgraph Planning["Planning and Validation"]
        V{"Plan Valid?"}
        R1["Planner Re-try<br/>结构化纠错"]
        P --> V
        V -- no --> R1 --> P
    end

    subgraph Specialists["Multi-Expert Agent Pool"]
        Q["ExecutionScheduler<br/>DAG + 并发控制"]
        W["Web / API / CVE / Cloud / AI / Foothold / Privesc / Lateral / AD / Payload"]
    end

    subgraph State["State Plane"]
        T["topology.md"]
        N["nodes/*.md"]
        EVD["facts / task_graph / run_state / artifacts"]
        U["Flag / Report / Submission"]
    end

    E --> S
    V -- yes --> Q
    Q --> W
    W --> X1["Docker MCP Sandbox<br/>terminal / execute_code / knowledge_search"]
    X1 --> EVD
    W --> EVD
    X0 --> Q
    EVD --> T
    EVD --> N
    T --> S
    N --> S
    EVD --> U
    U --> B
```

### 部署形态

```text
+----------------------------------------------------------------------------------+
| Host Machine                                                                     |
|                                                                                  |
|  FastAPI Web Server                                                              |
|  - Dashboard / Knowledge UI                                                      |
|  - Task API / Decision API / File API / SSE                                      |
|  - SystemOrchestrator / DecisionAgent / Scope Guard / SandboxPool                |
|                                                                                  |
|  Docker Sandbox Pool                                                             |
|  - mcp-sandbox-1  --> python_executor_mcp.py --> Jupyter kernel --> toolset      |
|  - mcp-sandbox-2  --> python_executor_mcp.py --> Jupyter kernel --> toolset      |
|  - mcp-sandbox-3  --> python_executor_mcp.py --> Jupyter kernel --> toolset      |
|                                                                                  |
|  Runtime Data                                                                    |
|  - data/tasks/<run_id>/{files,runtime,state,artifacts,logs,run_state.json}       |
|  - data/submitted_flags.json / data/web_server.log / data/sandbox/*              |
+----------------------------------------------------------------------------------+
```

## 端到端流程

### 手动任务（Manual Task）流程

1. 用户通过 Web UI 或 `POST /api/tasks` 提交目标 URL、IP 或任务描述。
2. `Scope Guard` 从文本里提取 URL / IP / 域名，对照 `allowed_cidrs` 与 `allowed_hosts` 做授权校验。
3. 系统创建独立任务目录：`data/tasks/<run_id>/`，初始化 `run_state`、事件流和文件索引。
4. `SandboxPool` 为该任务分配一个独占容器；容器未启动时自动拉起 MCP 服务与 Python 执行环境。
5. 系统进入固定宏观流程图，第一步总是 `Supervisor` 读取当前 `topology.md`、`nodes/*.md` 和历史结果。
6. `Supervisor` 作为决策 agent 给出 `start_from`，明确这一轮是从 `recon`、`mapper` 还是 `planner` 继续，而不是每轮都强制从头执行。
7. 若从 `recon` 开始，系统先做基础侦察；若信息已经足够，则可直接跳到 `mapper` 或 `planner`，减少重复动作。
8. `Attack Surface Mapper` 把入口点、资产、接口、身份点、服务和信任关系整理进 `topology.md` 和相应的节点文件。
9. `Planner` 根据当前拓扑和节点状态生成任务 DAG，并给每个任务指定合适的 specialist owner。
10. 系统执行 `plan schema validation`：如果 `tasks` 为空、`owner` 缺失、依赖引用不存在或阶段非法，会立即要求 Planner 重新生成计划。
11. `ExecutionScheduler` 按依赖与并发限制调度多个专家 agent；专家在沙箱内调用 `terminal`、`execute_code`、`toolset.pentest.*` 等能力完成各自节点。
12. 执行结果持续回写到 `topology.md` 和 `nodes/*.md`：全局关系写进 topology，节点级资产/漏洞/利用结果写进 node 文件。
13. 每轮执行后系统会做 context compaction，压缩拓扑和节点内容；达到结束条件后再进入 `writeup` 阶段整理结果。
14. 任务可以在安全点 `pause`、`resume`、`stop`，历史结果在服务重启后仍可浏览。

### 竞赛模式（Competition Mode）流程

1. `DecisionAgent` 从竞赛平台拉取全部题目，并按 `hard / medium / easy` 组合策略选择待处理题目。
2. 针对每道题调用竞赛 API：启动实例、拉取 hint、读取入口点、构造任务目标描述。
3. 为每道题创建一个标准多智能体任务，继承统一工作流和当前竞赛配置。
4. 任务执行期间，后台会持续从结果、证据和日志中提取潜在 `flag{...}`。
5. 提交前会过滤明显假 flag / placeholder，并用 `FlagSubmissionStore` 做**持久化去重**，避免重复提交同一 flag。
6. 题目超时后，系统会保留当前任务目录和中间证据，停止实例并切换到下一题。
7. 所有竞赛调度逻辑是**纯规则引擎**，不额外消耗 LLM 做调度决策。

## 智能体拓扑

| 层级       | Agent                                 | 主要职责                                              |
| ---------- | ------------------------------------- | ----------------------------------------------------- |
| Control    | `supervisor-orchestrator`           | 读取规则、维护全局状态、决定轮次、预算和停机条件      |
| Analysis   | `attack-surface-mapper-agent`       | 把资产、接口、凭据、服务和信任关系组织成攻击面图谱    |
| Analysis   | `planner-agent`                     | 基于当前证据生成任务 DAG，选择 owner，控制成本收益    |
| Capability | `recon-agent`                       | 基础侦察、端口探测、服务识别、页面与接口枚举          |
| Specialist | `web-vuln-agent`                    | SQLi、XSS、SSRF、SSTI、上传、文件包含、命令执行等     |
| Specialist | `api-auth-logic-agent`              | IDOR、OAuth/SSO、RBAC/ABAC、会话、权限与业务逻辑漏洞  |
| Specialist | `cve-exploit-agent`                 | 组件识别、N-day / CVE 匹配、前提判断与利用验证        |
| Specialist | `cloud-container-security-agent`    | 云权限、对象存储、Metadata、容器、K8s、CI/CD 暴露面   |
| Specialist | `ai-infra-llm-security-agent`       | 模型 API、Prompt Injection、RAG 污染、AI 基础设施风险 |
| Specialist | `initial-foothold-agent`            | 从入口系统拿到第一跳权限或初始立足点                  |
| Specialist | `privilege-escalation-agent`        | Linux / Windows 本机提权与权限链闭环                  |
| Specialist | `lateral-movement-agent`            | SMB、WinRM、RDP、SSH、WMI、分段网络与多跳移动         |
| Specialist | `ad-domain-agent`                   | Kerberos、LDAP、Roasting、委派、DCSync、域控路径      |
| Specialist | `persistence-evasion-agent`         | 持久化、规避检测、动作顺序与痕迹管理                  |
| Specialist | `payload-exploit-engineering-agent` | payload 编码、绕过、loader、webshell 兼容与工程化修复 |
| Capability | `context-compactor-agent`           | 压缩上下文，去掉冗余噪声，仅保留关键结构化信息        |
| Output     | `writeup-submission-agent`          | 汇总攻击链、证据摘要、flag 和最终 writeup             |

## 功能矩阵

### 1. 工作流与任务编排

| 功能             | 说明                                                                 |
| ---------------- | -------------------------------------------------------------------- |
| 多轮工作流       | 以 round 为单位循环执行，总控可以根据当前证据决定是否继续推进        |
| 结构化任务图     | Planner 输出 `Plan`，Scheduler 将其转为可执行 DAG                  |
| 阶段并发控制     | 支持 `global / recon / exploit` 多维并发限制                       |
| 停止条件         | 支持 `expected_flag_count`、`stop_on_first_flag` 和失败/超时退出 |
| 任务生命周期管理 | 支持创建、停止、暂停、恢复、删除、快照和历史恢复浏览                 |
| 工作区隔离       | 每个 run 独立目录、独立状态、独立沙箱                                |

### 2. 攻击面与专家能力覆盖

| 功能域              | 说明                                                   |
| ------------------- | ------------------------------------------------------ |
| Recon               | 端口、服务、目录、页面、接口、资产入口与基础指纹       |
| Web                 | 参数注入、模板注入、上传、文件访问、回显差异、OOB 验证 |
| API / Auth          | 登录流、会话、权限边界、业务链、IDOR、OAuth/SSO        |
| CVE / Component     | 组件版本、POC 条件、漏洞适配、利用前提和回显验证       |
| Cloud / Container   | 云元数据、存储桶、K8s、容器、Secret、流水线暴露面      |
| AI Infra / LLM      | 模型服务接口、Prompt/Tool 注入、RAG 污染、链路滥用     |
| Initial Access      | 从 VPN/OA/Web/共享/邮件等入口获取第一跳                |
| Host / Domain       | 本机提权、凭据利用、横向移动、Active Directory 攻击链  |
| Payload Engineering | payload 编码、混淆、过滤绕过、callback 服务、落地兼容  |

### 3. 执行平面与工具能力

| 能力                        | 说明                                                                                          | 典型使用者                       |
| --------------------------- | --------------------------------------------------------------------------------------------- | -------------------------------- |
| `toolset.terminal`        | 在沙箱内调用命令行工具，如 `nmap`、`curl`、`ffuf`、`sqlmap`、`nuclei`、`impacket` | Recon / Web / CVE / AD / Lateral |
| `execute_code`            | 通过 `python_executor_mcp.py` 执行有状态 Python，会话内保留变量与 notebook                  | Web / API / Payload / 分析型任务 |
| `knowledge_search`        | 检索本地知识库与技能库，返回与当前任务最相关片段                                              | Supervisor / Mapper / Planner    |
| `toolset.pentest.http`    | HTTP 请求、差异比较、定制请求构造                                                             | Web / API                        |
| `toolset.pentest.scan`    | 侦察、扫描、目录/组件识别、探测类操作                                                         | Recon / CVE                      |
| `toolset.pentest.ad`      | AD/LDAP/Kerberos 相关辅助                                                                     | AD / Host / Lateral              |
| `toolset.pentest.oob`     | OOB 回连与回显辅助                                                                            | Web / Payload / CVE              |
| `toolset.pentest.payload` | 编码、变形、构造 payload                                                                      | Payload / Web / CVE              |

### 4. 最小权限（Least Privilege）工具配置

| Tool Profile               | 能力集合                                                               | 典型角色                             |
| -------------------------- | ---------------------------------------------------------------------- | ------------------------------------ |
| `control_readonly`       | 无主动执行能力                                                         | Supervisor / Mapper / Planner        |
| `recon_light`            | `http_ops`, `scan_ops`, `terminal`                               | Recon                                |
| `web_specialist`         | `http_ops`, `scan_ops`, `payload_ops`, `oob_ops`, `terminal` | Web / API / AI                       |
| `component_specialist`   | `http_ops`, `scan_ops`, `oob_ops`, `terminal`                  | Cloud / Component                    |
| `cve_specialist`         | `http_ops`, `scan_ops`, `payload_ops`, `oob_ops`, `terminal` | CVE                                  |
| `foothold_specialist`    | `http_ops`, `scan_ops`, `ad_ops`, `oob_ops`, `terminal`      | Initial Foothold                     |
| `host_domain_specialist` | `scan_ops`, `ad_ops`, `oob_ops`, `terminal`                    | Privesc / Lateral / AD / Persistence |
| `payload_specialist`     | `payload_ops`, `oob_ops`, `http_ops`, `scan_ops`, `terminal` | Payload Engineering                  |
| `writeup_only`           | 无主动执行能力                                                         | Writeup / Context Compactor          |

### 5. 状态、产物与恢复

| 模块       | 产物                                                                      |
| ---------- | ------------------------------------------------------------------------- |
| 拓扑状态   | `topology.md` 记录整体攻击面、入口与主路径                              |
| 节点状态   | `nodes/*.md` 按资产/节点沉淀漏洞、凭据、flag 和横向线索                 |
| 结构化状态 | `run_state.json`、`facts`、`evidence`、`task_graph`、`sessions` |
| 运行产物   | `artifacts/` 存储差异摘要、结果索引和关键输出                           |
| 任务日志   | `system.log`、`agent_output.log`、前端可预览文件快照                  |

### 6. 观测与控制

| 功能           | 说明                                                              |
| -------------- | ----------------------------------------------------------------- |
| Dashboard      | 统一展示任务列表、节点状态、总览、工作流图、日志与文件            |
| SSE 事件流     | `GET /api/tasks/{task_id}/events` 支持增量订阅与断线续读        |
| Snapshot       | `GET /api/tasks/{task_id}/snapshot` 获取首屏快照                |
| Health Check   | `GET /healthz` 汇总工具链、provider、toolset 导出与启动健康状态 |
| Pause / Resume | 在安全点暂停，不强杀当前 agent，恢复后继续执行                    |
| Restore        | 服务重启后恢复历史任务的浏览态和快照，不自动续跑旧后台任务        |

## 运行产物与目录布局

单个任务的默认目录结构如下：

```text
data/tasks/<run_id>/
├── files/
│   ├── topology.md
│   └── nodes/
│       ├── target-01.md
│       └── ...
├── run_state.json
├── runtime/
│   ├── supervisor/
│   ├── recon/
│   ├── web_vuln/
│   └── ...
├── state/
│   ├── evidence_index.json
│   └── ...
├── logs/
│   ├── system.log
│   └── agent_output.log
└── artifacts/
    ├── ev-xxxxxxxxxxxx-finding.txt
    ├── ev-xxxxxxxxxxxx-flag.txt
    └── ...
```

其中：

- `files/` 存放可阅读的分析产物与节点文件。
- `run_state.json` 是任务级快照文件，前端恢复与历史浏览主要依赖它。
- `runtime/` 存放每个 agent 的运行时工作目录与 prompt 副本。
- `state/` 存放辅助索引，如 `evidence_index.json`。
- `logs/` 存放任务级 `system.log` 与 `agent_output.log`。
- `artifacts/` 存放证据与机器生成的中间结果。

## Web UI 展示

### Dashboard

主看板集中提供任务管理与运行观察：

<p align="center">
  <img src="image/dashboard.png" alt="RedCortex task dashboard screenshot" width="1200">
</p>

当前 Dashboard 主要覆盖：

- 手动任务 / Demo / 竞赛模式切换
- 任务创建、停止、暂停、恢复、删除
- 工作流可视化与 agent 节点状态展示
- 任务总览、里程碑、事实、证据、最终结果
- 调用序列过滤、单次调用详情、任务图追踪
- `topology`、`nodes`、`artifacts`、日志文件预览
- 系统健康检查与核心接口状态展示

### Knowledge Search

知识检索页独立暴露本地 `knowledge_search` 能力：

<p align="center">
  <img src="image/knowledge.png" alt="RedCortex knowledge search screenshot" width="1200">
</p>

支持的主要知识源包括：

- `ht` / `HackTricks`
- `hth` / `HowToHunt`
- `patt` / `PayloadsAllTheThings`
- `skill` / 本地技能库 `agent-skills`

## API 一览

### 页面与系统接口

| 接口                        | 说明                   |
| --------------------------- | ---------------------- |
| `GET /`                   | Dashboard 首页         |
| `GET /knowledge`          | 知识检索页面           |
| `GET /healthz`            | 系统健康检查           |
| `GET /api/files?path=...` | 读取允许范围内文本文件 |

### 任务接口

| 接口                                  | 说明                         |
| ------------------------------------- | ---------------------------- |
| `POST /api/tasks`                   | 创建任务并启动后台工作流     |
| `GET /api/tasks`                    | 列出所有任务                 |
| `GET /api/tasks/{task_id}`          | 获取任务详情                 |
| `POST /api/tasks/{task_id}/stop`    | 终止任务                     |
| `POST /api/tasks/{task_id}/pause`   | 请求在安全点暂停             |
| `POST /api/tasks/{task_id}/resume`  | 从安全点恢复                 |
| `DELETE /api/tasks/{task_id}`       | 删除已停止任务及其 workspace |
| `GET /api/tasks/{task_id}/snapshot` | 获取任务首屏快照             |
| `GET /api/tasks/{task_id}/events`   | SSE 增量事件流               |

### 竞赛调度接口

| 接口                         | 说明                                                     |
| ---------------------------- | -------------------------------------------------------- |
| `POST /api/decision/start` | 启动竞赛调度器，支持 `demo` / `competition` 快捷模式 |
| `POST /api/decision/stop`  | 停止竞赛调度器                                           |
| `GET /api/decision/status` | 查看竞赛调度器状态                                       |
| `GET /api/decision/logs`   | 获取竞赛调度日志                                         |

### 知识检索接口

| 接口                           | 说明               |
| ------------------------------ | ------------------ |
| `POST /api/knowledge/search` | 执行本地知识库检索 |

## 快速开始

### 0. 前置要求

运行本项目前，请先确认以下依赖条件：

- `Python 3.12+`
- `Docker`
- 宿主机可执行 `tmux`
- 本地已准备沙箱镜像 `tpt-kali-sandbox:latest`
- 具备可用的模型网关与 API Key

> 当前仓库**不包含** `tpt-kali-sandbox:latest` 的构建脚本；如果本地没有该镜像，需要先按你的内部基线镜像流程准备。

### 1. 安装依赖

```bash
git clone git@github.com:CloudEver-Team/RedCortex.git
cd RedCortex

python3 -m venv .venv
source .venv/bin/activate

pip install -U pip
pip install -e .
pip install -e ./toolset
```

### 2. 准备配置

创建 `.env`，填入模型与竞赛相关密钥：

```bash
cat > .env <<'EOF'
TOKENHUB_MINIMAX_BASE_URL=
TOKENHUB_MINIMAX_API_KEY=
TOKENHUB_MINIMAX_MODEL=ep-jsc7o0kw

CLAUDE_OPUS_BASE_URL=
CLAUDE_OPUS_API_KEY=
CLAUDE_OPUS_MODEL=claude-opus-4-6

COMPETITION_SERVER_URL=
COMPETITION_AGENT_TOKEN=
EOF
```

如果需要在本地覆盖默认配置，新增未提交的 `config.local.yml` 即可。配置优先级为：

1. 环境变量
2. `config.local.yml`
3. `config.yml`
4. 代码默认值

### 3. 启动沙箱容器池

```bash
bash scripts/mcp_container.sh start-pool 3
bash scripts/mcp_container.sh pool-status 3
```

如果只想起一个容器用于本地调试：

```bash
bash scripts/mcp_container.sh start
bash scripts/mcp_container.sh status
```

### 4. 启动 Web 服务

推荐手动启动，便于观察日志：

```bash
export PYTHONPATH="$(pwd)"
export WEB_STRICT_STARTUP=0
python3 -m uvicorn src.web.server:app --host 0.0.0.0 --port 8088
```

说明：

- `WEB_STRICT_STARTUP=1` 是默认行为；若系统健康检查失败，服务会拒绝启动。
- 本地调试阶段可设为 `0`，允许在部分 provider 或工具缺失时以降级模式启动。

### 5. 打开页面并检查健康状态

```text
http://127.0.0.1:8088/
http://127.0.0.1:8088/knowledge
```

```bash
curl http://127.0.0.1:8088/healthz | python3 -m json.tool
```

### 6. 创建一个手动任务

```bash
curl -X POST http://127.0.0.1:8088/api/tasks \
  -H 'Content-Type: application/json' \
  -d '{
    "task_name": "local-lab",
    "target": "http://127.0.0.1:8080",
    "workflow": "layered-capability-multi-agent",
    "arena": "unified",
    "expected_flag_count": 1
  }'
```

### 7. 启动竞赛模式

如果已配置 `COMPETITION_SERVER_URL` 与 `COMPETITION_AGENT_TOKEN`：

```bash
curl -X POST http://127.0.0.1:8088/api/decision/start \
  -H 'Content-Type: application/json' \
  -d '{
    "mode": "competition",
    "target_levels": [3, 4],
    "priority_levels": [3, 4],
    "max_parallel": 3
  }'
```

查看状态：

```bash
curl http://127.0.0.1:8088/api/decision/status | python3 -m json.tool
```

### 8. 一键启动脚本

也可以直接使用脚本启动容器池与 Web：

```bash
bash scripts/start_competition.sh
```

如果启动后直接拉起竞赛调度器：

```bash
bash scripts/start_competition.sh --start
```

注意：该脚本默认使用 `WEB_PORT=9090`，与手动启动示例的 `8088` 不同；如需统一端口，请显式设置：

```bash
WEB_PORT=8088 bash scripts/start_competition.sh
```

## 典型调用示例

### 暂停 / 恢复 / 停止任务

```bash
curl -X POST http://127.0.0.1:8088/api/tasks/<task_id>/pause
curl -X POST http://127.0.0.1:8088/api/tasks/<task_id>/resume
curl -X POST http://127.0.0.1:8088/api/tasks/<task_id>/stop
```

### 查看任务快照

```bash
curl http://127.0.0.1:8088/api/tasks/<task_id>/snapshot | python3 -m json.tool
```

### 订阅任务事件流

```bash
curl -N "http://127.0.0.1:8088/api/tasks/<task_id>/events?after_event_id=0"
```

### 执行知识检索

```bash
curl -X POST http://127.0.0.1:8088/api/knowledge/search \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "JWT none alg bypass",
    "task_context": "登录态鉴权绕过",
    "sources": ["patt", "skill"],
    "max_docs": 3
  }'
```

## 配置模型

主配置文件是 [config.yml](config.yml)。开源默认配置不包含真实密钥、内部 IP、题解或历史比赛数据。

### 模型池（Model Pool）

当前默认区分两类模型角色：

- `decision`：用于 `Supervisor / Mapper / Planner`
- `worker`：用于所有 specialist agent

默认配置内置了三类模型池入口：

- `minimax`
- `deepseek`
- `claude-opus`

你可以通过 `config.local.yml` 或环境变量覆盖：

- 模型 `base_url`
- API key
- model name
- 优先级
- 并发额度
- API 协议格式（`openai` / `anthropic`）

### 常用环境变量

| 变量                             | 说明                           |
| -------------------------------- | ------------------------------ |
| `TOKENHUB_MINIMAX_BASE_URL`    | Worker 模型网关                |
| `TOKENHUB_MINIMAX_API_KEY`     | Worker API Key                 |
| `TOKENHUB_MINIMAX_MODEL`       | Worker 模型名                  |
| `CLAUDE_OPUS_BASE_URL`         | 决策模型网关                   |
| `CLAUDE_OPUS_API_KEY`          | 决策模型 API Key               |
| `CLAUDE_OPUS_MODEL`            | 决策模型名                     |
| `COMPETITION_SERVER_URL`       | 竞赛平台地址                   |
| `COMPETITION_AGENT_TOKEN`      | 竞赛平台 Agent Token           |
| `WEB_STRICT_STARTUP`           | Web 启动时是否强制健康检查通过 |
| `PENTEST_ALLOW_PUBLIC_TARGETS` | 是否允许公网目标，默认 `0`   |
| `PENTEST_ALLOWED_CIDRS`        | 额外授权 CIDR，逗号分隔        |
| `PENTEST_ALLOWED_HOSTS`        | 额外授权域名或通配符，逗号分隔 |

## 授权范围保护

默认允许的目标范围包括：

- `127.0.0.0/8`
- `10.0.0.0/8`
- `172.16.0.0/12`
- `192.168.0.0/16`
- `169.254.0.0/16`
- `::1/128`
- `fc00::/7`
- `fe80::/10`
- `localhost`
- `*.local`
- `*.internal`

为明确授权的域名或网段开放访问：

```bash
export PENTEST_ALLOWED_HOSTS="lab.example.com,*.corp.example.com"
export PENTEST_ALLOWED_CIDRS="203.0.113.0/24"
```

仅在隔离且明确授权的环境中，才临时放开公网目标：

```bash
export PENTEST_ALLOW_PUBLIC_TARGETS=1
```

## 项目结构

```text
.
├── src/
│   ├── agents/                  # 分层 agent 封装与工具装配
│   ├── core/
│   │   ├── competition/         # 竞赛 API 与 DecisionAgent 调度器
│   │   ├── knowledge/           # 本地知识检索与技能库索引
│   │   ├── orchestration/       # orchestrator、plan、scheduler、memory、evidence
│   │   ├── registry/            # agent / workflow / arena / tool profile 注册表
│   │   ├── runtime/             # scope guard、sandbox pool、health、REM 等
│   │   └── state/               # run events、task store、快照恢复
│   ├── integrations/            # 外部 provider 适配层
│   └── web/                     # FastAPI、静态页面、文件访问、SSE
├── service/                     # python_executor_mcp.py，有状态 Python MCP 服务
├── toolset/                     # 沙箱内可导入的安全工具 API
├── runtime/                     # 各 agent 的运行时 prompt 模板
├── knowledge/                   # 本地知识库压缩包
├── agent-skills/                # 技能库索引、模板与 Markdown 能力库
├── scripts/                     # 容器管理与竞赛启动脚本
├── assets/                      # Logo 与架构图资源
├── image/                       # UI 截图
├── docs/                        # 项目实践、部署与补充文档
├── test/                        # 主测试集
└── data/                        # 运行时产物（任务、日志、沙箱状态、提交记录）
```

## 开发与测试

安装开发依赖：

```bash
pip install -e ".[dev]"
```

运行测试：

```bash
python -m pytest -q
python -m compileall -q src service toolset/src test
```

格式化与检查：

```bash
ruff format src service toolset/src test
ruff check src service toolset/src test
```

开发约定：

- 新增安全边界、状态恢复、配置解析、调度逻辑时必须补测试。
- 不提交真实 token、flag、题解、内部地址和运行产物。
- 优先保持 agent 角色边界清晰，不在单个 agent 中堆叠过多职责。
- Planner 输出必须显式指定 owner，系统不会默认替你填充专家 agent。

## 相关文档

- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
- [docs/PROJECT_PRACTICES.md](docs/PROJECT_PRACTICES.md)
- [service/README.md](service/README.md)
- [toolset/README.md](toolset/README.md)

## License

仓库当前尚未附带顶层 `LICENSE` 文件；正式公开发布前建议补齐许可证并同步更新 `README`、`SECURITY.md` 与 `CONTRIBUTING.md`。
