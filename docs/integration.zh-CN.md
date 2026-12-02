# 集成指南

[English](integration.md) · [返回首页](../README.zh-CN.md)

Deep Search Agent Harness 通过 CLI、MCP、HTTP 和 Python 提供完整调研流程。本指南对应运行时版本 `0.2.0`。本仓库默认使用 Ai2 DR-Tulu2-4B。使用其他模型时，请配置支持流式工具调用的 OpenAI 兼容服务。请先准备运行环境、模型和搜索后端。[部署及模型服务要求](deployment.zh-CN.md)

## 从任意目录调用 CLI

下文示例使用 Windows PowerShell。macOS 用户可参见 [Mac 启动脚本与 stdio MCP 配置](macos.zh-CN.md#跨项目-cli-与-mcp)。

在 PowerShell 中，将示例路径替换为运行时项目的绝对路径。每个使用下文示例的 Shell 都需先执行这段设置。

```powershell
$env:DRTULU_PROJECT_DIR = 'E:\work\deep-search-agent-harness'
$root = (Resolve-Path -LiteralPath $env:DRTULU_PROJECT_DIR).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
```

从调用方的任意目录使用运行时自带的 Python。`drtulu` 入口位于该虚拟环境中。`-I` 将模块导入与调用方目录隔离，`-X utf8` 启用 UTF-8，`--work-dir` 指向运行时的配置和产物目录。请将 `drtulu_agent` 安装到该虚拟环境中，以便隔离模式可以导入模块。

```powershell
& $python -I -X utf8 -m drtulu_agent --work-dir $root --mode fast `
    --max-tool-calls 12 --output-format json -p 'What does astronomy study?'
```

`-p` 执行一次调研。`standard` 用 URL 浏览，`doc_id` 用本次运行中的文档 ID 浏览，`fast` 适合快速检索。`--max-tool-calls` 设置工具调用预算，`--focus` 指定希望重点关注的证据。

| `--output-format` | 标准输出 |
| --- | --- |
| `text`（默认） | 供父代理使用的 Markdown 报告，附可用的正文来源和运行统计。 |
| `json` | 一个 JSON 对象，包含 `report`、`canonical_answer`、`sources`、用量、压缩计数、`stop_reason` 和 `error`。 |
| `stream-json` | NDJSON，每行一个事件，包括 `thinking`、`assistant`、`tool_use`、`tool_result`、`compact`、`error` 和最终的 `result` 事件。最终报告在该事件的 `result` 字段。 |

请分别接收标准输出和标准错误。调研出错且没有生成报告时，`text` 和 `json` 返回退出码 `1`。发出 `error` 事件时，`stream-json` 返回 `1`。部分报告也可能附带 `error`。完整报告的 `Original source links` 附录用本轮返回非空摘录的记录生成，并将文档编号对应到实际 URL。附录出现在最终 NDJSON/SSE 结果中，不随模型的中间文本事件发送。结构化字段 `sources_with_excerpts` 及其旧别名 `verified_sources` 也列出有返回正文的 URL；这些列表不代表摘录已核实某条结论。

开启自动启动时，CLI、MCP 和 HTTP 的首个调研请求可以冷启动参考 WSL 模型。使用独立管理的模型时，传入 `--no-autostart`，或在工作区配置中设置 `vllm_autostart.enabled: false`。CLI 诊断日志写入 `<work-dir>/.drtulu/debug.log`。

## 接入 Claude Code 和其他 MCP 客户端

在 Claude Code 中打开运行时项目，会加载使用服务器键 `drtulu` 的项目级 `.mcp.json`。配置从客户端进程环境读取 `DRTULU_PROJECT_DIR`，默认使用 `.`。需要显式指定绝对路径时，在启动 Claude Code 前设置该变量。按提示批准项目 MCP 后，可调用 `mcp__drtulu__deep_research`，或委托给随附的 `drtulu-researcher` 子代理。[项目 MCP 配置](../.mcp.json)

在其他 Claude Code 项目中，将下面生成的 `drtulu` 项合并到调用方项目 `.mcp.json` 的 `mcpServers` 下。其他 MCP 客户端可按各自的配置格式填写相同的可执行文件和参数数组。在 PowerShell 中按上文设置 `$root` 和 `$python` 后执行。

```powershell
@{
    mcpServers = @{
        drtulu = @{
            type = 'stdio'
            command = $python
            args = @('-I', '-X', 'utf8', '-m', 'drtulu_agent', '--work-dir', $root,
                     '--mcp', '--mcp-transport', 'stdio')
        }
    }
} | ConvertTo-Json -Depth 5
```

客户端会启动一个 stdio 子进程。子进程读取运行时工作区配置，并可继承客户端进程环境中的凭据。该传输方式可独立于终端界面和 `18080` 监听服务运行。CLI 还接受 `--mcp-transport sse` 和 `--mcp-transport streamable-http`，监听设置由 MCP SDK 提供。CLI 的 `--host` 和 `--port` 用于 `--serve-subagent`。

| MCP 工具 | 用法 |
| --- | --- |
| `research_health` | 检查已配置的模型和工具端点。 |
| `deep_research` | 同步处理短任务。传入 `query`，可选 `mode`、`max_tool_calls` 或 `focus_hint`。默认返回 Markdown，设置 `output_json: true` 时返回 JSON 文本。 |
| `research_task_start` | 提交耗时较长或需要等待模型加载的任务，立即返回 `task_id`。 |
| `research_task_status`、`research_task_list`、`research_task_cancel` | 按 ID 查询、列出任务或请求取消。 |

两个调研工具默认使用 `40` 次工具调用，并将 `max_tool_calls` 限制在 `1` 到 `150`。后台任务运行时，请保持同一个 stdio 连接和服务进程存活。使用返回的 `task_id` 轮询 `research_task_status`，直至 `completed`、`failed` 或 `cancelled`，再读取可用的 `result`。任务 ID 保存在服务进程内存中，进程退出即失效。若客户端每次调用都会启动新进程，可改用 `deep_research`、单次 CLI 调用或常驻 HTTP 服务。

## HTTP 和 SSE

按上文设置路径后，在一个 PowerShell 窗口启动服务。在另一个同样设置过的窗口运行请求示例。本机使用时请绑定回环地址。HTTP 服务没有内置鉴权，任何能访问端口的客户端都可以提交请求或查看任务状态。联网工具和远程模型涉及的数据传输见[部署指南](deployment.zh-CN.md)。

```powershell
& $python -I -X utf8 -m drtulu_agent --work-dir $root --serve-subagent `
    --host 127.0.0.1 --port 18080
```

### JSON 或 SSE 调研请求

`POST /v1/research` 默认返回结构化调研结果。请求字段 `max_tool_calls` 接受 `1` 至 `150`，默认 `40`。检查 `/health` 中的 `model_endpoint.ok` 和 `tools_endpoint.ok` 可了解依赖状态。顶层 `status` 表示 HTTP 服务已响应。

```powershell
$base = 'http://127.0.0.1:18080'
Invoke-RestMethod "$base/health"

$request = @{
    query = 'What does astronomy study?'
    mode = 'fast'
    max_tool_calls = 12
}
$body = $request | ConvertTo-Json -Compress
$result = Invoke-RestMethod "$base/v1/research" -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ($utf8.GetBytes($body))
$result | Select-Object report, sources, error
```

在同一个请求中设置 `stream: true` 可接收 SSE。每个 `data:` 帧携带与 CLI NDJSON 字段一致的 JSON 事件，流以 `data: [DONE]` 结束。读取最终的 `result` 事件并处理错误事件。流中可能包含推理文本和工具原始输出。

```powershell
$streamRequest = $request.Clone()
$streamRequest['stream'] = $true
$streamRequest | ConvertTo-Json -Compress | curl.exe --no-buffer --silent --show-error `
    --noproxy '*' --header 'Content-Type: application/json; charset=utf-8' `
    --data-binary '@-' "$base/v1/research"
```

### 后台任务

使用 `POST /v1/tasks` 提交工作，无需持续打开调研请求。复用 JSON 示例中的 `$body`。重复执行最后一行轮询同一个 HTTP 服务，直至任务进入终态。

```powershell
$job = Invoke-RestMethod "$base/v1/tasks" -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ($utf8.GetBytes($body))
$taskUri = "$base/v1/tasks/$($job.task_id)"
Invoke-RestMethod $taskUri
```

`GET /v1/tasks` 列出任务，`DELETE /v1/tasks/{task_id}` 请求取消。用 `GET /v1/tasks/{task_id}` 查询最终状态和 `result`。可用不同的 HTTP 连接轮询同一个运行中的服务进程。重启服务会清除任务和轨迹。`GET /v1/traces` 读取内存中的轨迹树，可用 `trace_id` 筛选。

### OpenAI 兼容 Chat Completions

将基础地址设为 `http://127.0.0.1:18080/v1`。`GET /v1/models` 列出 `dr-tulu2-subagent`（标准）和 `dr-tulu2-fast`（快速）。这些 ID 选择调研模式，底层模型由运行时的 provider 配置决定。要求填写 API Key 的客户端可对本机回环服务填写占位值 `local`。

```powershell
$chat = @{
    model = 'dr-tulu2-subagent'
    messages = @(@{ role = 'user'; content = $request.query })
    max_tool_calls = 12
} | ConvertTo-Json -Depth 5 -Compress
$reply = Invoke-RestMethod "$base/v1/chat/completions" -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ($utf8.GetBytes($chat))
$reply.choices[0].message.content
```

`POST /v1/chat/completions` 使用 `system` 和 `user` 消息中的文本开始一次新的调研。非流式响应在 `choices[0].message.content` 中返回报告。设置 `stream: true` 时，过程信息可能出现在 `delta.reasoning_content` 中。最终报告在停止块和 `[DONE]` 之前通过 `delta.content` 一次性发送。需要结构化来源、错误和工具事件时，使用 `/v1/research`。

## Python SDK

将下文保存为调用方项目中的 `research.py`，用运行时的 Python 和第一节设置的绝对工作区路径执行。每次 `run` 都启动独立的调研会话。

```python
import asyncio
import os
from pathlib import Path

from drtulu_agent import ResearchMode, ResearchRequest, SubagentRunner


async def main():
    workspace = Path(os.environ["DRTULU_PROJECT_DIR"]).resolve()
    runner = SubagentRunner(work_dir=str(workspace))
    request = ResearchRequest(
        query="What does astronomy study?",
        mode=ResearchMode.FAST,
        max_tool_calls=12,
    )
    result = await runner.run(request)
    if result.error:
        raise RuntimeError(result.error)
    print(result.format_for_parent_agent())


if __name__ == "__main__":
    asyncio.run(main())
```

```powershell
& $python -I -X utf8 .\research.py
```

用 `result.to_dict()` 获取结构化数据，或用 `async for` 遍历 `runner.stream_events(request)`。事件字典与 CLI 和调研 SSE 使用的格式相同。
