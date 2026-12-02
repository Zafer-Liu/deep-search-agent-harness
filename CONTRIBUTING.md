# Contributing

**English** · [简体中文](#简体中文) · [Project overview](README.md)

## Find the part you want to change

| Area | Location |
| --- | --- |
| Interactive terminal and commands | [`drtulu_agent/app.py`](drtulu_agent/app.py), [`drtulu_agent/commands/`](drtulu_agent/commands/) |
| Research loop and model client | [`drtulu_agent/agent.py`](drtulu_agent/agent.py), [`drtulu_agent/client.py`](drtulu_agent/client.py) |
| Search, page reading, and source ledger | [`drtulu_agent/tools/`](drtulu_agent/tools/) |
| Context management and session persistence | [`drtulu_agent/context/`](drtulu_agent/context/), [`drtulu_agent/memory/`](drtulu_agent/memory/) |
| CLI, MCP, HTTP, and Python integration | [`drtulu_agent/__main__.py`](drtulu_agent/__main__.py), [`drtulu_agent/subagent/`](drtulu_agent/subagent/) |
| Regression tests | [`tests/`](tests/) |

## Develop and verify

Use Python 3.11+ in your chosen virtual environment. With pip 25.1 or later, install the source tree and the development dependencies defined in [`pyproject.toml`](pyproject.toml):

```powershell
python -m pip install -e . --group dev
```

Use the existing test suite to check changes to tool behavior, compression, the UI, and interfaces. Test runs and live model checks are separate: do not make unit tests depend on a GPU or on a paid search provider.

```powershell
python -m pytest
```

When reporting an issue, include the runtime version, launch method, model and tool backend, minimal steps to reproduce, and the relevant error. Remove keys, local paths, private prompts, and report contents before sharing logs. Leave upstream code and model assets in their own checkouts; change the harness instead unless the issue belongs upstream.

## Documentation and compatibility

- Update the English and Simplified Chinese versions together when flags, commands, or behavior change. Use repository-relative links and examples with no secrets or machine-specific paths.
- Keep documentation assets in `docs/assets/`. Prefer SVG for diagrams. Label illustrations as such rather than presenting them as recorded output.
- Treat `drtulu`, `drtulu_agent`, `.drtulu/`, the MCP tool names, and HTTP model identifiers as compatibility surfaces. Document an intentional break before changing any of them.
- Do not include local configuration, model weights, WSL data, logs, run histories, or private reports in a proposed change.

## 简体中文

[English](#contributing) · [项目首页](README.zh-CN.md)

交互面板和斜杠命令见 [`app.py`](drtulu_agent/app.py) 与 [`commands/`](drtulu_agent/commands/)；研究循环、工具和上下文见 [`agent.py`](drtulu_agent/agent.py)、[`tools/`](drtulu_agent/tools/) 与 [`context/`](drtulu_agent/context/)；CLI、MCP 和 HTTP 接入见 [`__main__.py`](drtulu_agent/__main__.py) 与 [`subagent/`](drtulu_agent/subagent/)。回归测试位于 [`tests/`](tests/)。

在选定的 Python 3.11+ 虚拟环境中，可按上面的命令安装源码及开发依赖，并运行回归测试。测试与实际模型验证是两件事：单元测试不应依赖 GPU 或付费搜索服务。报告问题时，请提供版本、启动方式、模型与工具后端、最短复现步骤和相关错误；分享日志前去掉密钥、私有路径、提问和报告内容。

- 命令或行为发生变化时，同步更新中英文文档。使用相对链接，示例不包含密钥或本机绝对路径。
- 文档配图放在 `docs/assets/`，架构图优先使用 SVG。示意图要明确标注，不当作实测输出。
- 保持 `drtulu`、`drtulu_agent`、`.drtulu/`、MCP 工具名和 HTTP 模型标识兼容。确需变更时，先说明迁移方式。
- 不提交本地配置、权重、WSL 数据、日志、运行历史或私人报告；上游源码和模型资产按各自项目维护。
