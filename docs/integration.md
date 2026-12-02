# Integration guide

[简体中文](integration.zh-CN.md) · [Back to README](../README.md)

Deep Search Agent Harness exposes the research loop through the CLI, MCP, HTTP, and Python. This guide covers runtime version `0.2.0`. The repository defaults to Ai2 DR-Tulu2-4B. To use another model, configure an OpenAI-compatible provider that supports streamed tool calls. Prepare the harness environment, model, and search backend first. [Deployment and provider requirements](deployment.md)

## CLI from any directory

The examples below use Windows PowerShell. On macOS, see [the launcher and stdio MCP configuration](macos.md#use-the-launcher-from-another-project).

In PowerShell, replace the example path with the absolute path of the harness checkout. Run this setup in each shell that uses the examples.

```powershell
$env:DRTULU_PROJECT_DIR = 'E:\work\deep-search-agent-harness'
$root = (Resolve-Path -LiteralPath $env:DRTULU_PROJECT_DIR).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
```

Use the harness's Python from any caller directory. The `drtulu` entry point belongs to its virtual environment. `-I` isolates imports from the caller directory, `-X utf8` enables UTF-8, and `--work-dir` points to the harness's configuration and artifact directory. Install `drtulu_agent` into that environment so the module can be imported in isolated mode.

```powershell
& $python -I -X utf8 -m drtulu_agent --work-dir $root --mode fast `
    --max-tool-calls 12 --output-format json -p 'What does astronomy study?'
```

`-p` runs a single research request. Choose `standard` for URL-based browsing, `doc_id` for browsing by document IDs from the current run, or `fast` for a quick scan. Use `--max-tool-calls` to set the tool budget and `--focus` to add an evidence focus hint.

| `--output-format` | Standard output |
| --- | --- |
| `text` (default) | Markdown report for the parent agent, including sources with excerpts and run statistics when available. |
| `json` | One JSON object with `report`, `canonical_answer`, `sources`, usage, compression counts, `stop_reason`, and `error`. |
| `stream-json` | NDJSON, with one event per line. Examples include `thinking`, `assistant`, `tool_use`, `tool_result`, `compact`, `error`, and the final `result` event. Read the final report from that event's `result` field. |

Capture stdout and stderr separately. `text` and `json` return exit code `1` for a research error with no report, and `stream-json` returns `1` if an `error` event is emitted. A partial report can also carry an `error`. Completed reports include an `Original source links` appendix from non-empty excerpts in the current run. It maps document IDs to their recorded URLs and is included in the final NDJSON/SSE result, not the model's intermediate text events. In structured results, `sources_with_excerpts` and its legacy alias `verified_sources` list URLs for which text was returned. Neither list verifies that an excerpt supports a specific claim.

The first research request through CLI, MCP, or HTTP can cold-start the reference WSL model if auto-start is enabled. Use `--no-autostart` for a separately managed model, or set `vllm_autostart.enabled: false` in the workspace config. The CLI writes diagnostic logs to `<work-dir>/.drtulu/debug.log`.

## MCP in Claude Code and other clients

Open the harness project in Claude Code to load its project-scoped `.mcp.json` with the server key `drtulu`. The config reads `DRTULU_PROJECT_DIR` from the client environment and falls back to `.`. Set the variable before launching Claude Code to use an explicit absolute path. Approve the project MCP when prompted, then call `mcp__drtulu__deep_research` or delegate through the bundled `drtulu-researcher` subagent. [Project MCP config](../.mcp.json)

In a different Claude Code project, merge the `drtulu` entry generated below into the caller project's `.mcp.json` under `mcpServers`. For another MCP client, enter the same executable and argument array using its config format. Run this in PowerShell after setting `$root` and `$python` as above.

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

The client starts the stdio worker as a subprocess. It uses the harness workspace configuration and can inherit credentials from the client process environment. TUI startup and the `18080` listener are optional for this transport. The CLI also accepts `--mcp-transport sse` and `--mcp-transport streamable-http`, with listener settings supplied by the MCP SDK. The CLI's `--host` and `--port` apply to `--serve-subagent`.

| MCP tool | Use |
| --- | --- |
| `research_health` | Check configured model and tool endpoints. |
| `deep_research` | Run a short request synchronously. Pass `query` and optional `mode`, `max_tool_calls`, or `focus_hint`. Returns Markdown by default or JSON text with `output_json: true`. |
| `research_task_start` | Submit a long task or one that may wait for the model to load. Returns a `task_id` immediately. |
| `research_task_status`, `research_task_list`, `research_task_cancel` | Poll by ID, list tasks, or request cancellation. |

Both research tools default to `40` tool calls and constrain `max_tool_calls` to `1`–`150`. Keep the same stdio connection and server process alive while a background task runs. Poll `research_task_status` with the returned `task_id` until `completed`, `failed`, or `cancelled`, and read the `result` if present. Task IDs live in the server process's memory and expire when it exits. A client that launches a fresh process for every call should use `deep_research`, the one-shot CLI, or a persistent HTTP server.

## HTTP and SSE

Start the server in one PowerShell window with the path setup above. Run the request examples in a second window with the same setup. Keep the bind address on loopback for local use. Any reachable client can submit requests or inspect task state because this service has no built-in authentication. Live tools and remote models follow the data boundaries in the [deployment guide](deployment.md).

```powershell
& $python -I -X utf8 -m drtulu_agent --work-dir $root --serve-subagent `
    --host 127.0.0.1 --port 18080
```

### Research as JSON or SSE

`POST /v1/research` returns the structured research result by default. The `max_tool_calls` request field accepts values from `1` to `150` and defaults to `40`. Look at `model_endpoint.ok` and `tools_endpoint.ok` in `/health` for dependency status. The top-level `status` reports that the HTTP service responded.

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

Set `stream: true` in the same request to receive SSE. Each `data:` frame carries a JSON event with the same fields as CLI NDJSON, followed by `data: [DONE]` at the end of the stream. Read the final `result` event and handle error events. The stream can contain reasoning text and raw tool output.

```powershell
$streamRequest = $request.Clone()
$streamRequest['stream'] = $true
$streamRequest | ConvertTo-Json -Compress | curl.exe --no-buffer --silent --show-error `
    --noproxy '*' --header 'Content-Type: application/json; charset=utf-8' `
    --data-binary '@-' "$base/v1/research"
```

### Background tasks

Use `POST /v1/tasks` to start work without holding a research request open. Reuse `$body` from the JSON example. Repeat the last line to poll the same HTTP server until the task reaches a terminal state.

```powershell
$job = Invoke-RestMethod "$base/v1/tasks" -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ($utf8.GetBytes($body))
$taskUri = "$base/v1/tasks/$($job.task_id)"
Invoke-RestMethod $taskUri
```

`GET /v1/tasks` lists tasks. `DELETE /v1/tasks/{task_id}` requests cancellation. Poll `GET /v1/tasks/{task_id}` for the final state and `result`. Separate HTTP connections can poll a running process. A server restart clears tasks and traces. Use `GET /v1/traces` to read its in-memory trace tree, optionally filtered by `trace_id`.

### OpenAI-compatible chat completions

Use `http://127.0.0.1:18080/v1` as the base URL. `GET /v1/models` advertises `dr-tulu2-subagent` (standard) and `dr-tulu2-fast` (fast). These IDs select a research mode. The underlying model is selected by the harness provider config. Clients that require an API key field can use `local` as a placeholder for the loopback service.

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

`POST /v1/chat/completions` uses the text of `system` and `user` messages to start each research run. Non-streaming responses put the report in `choices[0].message.content`. With `stream: true`, progress can appear in `delta.reasoning_content`, and the final report is sent together in `delta.content` before the stop chunk and `[DONE]`. Use `/v1/research` for structured sources, errors, and per-tool events.

## Python SDK

Save this as `research.py` in the calling project. Run it with the harness Python and the absolute workspace from the first section. Each `run` starts a separate research conversation.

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

Use `result.to_dict()` for structured data or iterate `runner.stream_events(request)` with `async for` for the same event dictionaries used by the CLI and research SSE.
