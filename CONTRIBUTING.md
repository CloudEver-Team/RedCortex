# Contributing

感谢你愿意改进这个项目。这个仓库面向授权安全测试和 CTF/靶场场景，任何贡献都应优先保护使用边界、证据质量和可维护性。

## 开发环境

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pip install -e ./toolset
```

## 提交前检查

```bash
ruff format src test service
ruff check src test service
python -m pytest -q
python -m compileall -q src test
```

## 代码风格

- 函数名表达意图，避免把业务含义藏在临时变量或长注释里。
- 注释解释约束、边界和取舍，不复述代码。
- 配置、解析、安全边界和状态恢复逻辑必须补测试。
- 不提交真实 API key、比赛 token、内部 IP、flag、题解或运行产物。
- 新增 agent 时同时更新 registry、tool profile、runtime prompt 和 README 中的结构说明。

## PR 建议

- 一个 PR 聚焦一个主题：功能、修复、文档或重构尽量分开。
- 行为变化需要说明影响面和验证命令。
- 涉及自动化攻击动作的改动，需要说明 scope guard 和 sandbox 边界是否受影响。
