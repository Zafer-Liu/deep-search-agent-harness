"""Parent-child execution traces and asynchronous background research tasks."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from drtulu_agent.subagent.runner import ResearchRequest, ResearchResult, SubagentRunner

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Parent-Child Execution & Token Trace Tree
# ---------------------------------------------------------------------------


@dataclass
class TraceNode:
    agent_id: str
    agent_type: str
    trace_id: str
    parent_id: str | None = None
    query: str = ""
    status: str = "running"  # "running" | "completed" | "failed" | "cancelled"
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    sources_found: int = 0
    compactions: int = 0
    start_time: float = field(default_factory=time.monotonic)
    end_time: float | None = None

    @property
    def elapsed_s(self) -> float:
        end = self.end_time if self.end_time is not None else time.monotonic()
        return max(0.0, end - self.start_time)


class TraceManager:
    def __init__(self) -> None:
        self._nodes: dict[str, TraceNode] = {}

    def create(
        self,
        agent_type: str = "drtulu-subagent",
        parent_id: str | None = None,
        trace_id: str | None = None,
        query: str = "",
        agent_id: str | None = None,
    ) -> TraceNode:
        aid = agent_id or uuid.uuid4().hex[:12]
        tid = trace_id or aid
        node = TraceNode(
            agent_id=aid,
            agent_type=agent_type,
            trace_id=tid,
            parent_id=parent_id,
            query=query[:120],
        )
        self._nodes[aid] = node
        return node

    def get(self, agent_id: str) -> TraceNode | None:
        return self._nodes.get(agent_id)

    def update(
        self,
        agent_id: str,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        tool_calls: int | None = None,
        sources_found: int | None = None,
        compactions: int | None = None,
    ) -> None:
        node = self._nodes.get(agent_id)
        if node is None:
            return
        if input_tokens is not None:
            node.input_tokens = input_tokens
        if output_tokens is not None:
            node.output_tokens = output_tokens
        if tool_calls is not None:
            node.tool_calls = tool_calls
        if sources_found is not None:
            node.sources_found = sources_found
        if compactions is not None:
            node.compactions = compactions

    def complete(self, agent_id: str, status: str = "completed") -> None:
        node = self._nodes.get(agent_id)
        if node is not None:
            node.status = status
            node.end_time = time.monotonic()

    def get_tree(self, trace_id: str | None = None) -> list[TraceNode]:
        if trace_id is None:
            return list(self._nodes.values())
        return [n for n in self._nodes.values() if n.trace_id == trace_id]

    def get_total_tokens(self, trace_id: str | None = None) -> tuple[int, int]:
        nodes = self.get_tree(trace_id)
        return (
            sum(n.input_tokens for n in nodes),
            sum(n.output_tokens for n in nodes),
        )

    def format_tree(self, trace_id: str | None = None) -> str:
        nodes = self.get_tree(trace_id)
        if not nodes:
            return "No trace records yet."
        by_parent: dict[str | None, list[TraceNode]] = {}
        known_ids = {n.agent_id for n in nodes}
        for n in nodes:
            pid = n.parent_id if n.parent_id in known_ids else None
            by_parent.setdefault(pid, []).append(n)

        lines: list[str] = []

        def _walk(pid: str | None, prefix: str = "") -> None:
            children = by_parent.get(pid, [])
            for idx, child in enumerate(children):
                last = idx == len(children) - 1
                branch = "└─ " if last else "├─ "
                icon = {"completed": "✓", "running": "●", "failed": "✗", "cancelled": "○"}.get(
                    child.status, "•"
                )
                q_part = f' "{child.query[:45]}"' if child.query else ""
                lines.append(
                    f"{prefix}{branch if prefix else ''}{icon} [{child.agent_type}] {child.agent_id}"
                    f"{q_part} · {child.tool_calls} tools · "
                    f"{child.input_tokens + child.output_tokens:,} tok · {child.elapsed_s:.1f}s ({child.status})"
                )
                next_prefix = prefix + ("   " if last else "│  ")
                _walk(child.agent_id, next_prefix if prefix else "  ")

        _walk(None)
        in_tok, out_tok = self.get_total_tokens(trace_id)
        lines.append(f"\nTotal tokens across trace: {in_tok:,} in + {out_tok:,} out = {in_tok + out_tok:,}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Background Subagent Task Manager & Notification Formatter
# ---------------------------------------------------------------------------


@dataclass
class TaskProgress:
    tool_call_count: int = 0
    sources_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    compactions: int = 0
    last_activity: str = ""


@dataclass
class BackgroundTask:
    id: str
    name: str
    query: str
    status: str = "running"  # "running" | "completed" | "failed" | "cancelled"
    result_text: str = ""
    result_obj: ResearchResult | None = None
    start_time: float = field(default_factory=time.monotonic)
    end_time: float | None = None
    cancel_fn: Callable[[], bool] | None = None
    progress: TaskProgress = field(default_factory=TaskProgress)

    @property
    def elapsed_s(self) -> float:
        end = self.end_time if self.end_time is not None else time.monotonic()
        return max(0.0, end - self.start_time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.id,
            "name": self.name,
            "query": self.query,
            "status": self.status,
            "elapsed_s": round(self.elapsed_s, 2),
            "progress": {
                "tool_calls": self.progress.tool_call_count,
                "sources": self.progress.sources_count,
                "input_tokens": self.progress.input_tokens,
                "output_tokens": self.progress.output_tokens,
                "compactions": self.progress.compactions,
                "last_activity": self.progress.last_activity,
            },
            "result": self.result_obj.to_dict() if self.result_obj else (self.result_text or None),
        }


def format_task_notification(task: BackgroundTask) -> str:
    """Format a completed background task as an XML notification."""
    return (
        f"<task-notification>\n"
        f"<task_id>{task.id}</task_id>\n"
        f"<agent_name>{task.name}</agent_name>\n"
        f"<status>{task.status}</status>\n"
        f"<elapsed_s>{task.elapsed_s:.1f}</elapsed_s>\n"
        f"<result>\n{task.result_text}\n</result>\n"
        f"</task-notification>"
    )


class TaskManager:
    """Async background subagent orchestrator with live progress tracking and wakeup queue."""

    def __init__(self) -> None:
        self._tasks: dict[str, BackgroundTask] = {}
        self._notify_queue: asyncio.Queue[str] = asyncio.Queue()
        self._async_tasks: dict[str, asyncio.Task[None]] = {}

    def launch(
        self,
        runner: SubagentRunner,
        request: ResearchRequest,
        name: str = "",
    ) -> str:
        task_id = uuid.uuid4().hex[:8]
        bg = BackgroundTask(
            id=task_id,
            name=name or f"research-{task_id}",
            query=request.query,
        )
        self._tasks[task_id] = bg

        async_task = asyncio.create_task(self._execute_background(task_id, runner, request))
        self._async_tasks[task_id] = async_task
        bg.cancel_fn = async_task.cancel
        return task_id

    async def _execute_background(
        self,
        task_id: str,
        runner: SubagentRunner,
        request: ResearchRequest,
    ) -> None:
        bg = self._tasks.get(task_id)
        if bg is None:
            return

        from drtulu_agent.agent import CompactNotification, ToolUseEvent, UsageEvent

        def _on_event(ev: Any) -> None:
            if isinstance(ev, ToolUseEvent):
                bg.progress.tool_call_count += 1
                arg_preview = (
                    ev.arguments.get("query")
                    or ev.arguments.get("command")
                    or ""
                )
                bg.progress.last_activity = f"{ev.tool_name}({str(arg_preview)[:50]})"
            elif isinstance(ev, UsageEvent):
                bg.progress.input_tokens = ev.input_tokens
                bg.progress.output_tokens = ev.output_tokens
            elif isinstance(ev, CompactNotification):
                bg.progress.compactions += 1
                bg.progress.last_activity = "context compacted"

        try:
            res = await runner.run(request, event_callback=_on_event)
            bg.result_obj = res
            bg.result_text = res.report or res.error or "(no output)"
            bg.progress.sources_count = len(res.sources)
            bg.progress.input_tokens = res.input_tokens
            bg.progress.output_tokens = res.output_tokens
            bg.progress.tool_call_count = res.tool_calls_used
            bg.progress.compactions = res.compactions
            bg.status = "failed" if (res.error and not res.report) else "completed"
        except asyncio.CancelledError:
            bg.status = "cancelled"
            bg.result_text = "Task was cancelled."
        except Exception as exc:
            log.exception("Background research task %s failed", task_id)
            bg.status = "failed"
            bg.result_text = f"Error: {exc}"
        finally:
            bg.end_time = time.monotonic()
            self._async_tasks.pop(task_id, None)
            await self._notify_queue.put(task_id)

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def list_tasks(self) -> list[BackgroundTask]:
        return list(self._tasks.values())

    def has_running(self) -> bool:
        return any(not t.done() for t in self._async_tasks.values())

    def cancel(self, task_id: str) -> bool:
        bg = self._tasks.get(task_id)
        if bg is None or bg.status != "running":
            return False
        at = self._async_tasks.get(task_id)
        if at and not at.done():
            at.cancel()
            return True
        return False

    def poll_completed(self) -> list[BackgroundTask]:
        out: list[BackgroundTask] = []
        while not self._notify_queue.empty():
            try:
                tid = self._notify_queue.get_nowait()
                bg = self._tasks.get(tid)
                if bg is not None:
                    out.append(bg)
            except asyncio.QueueEmpty:
                break
        return out
