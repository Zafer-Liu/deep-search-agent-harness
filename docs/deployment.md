# Deployment guide

[简体中文](deployment.zh-CN.md) · [Back to README](../README.md)

**Deep Search Agent Harness** is the local research runtime for the terminal UI and integrations. This repository defaults to **Ai2 DR-Tulu2-4B**. The harness can also connect to a separately configured model service that meets the compatibility requirements below. The official evaluation client under `repo/drtulu2-client/` runs separately and connects directly to the model and tool services. [Ai2 model weights](https://huggingface.co/allenai/DR-Tulu2-4B) · [Official Ai2 repository](https://github.com/allenai/dr-tulu2)

## Choose a setup

| Setup | Prepare before starting |
| --- | --- |
| Windows with the preconfigured WSL2 stack | The Windows `.venv` with Python 3.11+ and `drtulu_agent` installed, the `drtulu2` WSL2 distribution, NVIDIA GPU access inside WSL, Docker Engine with NVIDIA Container Toolkit, the `drtulu2-inference` image, and the weights at `models/DR-Tulu2-4B/`. For the manual demo stack and Docker evaluation, also prepare the upstream checkout under `repo/`, `drtulu2-services:local`, `demo/corpus.jsonl`, and `demo/bm25/`. |
| [macOS](macos.md) | Python 3.11+, the Mac launcher, and a reachable model endpoint. Reuse the reference DR-Tulu2 service or configure a compatible local model. |
| Bring your own model service | A Python environment with the harness installed, a reachable OpenAI-compatible model endpoint, and a search backend or local corpus. Manage the model service independently of the WSL launchers. |

The reference WSL2 setup uses an Ubuntu 24.04 distribution named `drtulu2`. Its model, stack, and weight download scripts use `/mnt/d/dr-tulu2` as a fixed root. `--work-dir` selects the harness workspace and `vllm_autostart.wsl_root` locates the launcher. Relocating the WSL stack also requires adapting the paths in the shell scripts and the distribution name used by the Windows stop script. The [integration guide](integration.md) shows how to run the CLI from a caller's directory using the harness's absolute path.

| Port | Purpose | Address and binding |
| --- | --- | --- |
| `8000` | vLLM model API, with the reference model served as `/model` | The harness connects to `http://127.0.0.1:8000/v1`. The WSL auto-launcher binds to `0.0.0.0` in WSL for Windows connectivity. The manual stack uses the upstream launcher's WSL loopback binding. |
| `1214` | Optional demo BM25 search and webterminal | Published to `127.0.0.1:1214` in WSL, with `/health`, `/search`, and `/terminal`. |
| `18080` | Optional harness HTTP API for research requests | Started separately with `--serve-subagent`. Defaults to `http://127.0.0.1:18080`, with model ID `dr-tulu2-subagent` for chat completions. |

Keep the model and harness API on trusted interfaces. The reference vLLM and harness HTTP launches accept requests without service-side authentication. WSL networking, port forwarding, and firewall rules determine who can reach the model's wildcard listener.

## Start the preconfigured Windows stack

Run this from the harness root in PowerShell, or open `start.cmd` from Explorer.

```powershell
.\start.cmd
```

The launcher uses the existing `.venv` and starts the terminal UI. It expects the environment, weights, and images to be ready. With auto-start enabled, a failed loopback model probe triggers the WSL model launcher. Wait for `/v1/models` to respond, or enter `/vllm logs` to follow startup. Pass `--no-autostart` to `start.cmd` to connect to an already running model service without launching WSL.

This distribution runs without systemd. The launchers start `dockerd` manually when needed and write its output to `/var/log/dockerd.log`. The auto-launcher copies the weights once from the Windows drive to `/var/lib/drtulu2/models/DR-Tulu2-4B/` on WSL ext4 to avoid slow model reads over 9P. Allow space for both copies and the Docker images and cache. The `.synced_from_drvf` stamp prevents an automatic resync when the source weights change. Refresh the ext4 copy deliberately if you replace the weights. The `drtulu2-vllm-cache` Docker volume retains the compilation cache.

The reference 24 GB GPU setup uses BF16, `131072` tokens (128K), and a GPU memory utilization target of `0.65`. The upstream launcher defaults to `262144` tokens and `0.85`. Treat `128K / 0.65` as reference settings. Adjust the auto-launcher's `vllm_autostart.max_model_len` and `gpu_memory_utilization` for available VRAM, and keep the configured provider context and output limits within the server's capacity. Restart the model container to apply new launch settings. Both launchers reuse a running container.

For the model plus demo tools, run the manual stack from PowerShell. The `start-stack.sh` path uses the weights on the Windows mount. For the ext4-backed auto-launch path with demo tools, set `vllm_autostart.start_demo_tools: true` in the harness configuration before a cold start.

```powershell
wsl.exe -d drtulu2 --exec bash /mnt/d/dr-tulu2/scripts/start-stack.sh
```

In the terminal UI, `/help` lists commands, `/sources` lists source status, and `/compact` summarizes the active context. Use `/session resume <id>` to reopen a saved session and `/report` to export its latest complete answer to `reports/` as Markdown. Sources marked “with excerpts” have returned page text. Verify the claims against that text when using a report.

## Use an existing model service

The implemented provider protocol is `openai-compat`, with `openai` as an alias. The model service must accept Chat Completions requests with `stream: true`, `tools`, `stream_options.include_usage`, and the configured sampling parameters. For the research loop, it must stream structured `delta.tool_calls` and finish a tool-call turn with `finish_reason: tool_calls`. Verify those behaviors for the specific model and serving stack.

Set `DRTULU_MODEL_URL` to your server's API base URL (typically ending in `/v1`), `DRTULU_MODEL_NAME` to the served model ID, and `DRTULU_API_KEY` to its credential in the harness process environment. Use the placeholder `local` for an unauthenticated loopback model. Add the following to `.drtulu/config.local.yaml`, adjusting both token limits for your server. This example uses the reference model's limits.

```yaml
providers:
  - protocol: openai-compat
    base_url: '${DRTULU_MODEL_URL}'
    model: '${DRTULU_MODEL_NAME}'
    api_key: '${DRTULU_API_KEY}'
    context_window: 131072
    max_output_tokens: 16384
vllm_autostart:
  enabled: false
```

The loader applies the home `.drtulu/config.yaml`, workspace `.drtulu/config.yaml`, and workspace `.drtulu/config.local.yaml` in that order. Later sections replace whole top-level keys, so carry over any settings you still need within an overridden section. An explicit `--config` selects a single file. The health probe requests `<base_url>/models` without an authorization header. An authenticated provider may therefore require a separate health check with its credentials.

## Choose a search backend

- **Local demo or custom corpus.** Set `search_backend` to `drtulu-http` in the `tools` section. The default tool URLs point to `:1214`. The included two-document corpus is suitable for a demo. If the tool service is unavailable and `enable_local_fallback` is enabled, the harness can search the JSONL at `fallback_corpus_path` (by default `demo/corpus.jsonl`). For a larger BM25 index, build it on native WSL ext4 and copy the result if needed. The Windows-mounted filesystem in the reference setup did not support the atomic directory rename Lucene needed during indexing.
- **Zhipu live web.** Set `search_backend` to `zhipu-mcp` and `zhipu_api_key` to `'${ZHIPU_API_KEY}'` in `tools`, then supply a valid key in the process environment. The outbound Streamable HTTP MCP bridge sends search terms to `web_search_prime` and page URLs to `webReader`. When Reader fails, the harness can fetch the URL directly. The `auto` backend selects this bridge when a key is available. With the local text-filter pipeline fallback enabled, the demo container is optional. In the TUI, `/mcp` probes the bridge and `/mcp test <query>` sends a live search.

For local-only research, use a local model with `drtulu-http` against the local demo, a local corpus service, or the bundled corpus fallback. Live search sends terms and URLs out of the machine, and a remote model service receives prompts and tool results. Keep credentials in the environment and avoid sending private material to third-party services. Local sessions, logs, tool results, and exported reports can contain research data.

### Configure Zhipu Web Reader

The reference deployment already uses the official [Web Reader MCP](https://docs.bigmodel.cn/cn/coding-plan/mcp/reader-mcp-server) over Streamable HTTP. For a new workspace, set `tools.zhipu_reader_mcp_url` to `https://open.bigmodel.cn/api/mcp/web_reader/mcp` and select `tools.search_backend: zhipu-mcp`. Set `tools.zhipu_api_key: '${ZHIPU_API_KEY}'` and supply the key in the process environment. The bridge calls `webReader` with Bearer authentication; keep credentials out of the repository. `/mcp` in the terminal reports Search and Reader tool availability separately. Exhaustive mode uses Reader for automatic public-page requests and records an unreadable source rather than retrying against the website from the host.

## Check and stop services

Check the model from Windows, then probe the demo from inside WSL if you started it.

```powershell
curl.exe --noproxy '*' -fsS http://127.0.0.1:8000/v1/models
wsl.exe -d drtulu2 --exec curl --noproxy '*' -fsS http://127.0.0.1:1214/health
```

Send a small direct request to the reference vLLM API to check model inference.

```powershell
$body = @{
    model = '/model'
    messages = @(@{ role = 'user'; content = 'What does astronomy study?' })
    max_tokens = 64
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/v1/chat/completions' `
    -ContentType 'application/json' -Body $body
```

To stop the terminal panel and the WSL model and demo containers, run this from the harness root. Use `stop.cmd` without `--no-pause` when you want the window to wait for a key press.

```powershell
.\stop.cmd --no-pause
```

The launcher skips an already stopped distribution and uses the local Docker socket with timeouts. It keeps Docker, images, volumes, weights, and sessions. To stop only the model and demo containers from an open WSL shell, run `bash /mnt/d/dr-tulu2/scripts/stop-stack.sh`. Stop any separately launched HTTP server with `Ctrl+C` and close stdio MCP through its client. If an older terminal panel stays open, exit that panel with `Ctrl+C`.

| Symptom | What to check |
| --- | --- |
| No Python environment or `drtulu_agent` import | Confirm `.venv/Scripts/python.exe` exists and the environment contains the installed package and dependencies. |
| WSL model fails to start | Run `wsl.exe -l -v`, and check the distribution, GPU access, local image tags, and weight mount. `logs/launcher.status`, `logs/launcher.log`, `logs/model.log`, and WSL's `/var/log/dockerd.log` show where startup stopped. Inspect `docker ps` inside WSL. |
| Windows cannot reach `8000` | Check `http://127.0.0.1:8000/v1/models` inside WSL and inspect the listener, Windows port conflicts, and WSL forwarding. A `localhost` proxy warning means the Windows loopback proxy may be unreachable inside WSL. Use a proxy address reachable from WSL when downloads need one, and bypass proxies for loopback probes. The stop script uses a Unix socket. |
| Missing image or slow downloads | The reference provisioning used an HF mirror for weights, Docker registry mirrors, and Tsinghua apt/PyPI mirrors. `scripts/fetch-model.sh` uses third-party download endpoints and installs dependencies into `hfenv`. `scripts/setup-docker.sh` changes apt and Docker settings in WSL. Review these scripts and use sources you trust when preparing a new environment. |

## Run the official evaluation client

For a one-question demo, start the manual stack above and check both endpoints. Open a Bash shell in `drtulu2` with `wsl.exe -d drtulu2`. Use a fresh output directory for each run.

```bash
root=/mnt/d/dr-tulu2
mkdir -p "$root/runs"
docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$root/models/DR-Tulu2-4B:/model:ro" \
  -v "$root/repo/drtulu2-client/tests:/tests:ro" \
  -v "$root/runs:/runs" \
  --entrypoint /app/eval.sh drtulu2-services:local generate \
  --questions /tests/demo-questions.jsonl --model /model --output /runs/demo-smoke --limit 1
```

Look under `runs/demo-smoke/artifacts/` for the trajectory JSONL. In WSL, pass a trajectory file to `python3 -I /mnt/d/dr-tulu2/scripts/show_trajectory2.py` to see the tool calls and result. For your own questions, mount the containing directory and pass the in-container JSONL path with `--questions`. Each row needs `id` and `question`, with an optional text `answer` for grading. Choose questions the selected corpus can answer.

For upstream live-web evaluation, stop the demo container if it is using `1214`. In a WSL shell with `SERPER_API_KEY` and `JINA_API_KEY` exported, run `./launch_web_services.sh docker` from `repo/drtulu2-client/` and keep it running. It starts search on `1214` and the terminal on `1215`. From a second shell in the same directory, run this example.

```bash
./run_eval.sh docker generate browsecomp /mnt/d/dr-tulu2/models/DR-Tulu2-4B \
  /mnt/d/dr-tulu2/runs/browsecomp-smoke --limit 1
```

When calling `generate` directly with the split services, pass `--search-url http://127.0.0.1:1214 --terminal-url http://127.0.0.1:1215`. Grading via `./run_eval.sh docker grade <run-dir>` is a separate step. Model-judged benchmarks need `OPENAI_API_KEY` and send evaluation data to the grader. See the official client guide for benchmark-specific requirements. [Upstream evaluation instructions](https://github.com/allenai/dr-tulu2/tree/main/drtulu2-client)
