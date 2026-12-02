"""Regression tests for bounded, deterministic candidate coverage."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from drtulu_agent.agent import LoopComplete, ResearchAgent
from drtulu_agent.config import ResearchMode, ToolsServiceConfig
from drtulu_agent.conversation import ConversationManager
from drtulu_agent.mcp_client import ZhipuWebMCPBridge, _extract_call_text
from drtulu_agent.tools import WebAssetStore, create_research_registry
from drtulu_agent.tools.base import StreamEnd, TextDelta, ToolCallComplete
from drtulu_agent.tools.search import SearchTool
from drtulu_agent.tools.webterminal import WebTerminalTool


@pytest.mark.asyncio
async def test_exhaustive_reads_unique_candidates_with_reserved_budget(tmp_path, monkeypatch):
    config = ToolsServiceConfig(search_backend="drtulu-http", num_results=3, max_tool_calls=6)
    store = WebAssetStore()
    mode = ResearchMode.EXHAUSTIVE
    registry = create_research_registry(config, store, str(tmp_path), mode)
    search = registry.get("search")
    reader = registry.get("webterminal")
    assert isinstance(search, SearchTool) and isinstance(reader, WebTerminalTool)
    a, b, c, ignored = (f"https://example.org/{name}" for name in ("a", "b", "c", "ignored"))
    queries: list[str] = []
    attempted: list[str] = []

    async def fetch_results(query):
        queries.append(query)
        urls = [a, b, a] if query == "first" else [a, c, ignored]
        return [{"url": url, "title": url, "snippet": "candidate"} for url in urls]

    async def fetch_page(url, *, automatic=False):
        assert automatic
        attempted.append(url)
        if url == b:
            raise RuntimeError("Reader refused this page")
        return url, "Page content " * 300

    monkeypatch.setattr(search, "_fetch_remote", fetch_results)
    monkeypatch.setattr(reader, "_fetch_page", fetch_page)

    class Model:
        async def stream(self, conversation, system="", tools=None, **kwargs):
            if not queries:
                assert [tool["name"] for tool in tools] == ["search"]
                yield ToolCallComplete("first", "search", {"query": "first"})
                yield ToolCallComplete("parallel", "search", {"query": "not admitted"})
            elif len(queries) == 1:
                assert attempted == [a, b]
                yield ToolCallComplete("second", "search", {"query": "second"})
            else:
                assert tools is None
                assert attempted == [a, b, c]
                yield TextDelta("Three candidates were attempted; two returned excerpts.")
            yield StreamEnd(stop_reason="stop")

    agent = ResearchAgent(Model(), registry, store, work_dir=str(tmp_path), mode=mode, tools_config=config)
    conversation = ConversationManager()
    conversation.add_user_message("Read the relevant pages.")
    events = [event async for event in agent.run(conversation)]

    assert queries == ["first", "second"]
    assert isinstance(events[-1], LoopComplete) and events[-1].tool_calls_used == 5
    assert agent.candidate_coverage.to_dict() == {"candidates": 3, "attempted": 3, "with_excerpts": 2, "failed": 1}
    assert {source.url for source in store.list_sources()} == {a, b, c}
    assert store.webterminal_calls == 3 and store.tool_failures == 1
    payloads = [
        json.loads(block.content)
        for message in conversation.history
        for block in message.tool_results
        if block.tool_use_id.startswith("candidate_")
    ]
    assert len(payloads) == 3
    assert [p["success"] for p in payloads] == [True, False, True]
    assert all(p["truncated"] and len(p["stdout"]) <= 1600 for p in payloads if p["success"])


@pytest.mark.asyncio
async def test_reader_only_does_not_open_an_http_client(monkeypatch):
    bridge = ZhipuWebMCPBridge(api_key="mock-key")

    async def reader_error(*args):
        return True, "unavailable"

    def disallow_http(*args, **kwargs):
        pytest.fail("Reader-only operation must not issue a direct HTTP request")

    monkeypatch.setattr(bridge._reader_client, "call_tool", reader_error)
    monkeypatch.setattr("drtulu_agent.mcp_client.httpx.AsyncClient", disallow_http)
    with pytest.raises(RuntimeError, match="Zhipu Reader: tool returned an error"):
        await bridge.fetch_page("https://example.org/page", allow_direct_http=False)


def test_reads_structured_only_mcp_result():
    response = SimpleNamespace(content=[], structured_content={"title": "Example", "content": "Page text"})
    assert json.loads(_extract_call_text(response))["content"] == "Page text"
