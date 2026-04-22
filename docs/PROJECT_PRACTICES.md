# 多智能体自动化渗透测试项目实践

本项目按“授权范围优先、证据优先、隔离优先、可复现优先”的原则维护。设计参考：

- OWASP Web Security Testing Guide: https://owasp.org/www-project-web-security-testing-guide/
- Penetration Testing Execution Standard: https://pentest-standard.readthedocs.io/

## 运行边界

- 所有手动任务和 orchestrator 入口都必须通过 scope guard。默认仅允许本地、私网、链路本地和 allow-list 目标。
- 对公网目标执行测试前，需要显式设置 `PENTEST_ALLOW_PUBLIC_TARGETS=1`，或通过 `scope.allowed_cidrs` / `scope.allowed_hosts` 加入授权范围。
- 竞赛 API token、LLM API key 只从环境变量或未提交的本地配置读取；示例配置不得包含真实密钥。

## Agent 结构

- 控制层 agent 负责决策、规划和报告，不直接执行攻击命令。
- 能力层 agent 通过 tool profile 获取最小必要工具集，默认不共享 shell 状态。
- 新增 agent 必须先注册到 `src/core/registry/agents.py`，再补 tool profile 和 runtime prompt。

## 证据与状态

- 任务输出必须沉淀到 topology、node、evidence 或 run events，避免只停留在 LLM 对话里。
- flag 判断应基于当前实例重新验证的证据；历史 writeup 只能作为线索。
- 重复动作、无进展结果和被拒绝路线应记录到 memory store，后续 prompt 需要能看见这些负反馈。

## 配置与密钥

- `config.yml` 只保留可提交的默认值、结构和 env 变量名。
- 本地密钥放在 `.env`，不要放进 `.env.example`、README、测试或 prompt 模板。
- 运行产物、缓存、二进制工具和打包元数据不进入源码树。

## 测试边界

- 根目录 `pytest` 只收集 `test/`，避免递归进入 `其他项目/` 下的外部样例工程。
- 新增核心策略、解析、scope、安全边界逻辑必须补单元测试。
- 提交前至少执行：

```bash
python -m pytest -q
python -m compileall -q src test
```
