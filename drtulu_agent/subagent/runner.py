"""Core SubagentRunner: isolated stateless/stateful DR-Tulu2 execution for external & parent agents."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

from drtulu_agent.agent import (
    AgentEvent,
    BudgetWarningEvent,
    CompactNotification,
    ErrorEvent,
    LoopComplete,
    ResearchAgent,
    RetryEvent,
    StreamText,
    ThinkingText,
    ToolResultEvent,
    ToolUseEvent,
    TurnComplete,
    UsageEvent,
)
from drtulu_agent.client import LLMClient, create_client
from drtulu_agent.config import AppConfig, ResearchMode, load_config
from drtulu_agent.conversation import ConversationManager
from drtulu_agent.subagent.task_manager import TaskManager, TraceManager
from drtulu_agent.tools import WebAssetStore, create_research_registry

_CANONICAL_JSON_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


def extract_canonical_answer(text: str) -> str | None:
    """Extract `{"answer": "..."}` from the end of a DR-Tulu2 report when present."""
    matches = _CANONICAL_JSON_RE.findall(text or "")
    for raw in reversed(matches):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and "answer" in obj:
                return str(obj["answer"]).strip()
        except json.JSONDecodeError:
            continue
    return None


@dataclass
class ResearchRequest:
    query: str
    mode: ResearchMode = ResearchMode.STANDARD
    max_tool_calls: int | None = None
    focus_hint: str = ""
    extra_instructions: str = ""
    parent_id: str | None = None
    trace_id: str | None = None


@dataclass
class SourceCitation:
    url: str
    title: str = ""
    doc_id: str = ""
    inspected: bool = False
    inspect_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "doc_id": self.doc_id,
            "inspected": self.inspected,
            "inspect_count": self.inspect_count,
        }


@dataclass
class ResearchResult:
    report: str
    canonical_answer: str | None = None
    sources: list[SourceCitation] = field(default_factory=list)
    queries_executed: list[str] = field(default_factory=list)
    num_turns: int = 0
    tool_calls_used: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    compactions: int = 0
    spilled_outputs: int = 0
    duration_ms: int = 0
    agent_id: str = ""
    trace_id: str = ""
    stop_reason: str = "end_turn"
    error: str | None = None
    candidate_coverage: dict[str, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        sources_with_excerpts = [s.url for s in self.sources if s.inspected]
        data = {
            "report": self.report,
            "canonical_answer": self.canonical_answer,
            "sources": [s.to_dict() for s in self.sources],
            "sources_with_excerpts": sources_with_excerpts,
            "verified_sources": sources_with_excerpts,  # Legacy alias, not fact verification.
            "queries_executed": self.queries_executed,
            "num_turns": self.num_turns,
            "tool_calls_used": self.tool_calls_used,
            "usage": {
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
            },
            "compression": {
                "compactions": self.compactions,
                "spilled_outputs": self.spilled_outputs,
            },
            "duration_ms": self.duration_ms,
            "agent_id": self.agent_id,
            "trace_id": self.trace_id,
            "stop_reason": self.stop_reason,
            "error": self.error,
        }
        if self.candidate_coverage is not None:
            data["candidate_coverage"] = self.candidate_coverage
        return data

    def format_for_parent_agent(self) -> str:
        """Render a clean, token-efficient markdown envelope ideal for parent LLM consumption."""
        parts: list[str] = []
        if self.error and not self.report:
            return f"[DR-Tulu2 Subagent Error] {self.error}"

        parts.append(self.report.strip() or "(Subagent produced no final report text)")

        inspected = [s for s in self.sources if s.inspected]
        if self.candidate_coverage is not None:
            counts = self.candidate_coverage
            parts.append(
                f"\nCandidate coverage: {counts['attempted']}/{counts['candidates']} attempted, "
                f"{counts['with_excerpts']} with excerpts, {counts['failed']} unreadable."
            )

        parts.append(
            f"\n_[Subagent Stats: {self.num_turns} turns · {self.tool_calls_used} tool calls · "
            f"{len(inspected)}/{len(self.sources)} sources with excerpts · "
            f"{self.compactions} compactions · {self.duration_ms / 1000:.1f}s]_"
        )
        return "\n".join(parts)


class SubagentRunner:
    """High-level orchestrator exposing DR-Tulu2 as a callable Subagent across Python, CLI, MCP, and HTTP."""

    def __init__(
        self,
        config: AppConfig | None = None,
        work_dir: str = ".",
        client_factory: Callable[[], LLMClient] | None = None,
        task_manager: TaskManager | None = None,
        trace_manager: TraceManager | None = None,
    ) -> None:
        self.config = config or load_config(work_dir=work_dir)
        self.work_dir = work_dir
        self._client_factory = client_factory
        self.task_manager = task_manager or TaskManager()
        self.trace_manager = trace_manager or TraceManager()
        self._semaphore = asyncio.Semaphore(max(1, self.config.subagent_server.max_concurrency))
        self._vllm_launcher: Any = None
        if self._client_factory is None and self.config.vllm_autostart.enabled:
            from drtulu_agent.vllm_launcher import VLLMLauncher

            self._vllm_launcher = VLLMLauncher(
                self.config.primary_provider,
                self.config.vllm_autostart,
                work_dir=self.work_dir,
            )

    async def ensure_model_ready(self) -> None:
        if self._vllm_launcher is None or not self._vllm_launcher.is_local_endpoint:
            return
        ok, _ = await self._vllm_launcher.is_online(timeout=2.0)
        if ok:
            return
        st = await self._vllm_launcher.trigger_start()
        if st.state == "starting":
            final_st = await self._vllm_launcher.wait_until_ready(poll_interval_s=3.0)
            if final_st.state != "online":
                raise RuntimeError(f"vLLM auto-start failed: {final_st.detail}")
        elif st.state == "failed":
            raise RuntimeError(f"vLLM auto-start failed: {st.detail}")

    def _make_client(self) -> LLMClient:
        if self._client_factory is not None:
            return self._client_factory()
        return create_client(self.config.primary_provider)

    def _build_isolated_agent(self, req: ResearchRequest) -> tuple[ResearchAgent, WebAssetStore]:
        provider = self.config.primary_provider
        asset_store = WebAssetStore()
        registry = create_research_registry(
            self.config.tools,
            asset_store=asset_store,
            work_dir=self.work_dir,
            mode=req.mode,
        )
        extra = req.extra_instructions
        if req.focus_hint.strip():
            extra = (
                f"{extra}\n\nFocus area requested by caller: {req.focus_hint.strip()}".strip()
            )
        max_calls = req.max_tool_calls or self.config.subagent_server.default_max_tool_calls
        agent = ResearchAgent(
            client=self._make_client(),
            registry=registry,
            asset_store=asset_store,
            protocol=provider.protocol,
            work_dir=self.work_dir,
            context_window=provider.get_context_window(),
            mode=req.mode,
            tools_config=self.config.tools,
            compact_config=self.config.compact,
            is_subagent=True,
            extra_instructions=extra,
            max_tool_calls_override=max_calls,
        )
        agent.parent_id = req.parent_id
        trace_node = self.trace_manager.create(
            agent_type=f"drtulu-{req.mode.value}",
            parent_id=req.parent_id,
            trace_id=req.trace_id,
            query=req.query,
            agent_id=agent.agent_id,
        )
        agent.trace_id = trace_node.trace_id
        return agent, asset_store

    async def run(
        self,
        request: ResearchRequest,
        *,
        event_callback: Callable[[AgentEvent], None] | None = None,
    ) -> ResearchResult:
        """Execute one isolated research subagent rollout and return structured ResearchResult."""
        t0 = time.monotonic()
        agent, asset_store = self._build_isolated_agent(request)
        conv = ConversationManager()
        conv.add_user_message(request.query)

        num_turns = 0
        last_turn_text = ""
        turn_buf = ""
        error_msg: str | None = None

        async with self._semaphore:
            try:
                await self.ensure_model_ready()
                async for event in agent.run(conv):
                    if event_callback is not None:
                        event_callback(event)
                    if isinstance(event, StreamText):
                        turn_buf += event.text
                    elif isinstance(event, TurnComplete):
                        num_turns = event.turn
                        if turn_buf.strip():
                            last_turn_text = turn_buf
                        turn_buf = ""
                        self.trace_manager.update(
                            agent.agent_id,
                            input_tokens=agent.total_input_tokens,
                            output_tokens=agent.total_output_tokens,
                            tool_calls=agent.tool_calls_executed,
                            sources_found=len(asset_store.list_sources()),
                            compactions=agent.recovery_state.compaction_count,
                        )
                    elif isinstance(event, ErrorEvent):
                        error_msg = event.message
                    elif isinstance(event, LoopComplete):
                        num_turns = event.total_turns
                        if event.report.strip():
                            last_turn_text = event.report
                        break
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                self.trace_manager.complete(agent.agent_id, "failed")
            else:
                self.trace_manager.update(
                    agent.agent_id,
                    input_tokens=agent.total_input_tokens,
                    output_tokens=agent.total_output_tokens,
                    tool_calls=agent.tool_calls_executed,
                    sources_found=len(asset_store.list_sources()),
                    compactions=agent.recovery_state.compaction_count,
                )
                self.trace_manager.complete(
                    agent.agent_id, "failed" if (error_msg and not last_turn_text) else "completed"
                )

        report = last_turn_text.strip()
        sources = [
            SourceCitation(
                url=s.url,
                title=s.title,
                doc_id=s.doc_id,
                inspected=s.inspected,
                inspect_count=s.inspect_count,
            )
            for s in asset_store.list_sources()
        ]
        queries = [q.query for q in asset_store.list_queries()]
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        return ResearchResult(
            report=report,
            canonical_answer=extract_canonical_answer(report),
            sources=sources,
            queries_executed=queries,
            num_turns=num_turns,
            tool_calls_used=agent.tool_calls_executed,
            input_tokens=agent.total_input_tokens,
            output_tokens=agent.total_output_tokens,
            compactions=agent.recovery_state.compaction_count,
            spilled_outputs=agent.recovery_state.spilled_tool_results,
            duration_ms=elapsed_ms,
            agent_id=agent.agent_id,
            trace_id=agent.trace_id or agent.agent_id,
            stop_reason="error" if (error_msg and not report) else "end_turn",
            error=error_msg,
            candidate_coverage=agent.candidate_coverage.to_dict() if agent.candidate_coverage else None,
        )

    async def stream_events(self, request: ResearchRequest) -> AsyncIterator[dict[str, Any]]:
        """Stream structured event dictionaries for NDJSON and SSE clients."""
        t0 = time.monotonic()
        agent, asset_store = self._build_isolated_agent(request)
        conv = ConversationManager()
        conv.add_user_message(request.query)

        turn_buf = ""
        last_turn_text = ""
        num_turns = 0
        tool_calls_log: list[dict[str, Any]] = []
        error_msg: str | None = None

        async with self._semaphore:
            try:
                await self.ensure_model_ready()
                async for event in agent.run(conv):
                    if isinstance(event, ThinkingText):
                        yield {"type": "thinking", "text": event.text}
                    elif isinstance(event, StreamText):
                        turn_buf += event.text
                        yield {"type": "assistant", "text": event.text}
                    elif isinstance(event, ToolUseEvent):
                        tool_calls_log.append(
                            {"name": event.tool_name, "tool_id": event.tool_id, "is_error": False}
                        )
                        yield {
                            "type": "tool_use",
                            "tool_name": event.tool_name,
                            "tool_id": event.tool_id,
                            "args": event.arguments,
                        }
                    elif isinstance(event, ToolResultEvent):
                        for tc_item in reversed(tool_calls_log):
                            if tc_item["tool_id"] == event.tool_id:
                                tc_item["is_error"] = event.is_error
                                break
                        yield {
                            "type": "tool_result",
                            "tool_name": event.tool_name,
                            "tool_id": event.tool_id,
                            "output": event.output,
                            "is_error": event.is_error,
                            "spilled": event.spilled,
                            "elapsed": round(event.elapsed, 3),
                        }
                    elif isinstance(event, CompactNotification):
                        yield {
                            "type": "compact",
                            "before_tokens": event.before_tokens,
                            "after_tokens": event.after_tokens,
                            "preserved_sources": event.preserved_sources,
                            "message": event.message,
                        }
                    elif isinstance(event, BudgetWarningEvent):
                        yield {"type": "budget_warning", "message": event.message}
                    elif isinstance(event, RetryEvent):
                        yield {"type": "retry", "reason": event.reason}
                    elif isinstance(event, UsageEvent):
                        yield {
                            "type": "usage",
                            "input_tokens": event.input_tokens,
                            "output_tokens": event.output_tokens,
                            "context_tokens": event.current_context_tokens,
                        }
                    elif isinstance(event, TurnComplete):
                        num_turns = event.turn
                        if turn_buf.strip():
                            last_turn_text = turn_buf
                        turn_buf = ""
                        yield {"type": "turn_complete", "turn": event.turn}
                    elif isinstance(event, ErrorEvent):
                        error_msg = event.message
                        yield {"type": "error", "message": event.message}
                    elif isinstance(event, LoopComplete):
                        num_turns = event.total_turns
                        if event.report.strip():
                            last_turn_text = event.report
                        break
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                self.trace_manager.complete(agent.agent_id, "failed")
                yield {"type": "error", "message": error_msg}
            else:
                self.trace_manager.update(
                    agent.agent_id,
                    input_tokens=agent.total_input_tokens,
                    output_tokens=agent.total_output_tokens,
                    tool_calls=agent.tool_calls_executed,
                    sources_found=len(asset_store.list_sources()),
                    compactions=agent.recovery_state.compaction_count,
                )
                self.trace_manager.complete(agent.agent_id, "completed")

        report = last_turn_text.strip()
        sources = [
            {
                "url": s.url,
                "title": s.title,
                "doc_id": s.doc_id,
                "inspected": s.inspected,
            }
            for s in asset_store.list_sources()
        ]
        result = {
            "type": "result",
            "result": report,
            "canonical_answer": extract_canonical_answer(report),
            "sources": sources,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "num_turns": num_turns,
            "tool_calls": tool_calls_log,
            "usage": {
                "input_tokens": agent.total_input_tokens,
                "output_tokens": agent.total_output_tokens,
            },
            "compression": {
                "compactions": agent.recovery_state.compaction_count,
                "spilled_outputs": agent.recovery_state.spilled_tool_results,
            },
            "agent_id": agent.agent_id,
            "trace_id": agent.trace_id or agent.agent_id,
            "stop_reason": "error" if (error_msg and not report) else "end_turn",
            "error": error_msg,
        }
        if agent.candidate_coverage is not None:
            result["candidate_coverage"] = agent.candidate_coverage.to_dict()
        yield result

    def launch_background(self, request: ResearchRequest, name: str = "") -> str:
        return self.task_manager.launch(self, request, name=name)
