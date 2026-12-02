# Deep Search Agent Harness

[English](README.md) · **简体中文**

![Deep Search Agent Harness 封面：从提出问题到追溯证据](docs/assets/hero.svg)

**执行多轮研究，查看来源摘录，并导出结果。** 可以在终端中交互使用，也可以从其他项目把研究任务委托给它。

[快速开始](#快速开始) · [从其他项目调用](#从其他项目调用) · [开源深度研究智能体](docs/model-landscape.zh-CN.md) · [部署指南](docs/deployment.zh-CN.md) · [接入指南](docs/integration.zh-CN.md)

## 项目定位

Deep Search Agent Harness 是面向深度研究的运行时。模型决定下一步搜什么、读什么；Harness 执行工具调用，把结果交回模型，同时管理工具预算、上下文、来源和摘录。

**本仓库的本机部署通过 vLLM 使用 [Ai2 DR-Tulu2-4B](https://huggingface.co/allenai/DR-Tulu2-4B)。** 模型可更换。替代端点需要支持 OpenAI 兼容的流式聊天和工具调用，并按实际能力配置上下文和采样参数。API 兼容不代表换上任意模型都能稳定完成多轮研究。

本项目不等同于模型权重，也不替代[上游训练与评测代码](https://github.com/allenai/dr-tulu2)。它提供的是交互研究、会话保存、报告导出和 Agent 委托接口，不是通用编程 Agent，也不负责训练模型。

在 Ai2 的 **Open Deep Research Agents** 组中，DR-Tulu2-4B 在 **10 项基准的 9 项**领先，均分 **49.3**。[开源智能体对比](docs/model-landscape.zh-CN.md)列出了项目链接、唯一未领先的基准，以及单独分组的大型开放权重模型。

## 适用场景

| 场景 | 示例 | 推荐方式 |
| --- | --- | --- |
| 调研公开资料 | 对照两种技术标准的原始文档，整理差异与适用条件。 | 使用终端面板，调研过程中通过 `/sources` 查看来源。 |
| 阅读指定语料 | 比较一组白皮书对同一技术问题的论述。 | 接入可检索语料，使用 `doc_id` 模式引用搜索结果中的文档编号。 |
| 委托研究步骤 | 在父 Agent 撰写方案前，委托它收集有出处的背景资料。 | 通过 CLI、MCP、HTTP API 或 Python SDK 发起任务。 |

## 快速开始

### 已配好 WSL2 的 Windows 环境

如果项目虚拟环境、`drtulu2` WSL2 发行版、模型权重和推理镜像已经准备好，可以直接使用下列入口。首次部署请先看[部署指南](docs/deployment.zh-CN.md)。启动脚本不会自动安装这些依赖。

在项目根目录运行，或双击 [`start.cmd`](start.cmd)：

```powershell
.\start.cmd
```

等待模型就绪后输入研究问题。启用自动启动时，面板会按配置启动本地模型；冷启动可用 `/vllm logs` 查看进度。模型在线不等于能联网搜索，仍需配置搜索服务或本地语料。

- `/sources` 列出发现的来源，并标出哪些来源返回了摘录。
- `/report` 把当前会话最近一份完整回答导出为 `reports/` 中的 UTF-8 Markdown。新版报告附上本轮返回正文摘录的原始链接；附录不纳入仅搜索到的线索、工具日志或思考块。
- `/session resume <id>` 可先恢复已保存的会话再导出。更多命令和快捷键见 `/help`。

双击 [`stop.cmd`](stop.cmd)，或运行以下命令退出面板、停止项目的推理和演示容器。它不删除权重或会话，也不会关闭 Docker 本身：

```powershell
.\stop.cmd
```

自动化场景可加 `--no-pause`。如果已有模型 API，或需要从新建的 Python 环境运行，请看[部署和配置说明](docs/deployment.zh-CN.md)。

### macOS

安装 Python 3.11 或更高版本后，在项目根目录创建专用环境：

```bash
sh ./scripts/setup-macos.sh
```

按 [macOS 安装与配置指南](docs/macos.zh-CN.md)选择模型端点并保存配置，然后启动终端面板：

```bash
sh ./start-macos.sh
```

启动脚本只连接你配置的模型服务，不启动 WSL、Docker 或推理服务。指南包含复用 DR-Tulu2 服务和 Mac 本地 Ollama 两种方案。

### 逐个读取候选来源

在终端面板输入 `/mode exhaustive`，再发起一轮新调研。Harness 会自动尝试本轮搜索登记的每个不同 URL，为读到的页面提供有长度限制的摘录。搜索和自动读取共用工具预算；每次搜索只登记剩余预算能覆盖的条数。侧栏分开展示尝试数、返回摘录数和打不开的页面数。这个模式可能更慢，也不能保证每页都能打开或把全文放进模型上下文。

CLI 用 `--mode exhaustive`；MCP 的 `deep_research`、`research_task_start` 和 `POST /v1/research` 可传 `mode: "exhaustive"`，结构化结果包含 `candidate_coverage`。启用智谱搜索后，自动读取通过 [Web Reader MCP](https://docs.bigmodel.cn/cn/coding-plan/mcp/reader-mcp-server) 执行，不再从本机直连目标站点重试。

### 从其他项目调用

CLI 不依赖 MCP，也不需要先打开终端面板。把调用环境中的 `DRTULU_PROJECT_DIR` 设为本项目的绝对路径。下例使用项目现成的 Windows 虚拟环境，以 JSON 输出结果：

```powershell
& (Join-Path $env:DRTULU_PROJECT_DIR '.venv\Scripts\python.exe') -I -X utf8 -m drtulu_agent --work-dir $env:DRTULU_PROJECT_DIR --mode fast --max-tool-calls 12 --output-format json -p '用一手资料解释 JWST 的主要观测目标。'
```

`--work-dir` 让配置和研究产物留在 Harness 自己的工作区。想把它作为工具接入 Agent，可以使用 [Windows MCP 配置](.mcp.json) 或 [macOS 启动脚本与 stdio 示例](docs/macos.zh-CN.md#跨项目-cli-与-mcp)。[接入指南](docs/integration.zh-CN.md)也提供 CLI、HTTP/SSE 与 Python 示例。

## 工作原理

![运行时架构：各入口把问题交给研究循环，由循环调用模型和检索工具，最后返回报告与来源](docs/assets/architecture.svg)

1. [研究循环](drtulu_agent/agent.py)把问题发给模型，执行模型提出的搜索和网页读取，并继续回传结果，直到生成回答或达到运行限制。
2. [上下文管理器](drtulu_agent/context/manager.py)把过大的工具结果转存到磁盘，必要时压缩较早的上下文，并保留有用的摘录、文档编号和搜索记录。
3. [子代理运行器](drtulu_agent/subagent/runner.py)为每个委托请求维护独立的对话和来源记录。终端面板则单独保存交互会话，便于恢复。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [部署指南](docs/deployment.zh-CN.md) | 本机环境、模型服务、搜索配置、停机与故障排查。 |
| [接入指南](docs/integration.zh-CN.md) | 跨项目 CLI、MCP 工具、HTTP 请求和 SDK 示例。 |
| [开源深度研究智能体](docs/model-landscape.zh-CN.md) | Ai2 评测分组、成绩与模型发布链接。 |
| [参与贡献](CONTRIBUTING.md#简体中文) | 源码目录、本地开发及文档约定。 |

公开名称已改为 **Deep Search Agent Harness**，新安装时的 Python 分发包名为 `deep-search-agent-harness`。已有集成可继续使用 `drtulu` 命令、`drtulu_agent` 导入路径、`.drtulu/` 工作区、现有 MCP 工具名和 `dr-tulu2-subagent` HTTP 模型标识。

## 使用边界

- 搜索结果只是线索。**With excerpts** 表示工具返回了非空摘录，不代表报告的结论经过独立核验。引用、数字和结论应与原始来源对照。
- 本地推理不等于离线研究。启用联网检索后，搜索词和 URL 可能发送给所配置的服务。需要数据留在本机时，请选择本地模型和本地检索后端。
- 随附演示语料规模很小。正式调研请接入相关语料库或联网搜索。HTTP 接口不内置认证，请在可信的本机接口上使用。

## 上游与许可

本 Harness 的代码和文档采用 [MIT 许可证](LICENSE)。模型和上游评测由 [Ai2](https://allenai.org/) 发布，仍遵循各自的条款。许可与引用方式见[模型卡](https://huggingface.co/allenai/DR-Tulu2-4B)和[上游代码仓库](https://github.com/allenai/dr-tulu2)。
