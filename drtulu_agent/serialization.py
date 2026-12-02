"""Message serialization for OpenAI-compatible (vLLM / Qwen3.5) and Anthropic protocols."""

from __future__ import annotations

import json
from typing import Any

from drtulu_agent.conversation import Message


def _last_plain_user_index(messages: list[Message]) -> int:
    """Find the index of the latest genuine user turn (excluding tool-result wrappers).

    Used by Qwen3.5 `thinking_retention="tool_cycle"`: reasoning_content is retained
    across tool steps inside the active user turn, and stripped from completed earlier turns
    so multi-turn conversations stay compact and aligned with DR-Tulu2 training.
    """
    for idx in range(len(messages) - 1, -1, -1):
        m = messages[idx]
        if m.role == "user" and not m.tool_results:
            return idx
    return 0


def build_chat_completion_messages(
    messages: list[Message],
    thinking_retention: str = "tool_cycle",
) -> list[dict[str, Any]]:
    """Serialize internal Messages into OpenAI Chat Completions wire format."""
    result: list[dict[str, Any]] = []
    cycle_start = _last_plain_user_index(messages) if thinking_retention == "tool_cycle" else 0

    for idx, m in enumerate(messages):
        keep_thinking = (
            thinking_retention == "all"
            or (thinking_retention == "tool_cycle" and idx >= cycle_start)
        )
        reasoning = (
            "".join(tb.thinking for tb in m.thinking_blocks)
            if (keep_thinking and m.thinking_blocks)
            else ""
        )

        if m.tool_uses:
            tool_calls = [
                {
                    "id": tu.tool_use_id,
                    "type": "function",
                    "function": {
                        "name": tu.tool_name,
                        "arguments": json.dumps(tu.arguments, ensure_ascii=False),
                    },
                }
                for tu in m.tool_uses
            ]
            msg: dict[str, Any] = {
                "role": "assistant",
                "content": m.content or "",
                "tool_calls": tool_calls,
            }
            if reasoning:
                msg["reasoning_content"] = reasoning
            result.append(msg)
        elif m.tool_results:
            for tr in m.tool_results:
                result.append(
                    {
                        "role": "tool",
                        "tool_call_id": tr.tool_use_id,
                        "content": tr.content,
                    }
                )
        else:
            msg = {"role": m.role, "content": m.content}
            if reasoning and m.role == "assistant":
                msg["reasoning_content"] = reasoning
            result.append(msg)
    return result


def build_anthropic_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Serialize internal Messages into Anthropic Messages API wire format."""
    result: list[dict[str, Any]] = []
    for m in messages:
        if m.tool_uses or m.thinking_blocks:
            content: list[dict[str, Any]] = []
            for tb in m.thinking_blocks:
                if tb.signature:
                    content.append(
                        {
                            "type": "thinking",
                            "thinking": tb.thinking,
                            "signature": tb.signature,
                        }
                    )
            if m.content:
                content.append({"type": "text", "text": m.content})
            for tu in m.tool_uses:
                content.append(
                    {
                        "type": "tool_use",
                        "id": tu.tool_use_id,
                        "name": tu.tool_name,
                        "input": tu.arguments,
                    }
                )
            if not content:
                content.append({"type": "text", "text": ""})
            result.append({"role": "assistant", "content": content})
        elif m.tool_results:
            content = []
            for tr in m.tool_results:
                body: Any = tr.content_blocks if tr.content_blocks else tr.content
                content.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tr.tool_use_id,
                        "content": body,
                        "is_error": tr.is_error,
                    }
                )
            result.append({"role": "user", "content": content})
        else:
            if (
                m.role == "user"
                and result
                and result[-1]["role"] == "user"
                and isinstance(result[-1]["content"], str)
            ):
                result[-1]["content"] = result[-1]["content"] + "\n" + m.content
            else:
                result.append({"role": m.role, "content": m.content})
    return result


def build_messages(
    messages: list[Message],
    protocol: str = "openai-compat",
    thinking_retention: str = "tool_cycle",
) -> list[dict[str, Any]]:
    if protocol == "anthropic":
        return build_anthropic_messages(messages)
    return build_chat_completion_messages(messages, thinking_retention=thinking_retention)
