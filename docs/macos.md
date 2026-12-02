# macOS setup

[简体中文](macos.zh-CN.md) · [README](../README.md) · [Deployment guide](deployment.md)

Run **Deep Search Agent Harness** on your Mac and connect it to an OpenAI-compatible model server. The macOS launcher does not start WSL, Docker, or an inference server. The reference deployment uses DR-Tulu2-4B; the optional Ollama example below uses a different model, Qwen3.5 4B.

## 1. Install the Python environment

Use Terminal from the root of the checkout. You need Python 3.11 or newer. Use an existing installation, or, if you already use Homebrew, install Python and tell the setup script where to find it:

```bash
brew install python@3.13
```

```bash
export DRTULU_BOOTSTRAP_PYTHON="$(brew --prefix python@3.13)/bin/python3.13"
```

Create the dedicated environment and install the harness dependencies:

```bash
sh ./scripts/setup-macos.sh
```

The [setup script](../scripts/setup-macos.sh) defaults to `.venv/bin/python`. It does not install model weights. To keep environments outside the checkout, export `DRTULU_VENV_DIR` as an absolute path before both setup and launch:

```bash
export DRTULU_VENV_DIR="$HOME/.venvs/deep-search-agent-harness"
```

Create a Python environment on the Mac rather than copying the Windows `.venv`. If the target directory exists but is not a usable macOS environment, setup stops without replacing it.

## 2. Choose a model server

### A. Reuse an existing DR-Tulu2 or compatible endpoint

[The reference configuration](../examples/macos.config.yaml) connects to `http://127.0.0.1:8000/v1` with model ID `/model`. If the server is on another machine, set the URL and model ID in your local config, or forward its loopback port to your Mac over SSH. In this example, replace `user@model-host` with the account and host where the model API is running, and leave the SSH session open:

```bash
ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 user@model-host
```

Check that the endpoint is reachable and lists the expected model:

```bash
curl --noproxy '*' -fsS http://127.0.0.1:8000/v1/models
```

Use the [macOS launcher](../start-macos.sh) with the example configuration:

```bash
sh ./start-macos.sh --config examples/macos.config.yaml
```

The example token limits are for the 128K reference deployment. Change `context_window` and `max_output_tokens` to match the actual server. For an authenticated endpoint, set `api_key: '${DRTULU_API_KEY}'` in your local config and supply that environment variable to the calling process. Use trusted HTTPS or an SSH tunnel for remote connections. The TUI's `/models` probe does not send credentials; use an authenticated API request to distinguish a rejected probe from an unreachable server.

### B. Run a different model locally with Ollama

Install [Ollama for macOS](https://docs.ollama.com/macos) separately. Ollama requires macOS 14 or later; Apple Silicon can use GPU acceleration, while Intel Macs are CPU-only. This option is a compatibility example, not a native DR-Tulu2-4B deployment or a claim of equivalent research performance.

With no other Ollama server listening on `11434`, run this in a dedicated terminal and keep it open. If you already have Ollama running, use that instance instead and match `context_window` to its configured context:

```bash
OLLAMA_HOST=127.0.0.1:11434 OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

From another terminal, download the [Qwen3.5 4B model](https://ollama.com/library/qwen3.5), then launch the harness from the checkout root:

```bash
ollama pull qwen3.5:4b
```

```bash
sh ./start-macos.sh --config examples/macos.ollama.yaml
```

[This example](../examples/macos.ollama.yaml) targets Ollama's [OpenAI-compatible API](https://docs.ollama.com/api/openai-compatibility) on `127.0.0.1:11434` and omits optional vLLM-specific sampling fields. If memory is tight, reduce the [server context](https://docs.ollama.com/context-length) and change the corresponding `context_window` and output limit in your local config.

## 3. Save your settings and choose search tools

For day-to-day use, copy the selected example to the ignored local configuration. The command below uses the reference endpoint; replace the source filename with `examples/macos.ollama.yaml` if you chose Ollama. `cp -n` does not overwrite an existing file.

```bash
mkdir -p .drtulu && cp -n examples/macos.config.yaml .drtulu/config.local.yaml
```

Edit `.drtulu/config.local.yaml`, then launch without a `--config` flag:

```bash
sh ./start-macos.sh
```

Without `--config`, the workspace's `.drtulu/config.local.yaml` overrides `.drtulu/config.yaml` by top-level section. With `--config`, only the selected file is read. Keep keys in environment variables or ignored local config, not in a tracked example.

Both examples use `drtulu-http` with fallback to the two-document [demo corpus](../demo/corpus.jsonl). A local model does not supply web search by itself. To enable live search, set `tools.search_backend: zhipu-mcp` and `tools.zhipu_api_key: '${ZHIPU_API_KEY}'` in your local file and provide the key in the process environment. See [search backend options](deployment.md#choose-a-search-backend). Live search and remote model endpoints receive request data; don't send private content unless that is intended.

## Use the launcher from another project

The launcher forwards all CLI arguments, anchors the workspace to this checkout, and disables Windows vLLM auto-start. It can be invoked by absolute path from another directory. From this project's root, the following checks a complete research request, not just the model list:

```bash
sh ./start-macos.sh --mode doc_id --max-tool-calls 6 --output-format stream-json -p 'Use search and the bundled corpus to explain what astronomy studies.'
```

Expect `tool_use` and `tool_result` events followed by a `result` event. If the model answers without tools, or prints tool markup as plain text, check that the server returns structured `delta.tool_calls` on streaming chat completions and the model follows the tool schema. An endpoint that only serves text completions is not enough for research.

For MCP clients, use the following macOS stdio entry. Replace the path with your checkout's absolute path. Configure its `env` if you use a custom `DRTULU_VENV_DIR` or environment-supplied credentials. The root `.mcp.json` on this repository uses the Windows executable path; use this entry in your macOS client's configuration instead.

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

See the [integration guide](integration.md) for the tools and HTTP/Python interfaces. In the terminal UI, use `/report` to export Markdown and `Ctrl+C` to exit. Shut down the model server independently when you are done; the Windows `stop.cmd` does not apply to macOS.
