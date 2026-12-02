"""Internal SubResearchTool allowing a lead ResearchAgent to delegate isolated sub-questions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from drtulu_agent.config import ResearchMode
from drtulu_agent.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from drtulu_agent.agent import ResearchAgent
    from drtulu_agent.subagent.runner import SubagentRunner


class SubResearchParams(BaseModel):
    query: str = Field(description="Focused research sub-question to investigate in an isolated context.")
    description: str = Field(default="", description="Short 3-6 word label for this sub-research task.")
    max_tool_calls: int = Field(default=25, ge=1, le=150, description="Tool call budget for the sub-agent.")
    run_in_background: bool = Field(
        default=False,
        description="If true, runs asynchronously in background and notifies via <task-notification> when complete.",
    )
    focus_hint: str = Field(default="", description="Optional evidence focus priority.")


class SubResearchTool(Tool):
    """Spawns an isolated child DR-Tulu2 subagent.

    Child subagents created by SubagentRunner do NOT register SubResearchTool,
    guaranteeing single-hop delegation and preventing infinite recursion.
    """

    name = "SubResearch"
    description = (
        "Delegate a self-contained research sub-question to an isolated DR-Tulu2 sub-agent "
        "with its own 128K context window, search/webterminal budget, and automatic compression. "
        "Use when investigating multiple independent entities or claims in parallel."
    )
    params_model = SubResearchParams
    category = "read"

    def __init__(self, runner: SubagentRunner, parent_agent: ResearchAgent) -> None:
        self._runner = runner
        self._parent_agent = parent_agent

    def is_concurrency_safe(self, args: dict[str, Any]) -> bool:
        return True

    async def execute(self, params: BaseModel) -> ToolResult:
        from drtulu_agent.subagent.runner import ResearchRequest

        p: SubResearchParams = params  # type: ignore[assignment]
        req = ResearchRequest(
            query=p.query,
            mode=self._parent_agent.mode if self._parent_agent else ResearchMode.STANDARD,
            max_tool_calls=p.max_tool_calls,
            focus_hint=p.focus_hint,
            parent_id=self._parent_agent.agent_id if self._parent_agent else None,
            trace_id=(
                (self._parent_agent.trace_id or self._parent_agent.agent_id)
                if self._parent_agent
                else None
            ),
        )

        if p.run_in_background:
            task_id = self._runner.launch_background(req, name=p.description or "sub-research")
            return ToolResult(
                output=(
                    f"Sub-researcher launched in background.\n"
                    f"Task ID: {task_id}\n"
                    f"Description: {p.description or p.query[:50]}\n"
                    f"The system will automatically deliver a <task-notification> when complete."
                )
            )

        res = await self._runner.run(req)
        if res.error and not res.report:
            return ToolResult(output=f"Sub-research failed: {res.error}", is_error=True)
        return ToolResult(output=res.format_for_parent_agent())
