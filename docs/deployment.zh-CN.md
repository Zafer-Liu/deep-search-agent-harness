# 部署指南

[English](deployment.md) · [返回首页](../README.zh-CN.md)

**Deep Search Agent Harness** 是提供终端界面和集成接口的本地调研运行时。本仓库默认使用 **Ai2 DR-Tulu2-4B**，也可接入满足下文兼容条件的其他模型服务。`repo/drtulu2-client/` 下的官方评测客户端独立运行，直接连接模型和工具服务。[Ai2 模型权重](https://huggingface.co/allenai/DR-Tulu2-4B) · [Ai2 官方仓库](https://github.com/allenai/dr-tulu2)

## 选择部署方式

| 方式 | 启动前准备 |
| --- | --- |
| Windows + 预配 WSL2 | Windows `.venv` 中已有 Python 3.11+ 和已安装的 `drtulu_agent`。准备 `drtulu2` WSL2 发行版，使 WSL 能访问 NVIDIA GPU，并准备 Docker Engine、NVIDIA Container Toolkit、`drtulu2-inference` 镜像及 `models/DR-Tulu2-4B/` 下的权重。手动启动演示和运行 Docker 评测还需 `repo/` 下的官方仓库、`drtulu2-services:local`、`demo/corpus.jsonl` 和 `demo/bm25/`。 |
| [macOS](macos.zh-CN.md) | Python 3.11+、Mac 启动脚本和可访问的模型端点。可复用参考 DR-Tulu2 服务，或配置兼容的本地模型。 |
| 自带模型服务 | 准备已安装运行时的 Python 环境、可访问的 OpenAI 兼容模型端点，以及搜索后端或本地语料。模型服务由你独立管理。 |

参考环境是名为 `drtulu2` 的 Ubuntu 24.04 WSL2 发行版。模型、整套服务启动和权重下载脚本固定使用 `/mnt/d/dr-tulu2`。`--work-dir` 选择运行时工作区，`vllm_autostart.wsl_root` 用于定位启动脚本。迁移 WSL 部署时，还需适配 Shell 脚本内部路径和 Windows 停止脚本使用的发行版名称。只需从其他项目调用 CLI 时，参见[集成指南](integration.zh-CN.md)中的绝对路径用法。

| 端口 | 用途 | 地址与绑定 |
| --- | --- | --- |
| `8000` | vLLM 模型 API，参考部署的模型 ID 为 `/model` | 运行时连接 `http://127.0.0.1:8000/v1`。自动启动在 WSL 内绑定 `0.0.0.0`，以便 Windows 连接。手动整套启动沿用上游脚本的 WSL 回环绑定。 |
| `1214` | 可选的 BM25 演示搜索和 webterminal | 发布到 WSL 内的 `127.0.0.1:1214`，提供 `/health`、`/search` 和 `/terminal`。 |
| `18080` | 可选的调研 HTTP API | 使用 `--serve-subagent` 单独启动。默认地址为 `http://127.0.0.1:18080`，Chat Completions 的模型 ID 为 `dr-tulu2-subagent`。 |

请将模型和运行时 API 限制在可信网络接口上。参考 vLLM 服务和运行时 HTTP 服务均接受无需服务端鉴权的请求。WSL 网络模式、端口转发和防火墙规则决定哪些客户端能访问模型的通配监听地址。

## 启动预配的 Windows 环境

在运行时根目录的 PowerShell 中执行以下命令，也可从资源管理器打开 `start.cmd`。

```powershell
.\start.cmd
```

脚本使用现有 `.venv` 启动终端界面，要求环境、权重和镜像已准备好。开启自动启动时，回环模型探测失败会触发 WSL 模型启动。等待 `/v1/models` 返回结果，或在界面中输入 `/vllm logs` 查看进度。给 `start.cmd` 加上 `--no-autostart` 可直接连接已运行的服务，无需启动 WSL。

该发行版没有启用 systemd。启动脚本会按需手动拉起 `dockerd`，日志写入 `/var/log/dockerd.log`。自动启动脚本会将权重从 Windows 盘复制到 WSL 原生 ext4 上的 `/var/lib/drtulu2/models/DR-Tulu2-4B/`，避免通过 9P 读取模型过慢。请为两份权重、Docker 镜像和缓存预留空间。`.synced_from_drvf` 标记会阻止自动重新同步，更换权重后需手动更新 ext4 副本。Docker 卷 `drtulu2-vllm-cache` 保留编译缓存。

参考 24 GB 显卡配置使用 BF16、`131072` token（128K）和 `0.65` 显存利用率目标。上游启动脚本默认 `262144` token 和 `0.85`。`128K / 0.65` 可作为参考，根据可用显存调整自动启动的 `vllm_autostart.max_model_len` 和 `gpu_memory_utilization`，并将运行时的上下文及输出上限设在服务端容量内。两种启动脚本都会复用运行中的容器。重启模型容器后，新启动参数才会生效。

要同时启动模型和演示服务，在 PowerShell 中运行手动启动脚本。`start-stack.sh` 使用 Windows 挂载盘上的权重。若希望走 ext4 自动启动路径并同时启动演示服务，可在冷启动前设置 `vllm_autostart.start_demo_tools: true`。

```powershell
wsl.exe -d drtulu2 --exec bash /mnt/d/dr-tulu2/scripts/start-stack.sh
```

终端界面的 `/help` 列出命令，`/sources` 查看来源状态，`/compact` 手动摘要当前上下文。可用 `/session resume <id>` 打开已保存会话，再用 `/report` 将最近的完整回答导出到 `reports/` 下的 Markdown 文件。标记为 “with excerpts” 的来源已返回正文。使用报告时，请结合正文核对结论。

## 接入已有模型服务

运行时实现的 provider 协议为 `openai-compat`，`openai` 是其别名。模型服务需接受带有 `stream: true`、`tools`、`stream_options.include_usage` 和所配置采样参数的 Chat Completions 请求。调研循环要求服务以流式 `delta.tool_calls` 返回结构化调用，并以 `finish_reason: tool_calls` 结束该轮。请确认所选模型与服务端组合具备这些能力。

在运行时进程的环境中设置 `DRTULU_MODEL_URL`（API 基础地址，通常以 `/v1` 结尾）、`DRTULU_MODEL_NAME`（服务实际公布的模型 ID）和 `DRTULU_API_KEY`（服务凭据）。无需鉴权的回环模型可用占位值 `local`。将以下内容加入 `.drtulu/config.local.yaml`，并按服务容量调整两个 token 上限。示例采用参考模型的上限。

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

配置依次读取用户目录的 `.drtulu/config.yaml`、工作区的 `.drtulu/config.yaml` 和 `.drtulu/config.local.yaml`。后加载的配置整段覆盖同名顶层键，请在覆盖时保留该段中仍需要的设置。指定 `--config` 后只读取该文件。健康探测请求 `<base_url>/models` 时不带鉴权头。启用鉴权的服务可能需要带凭据单独检查。

## 选择搜索后端

- **本地演示或自有语料。** 在 `tools` 段将 `search_backend` 设为 `drtulu-http`。工具地址默认指向 `:1214`。随附语料只有两篇文档，适合演示。工具服务不可用且启用了 `enable_local_fallback` 时，运行时可读取 `fallback_corpus_path` 指定的 JSONL（默认为 `demo/corpus.jsonl`）。构建更大的 BM25 索引时，先在 WSL 原生 ext4 上构建，再按需复制。参考部署的 Windows 挂载盘不支持 Lucene 构建时所需的目录原子重命名。
- **智谱联网搜索。** 在 `tools` 段将 `search_backend` 设为 `zhipu-mcp`，将 `zhipu_api_key` 设为 `'${ZHIPU_API_KEY}'`，再通过进程环境提供有效密钥。出站 Streamable HTTP MCP 桥接将检索词发给 `web_search_prime`，将网页地址发给 `webReader`。Reader 失败时，运行时可能直接访问网页。`auto` 在有可用密钥时选择该桥接。保留本地文本管道回退时，智谱联网可独立于演示容器运行。在终端界面输入 `/mcp` 可检查桥接，`/mcp test <query>` 会发出一次联网搜索。

仅在本机调研时，请使用本地模型，并将 `drtulu-http` 接到本地演示、自建本地语料服务或随附的语料回退。联网检索会将检索词和 URL 发出本机，远程模型服务会收到提示词和工具结果。请将凭据留在环境变量中，避免将私密资料发送给第三方。会话、日志、工具结果和导出报告也可能在本地保留调研数据。

### 配置智谱 Web Reader

参考部署已使用智谱官方 [Web Reader MCP](https://docs.bigmodel.cn/cn/coding-plan/mcp/reader-mcp-server) 的 Streamable HTTP 端点。新工作区在 `tools` 下设 `search_backend: zhipu-mcp`，把 `zhipu_reader_mcp_url` 指向 `https://open.bigmodel.cn/api/mcp/web_reader/mcp`，并通过 `zhipu_api_key: '${ZHIPU_API_KEY}'` 从进程环境读取密钥。桥接会用 Bearer 鉴权调用 `webReader`，不要在仓库提交密钥。面板里输入 `/mcp` 可分别查看 Search 和 Reader 是否就绪。全量模式自动读取公开页面时走 Reader；失败会标为不可读，不会从本机直连目标站点重试。

## 检查和停止服务

先从 Windows 检查模型。如果已启动演示服务，再从 WSL 内检查演示端口。

```powershell
curl.exe --noproxy '*' -fsS http://127.0.0.1:8000/v1/models
wsl.exe -d drtulu2 --exec curl --noproxy '*' -fsS http://127.0.0.1:1214/health
```

向参考 vLLM API 直接发一个短请求，确认模型可以推理。

```powershell
$body = @{
    model = '/model'
    messages = @(@{ role = 'user'; content = 'What does astronomy study?' })
    max_tokens = 64
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/v1/chat/completions' `
    -ContentType 'application/json' -Body $body
```

要退出终端界面并停止 WSL 内的模型和演示容器，在运行时根目录执行以下命令。需要停机窗口等待按键时，运行 `stop.cmd` 并省略 `--no-pause`。

```powershell
.\stop.cmd --no-pause
```

停止脚本会跳过已停止的发行版，并通过本地 Docker socket 发请求，等待有超时上限。Docker、镜像、卷、权重和会话均会保留。若只需停止模型和演示容器，可在已打开的 WSL Shell 中运行 `bash /mnt/d/dr-tulu2/scripts/stop-stack.sh`。单独启动的 HTTP 服务可用 `Ctrl+C` 结束，stdio MCP 由其客户端关闭。如果旧版终端界面没有退出，可在该界面按 `Ctrl+C`。

| 现象 | 检查项 |
| --- | --- |
| 缺少 Python 环境或无法导入 `drtulu_agent` | 确认 `.venv/Scripts/python.exe` 存在，且该环境已安装包和依赖。 |
| WSL 模型启动失败 | 运行 `wsl.exe -l -v`，检查发行版、GPU 可见性、本地镜像标签和权重挂载。查看 `logs/launcher.status`、`logs/launcher.log`、`logs/model.log` 及 WSL 内的 `/var/log/dockerd.log`，并在 WSL 内执行 `docker ps`。 |
| Windows 连不上 `8000` | 从 WSL 内检查 `http://127.0.0.1:8000/v1/models`，核对监听地址、Windows 端口占用和 WSL 转发。出现 `localhost` 代理提示时，WSL 内可能访问不到 Windows 回环代理。下载需要代理时请使用 WSL 可达的地址，回环探测应绕过代理。停止脚本使用 Unix socket。 |
| 缺少镜像或下载缓慢 | 参考环境曾使用 HF 权重镜像、Docker 镜像加速和清华 apt/PyPI 镜像。`scripts/fetch-model.sh` 会访问第三方下载端点并在 `hfenv` 中安装依赖。`scripts/setup-docker.sh` 会更改 WSL 中的 apt 和 Docker 配置。准备新环境时请先审阅脚本并选择可信来源。 |

## 运行官方评测客户端

要用一道题走通演示，先按上文启动手动整套服务并检查两个端点。运行 `wsl.exe -d drtulu2` 进入发行版的 Bash。每次评测请选择新的输出目录。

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

轨迹 JSONL 位于 `runs/demo-smoke/artifacts/` 下。可在 WSL 内将轨迹文件路径传给 `python3 -I /mnt/d/dr-tulu2/scripts/show_trajectory2.py`，查看工具调用和结果。换成自己的问题时，挂载题目文件所在目录，再通过 `--questions` 指定容器内的 JSONL 路径。每行包含 `id` 和 `question`，评分可选用文本 `answer`。问题应能在所选语料中找到答案。

使用上游实时联网评测时，先停止占用 `1214` 的演示容器。在已导出 `SERPER_API_KEY` 和 `JINA_API_KEY` 的 WSL Shell 中，进入 `repo/drtulu2-client/` 并运行 `./launch_web_services.sh docker`，保持它在前台运行。搜索使用 `1214`，终端使用 `1215`。在同目录的另一个 Shell 中运行以下示例。

```bash
./run_eval.sh docker generate browsecomp /mnt/d/dr-tulu2/models/DR-Tulu2-4B \
  /mnt/d/dr-tulu2/runs/browsecomp-smoke --limit 1
```

在搜索与终端分离的配置下直接调用 `generate` 时，传入 `--search-url http://127.0.0.1:1214 --terminal-url http://127.0.0.1:1215`。`./run_eval.sh docker grade <run-dir>` 是独立评分步骤。使用模型评分的基准需要 `OPENAI_API_KEY`，并将评测数据发给评分服务。各基准的要求见官方客户端文档。[上游评测说明](https://github.com/allenai/dr-tulu2/tree/main/drtulu2-client)
