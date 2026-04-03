# tecent_penetration_simple

围绕“拓扑文件 + 每节点信息文件”构建的精简版多智能体工作流。
当前主链按“直接读取 Markdown 原文 -> 调用 Claude agent -> 把有价值信息回写到拓扑或节点文件”运行，不再要求先统一成 `NetworkGraph / NodeContext`。
原始输入默认放在 `src/file/` 下：
- `src/file/topology/`：网络拓扑图 Markdown 文件
- `src/file/nodes/`：每个节点的信息 Markdown 文件
- `data/nodes/`：运行时生成的 `memory.md` / `state.md`
- `data/graphs/`：运行时生成的路径图和拓扑快照 Markdown 文件

Web 页面每次新启动一个 run 时，会自动创建独立工作目录 `data/tasks/{run_id}/`：
- `data/tasks/{run_id}/files/`：该 run 自己的 `topology.md` 和节点文件
- `data/tasks/{run_id}/graphs/`：该 run 自己的拓扑快照
- `data/tasks/{run_id}/runtime/`：从项目 `runtime/` 复制出来的该 run 专属 agent 运行目录

Web 首页现在是“左侧任务管理 + 右侧任务详情可视化”布局，页面入口由 `src/web/static/task_dashboard.html` 提供。

## 当前实现

- `ExplorerAgent / ExplorerWorkerAgent`：信息收集群。主 agent 只看当前拓扑和子 agent 结果，决定“保存信息”还是“继续规划子任务”。
- `PathPlannerAgent`：读取拓扑文件和按需选取的节点文件，输出可能的漏洞猜测并保存到拓扑或节点文件。
- `ExploiterAgent / ExploiterWorkerAgent`：漏洞利用群。主 agent 只做任务安排与结果汇总，子 agent 负责具体利用任务。
- `SummarizerAgent`：读取拓扑文件和节点文件，压缩上下文，只保留真正有价值的信息。
- `SystemOrchestrator`：负责主链调度、节点文件动态发现、阶段结果落盘和最终报告生成。

## 当前工作流

1. 信息收集群先调用信息收集主 agent。
2. 如果主 agent 选择 `plan`，就按返回的子 agent 名字数组和任务描述数组逐个触发信息收集子 agent。
3. 所有子 agent 结果回传给信息收集主 agent，由主 agent 决定继续规划还是保存到拓扑/节点文件。
4. 路径规划 agent 读取拓扑文件和按需选取的节点文件，写入漏洞猜测。
5. 漏洞利用群按与信息收集群相同的方式运行，目标固定为 `拿到flag`。
6. 精简上下文 agent 对拓扑文件和节点文件做压缩覆盖，保留后续轮次真正需要的信息。

## 目录

```text
.
├── agent-skills/
├── src/
│   ├── agents/
│   ├── core/
│   ├── data_structures/
│   └── file/
│       ├── nodes/
│       └── topology/
├── data/
│   ├── graphs/
│   ├── nodes/
├── logs/
├── main.py
├── requirements.txt
└── ...
```

## 运行

```bash
cd /opt/tecent_penetration_simple
pip install -r requirements.txt
SIMPLE_AGENT_MODE=mock python3 main.py --topology-file src/file/topology/sample_topology.md
```

如果本地已经配置好 `claude-agent-sdk`、模型凭据和相关运行目录，也可以去掉 `SIMPLE_AGENT_MODE=mock` 让 agent 真正发起调用。

其中：
- 信息收集主 agent、路径规划 agent、漏洞利用主 agent 都使用无额外配置的 `ClaudeAgentOptions(system_prompt=...)`。
- 信息收集子 agent、漏洞利用子 agent、精简上下文 agent 都根据各自启动目录自动继承 Claude skill / MCP / 项目记忆配置。

## Markdown 输入格式

参考 [`sample_topology.md`](/opt/tecent_penetration_simple/src/file/topology/sample_topology.md) 和 [`web-01.md`](/opt/tecent_penetration_simple/src/file/nodes/web-01.md)：

```md
# Network Topology

## Overview
办公网和业务网之间通过应用层网关连接。

## Nodes
- web-01
- api-01

## Relationships
- web-01 -> api-01: portal -> internal api
```
