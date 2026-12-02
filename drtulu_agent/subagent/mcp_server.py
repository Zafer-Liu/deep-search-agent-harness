"""MCP server exposing DR-Tulu2 research tools to MCP hosts.

Supports both `mcp` v2 (`MCPServer`) and `mcp` v1 (`FastMCP`), over `stdio`, `sse`, or `streamable-http`.
"""

from __future__ import annotations

import json
from typing import Any, Literal

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:  # pragma: no cover - fallback for mcp 1.x environments
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[no-redef]

from drtulu_agent.client import check_endpoints_health
from drtulu_agent.config import AppConfig, ResearchMode, load_config
from drtulu_agent.subagent.runner import ResearchRequest, SubagentRunner


def create_mcp_server(
    runner: SubagentRunner | None = None,
    config: AppConfig | None = None,
    work_dir: str = ".",
) -> Any:
    cfg = config or (runner.config if runner else load_config(work_dir=work_dir))
    active_runner = runner or SubagentRunner(config=cfg, work_dir=work_dir)

    mcp = _MCPServerClass("drtulu-research")

    @mcp.tool()
    async def deep_research(
        query: str,
        max_tool_calls: int = 40,
        mode: str = "standard",
        focus_hint: str = "",
        output_json: bool = False,
    ) -> str:
        """Run DR-Tulu2 as an isolated Deep Research Subagent.

        Executes multi-step search and page inspection with automatic context
        compression, returning a synthesized report and sources with excerpts.

        Args:
            query: The research question or investigation brief.
            max_tool_calls: Maximum search + webterminal calls allowed (1-150, default 40).
            mode: 'standard', 'doc_id', 'fast', or 'exhaustive' (attempt every candidate within budget).
            focus_hint: Optional focus topic to prioritize during research and context compression.
            output_json: If True, returns full structured JSON metadata + report; otherwise formatted Markdown.
        """
        try:
            rmode = ResearchMode(mode)
        except ValueError:
            rmode = ResearchMode.STANDARD

        req = ResearchRequest(
            query=query,
            mode=rmode,
            max_tool_calls=max(1, min(150, max_tool_calls)),
            focus_hint=focus_hint,
        )
        res = await active_runner.run(req)
        if output_json:
            return json.dumps(res.to_dict(), ensure_ascii=False, indent=2)
        return res.format_for_parent_agent()

    @mcp.tool()
    async def research_task_start(
        query: str,
        max_tool_calls: int = 40,
        mode: str = "standard",
        focus_hint: str = "",
        name: str = "",
    ) -> str:
        """Launch an asynchronous DR-Tulu2 background subagent task and return its task_id immediately."""
        try:
            rmode = ResearchMode(mode)
        except ValueError:
            rmode = ResearchMode.STANDARD

        req = ResearchRequest(
            query=query,
            mode=rmode,
            max_tool_calls=max(1, min(150, max_tool_calls)),
            focus_hint=focus_hint,
        )
        task_id = active_runner.launch_background(req, name=name)
        return json.dumps(
            {
                "task_id": task_id,
                "status": "running",
                "message": "Background research subagent started. Poll with research_task_status(task_id).",
            },
            ensure_ascii=False,
        )

    @mcp.tool()
    async def research_task_status(task_id: str) -> str:
        """Check status, live progress (tool calls, tokens, sources), and result of a background research task."""
        bg = active_runner.task_manager.get(task_id)
        if bg is None:
            return json.dumps({"error": f"Unknown task_id '{task_id}'"}, ensure_ascii=False)
        return json.dumps(bg.to_dict(), ensure_ascii=False, indent=2)

    @mcp.tool()
    async def research_task_list() -> str:
        """List all running and completed DR-Tulu2 background subagent tasks."""
        tasks = [
            {
                "task_id": t.id,
                "name": t.name,
                "status": t.status,
                "elapsed_s": round(t.elapsed_s, 1),
                "tool_calls": t.progress.tool_call_count,
                "sources": t.progress.sources_count,
                "query": t.query[:100],
            }
            for t in active_runner.task_manager.list_tasks()
        ]
        return json.dumps({"tasks": tasks}, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def research_task_cancel(task_id: str) -> str:
        """Cancel a running background research subagent task."""
        cancelled = active_runner.task_manager.cancel(task_id)
        return json.dumps({"task_id": task_id, "cancelled": cancelled}, ensure_ascii=False)

    @mcp.tool()
    async def research_health() -> str:
        """Check readiness of the local DR-Tulu2 vLLM model server (:8000) and Search/Terminal service (:1214)."""
        h = await check_endpoints_health(cfg.primary_provider, cfg.tools)
        return json.dumps(
            {
                "model_ok": h.model_ok,
                "model_url": h.model_url,
                "model_detail": h.model_detail,
                "tools_ok": h.tools_ok,
                "tools_url": h.tools_url,
                "tools_detail": h.tools_detail,
                "documents_count": h.documents_count,
                "local_fallback_enabled": cfg.tools.enable_local_fallback,
            },
            ensure_ascii=False,
            indent=2,
        )

    return mcp


def run_mcp_server(
    transport: Literal["stdio", "sse", "streamable-http"] = "stdio",
    config: AppConfig | None = None,
    work_dir: str = ".",
) -> None:
    server = create_mcp_server(config=config, work_dir=work_dir)
    server.run(transport=transport)
