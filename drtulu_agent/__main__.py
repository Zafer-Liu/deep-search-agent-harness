"""Unified CLI entry point for Deep Search Agent Harness:
1. Interactive Terminal Panel (TUI): `drtulu`
2. Headless Subagent CLI:            `drtulu -p "question" --output-format text|json|stream-json`
3. MCP Subagent Server:              `drtulu --mcp [--mcp-transport stdio|sse|streamable-http]`
4. HTTP + OpenAI-compat Subagent:    `drtulu --serve-subagent [--host 127.0.0.1] [--port 18080]`
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from drtulu_agent.branding import PROJECT_NAME
from drtulu_agent.config import ResearchMode, load_config


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drtulu",
        description=f"{PROJECT_NAME} — local research and subagent delegation",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=None,
        help="Project folder for configuration, logs, and research artifacts (default: current directory)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config.yaml, relative to --work-dir if not absolute",
    )
    parser.add_argument(
        "--mode",
        choices=[m.value for m in ResearchMode],
        default=None,
        help="Research mode: standard, doc_id, fast, or exhaustive (attempt every search candidate)",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        metavar="QUERY",
        default=None,
        help="Run non-interactively as a subagent on QUERY and print result to stdout",
    )
    parser.add_argument(
        "--output-format",
        choices=["text", "json", "stream-json"],
        default="text",
        help="Output format for -p subagent mode: text, json, or stream-json (NDJSON)",
    )
    parser.add_argument(
        "--max-tool-calls",
        type=int,
        default=None,
        help="Override maximum search + webterminal tool calls for -p subagent mode",
    )
    parser.add_argument(
        "--focus",
        default="",
        help="Optional evidence focus hint for research and context compression",
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        default=False,
        help="Start as an MCP Subagent Server exposing `deep_research` & async task tools",
    )
    parser.add_argument(
        "--mcp-transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="Transport protocol when running with --mcp (default: stdio)",
    )
    parser.add_argument(
        "--serve-subagent",
        action="store_true",
        default=False,
        help="Start HTTP Subagent Server (/v1/research, /v1/tasks, /v1/chat/completions)",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind host for --serve-subagent (default from config: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port for --serve-subagent (default from config: 18080)",
    )
    parser.add_argument(
        "--alt-screen",
        action="store_true",
        default=False,
        help="Use terminal alternate screen in TUI mode instead of NoAltScreenDriver",
    )
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        default=False,
        help="Disable automatic WSL vLLM startup when local :8000 is offline",
    )
    return parser


async def run_cli_prompt(
    config,
    query: str,
    output_format: str = "text",
    max_tool_calls: int | None = None,
    focus_hint: str = "",
    work_dir: str = ".",
) -> int:
    from drtulu_agent.subagent.runner import ResearchRequest, SubagentRunner

    runner = SubagentRunner(config=config, work_dir=work_dir)
    req = ResearchRequest(
        query=query,
        mode=config.research_mode,
        max_tool_calls=max_tool_calls,
        focus_hint=focus_hint,
    )

    if output_format == "stream-json":
        had_error = False
        async for ev in runner.stream_events(req):
            if ev.get("type") == "error":
                had_error = True
            print(json.dumps(ev, ensure_ascii=False), flush=True)
        return 1 if had_error else 0

    res = await runner.run(req)
    if output_format == "json":
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2), flush=True)
    else:
        if res.error and not res.report:
            print(f"Error: {res.error}", file=sys.stderr, flush=True)
            return 1
        print(res.format_for_parent_agent(), flush=True)
    return 1 if (res.error and not res.report) else 0


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    workspace = (args.work_dir or Path.cwd()).expanduser().resolve()
    if not workspace.is_dir():
        parser.error(f"Work directory does not exist or is not a directory: {workspace}")
    work_dir = str(workspace)
    config_path = workspace / args.config.expanduser() if args.config is not None else None

    (workspace / ".drtulu").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        filename=str(Path(work_dir, ".drtulu", "debug.log")),
        filemode="a",
    )

    try:
        config = load_config(path=config_path, work_dir=workspace)
    except Exception as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.mode:
        config.research_mode = ResearchMode(args.mode)
    if args.no_autostart:
        config.vllm_autostart.enabled = False

    # 1) MCP Subagent Server mode
    if args.mcp:
        from drtulu_agent.subagent.mcp_server import run_mcp_server

        run_mcp_server(transport=args.mcp_transport, config=config, work_dir=work_dir)
        return

    # 2) HTTP / SSE / OpenAI-compatible Subagent Server mode
    if args.serve_subagent:
        import uvicorn

        from drtulu_agent.subagent.http_server import create_subagent_http_app

        host = args.host or config.subagent_server.host
        port = args.port or config.subagent_server.port
        http_app = create_subagent_http_app(config=config, work_dir=work_dir)
        uvicorn.run(http_app, host=host, port=port)
        return

    # 3) Non-interactive CLI Subagent mode (-p)
    if args.prompt is not None:
        code = asyncio.run(
            run_cli_prompt(
                config=config,
                query=args.prompt,
                output_format=args.output_format,
                max_tool_calls=args.max_tool_calls,
                focus_hint=args.focus,
                work_dir=work_dir,
            )
        )
        if code != 0:
            sys.exit(code)
        return

    # 4) Interactive Terminal Panel (Textual TUI)
    from drtulu_agent.app import DRTuluApp
    from drtulu_agent.driver import NoAltScreenDriver

    driver_cls = None if args.alt_screen else NoAltScreenDriver
    tui = DRTuluApp(config=config, work_dir=work_dir, driver_class=driver_cls)
    tui.run()


if __name__ == "__main__":
    main()
