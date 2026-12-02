"""Remote & Stdio MCP Client + Zhipu Coding Plan Web Search / Reader MCP Bridge.

Connects DR-Tulu2's RL-trained `search(query)` and `webterminal("browse <url> | ...")`
directly to Zhipu's Remote MCP servers:
- Search MCP: `https://open.bigmodel.cn/api/mcp/web_search_prime/mcp` (`web_search_prime`)
- Reader MCP: `https://open.bigmodel.cn/api/mcp/web_reader/mcp` (`webReader`)
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import httpx
import httpx2
from mcp import Client, types
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from drtulu_agent.config import MCPServerEntry, resolve_env_vars

log = logging.getLogger(__name__)

CLIENT_INFO = types.Implementation(name="drtulu-agent", version="0.2.0")

ZHIPU_SEARCH_MCP_URL = "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
ZHIPU_READER_MCP_URL = "https://open.bigmodel.cn/api/mcp/web_reader/mcp"


def unwrap_mcp_json(raw_text: str) -> Any:
    """Parse Zhipu MCP text payloads which may be single- or double-JSON-encoded strings."""
    text = (raw_text or "").strip()
    if not text:
        return None
    val: Any = text
    for _ in range(2):
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except json.JSONDecodeError:
                break
    return val


def _extract_call_text(result: types.CallToolResult) -> str:
    parts: list[str] = []
    for item in result.content or []:
        t = getattr(item, "text", None)
        if isinstance(t, str) and t:
            parts.append(t)
    if parts:
        return "\n".join(parts)
    structured = getattr(result, "structured_content", getattr(result, "structuredContent", None))
    if isinstance(structured, (dict, list)) and structured:
        return json.dumps(structured, ensure_ascii=False)
    return ""


def _strip_html_to_text(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|h[1-6]|li|tr|section|article)>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


class RemoteMCPClient:
    """Lightweight async MCP client for `streamable-http` and `stdio`."""

    def __init__(self, entry: MCPServerEntry, timeout: float = 30.0) -> None:
        self.entry = entry
        self.timeout = timeout

    async def list_tools(self) -> list[types.Tool]:
        async with self._open_session() as client:
            res = await client.list_tools()
            return list(res.tools)

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        async with self._open_session() as client:
            res = await client.call_tool(tool_name, arguments)
            return bool(res.is_error), _extract_call_text(res)

    def _open_session(self) -> "_MCPSessionContext":
        return _MCPSessionContext(self.entry, timeout=self.timeout)


class _MCPSessionContext:
    def __init__(self, entry: MCPServerEntry, timeout: float = 30.0) -> None:
        self.entry = entry
        self.timeout = timeout
        self._stack: AsyncExitStack | None = None

    async def __aenter__(self) -> Client:
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        try:
            if self.entry.command:
                env = dict(os.environ)
                for k, v in (self.entry.env or {}).items():
                    env[k] = resolve_env_vars(v)
                params = StdioServerParameters(
                    command=self.entry.command,
                    args=self.entry.args,
                    env=env,
                )
                devnull = open(os.devnull, "w")  # noqa: SIM115
                self._stack.callback(devnull.close)
                transport = stdio_client(params, errlog=devnull)
            else:
                if not self.entry.url:
                    raise ValueError(f"MCP server '{self.entry.name}' requires either `url` or `command`.")
                headers = {
                    k: resolve_env_vars(v) for k, v in (self.entry.headers or {}).items()
                }
                # Direct connection (`trust_env=False`) avoids Windows SOCKS proxy errors on domestic endpoints
                http_client = httpx2.AsyncClient(
                    headers=headers,
                    timeout=self.timeout,
                    trust_env=self.entry.trust_env,
                )
                await self._stack.enter_async_context(http_client)
                transport = streamable_http_client(self.entry.url, http_client=http_client)

            client = await self._stack.enter_async_context(
                Client(transport, mode="auto", client_info=CLIENT_INFO)
            )
            return client
        except BaseException:
            await self._safe_close()
            raise

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self._safe_close()

    async def _safe_close(self) -> None:
        if self._stack is None:
            return
        try:
            await self._stack.__aexit__(None, None, None)
        except BaseException as exc:
            log.debug("MCP session cleanup suppressed benign error: %s", exc)
        finally:
            self._stack = None


@dataclass
class ZhipuMCPStatus:
    search_ok: bool
    search_url: str
    search_detail: str
    reader_ok: bool
    reader_url: str
    reader_detail: str
    extra_servers: list[tuple[str, bool, str]] = field(default_factory=list)


class ZhipuWebMCPBridge:
    """Adapts Zhipu Coding Plan `web-search-prime` and `web-reader` MCP servers
    into DR-Tulu2's `search` and `webterminal` page-fetch interfaces."""

    def __init__(
        self,
        api_key: str,
        *,
        search_mcp_url: str = ZHIPU_SEARCH_MCP_URL,
        reader_mcp_url: str = ZHIPU_READER_MCP_URL,
        timeout: float = 30.0,
        content_size: str = "medium",
        location: str = "cn",
        trust_env: bool = False,
    ) -> None:
        self.api_key = resolve_env_vars(api_key).strip()
        self.search_mcp_url = search_mcp_url
        self.reader_mcp_url = reader_mcp_url
        self.timeout = timeout
        self.content_size = content_size
        self.location = location
        self.trust_env = trust_env

        auth_headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        self._search_client = RemoteMCPClient(
            MCPServerEntry(
                name="web-search-prime",
                url=self.search_mcp_url,
                headers=auth_headers,
                trust_env=self.trust_env,
            ),
            timeout=self.timeout,
        )
        self._reader_client = RemoteMCPClient(
            MCPServerEntry(
                name="web-reader",
                url=self.reader_mcp_url,
                headers=auth_headers,
                trust_env=self.trust_env,
            ),
            timeout=self.timeout,
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key and not self.api_key.startswith("${"))

    async def search(self, query: str, num_results: int = 10) -> list[dict[str, Any]]:
        if not self.configured:
            raise RuntimeError("Zhipu MCP API key is not configured.")

        # Zhipu doc recommends search_query <= 70 chars; trim gracefully at word boundary if ultra-long
        trimmed_query = query.strip()[:100]
        args: dict[str, Any] = {
            "search_query": trimmed_query,
            "content_size": self.content_size,
            "location": self.location,
        }
        is_err, raw_txt = await self._search_client.call_tool("web_search_prime", args)
        if is_err:
            raise RuntimeError(f"Zhipu web_search_prime error: {raw_txt}")

        parsed = unwrap_mcp_json(raw_txt)
        items: list[dict[str, Any]] = []
        if isinstance(parsed, list):
            items = [x for x in parsed if isinstance(x, dict)]
        elif isinstance(parsed, dict):
            for key in ("results", "organic", "data", "items"):
                candidate = parsed.get(key)
                if isinstance(candidate, list):
                    items = [x for x in candidate if isinstance(x, dict)]
                    break

        normalized: list[dict[str, Any]] = []
        for pos, item in enumerate(items[:num_results], start=1):
            url = str(item.get("link") or item.get("url") or "").strip()
            title = str(item.get("title") or "Untitled").strip()
            snippet = str(
                item.get("content") or item.get("snippet") or item.get("description") or ""
            ).strip()
            normalized.append(
                {
                    "url": url,
                    "link": url,
                    "title": title,
                    "snippet": snippet,
                    "description": snippet,
                    "docid": str(item.get("refer") or f"web_{pos}"),
                    "position": pos,
                }
            )
        return normalized

    async def fetch_page(self, url: str, *, allow_direct_http: bool = True) -> tuple[str, str]:
        """Fetch a page via Zhipu `webReader`, optionally falling back to direct HTTP."""
        reader_error = "not configured"
        if self.configured:
            try:
                is_err, raw_txt = await self._reader_client.call_tool(
                    "webReader",
                    {
                        "url": url,
                        "return_format": "markdown",
                        "retain_images": False,
                        "timeout": min(25, int(self.timeout)),
                    },
                )
                reader_error = "tool returned an error" if is_err else "no readable text returned"
                if not is_err and raw_txt.strip():
                    parsed = unwrap_mcp_json(raw_txt)
                    if isinstance(parsed, dict):
                        title = str(parsed.get("title") or "").strip()
                        content = str(
                            parsed.get("content") or parsed.get("text") or parsed.get("description") or ""
                        )
                        if content.strip():
                            header = f"Title: {title}\nURL Source: {url}\n\n" if title else ""
                            return title, header + content
                    elif isinstance(parsed, str) and parsed.strip():
                        return "", parsed
            except Exception as exc:
                reader_error = type(exc).__name__
        if not allow_direct_http:
            raise RuntimeError(f"Zhipu Reader: {reader_error}")

        log.debug("Zhipu webReader fallback to direct HTTP: %s", reader_error)
        timeout = min(20.0, self.timeout)
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=True,
                trust_env=self.trust_env,
                headers={"User-Agent": "Mozilla/5.0 (compatible; DRTulu2-ResearchAgent/0.2)"},
            ) as http:
                resp = await http.get(url)
                resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = f"{exc.response.status_code} {exc.response.reason_phrase}".strip()
            raise RuntimeError(f"Direct HTTP: {status}; Zhipu Reader: {reader_error}") from exc
        except httpx.TimeoutException as exc:
            raise RuntimeError(
                f"Direct HTTP: {type(exc).__name__} ({timeout:g}s timeout); Zhipu Reader: {reader_error}"
            ) from exc
        except (httpx.RequestError, httpx.InvalidURL) as exc:
            raise RuntimeError(
                f"Direct HTTP: {type(exc).__name__}; Zhipu Reader: {reader_error}"
            ) from exc

        ctype = resp.headers.get("content-type", "").lower()
        title, content = "", resp.text
        if "html" in ctype or "<html" in content[:500].lower():
            m_title = re.search(r"(?is)<title[^>]*>(.*?)</title>", content)
            title = html.unescape(m_title.group(1).strip()) if m_title else ""
            content = _strip_html_to_text(content)
        if not content.strip():
            raise RuntimeError(f"Direct HTTP: no readable text returned; Zhipu Reader: {reader_error}")
        return title, content

    async def check_health(self) -> ZhipuMCPStatus:
        s_ok = False
        s_detail = "not configured"
        r_ok = False
        r_detail = "not configured"

        if self.configured:
            try:
                s_tools = await self._search_client.list_tools()
                names = ", ".join(t.name for t in s_tools)
                s_ok = any(t.name == "web_search_prime" for t in s_tools)
                s_detail = f"connected ({names})" if s_ok else "web_search_prime not listed"
            except Exception as exc:
                s_detail = f"error ({exc})"

            try:
                r_tools = await self._reader_client.list_tools()
                names = ", ".join(t.name for t in r_tools)
                r_ok = any(t.name == "webReader" for t in r_tools)
                r_detail = f"connected ({names})" if r_ok else "webReader not listed"
            except Exception as exc:
                r_detail = f"error ({exc})"

        return ZhipuMCPStatus(
            search_ok=s_ok,
            search_url=self.search_mcp_url,
            search_detail=s_detail,
            reader_ok=r_ok,
            reader_url=self.reader_mcp_url,
            reader_detail=r_detail,
        )
