"""Tools package exports and factory helper."""

from __future__ import annotations

from drtulu_agent.config import ResearchMode, ToolsServiceConfig
from drtulu_agent.tools.base import Tool, ToolRegistry, ToolResult
from drtulu_agent.tools.document_refs import (
    DocumentReferenceError,
    DocumentReferences,
    QueryRecord,
    SourceRecord,
    WebAssetStore,
)
from drtulu_agent.tools.search import SearchParams, SearchTool
from drtulu_agent.tools.webterminal import (
    WebTerminalParams,
    WebTerminalTool,
    execute_local_pipeline,
)


def create_research_registry(
    tools_config: ToolsServiceConfig,
    asset_store: WebAssetStore,
    work_dir: str = ".",
    mode: ResearchMode = ResearchMode.STANDARD,
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        SearchTool(tools_config, asset_store=asset_store, work_dir=work_dir, mode=mode)
    )
    registry.register(
        WebTerminalTool(
            tools_config, asset_store=asset_store, work_dir=work_dir, mode=mode
        )
    )
    return registry


__all__ = [
    "DocumentReferenceError",
    "DocumentReferences",
    "QueryRecord",
    "SearchParams",
    "SearchTool",
    "SourceRecord",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "WebAssetStore",
    "WebTerminalParams",
    "WebTerminalTool",
    "create_research_registry",
    "execute_local_pipeline",
]
