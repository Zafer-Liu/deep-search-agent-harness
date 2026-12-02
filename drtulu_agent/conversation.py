"""Protocol-agnostic conversation history, usage anchors, and tool-call pairing."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any

_CHARS_PER_TOKEN = 3.5

INTERRUPTED_TOOL_RESULT = (
    "Tool execution was interrupted. The tool may or may not have completed; "
    "re-run search or webterminal if you still need this evidence."
)


@dataclass
class ToolUseBlock:
    tool_use_id: str
    tool_name: str
    arguments: dict[str, Any]


@dataclass
class ToolResultBlock:
    tool_use_id: str
    content: str
    is_error: bool = False
    content_blocks: list[dict[str, Any]] | None = None


@dataclass
class ThinkingBlock:
    thinking: str
    signature: str = ""


@dataclass
class Message:
    role: str  # "user" | "assistant"
    content: str
    tool_uses: list[ToolUseBlock] = field(default_factory=list)
    tool_results: list[ToolResultBlock] = field(default_factory=list)
    thinking_blocks: list[ThinkingBlock] = field(default_factory=list)
    persisted: bool = field(default=False, compare=False, repr=False)
    report_appendix: str = ""  # Display/export only; never serialized into a model prompt.

    @property
    def display_content(self) -> str:
        return self.content.rstrip() + self.report_appendix if self.report_appendix else self.content


def message_chars(m: Message) -> int:
    n = len(m.content)
    for tb in m.thinking_blocks:
        n += len(tb.thinking)
    for tu in m.tool_uses:
        n += len(tu.tool_name) + len(json.dumps(tu.arguments, ensure_ascii=False))
    for tr in m.tool_results:
        n += len(tr.content)
    return n


def estimate_tokens(messages: list[Message]) -> int:
    """Heuristic token estimate for messages not yet anchored by real API usage."""
    total = sum(message_chars(m) for m in messages)
    return int(total / _CHARS_PER_TOKEN)


@dataclass
class UsageAnchor:
    """Real API token usage anchor (prompt + cache + output) at a known history index."""

    baseline_tokens: int = 0
    anchor_count: int = 0
    has_usage: bool = False

    @staticmethod
    def from_api_usage(
        input_tokens: int,
        output_tokens: int = 0,
        cache_read: int = 0,
        cache_creation: int = 0,
        msg_count: int = 0,
    ) -> UsageAnchor:
        return UsageAnchor(
            baseline_tokens=input_tokens + cache_read + cache_creation + output_tokens,
            anchor_count=msg_count,
            has_usage=True,
        )


def ensure_tool_pairing(messages: list[Message]) -> list[Message]:
    """Return a non-mutating copy where every tool_use has a matching tool_result
    and orphan tool_results are dropped."""
    resolved: set[str] = set()
    issued: set[str] = set()
    for m in messages:
        for tr in m.tool_results or []:
            resolved.add(tr.tool_use_id)
        for tu in m.tool_uses or []:
            issued.add(tu.tool_use_id)

    out: list[Message] = []
    for m in messages:
        current = m
        if m.tool_results:
            kept = [tr for tr in m.tool_results if tr.tool_use_id in issued]
            if not kept and not m.content and not m.tool_uses:
                continue
            current = replace(m, tool_results=kept)
        out.append(current)

        missing: list[ToolResultBlock] = []
        for tu in m.tool_uses or []:
            if tu.tool_use_id in resolved:
                continue
            missing.append(
                ToolResultBlock(
                    tool_use_id=tu.tool_use_id,
                    content=INTERRUPTED_TOOL_RESULT,
                    is_error=True,
                )
            )
            resolved.add(tu.tool_use_id)
        if missing:
            out.append(Message(role="user", content="", tool_results=missing))
    return out


@dataclass
class ConversationManager:
    history: list[Message] = field(default_factory=list)
    last_input_tokens: int = field(default=0, init=False)
    baseline_tokens: int = field(default=0, init=False)
    anchor_count: int = field(default=0, init=False)

    def record_usage_anchor(
        self,
        input_tokens: int,
        output_tokens: int = 0,
        cache_read: int = 0,
        cache_creation: int = 0,
    ) -> None:
        total = input_tokens + cache_read + cache_creation + output_tokens
        if total > 0:
            self.baseline_tokens = total
            self.anchor_count = len(self.history)
            self.last_input_tokens = total

    def current_tokens(self) -> int:
        if self.baseline_tokens <= 0:
            return estimate_tokens(self.history)
        tail = self.history[self.anchor_count :]
        return self.baseline_tokens + estimate_tokens(tail)

    def add_user_message(self, content: str) -> None:
        self.history.append(Message(role="user", content=content))

    def add_assistant_message(
        self,
        content: str,
        tool_uses: list[ToolUseBlock] | None = None,
        thinking_blocks: list[ThinkingBlock] | None = None,
        *,
        report_appendix: str = "",
    ) -> None:
        self.history.append(
            Message(
                role="assistant",
                content=content,
                tool_uses=tool_uses or [],
                thinking_blocks=thinking_blocks or [],
                report_appendix=report_appendix,
            )
        )

    def add_system_reminder(self, content: str) -> None:
        self.history.append(
            Message(
                role="user",
                content=f"<system-reminder>\n{content}\n</system-reminder>",
            )
        )

    def has_reminder_containing(self, marker: str) -> bool:
        return any(
            msg.role == "user" and marker in (msg.content or "")
            for msg in self.history
        )

    def add_tool_results_message(self, tool_results: list[ToolResultBlock]) -> None:
        self.history.append(Message(role="user", content="", tool_results=tool_results))

    def replace_history(self, new_messages: list[Message]) -> None:
        self.history = new_messages
        self.baseline_tokens = 0
        self.anchor_count = 0
        self.last_input_tokens = 0

    def get_messages(self) -> list[Message]:
        return list(self.history)
