"""Base Tool, ToolRegistry, and LLM StreamEvent primitives."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

ToolCategory = Literal["read", "write", "command"]


@dataclass
class ToolResult:
    output: str
    is_error: bool = False
    content_blocks: list[dict[str, Any]] | None = None
    candidate_urls: list[str] = field(default_factory=list)


class Tool(ABC):
    name: str
    description: str
    params_model: type[BaseModel]
    category: ToolCategory = "read"

    @property
    def is_read_only(self) -> bool:
        return self.category == "read"

    def is_concurrency_safe(self, args: dict[str, Any]) -> bool:
        return self.is_read_only

    def get_schema(self, protocol: str = "openai-compat") -> dict[str, Any]:
        schema = self.params_model.model_json_schema()
        schema.pop("title", None)
        if protocol == "anthropic":
            return {
                "name": self.name,
                "description": self.description,
                "input_schema": schema,
            }
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": schema,
        }

    @abstractmethod
    async def execute(self, params: BaseModel) -> ToolResult: ...


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._disabled: set[str] = set()

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)
        self._disabled.discard(name)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def set_enabled(self, name: str, enabled: bool) -> None:
        if enabled:
            self._disabled.discard(name)
        else:
            self._disabled.add(name)

    def is_enabled(self, name: str) -> bool:
        return name in self._tools and name not in self._disabled

    def list_tools(self) -> list[Tool]:
        return list(self._tools.values())

    def get_all_schemas(self, protocol: str = "openai-compat") -> list[dict[str, Any]]:
        return [
            t.get_schema(protocol)
            for t in self._tools.values()
            if t.name not in self._disabled
        ]


# --- Streaming Events ---


@dataclass
class TextDelta:
    text: str


@dataclass
class ToolCallStart:
    tool_name: str
    tool_id: str


@dataclass
class ToolCallDelta:
    text: str


@dataclass
class ToolCallComplete:
    tool_id: str
    tool_name: str
    arguments: dict[str, Any]


@dataclass
class ThinkingDelta:
    text: str


@dataclass
class ThinkingComplete:
    thinking: str
    signature: str = ""


@dataclass
class StreamEnd:
    stop_reason: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0


StreamEvent = (
    TextDelta
    | ThinkingDelta
    | ThinkingComplete
    | ToolCallStart
    | ToolCallDelta
    | ToolCallComplete
    | StreamEnd
)
