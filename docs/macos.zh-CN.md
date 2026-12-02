# macOS 安装与配置

[English](macos.md) · [项目首页](../README.zh-CN.md) · [通用部署指南](deployment.zh-CN.md)

在 Mac 上运行 **Deep Search Agent Harness**，由它连接支持 OpenAI 兼容接口的模型服务。新版启动脚本不启动 WSL、Docker 或推理服务。参考部署使用 DR-Tulu2-4B；下文也给出 Ollama + Qwen3.5 4B 的本地替代方案，两者不是同一个模型。

## 1. 安装 Python 环境

在 Terminal 中进入项目根目录。需要 Python 3.11 或更高版本。已有合适版本可以直接使用。如果已经使用 Homebrew，也可以安装 Python 并指定解释器：

```bash
brew install python@3.13
```

```bash
export DRTULU_BOOTSTRAP_PYTHON="$(brew --prefix python@3.13)/bin/python3.13"
```

创建专用环境并安装 Harness 依赖：

```bash
sh ./scripts/setup-macos.sh
```

[安装脚本](../scripts/setup-macos.sh)默认使用 `.venv/bin/python`，不下载模型权重。如果想把环境放在项目外，先设置下列变量，并在安装和启动时都保留它：

```bash
export DRTULU_VENV_DIR="$HOME/.venvs/deep-search-agent-harness"
```

请在 Mac 上创建虚拟环境，不要复制 Windows 的 `.venv`。如果目标目录已存在但不是可用的 macOS 环境，脚本会报错退出，不会覆盖它。

## 2. 选择模型服务

### 方案 A：复用已有的 DR-Tulu2 或其他兼容服务

[参考配置](../examples/macos.config.yaml)连接 `http://127.0.0.1:8000/v1`，模型 ID 为 `/model`。如果服务在另一台机器，可在本地配置中填写真实地址和模型 ID，也可用 SSH 将远端回环端口转发到 Mac。将示例中的 `user@model-host` 换成模型服务所在主机的账号与地址，并保持该 SSH 会话打开：

```bash
ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 user@model-host
```

查看模型 API 是否可达、列表中是否有预期模型：

```bash
curl --noproxy '*' -fsS http://127.0.0.1:8000/v1/models
```

用参考配置打开[macOS 启动脚本](../start-macos.sh)：

```bash
sh ./start-macos.sh --config examples/macos.config.yaml
```

模板的 token 上限对应 128K 参考部署。请按服务实际容量调整 `context_window` 和 `max_output_tokens`。如果端点需要认证，在本地配置把 `api_key` 改为 `'${DRTULU_API_KEY}'`，并在调用进程的环境里提供密钥。远程连接优先用可信 HTTPS 或 SSH 隧道。TUI 探测 `/models` 时不带认证头；如果状态显示离线，可用带认证的 API 请求区分权限问题与连通问题。

### 方案 B：用 Ollama 在 Mac 上运行替代模型

单独安装 [Ollama for macOS](https://docs.ollama.com/macos)。Ollama 需要 macOS 14 或更高版本；Apple Silicon 可用 GPU 加速，Intel Mac 仅用 CPU。这是可选的兼容配置，不是 DR-Tulu2-4B 的原生 macOS 部署，也不保证相同的调研效果。

如果 `11434` 端口还没有 Ollama 服务，在独立窗口执行下列命令并保留窗口。已运行 Ollama 时不要重复启动；使用现有服务的话，应将模板的 `context_window` 调整为实际配置：

```bash
OLLAMA_HOST=127.0.0.1:11434 OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

在另一个终端下载 [Qwen3.5 4B 模型](https://ollama.com/library/qwen3.5)，再从本项目根目录启动 Harness：

```bash
ollama pull qwen3.5:4b
```

```bash
sh ./start-macos.sh --config examples/macos.ollama.yaml
```

[Ollama 模板](../examples/macos.ollama.yaml)使用 `127.0.0.1:11434` 上的 [OpenAI 兼容 API](https://docs.ollama.com/api/openai-compatibility)，不发送 vLLM 专用的扩展采样参数。如果内存紧张，缩小[服务端上下文](https://docs.ollama.com/context-length)，同时在本地配置调小 `context_window` 和输出上限。

## 3. 保存配置与选择搜索后端

日常使用可以把所选模板复制成受 `.gitignore` 保护的本地配置。下例使用参考端点；若选的是 Ollama，将源文件改为 `examples/macos.ollama.yaml`。`cp -n` 不会覆盖已有文件。

```bash
mkdir -p .drtulu && cp -n examples/macos.config.yaml .drtulu/config.local.yaml
```

按实际模型端点编辑 `.drtulu/config.local.yaml`，随后直接启动：

```bash
sh ./start-macos.sh
```

不传 `--config` 时，工作区的 `.drtulu/config.local.yaml` 按顶层字段覆盖 `.drtulu/config.yaml`。指定 `--config` 时，只读取指定文件。密钥请放在环境变量或被忽略的本地配置里，不要写进仓库模板。

两份模板默认使用 `drtulu-http`，当本地工具服务未启动时，会回退到随附的[两篇演示语料](../demo/corpus.jsonl)。本地模型本身不提供联网搜索。要启用智谱联网检索，可在本地配置设置 `tools.search_backend: zhipu-mcp`、`tools.zhipu_api_key: '${ZHIPU_API_KEY}'`，并在调用进程的环境中提供密钥。更多选项见[搜索后端配置](deployment.zh-CN.md#选择搜索后端)。联网检索和远程模型会收到相关请求数据，请勿无意发送私有资料。

## 跨项目 CLI 与 MCP

启动脚本会转发 CLI 参数、定位到自己的工作区，并关闭 Windows vLLM 自动启动。其他项目可以用绝对路径调用此脚本。下面在本项目根目录发起一次完整的模型和工具调用检查，不只是请求模型列表：

```bash
sh ./start-macos.sh --mode doc_id --max-tool-calls 6 --output-format stream-json -p '请调用 search，在演示语料中查找并简要说明天文学研究什么。'
```

预期看到 `tool_use` 和 `tool_result`，最后收到 `result`。如果模型不调用工具，或直接输出工具标记文本，请核对服务端是否支持流式 Chat Completions 的结构化 `delta.tool_calls`，以及所选模型是否遵循工具格式。纯文本补全并不足以运行完整研究流程。

其他 MCP 客户端可使用下面的 macOS stdio 配置。将路径换成本项目的绝对路径；如果用了自定义 `DRTULU_VENV_DIR` 或环境变量密钥，请在客户端进程中配置相应环境。仓库根目录 `.mcp.json` 使用 Windows Python 路径，macOS 客户端请用此配置入口替代：

```json
{
  "mcpServers": {
    "drtulu": {
      "type": "stdio",
      "command": "/bin/sh",
      "args": ["/path/to/deep-search-agent-harness/start-macos.sh", "--mcp"]
    }
  }
}
```

MCP 工具、HTTP 和 Python 接口见[接入指南](integration.zh-CN.md)。终端界面中用 `/report` 导出 Markdown，按 `Ctrl+C` 退出。模型服务独立管理，用完后到对应终端或应用停止，不要在 macOS 上使用 Windows 的 `stop.cmd`。
