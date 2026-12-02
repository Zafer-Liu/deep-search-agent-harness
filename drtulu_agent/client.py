"""Streaming OpenAI-compatible model client and endpoint health checks."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx
from openai import AsyncOpenAI

from drtulu_agent.config import ProviderConfig, ToolsServiceConfig
from drtulu_agent.conversation import ConversationManager, ensure_tool_pairing
from drtulu_agent.serialization import (
    build_anthropic_messages,
    build_chat_completion_messages,
)
from drtulu_agent.tools.base import (
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingComplete,
    ThinkingDelta,
    ToolCallComplete,
    ToolCallDelta,
    ToolCallStart,
)

_THINK_TAG_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)


class LLMError(Exception):
    pass


class AuthenticationError(LLMError):
    pass


class RateLimitError(LLMError):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class NetworkError(LLMError):
    pass


class LLMClient(ABC):
    @abstractmethod
    async def stream(
        self,
        conversation: ConversationManager,
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        *,
        summary_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        yield TextDelta("")

    def set_max_output_tokens(self, tokens: int) -> None:
        pass


class OpenAICompatClient(LLMClient):
    """OpenAI Chat Completions client tailored for vLLM serving DR-Tulu2-4B (Qwen3.5)."""

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config
        self.model = config.model
        self.max_output_tokens = config.get_max_output_tokens()
        api_key = config.resolve_api_key()
        if not api_key:
            raise AuthenticationError("API key not configured.")
        is_local = "127.0.0.1" in config.base_url or "localhost" in config.base_url
        http_client = httpx.AsyncClient(trust_env=not is_local) if is_local else None
        self._client = AsyncOpenAI(
            api_key=api_key, base_url=config.base_url, http_client=http_client
        )

    def set_max_output_tokens(self, tokens: int) -> None:
        self.max_output_tokens = tokens

    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for t in tools:
            if "function" in t:
                converted.append(t)
            else:
                converted.append(
                    {
                        "type": "function",
                        "function": {
                            "name": t["name"],
                            "description": t.get("description", ""),
                            "parameters": t.get("parameters", t.get("input_schema", {})),
                        },
                    }
                )
        return converted

    async def stream(
        self,
        conversation: ConversationManager,
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        *,
        summary_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        import openai as _openai

        messages = build_chat_completion_messages(
            ensure_tool_pairing(conversation.get_messages()),
            thinking_retention="none" if summary_mode else self.config.thinking_retention,
        )
        if system:
            messages = [{"role": "system", "content": system}] + messages

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": min(self.max_output_tokens, 8192) if summary_mode else self.max_output_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        if summary_mode:
            kwargs["temperature"] = 0.2
            kwargs["top_p"] = 0.9
        else:
            kwargs["temperature"] = self.config.sampling.temperature
            kwargs["top_p"] = self.config.sampling.top_p
            extra_body = self.config.sampling.to_extra_body()
            if extra_body:
                kwargs["extra_body"] = extra_body

        if tools and not summary_mode:
            kwargs["tools"] = self._convert_tools(tools)

        active_calls: dict[int, dict[str, str]] = {}
        reasoning_accum = ""
        emitted_end = False

        try:
            response = await self._client.chat.completions.create(**kwargs)
            async for chunk in response:
                if not chunk.choices:
                    if chunk.usage:
                        details = getattr(chunk.usage, "prompt_tokens_details", None)
                        cache_read = getattr(details, "cached_tokens", 0) or 0
                        prompt_tokens = chunk.usage.prompt_tokens or 0
                        emitted_end = True
                        yield StreamEnd(
                            stop_reason="end_turn",
                            input_tokens=max(prompt_tokens - cache_read, 0),
                            output_tokens=chunk.usage.completion_tokens or 0,
                            cache_read=cache_read,
                            cache_creation=0,
                        )
                    continue

                choice = chunk.choices[0]
                delta = choice.delta

                if delta:
                    rc = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if rc:
                        reasoning_accum += rc
                        yield ThinkingDelta(text=rc)

                if delta and delta.content:
                    yield TextDelta(text=delta.content)

                if delta and delta.tool_calls:
                    for tc in delta.tool_calls:
                        idx = tc.index
                        if idx not in active_calls:
                            active_calls[idx] = {"id": "", "name": "", "args": ""}
                        call = active_calls[idx]
                        if tc.id:
                            call["id"] = tc.id
                        if tc.function and tc.function.name:
                            call["name"] = tc.function.name
                            yield ToolCallStart(
                                tool_name=call["name"],
                                tool_id=call["id"] or f"call_{idx}",
                            )
                        if tc.function and tc.function.arguments:
                            call["args"] += tc.function.arguments
                            yield ToolCallDelta(text=tc.function.arguments)

                if choice.finish_reason in ("tool_calls", "stop", "length"):
                    if reasoning_accum:
                        yield ThinkingComplete(thinking=reasoning_accum, signature="")
                        reasoning_accum = ""
                    if active_calls and choice.finish_reason == "tool_calls":
                        for idx, call in sorted(active_calls.items()):
                            try:
                                args = json.loads(call["args"]) if call["args"] else {}
                            except json.JSONDecodeError:
                                args = {}
                            yield ToolCallComplete(
                                tool_id=call["id"] or f"call_{idx}",
                                tool_name=call["name"],
                                arguments=args,
                            )
                        active_calls.clear()
                    if choice.finish_reason == "length" and not emitted_end:
                        emitted_end = True
                        yield StreamEnd(stop_reason="max_tokens")

            if not emitted_end:
                yield StreamEnd(stop_reason="end_turn")

        except _openai.AuthenticationError as e:
            raise AuthenticationError(f"Invalid API key: {e}") from e
        except _openai.RateLimitError as e:
            raise RateLimitError(f"Rate limited: {e}") from e
        except _openai.APIConnectionError as e:
            # The WSL command below is a hint for the reference Windows deployment.
            raise NetworkError(
                f"Cannot reach LLM endpoint ({self.config.base_url}): {e}. "
                "Start DR-Tulu2 stack via `wsl -d drtulu2 -- bash /mnt/d/dr-tulu2/scripts/start-stack.sh`."
            ) from e
        except _openai.APIStatusError as e:
            raise LLMError(f"API error ({e.status_code}): {e.message}") from e


def strip_inline_think_tags(text: str) -> tuple[str, str]:
    """If an endpoint emits literal `<think>...</think>` inside content instead of `reasoning_content`,
    separate the thinking block cleanly from visible output."""
    thoughts: list[str] = []

    def _collect(m: re.Match[str]) -> str:
        thoughts.append(m.group(1).strip())
        return ""

    cleaned = _THINK_TAG_RE.sub(_collect, text).lstrip()
    return "\n\n".join(thoughts), cleaned


def create_client(config: ProviderConfig) -> LLMClient:
    if config.protocol in ("openai-compat", "openai"):
        return OpenAICompatClient(config)
    raise ValueError(f"Unsupported protocol '{config.protocol}'. Expected 'openai-compat'.")


@dataclass
class EndpointHealth:
    model_ok: bool
    model_url: str
    model_detail: str
    tools_ok: bool
    tools_url: str
    tools_detail: str
    documents_count: int = 0
    zhipu_mcp_enabled: bool = False


async def check_endpoints_health(
    provider: ProviderConfig, tools_cfg: ToolsServiceConfig, timeout: float = 4.0
) -> EndpointHealth:
    """Probe vLLM (/v1/models) and active Search/Reader backend (Zhipu Remote MCP or :1214)."""
    models_url = provider.base_url.rstrip("/") + "/models"
    is_local_model = "127.0.0.1" in models_url or "localhost" in models_url
    model_ok = False
    model_detail = "offline"
    tools_ok = False
    tools_detail = "offline (local fallback active)" if tools_cfg.enable_local_fallback else "offline"
    docs_count = 0

    async with httpx.AsyncClient(timeout=timeout, trust_env=not is_local_model) as client:
        try:
            r = await client.get(models_url)
            if r.status_code == 200:
                data = r.json()
                ids = [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]
                model_ok = True
                model_detail = f"online ({', '.join(ids) if ids else provider.model})"
            else:
                model_detail = f"HTTP {r.status_code}"
        except Exception:
            pass

    if tools_cfg.use_zhipu_mcp:
        try:
            from drtulu_agent.mcp_client import ZhipuWebMCPBridge

            bridge = ZhipuWebMCPBridge(
                api_key=tools_cfg.resolve_zhipu_key(),
                search_mcp_url=tools_cfg.zhipu_search_mcp_url,
                reader_mcp_url=tools_cfg.zhipu_reader_mcp_url,
                timeout=max(8.0, timeout),
            )
            st = await bridge.check_health()
            tools_ok = st.search_ok
            reader_tag = " + webReader" if st.reader_ok else ""
            tools_detail = (
                f"Zhipu MCP online (web_search_prime{reader_tag})"
                if st.search_ok
                else f"Zhipu MCP error: {st.search_detail}"
            )
            return EndpointHealth(
                model_ok=model_ok,
                model_url=provider.base_url,
                model_detail=model_detail,
                tools_ok=tools_ok,
                tools_url=tools_cfg.zhipu_search_mcp_url,
                tools_detail=tools_detail,
                documents_count=0,
                zhipu_mcp_enabled=True,
            )
        except Exception as exc:
            tools_detail = f"Zhipu MCP error ({exc})"

    is_local_tools = "127.0.0.1" in tools_cfg.health_url or "localhost" in tools_cfg.health_url
    async with httpx.AsyncClient(timeout=timeout, trust_env=not is_local_tools) as client2:
        try:
            r2 = await client2.get(tools_cfg.health_url)
            if r2.status_code == 200:
                d2 = r2.json()
                tools_ok = True
                svc = d2.get("service", "DR-Tulu2 Tools")
                docs_count = int(d2.get("documents", 0) or 0)
                tools_detail = f"online ({svc}, {docs_count:,} docs)"
            else:
                tools_detail = f"HTTP {r2.status_code}"
        except Exception:
            pass

    return EndpointHealth(
        model_ok=model_ok,
        model_url=provider.base_url,
        model_detail=model_detail,
        tools_ok=tools_ok,
        tools_url=tools_cfg.health_url,
        tools_detail=tools_detail,
        documents_count=docs_count,
        zhipu_mcp_enabled=False,
    )
