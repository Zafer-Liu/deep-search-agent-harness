# Deep Search Agent Harness

**English** · [简体中文](README.zh-CN.md)

![Deep Search Agent Harness banner: ask a question and trace the evidence](docs/assets/hero.svg)

**Run multi-step research, inspect the source excerpts, and export the result.** Use the terminal panel or delegate a research task from another project.

[Quick start](#quick-start) · [Call from another project](#call-from-another-project) · [Open Deep Research Agents](docs/model-landscape.md) · [Deployment guide](docs/deployment.md) · [Integration guide](docs/integration.md)

## What it is

Deep Search Agent Harness is a runtime for tool-using research models. The model decides what to search and read. The harness runs those tool calls, sends their results back to the model, manages tool and context budgets, and keeps a record of sources and excerpts.

**This repository's local deployment uses [Ai2 DR-Tulu2-4B](https://huggingface.co/allenai/DR-Tulu2-4B) through vLLM.** The model is configurable: another endpoint must support OpenAI-compatible streaming chat completions and the research tool calls. Match the context and sampling settings to the endpoint; being served by an OpenAI-compatible API alone does not make a model a capable research agent.

The harness is separate from the model weights and the [upstream training and evaluation code](https://github.com/allenai/dr-tulu2). It adds interactive research, saved sessions, report export, and interfaces for other agents. It is not a coding agent or a training framework.

Ai2 reports that DR-Tulu2-4B led the evaluated **Open Deep Research agents** on **9 of 10** benchmarks, averaging **49.3**. See the [comparison and project links](docs/model-landscape.md) for the other agents, the exception, and the separate large open-weight model baselines.

## When to use it

| Scenario | Example | How to use it |
| --- | --- | --- |
| Investigate a public topic | Compare two technical standards against their primary documentation. | Use the terminal panel and follow `/sources` as the answer develops. |
| Research a selected collection | Compare what a set of white papers says about the same technical claim. | Connect a searchable corpus and use `doc_id` mode to refer to search hits by document ID. |
| Delegate a research step | Ask a parent agent to obtain a source-backed brief before writing a proposal. | Call the CLI, MCP tools, HTTP API, or Python SDK. |

## Quick start

### Windows with a prepared WSL2 deployment

Use this path if the project virtual environment, the `drtulu2` WSL2 distribution, the model weights, and the inference image are already in place. Otherwise, start with the [deployment guide](docs/deployment.md). The launchers do not install these prerequisites.

Start the terminal panel from the project root, or double-click [`start.cmd`](start.cmd):

```powershell
.\start.cmd
```

Wait for the model to be ready, then enter a research question. If vLLM auto-start is enabled, the panel starts the configured local model when needed. Use `/vllm logs` to follow a cold start. Web search requires a configured provider or a local corpus; a running model alone does not provide web access.

- `/sources` lists discovered sources and shows which ones returned excerpts.
- `/report` exports the latest completed answer in the current session as UTF-8 Markdown in `reports/`. New reports include original links from pages that returned excerpts in that run. Search-only leads, tool logs, and reasoning blocks are not part of the appendix.
- `/session resume <id>` reopens a saved conversation before export. `/help` lists the remaining commands and shortcuts.

Double-click [`stop.cmd`](stop.cmd) or run the following to exit the panel and stop the project's inference and demo containers without removing weights, session files, or Docker itself:

```powershell
.\stop.cmd
```

For non-interactive shutdown, use `--no-pause`. For an existing model endpoint or a fresh Python environment, see [deployment and configuration](docs/deployment.md).

### macOS

With Python 3.11+ installed, create the harness environment:

```bash
sh ./scripts/setup-macos.sh
```

Follow the [macOS setup guide](docs/macos.md) to select a model endpoint and save its configuration, then start the terminal panel:

```bash
sh ./start-macos.sh
```

The launcher connects to your model service without starting WSL, Docker, or an inference server. The guide covers the existing DR-Tulu2 endpoint and an optional local Ollama configuration.

### Read every search candidate

Enter `/mode exhaustive` in the terminal panel, then ask a new research question. The harness attempts each unique search candidate automatically and supplies a bounded excerpt for each successful read. Searches and reads share the same tool budget, so each search admits only as many results as the remaining budget can cover. The Inspector reports candidates attempted, excerpts returned, and unreadable pages separately. This mode can take longer; it does not guarantee access to every page or provide full-page text in the model context.

For the CLI use `--mode exhaustive`; for `deep_research`, `research_task_start`, or `POST /v1/research`, pass `mode: "exhaustive"`. Structured results include `candidate_coverage`. With the Zhipu search backend configured, automatic reads use [Web Reader MCP](https://docs.bigmodel.cn/cn/coding-plan/mcp/reader-mcp-server) and do not retry through direct HTTP from the host.

### Call from another project

The CLI does not require MCP or the terminal panel. Set `DRTULU_PROJECT_DIR` in the calling environment to the absolute path of this checkout. This example uses the checkout's prepared Windows virtual environment and returns JSON on stdout:

```powershell
& (Join-Path $env:DRTULU_PROJECT_DIR '.venv\Scripts\python.exe') -I -X utf8 -m drtulu_agent --work-dir $env:DRTULU_PROJECT_DIR --mode fast --max-tool-calls 12 --output-format json -p 'Explain the main observation goals of JWST using primary sources.'
```

`--work-dir` keeps the harness configuration and research artifacts in its own workspace. For tool integration, use the [Windows MCP configuration](.mcp.json) or the [macOS launcher and stdio example](docs/macos.md#use-the-launcher-from-another-project). The [integration guide](docs/integration.md) also covers CLI, HTTP/SSE, and Python.

## How it works

![Architecture: callers submit a question to the research loop, which interacts with the model and search tools and returns a report with sources](docs/assets/architecture.svg)

1. The [research loop](drtulu_agent/agent.py) submits the prompt to the model, runs its search and page-reading calls, and feeds results back until the model produces an answer or the run reaches a limit.
2. The [context manager](drtulu_agent/context/manager.py) moves oversized tool outputs to disk and summarizes older context when necessary. It preserves useful excerpts, document references, and a record of queries during compaction.
3. The [subagent runner](drtulu_agent/subagent/runner.py) gives each delegated request its own conversation and source ledger. The terminal panel separately saves interactive sessions for later use.

## Documentation

| Guide | Covers |
| --- | --- |
| [Deployment](docs/deployment.md) | Requirements, local model service, search options, shutdown, and troubleshooting. |
| [Integration](docs/integration.md) | Calling from other projects, MCP tool names, HTTP requests, and SDK usage. |
| [Open Deep Research Agents](docs/model-landscape.md) | Ai2 benchmark groups, scores, and links to model releases. |
| [Contributing](CONTRIBUTING.md) | Source layout, local development, and documentation conventions. |

The public name and new Python distribution are **Deep Search Agent Harness** / `deep-search-agent-harness`. Existing integrations can keep the `drtulu` command, `drtulu_agent` import, `.drtulu/` workspace, MCP tool names, and `dr-tulu2-subagent` HTTP model identifier.

## Limits and data handling

- A search hit is a lead. A source marked **with excerpts** returned non-empty output; that does not independently verify the report's claims. Review quotes, figures, and conclusions against the source pages.
- Local inference does not make web research offline. Configured search and page readers can receive derived queries and URLs. Use a local model and a local search backend for work that must stay on your machine.
- The bundled demo corpus is small. Use a relevant corpus or configure live search for substantive research. Keep the HTTP integration on a trusted local interface; it does not provide an authentication layer.

## Upstream and licensing

The harness code and documentation are licensed under the [MIT License](LICENSE). The model and upstream evaluation work are by [Ai2](https://allenai.org/) and remain subject to their own terms. See the [model card](https://huggingface.co/allenai/DR-Tulu2-4B) and [upstream repository](https://github.com/allenai/dr-tulu2) for their licenses and citation information.
