"""Core event-driven DR-Tulu2 ResearchAgent with streaming batching, tool budgets, and dual-layer compression."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from pydantic import ValidationError

from drtulu_agent.client import LLMClient, strip_inline_think_tags
from drtulu_agent.config import CompactConfig, ResearchMode, ToolsServiceConfig
from drtulu_agent.context import (
    CompactBoundary,
    CompactCircuitBreaker,
    CompactEvent,
    ResearchRecoveryState,
    apply_tool_result_budget,
    auto_compact,
    ensure_session_dir,
    maybe_persist_single_result,
)
from drtulu_agent.conversation import (
    ConversationManager,
    ThinkingBlock as ConvThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from drtulu_agent.prompts import FINAL_TOOL_CALL_WARNING, build_research_system_prompt
from drtulu_agent.reporting import build_source_appendix
from drtulu_agent.tools.base import (
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingComplete,
    ThinkingDelta,
    ToolCallComplete,
    ToolCallDelta,
    ToolCallStart,
    ToolRegistry,
    ToolResult,
)
from drtulu_agent.tools.document_refs import WebAssetStore
from drtulu_agent.tools.search import SearchTool
from drtulu_agent.tools.webterminal import WebTerminalTool

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Agent Events (consumed identically by TUI, CLI stream-json, HTTP SSE, and SubagentRunner)
# ---------------------------------------------------------------------------


@dataclass
class StreamText:
    text: str


@dataclass
class ThinkingText:
    text: str


@dataclass
class RetryEvent:
    reason: str


@dataclass
class ToolUseEvent:
    tool_name: str
    tool_id: str
    arguments: dict[str, Any]


@dataclass
class ToolResultEvent:
    tool_id: str
    tool_name: str
    output: str
    is_error: bool
    elapsed: float
    spilled: bool = False


@dataclass
class BudgetWarningEvent:
    message: str


@dataclass
class CompactNotification:
    before_tokens: int
    after_tokens: int
    preserved_sources: int
    message: str
    boundary: CompactBoundary | None = None


@dataclass
class UsageEvent:
    input_tokens: int
    output_tokens: int
    current_context_tokens: int = 0


@dataclass
class TurnComplete:
    turn: int


@dataclass
class LoopComplete:
    total_turns: int
    tool_calls_used: int
    report: str = ""


@dataclass
class CandidateCoverage:
    candidates: int = 0
    attempted: int = 0
    with_excerpts: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "candidates": self.candidates,
            "attempted": self.attempted,
            "with_excerpts": self.with_excerpts,
            "failed": self.attempted - self.with_excerpts,
        }


@dataclass
class ErrorEvent:
    message: str


AgentEvent = (
    StreamText
    | ThinkingText
    | RetryEvent
    | ToolUseEvent
    | ToolResultEvent
    | BudgetWarningEvent
    | CompactNotification
    | UsageEvent
    | TurnComplete
    | LoopComplete
    | ErrorEvent
)


# ---------------------------------------------------------------------------
# Stream Collector & Concurrent Batch Executor
# ---------------------------------------------------------------------------


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCallComplete] = field(default_factory=list)
    thinking_blocks: list[ConvThinkingBlock] = field(default_factory=list)
    stop_reason: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0


class StreamCollector:
    def __init__(self) -> None:
        self.response = LLMResponse()

    async def consume(self, stream: AsyncIterator[StreamEvent]) -> AsyncIterator[AgentEvent]:
        async for event in stream:
            if isinstance(event, TextDelta):
                self.response.text += event.text
                yield StreamText(text=event.text)
            elif isinstance(event, ThinkingDelta):
                yield ThinkingText(text=event.text)
            elif isinstance(event, ThinkingComplete):
                self.response.thinking_blocks.append(
                    ConvThinkingBlock(thinking=event.thinking, signature=event.signature)
                )
            elif isinstance(event, (ToolCallStart, ToolCallDelta)):
                pass
            elif isinstance(event, ToolCallComplete):
                self.response.tool_calls.append(event)
                yield ToolUseEvent(
                    tool_name=event.tool_name,
                    tool_id=event.tool_id,
                    arguments=event.arguments,
                )
            elif isinstance(event, StreamEnd):
                self.response.stop_reason = event.stop_reason
                self.response.input_tokens = event.input_tokens
                self.response.output_tokens = event.output_tokens
                self.response.cache_read = event.cache_read
                self.response.cache_creation = event.cache_creation


@dataclass
class _ToolBatch:
    concurrent: bool
    calls: list[ToolCallComplete]


@dataclass
class _ToolExecResult:
    tool_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: ToolResult
    elapsed: float


def partition_tool_calls(
    tool_calls: list[ToolCallComplete], registry: ToolRegistry
) -> list[_ToolBatch]:
    batches: list[_ToolBatch] = []
    for tc in tool_calls:
        tool = registry.get(tc.tool_name)
        safe = tool is not None and tool.is_concurrency_safe(tc.arguments)
        if safe and batches and batches[-1].concurrent:
            batches[-1].calls.append(tc)
        else:
            batches.append(_ToolBatch(concurrent=safe, calls=[tc]))
    return batches


class StreamingExecutor:
    """Batch-executes read-only research calls (`search`, `webterminal`) concurrently
    while preserving exact call ordering in tool_results."""

    def __init__(self) -> None:
        self._calls: list[ToolCallComplete] = []

    def submit(self, tc: ToolCallComplete) -> None:
        self._calls.append(tc)

    async def execute_all(
        self,
        registry: ToolRegistry,
        run_one: Callable[[ToolCallComplete], Any],
    ) -> list[_ToolExecResult]:
        if not self._calls:
            return []
        out: list[_ToolExecResult] = []
        for batch in partition_tool_calls(self._calls, registry):
            if batch.concurrent and len(batch.calls) > 1:
                gathered = await asyncio.gather(
                    *(run_one(tc) for tc in batch.calls), return_exceptions=True
                )
                for tc, r in zip(batch.calls, gathered):
                    if isinstance(r, BaseException):
                        out.append(
                            _ToolExecResult(
                                tool_id=tc.tool_id,
                                tool_name=tc.tool_name,
                                arguments=tc.arguments,
                                result=ToolResult(output=f"Tool execution error: {r}", is_error=True),
                                elapsed=0.0,
                            )
                        )
                    else:
                        out.append(r)
            else:
                for tc in batch.calls:
                    try:
                        out.append(await run_one(tc))
                    except Exception as exc:
                        out.append(
                            _ToolExecResult(
                                tool_id=tc.tool_id,
                                tool_name=tc.tool_name,
                                arguments=tc.arguments,
                                result=ToolResult(output=f"Tool execution error: {exc}", is_error=True),
                                elapsed=0.0,
                            )
                        )
        return out


# ---------------------------------------------------------------------------
# ResearchAgent
# ---------------------------------------------------------------------------


class ResearchAgent:
    """Unified DR-Tulu2 agent supporting interactive TUI, headless Subagent runs, and two-layer compression."""

    def __init__(
        self,
        client: LLMClient,
        registry: ToolRegistry,
        asset_store: WebAssetStore,
        *,
        protocol: str = "openai-compat",
        work_dir: str = ".",
        context_window: int = 131_072,
        mode: ResearchMode = ResearchMode.STANDARD,
        tools_config: ToolsServiceConfig | None = None,
        compact_config: CompactConfig | None = None,
        is_subagent: bool = False,
        extra_instructions: str = "",
        max_tool_calls_override: int | None = None,
    ) -> None:
        self.client = client
        self.registry = registry
        self.asset_store = asset_store
        self.protocol = protocol
        self.work_dir = work_dir
        self.context_window = context_window
        self.mode = mode
        self.tools_config = tools_config or ToolsServiceConfig()
        self.compact_config = compact_config or CompactConfig()
        self.is_subagent = is_subagent
        self.extra_instructions = extra_instructions
        self._max_tool_calls_override = max_tool_calls_override

        self.compact_breaker = CompactCircuitBreaker(
            max_failures=self.compact_config.circuit_breaker_max_failures
        )
        self.recovery_state = ResearchRecoveryState()

        self.agent_id: str = uuid.uuid4().hex[:12]
        self.parent_id: str | None = None
        self.trace_id: str | None = None
        self.session_id: str = ""
        self.notification_fn: Callable[[], list[str]] | None = None

        # Cumulative metrics
        self.total_input_tokens: int = 0
        self.total_output_tokens: int = 0
        self.tool_calls_executed: int = 0
        self._turn_warning_sent: bool = False
        self.candidate_coverage: CandidateCoverage | None = None

    @property
    def effective_max_tool_calls(self) -> int:
        if self._max_tool_calls_override and self._max_tool_calls_override > 0:
            return self._max_tool_calls_override
        if self.mode == ResearchMode.FAST:
            return self.tools_config.fast_max_tool_calls
        return self.tools_config.max_tool_calls

    @property
    def effective_max_turns(self) -> int:
        return self.effective_max_tool_calls + 3

    @property
    def session_dir(self) -> Path:
        return ensure_session_dir(self.work_dir, self.session_id or self.agent_id)

    @property
    def transcript_path(self) -> str:
        if self.session_id:
            return str(Path(self.work_dir) / ".drtulu" / "sessions" / f"{self.session_id}.jsonl")
        return ""

    def set_mode(self, mode: ResearchMode) -> None:
        if mode != self.mode:
            self.candidate_coverage = None
        self.mode = mode
        for tool in self.registry.list_tools():
            set_m = getattr(tool, "set_mode", None)
            if callable(set_m):
                set_m(mode)

    def reset_rollout_counters(self) -> None:
        self.tool_calls_executed = 0
        self._turn_warning_sent = False
        self.candidate_coverage = None
        self.asset_store.reset_call_counters()

    def build_system_prompt(self) -> str:
        return build_research_system_prompt(
            mode=self.mode,
            max_tool_calls=self.effective_max_tool_calls,
            terminal_truncation=self.tools_config.terminal_truncation,
            is_subagent=self.is_subagent,
            extra_instructions=self.extra_instructions,
        )

    async def _execute_one_tool(
        self, tc: ToolCallComplete, *, search_result_limit: int | None = None
    ) -> _ToolExecResult:
        t0 = time.monotonic()
        tool = self.registry.get(tc.tool_name)
        if tool is None:
            return _ToolExecResult(
                tool_id=tc.tool_id,
                tool_name=tc.tool_name,
                arguments=tc.arguments,
                result=ToolResult(output=f"Error: unknown tool '{tc.tool_name}'", is_error=True),
                elapsed=time.monotonic() - t0,
            )
        if not self.registry.is_enabled(tc.tool_name):
            return _ToolExecResult(
                tool_id=tc.tool_id,
                tool_name=tc.tool_name,
                arguments=tc.arguments,
                result=ToolResult(output=f"Error: tool '{tc.tool_name}' is disabled", is_error=True),
                elapsed=time.monotonic() - t0,
            )
        try:
            params = tool.params_model.model_validate(tc.arguments)
            if isinstance(tool, SearchTool) and search_result_limit is not None:
                result = await tool.execute(params, result_limit=search_result_limit)
            else:
                result = await tool.execute(params)
        except ValidationError as exc:
            result = ToolResult(output=f"Parameter validation error: {exc}", is_error=True)
        except Exception as exc:
            result = ToolResult(output=f"Tool execution error: {exc}", is_error=True)

        if not result.is_error and tc.tool_name == "webterminal":
            cmd = str(tc.arguments.get("command") or "")
            stdout_preview = result.output
            try:
                parsed = json.loads(result.output)
                if isinstance(parsed, dict):
                    stdout_preview = str(parsed.get("stdout") or "")
            except json.JSONDecodeError:
                pass
            if stdout_preview.strip():
                parts = cmd.split()
                url_arg = parts[1] if len(parts) >= 2 and parts[0] == "browse" else cmd
                self.recovery_state.record_inspection(url_arg, cmd, stdout_preview)

        return _ToolExecResult(
            tool_id=tc.tool_id,
            tool_name=tc.tool_name,
            arguments=tc.arguments,
            result=result,
            elapsed=time.monotonic() - t0,
        )

    async def _attempt_candidates(
        self, conversation: ConversationManager, reader: WebTerminalTool,
        urls: list[str], coverage: CandidateCoverage,
    ) -> AsyncIterator[AgentEvent]:
        if not urls:
            return

        coverage.candidates += len(urls)
        excerpt_chars = min(
            1600,
            self.tools_config.terminal_truncation if self.tools_config.terminal_truncation > 0 else 1600,
            max(128, self.context_window // (4 * len(urls))),
        )
        # Small bounded batches keep the reader and each tool-call history block manageable.
        for offset in range(0, len(urls), 4):
            batch = urls[offset : offset + 4]
            uses = [
                ToolUseBlock(f"candidate_{uuid.uuid4().hex[:16]}", "webterminal", {"command": f"browse {url}"})
                for url in batch
            ]
            conversation.add_assistant_message("", tool_uses=uses)
            for use in uses:
                yield ToolUseEvent(use.tool_name, use.tool_use_id, use.arguments)

            results = await asyncio.gather(
                *(reader.read_candidate(url, excerpt_chars=excerpt_chars) for url in batch)
            )
            conversation.add_tool_results_message([
                ToolResultBlock(use.tool_use_id, result.output, result.is_error)
                for use, result in zip(uses, results)
            ])
            for use, result in zip(uses, results):
                self.tool_calls_executed += 1
                coverage.attempted += 1
                if not result.is_error:
                    coverage.with_excerpts += 1
                elapsed = float(json.loads(result.output)["execution_time"])
                yield ToolResultEvent(use.tool_use_id, use.tool_name, result.output, result.is_error, elapsed)

        conversation.add_system_reminder(
            f"Exhaustive source coverage for this request: {coverage.attempted}/{coverage.candidates} "
            f"unique candidates attempted; {coverage.with_excerpts} returned text; "
            f"{coverage.attempted - coverage.with_excerpts} unreadable. "
            "Only excerpts, not entire pages, were supplied. Report any evidence gaps."
        )

    async def run(self, conversation: ConversationManager) -> AsyncIterator[AgentEvent]:
        """Event-driven research loop with automatic Layer-1/Layer-2 context compression and tool-budget guardrails."""
        iteration = 0
        max_turns = self.effective_max_turns
        max_calls = self.effective_max_tool_calls
        # The TUI source ledger may already contain pages from earlier user requests.
        prior_inspections = {source.url: source.inspect_count for source in self.asset_store.list_sources()}
        exhaustive = self.mode == ResearchMode.EXHAUSTIVE
        self.candidate_coverage = CandidateCoverage() if exhaustive else None
        seen_candidates: set[str] = set()
        close_search = False
        reader = self.registry.get("webterminal") if exhaustive else None
        if exhaustive and (
            not isinstance(reader, WebTerminalTool)
            or not self.registry.is_enabled("webterminal")
            or not isinstance(self.registry.get("search"), SearchTool)
            or not self.registry.is_enabled("search")
        ):
            yield ErrorEvent("Exhaustive mode requires the built-in search and webterminal tools.")
            return

        while True:
            iteration += 1
            if iteration > max_turns:
                yield ErrorEvent(message=f"Reached maximum turn limit ({max_turns}).")
                break

            if self.notification_fn:
                for note in self.notification_fn():
                    conversation.add_system_reminder(note)

            system = self.build_system_prompt()
            remaining = max_calls - self.tool_calls_executed
            tools = [] if remaining <= 0 else self.registry.get_all_schemas(self.protocol)
            search_result_limit: int | None = None
            if exhaustive:
                # Reserve one call for search and one for each result, before any result is exposed.
                search_result_limit = max(0, min(self.tools_config.num_results, remaining - 1))
                tools = [t for t in tools if t["name"] == "search"] if search_result_limit and not close_search else []
                if not tools:
                    system += "\nNo further searches are available. Synthesize the gathered evidence now."

            # Layer 2: Auto-compact check before sending request
            compact_res = await auto_compact(
                conversation,
                self.client,
                self.context_window,
                self.session_dir,
                self.compact_config,
                breaker=self.compact_breaker,
                recovery=self.recovery_state,
                asset_store=self.asset_store,
                tool_schemas=tools,
                transcript_path=self.transcript_path,
            )
            if isinstance(compact_res, CompactEvent):
                msg = (
                    f"Context auto-compacted: {compact_res.before_tokens:,} → "
                    f"{compact_res.after_tokens:,} tokens "
                    f"({compact_res.preserved_sources} sources preserved)"
                )
                yield CompactNotification(
                    before_tokens=compact_res.before_tokens,
                    after_tokens=compact_res.after_tokens,
                    preserved_sources=compact_res.preserved_sources,
                    message=msg,
                    boundary=compact_res.boundary,
                )
            elif isinstance(compact_res, str):
                yield ErrorEvent(message=compact_res)

            collector = StreamCollector()
            executor = StreamingExecutor()
            allowed_calls: list[ToolCallComplete] = []
            rejected_calls: list[tuple[ToolCallComplete, str]] = []

            llm_stream = self.client.stream(conversation, system=system, tools=tools or None)
            pending_count = self.tool_calls_executed
            async for event in collector.consume(llm_stream):
                if isinstance(event, ToolUseEvent):
                    tc = collector.response.tool_calls[-1]
                    if exhaustive and (not tools or tc.tool_name != "search" or allowed_calls):
                        rejected_calls.append((
                            tc,
                            "Tool not executed: exhaustive mode allows one search per turn; "
                            "the harness reads its candidates automatically.",
                        ))
                    elif pending_count < max_calls:
                        pending_count += 1
                        allowed_calls.append(tc)
                        executor.submit(tc)
                    else:
                        rejected_calls.append((tc, f"Tool not executed: tool-call budget ({max_calls}) exhausted. {FINAL_TOOL_CALL_WARNING}"))
                yield event

            response = collector.response

            # Handle endpoints that embed `<think>...</think>` inside `content` instead of `reasoning_content`
            if response.text and "<think>" in response.text and not response.thinking_blocks:
                inline_thought, cleaned_text = strip_inline_think_tags(response.text)
                if inline_thought:
                    response.thinking_blocks.append(ConvThinkingBlock(thinking=inline_thought))
                    response.text = cleaned_text
                    yield ThinkingText(text=inline_thought)

            self.total_input_tokens += response.input_tokens
            self.total_output_tokens += response.output_tokens

            if not response.tool_calls:
                appendix = ""
                if response.text.strip():
                    appendix = build_source_appendix(
                        source for source in self.asset_store.list_sources()
                        if source.inspect_count > prior_inspections.get(source.url, 0)
                    )
                conversation.add_assistant_message(
                    response.text,
                    thinking_blocks=response.thinking_blocks,
                    report_appendix=appendix,
                )
                report = conversation.history[-1].display_content
                conversation.record_usage_anchor(
                    response.input_tokens,
                    response.output_tokens,
                    response.cache_read,
                    response.cache_creation,
                )
                yield UsageEvent(
                    input_tokens=self.total_input_tokens,
                    output_tokens=self.total_output_tokens,
                    current_context_tokens=conversation.current_tokens(),
                )
                yield LoopComplete(
                    total_turns=iteration,
                    tool_calls_used=self.tool_calls_executed,
                    report=report,
                )
                break

            tool_uses = [
                ToolUseBlock(
                    tool_use_id=tc.tool_id,
                    tool_name=tc.tool_name,
                    arguments=tc.arguments,
                )
                for tc in response.tool_calls
            ]
            conversation.add_assistant_message(
                response.text, tool_uses, thinking_blocks=response.thinking_blocks
            )
            conversation.record_usage_anchor(
                response.input_tokens,
                response.output_tokens,
                response.cache_read,
                response.cache_creation,
            )

            exempt_ids: set[str] = set()
            tool_results: list[ToolResultBlock] = []

            exec_results = await executor.execute_all(
                self.registry,
                lambda tc: self._execute_one_tool(tc, search_result_limit=search_result_limit),
            )
            for er in exec_results:
                self.tool_calls_executed += 1
                stored_content, was_spilled = maybe_persist_single_result(
                    er.tool_id,
                    er.result.output,
                    self.session_dir,
                    self.compact_config,
                    exempt_ids,
                )
                if was_spilled:
                    self.recovery_state.record_spill(1)

                # Near-budget warning & final tool-call warning (matching DR-Tulu2 environment.py)
                remaining_calls = max_calls - self.tool_calls_executed
                warn_threshold = max(1, math.floor(max_calls * self.tools_config.turn_budget_warning_fraction))
                if remaining_calls == 0:
                    stored_content = f"{stored_content}\n\n{FINAL_TOOL_CALL_WARNING}"
                    yield BudgetWarningEvent(message="Tool call budget reached; requesting final synthesis.")
                elif remaining_calls <= warn_threshold and not self._turn_warning_sent:
                    self._turn_warning_sent = True
                    notice = (
                        f"IMPORTANT: Only {remaining_calls} of {max_calls} tool calls remain. "
                        "Finish gathering essential evidence and prepare your final answer."
                    )
                    stored_content = f"{stored_content}\n\n{notice}"
                    yield BudgetWarningEvent(message=notice)

                tool_results.append(
                    ToolResultBlock(
                        tool_use_id=er.tool_id,
                        content=stored_content,
                        is_error=er.result.is_error,
                        content_blocks=er.result.content_blocks,
                    )
                )
                yield ToolResultEvent(
                    tool_id=er.tool_id,
                    tool_name=er.tool_name,
                    output=er.result.output,
                    is_error=er.result.is_error,
                    elapsed=er.elapsed,
                    spilled=was_spilled,
                )

            for tc, msg in rejected_calls:
                tool_results.append(
                    ToolResultBlock(tool_use_id=tc.tool_id, content=msg, is_error=True)
                )
                yield ToolResultEvent(
                    tool_id=tc.tool_id,
                    tool_name=tc.tool_name,
                    output=msg,
                    is_error=True,
                    elapsed=0.0,
                )

            batch_spilled = apply_tool_result_budget(
                tool_results, self.session_dir, self.compact_config, exempt_ids
            )
            if batch_spilled:
                self.recovery_state.record_spill(batch_spilled)

            conversation.add_tool_results_message(tool_results)
            if exhaustive and self.candidate_coverage is not None and isinstance(reader, WebTerminalTool):
                if not exec_results:
                    if close_search or not tools:
                        yield ErrorEvent("The model attempted a tool call after exhaustive search was closed.")
                        break
                    close_search = True
                urls: list[str] = []
                for er in exec_results:
                    for url in er.result.candidate_urls:
                        if url not in seen_candidates:
                            seen_candidates.add(url)
                            urls.append(url)
                async for read_event in self._attempt_candidates(conversation, reader, urls, self.candidate_coverage):
                    yield read_event

            yield UsageEvent(
                input_tokens=self.total_input_tokens,
                output_tokens=self.total_output_tokens,
                current_context_tokens=conversation.current_tokens(),
            )
            yield TurnComplete(turn=iteration)

    async def manual_compact(
        self,
        conversation: ConversationManager,
        *,
        focus_hint: str = "",
        force: bool = False,
    ) -> CompactNotification | ErrorEvent:
        tools = self.registry.get_all_schemas(self.protocol)
        result = await auto_compact(
            conversation,
            self.client,
            self.context_window,
            self.session_dir,
            self.compact_config,
            manual=True,
            force=force,
            focus_hint=focus_hint,
            breaker=self.compact_breaker,
            recovery=self.recovery_state,
            asset_store=self.asset_store,
            tool_schemas=tools,
            transcript_path=self.transcript_path,
        )
        if isinstance(result, CompactEvent):
            return CompactNotification(
                before_tokens=result.before_tokens,
                after_tokens=result.after_tokens,
                preserved_sources=result.preserved_sources,
                message=(
                    f"Context compacted: {result.before_tokens:,} → "
                    f"{result.after_tokens:,} tokens "
                    f"({result.preserved_sources} sources preserved)"
                ),
                boundary=result.boundary,
            )
        return ErrorEvent(message=result or "Nothing to compact.")

    async def run_to_completion(
        self,
        task: str,
        conversation: ConversationManager | None = None,
        event_callback: Callable[[AgentEvent], None] | None = None,
    ) -> str:
        """Headless execution entry point for SubagentRunner, TaskManager, MCP, and HTTP servers."""
        conv = conversation if conversation is not None else ConversationManager()
        if task:
            conv.add_user_message(task)

        last_turn_text = ""
        current_turn_buf = ""

        async for event in self.run(conv):
            if event_callback is not None:
                event_callback(event)
            if isinstance(event, StreamText):
                current_turn_buf += event.text
            elif isinstance(event, TurnComplete):
                if current_turn_buf.strip():
                    last_turn_text = current_turn_buf
                current_turn_buf = ""
            elif isinstance(event, LoopComplete):
                if event.report.strip():
                    last_turn_text = event.report
                break

        return last_turn_text.strip()
