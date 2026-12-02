"""End-to-end tests for DR-Tulu2 Subagent capabilities:
1. Python SDK (`SubagentRunner.run` & `stream_events` & `TaskManager` + `TraceManager`)
2. MCP Server (`create_mcp_server`: `deep_research`, `research_task_start`, `research_task_status`, `research_health`)
3. HTTP Subagent Server (`POST /v1/research` JSON & SSE, `/v1/tasks/*`, OpenAI-compatible `POST /v1/chat/completions`)
4. CLI non-interactive `-p --output-format text|json|stream-json`
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest

from drtulu_agent.__main__ import run_cli_prompt
from drtulu_agent.client import LLMClient
from drtulu_agent.config import AppConfig, ResearchMode, ToolsServiceConfig, VLLMAutoStartConfig
from drtulu_agent.conversation import ConversationManager
from drtulu_agent.subagent import (
    ResearchRequest,
    SubagentRunner,
    create_mcp_server,
    create_subagent_http_app,
)
from drtulu_agent.tools.base import (
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingComplete,
    ThinkingDelta,
    ToolCallComplete,
)


class MockResearchLLM(LLMClient):
    """Deterministic multi-turn mock DR-Tulu2 model:
    Turn 1 -> thinks + calls `search`
    Turn 2 -> thinks + calls `webterminal`
    Turn 3 -> synthesizes final report with citation & canonical JSON block
    """

    def __init__(self) -> None:
        self.turn = 0

    async def stream(
        self,
        conversation: ConversationManager,
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        *,
        summary_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        self.turn += 1
        if self.turn == 1:
            yield ThinkingDelta("Let me search the corpus first.")
            yield ThinkingComplete(thinking="Let me search the corpus first.")
            yield ToolCallComplete(
                tool_id="call_s1",
                tool_name="search",
                arguments={"query": "astronomy stars galaxies"},
            )
            yield StreamEnd(stop_reason="tool_calls", input_tokens=300, output_tokens=45)
        elif self.turn == 2:
            use_doc_id = "browse doc1" in system
            target = "doc1" if use_doc_id else "https://example.org/stars"
            yield ThinkingDelta("Now I will verify the page with webterminal.")
            yield ThinkingComplete(thinking="Now I will verify the page with webterminal.")
            yield ToolCallComplete(
                tool_id="call_w1",
                tool_name="webterminal",
                arguments={"command": f"browse {target} | head -n 5"},
            )
            yield StreamEnd(stop_reason="tool_calls", input_tokens=480, output_tokens=50)
        else:
            report = (
                "Astronomy studies **stars, galaxies, and planets** "
                "(verified via https://example.org/stars).\n\n"
                '```json\n{"answer": "stars, galaxies, and planets"}\n```'
            )
            yield ThinkingDelta("Evidence confirmed; composing final report.")
            yield ThinkingComplete(thinking="Evidence confirmed; composing final report.")
            yield TextDelta(report)
            yield StreamEnd(stop_reason="end_turn", input_tokens=620, output_tokens=75)


def _make_test_config(tmp_path: Path) -> AppConfig:
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        json.dumps({
            "docid": "1",
            "url": "https://example.org/stars",
            "title": "Astronomy",
            "contents": "Astronomy studies stars, galaxies, and planets.",
        }) + "\n",
        encoding="utf-8",
    )
    return AppConfig(
        vllm_autostart=VLLMAutoStartConfig(enabled=False),
        tools=ToolsServiceConfig(
            search_url="http://127.0.0.1:59998/search",
            terminal_url="http://127.0.0.1:59998/terminal",
            health_url="http://127.0.0.1:59998/health",
            max_retries=1,
            timeout=0.2,
            enable_local_fallback=True,
            fallback_corpus_path="corpus.jsonl",
        )
    )


@pytest.mark.asyncio
async def test_subagent_runner_sync_stream_and_background(tmp_path: Path):
    cfg = _make_test_config(tmp_path)
    runner = SubagentRunner(
        config=cfg,
        work_dir=str(tmp_path),
        client_factory=MockResearchLLM,
    )

    # 1. Direct synchronous SDK call
    res = await runner.run(ResearchRequest(query="What does astronomy study?", mode=ResearchMode.DOC_ID))
    assert res.error is None
    assert res.canonical_answer == "stars, galaxies, and planets"
    assert res.num_turns == 3
    assert res.tool_calls_used == 2
    assert len(res.sources) == 1 and res.sources[0].inspected is True
    assert res.input_tokens == 300 + 480 + 620

    # 2. Streaming NDJSON events
    events = [ev async for ev in runner.stream_events(ResearchRequest(query="What does astronomy study?"))]
    ev_types = [e["type"] for e in events]
    assert "thinking" in ev_types
    assert "tool_use" in ev_types
    assert "tool_result" in ev_types
    assert ev_types[-1] == "result"
    assert events[-1]["canonical_answer"] == "stars, galaxies, and planets"

    # 3. Async Background TaskManager + TraceManager rollup
    tid = runner.launch_background(
        ResearchRequest(query="Background astronomy check", parent_id=res.agent_id, trace_id=res.trace_id),
        name="bg-astro",
    )
    for _ in range(30):
        bg = runner.task_manager.get(tid)
        if bg and bg.status == "completed":
            break
        await asyncio.sleep(0.05)
    completed = runner.task_manager.poll_completed()
    assert len(completed) == 1 and completed[0].id == tid
    assert "stars, galaxies, and planets" in completed[0].result_text

    # Trace tree has parent + child
    tree = runner.trace_manager.get_tree(res.trace_id)
    assert len(tree) == 2


@pytest.mark.asyncio
async def test_mcp_server_subagent_tools(tmp_path: Path):
    cfg = _make_test_config(tmp_path)
    runner = SubagentRunner(config=cfg, work_dir=str(tmp_path), client_factory=MockResearchLLM)
    mcp_srv = create_mcp_server(runner=runner, config=cfg, work_dir=str(tmp_path))

    tools = await mcp_srv.list_tools()
    tool_names = {t.name for t in tools}
    assert {
        "deep_research",
        "research_task_start",
        "research_task_status",
        "research_task_list",
        "research_task_cancel",
        "research_health",
    }.issubset(tool_names)

    # Invoke deep_research via MCPServer.call_tool
    call_res = await mcp_srv.call_tool(
        "deep_research",
        {"query": "What does astronomy study?", "max_tool_calls": 10, "output_json": True},
    )
    # Extract text from MCP CallToolResult (mcp 2.x) or content list (mcp 1.x)
    if hasattr(call_res, "content"):
        raw_text = call_res.content[0].text
    else:
        blocks = call_res[0] if isinstance(call_res, tuple) else call_res
        raw_text = blocks[0].text if hasattr(blocks[0], "text") else str(blocks)
    parsed = json.loads(raw_text)
    assert parsed["canonical_answer"] == "stars, galaxies, and planets"
    assert parsed["verified_sources"] == ["https://example.org/stars"]


@pytest.mark.asyncio
async def test_http_and_openai_compat_subagent_endpoints(tmp_path: Path):
    cfg = _make_test_config(tmp_path)
    runner = SubagentRunner(config=cfg, work_dir=str(tmp_path), client_factory=MockResearchLLM)
    app = create_subagent_http_app(runner=runner, config=cfg, work_dir=str(tmp_path))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1) POST /v1/research (JSON)
        r1 = await client.post("/v1/research", json={"query": "What does astronomy study?"})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["canonical_answer"] == "stars, galaxies, and planets"

        # 2) POST /v1/research (SSE stream=true)
        r2 = await client.post("/v1/research", json={"query": "What does astronomy study?", "stream": True})
        assert r2.status_code == 200
        assert "data: [DONE]" in r2.text
        assert '"type": "tool_use"' in r2.text

        # 3) OpenAI-compatible Subagent endpoint: POST /v1/chat/completions
        r3 = await client.post(
            "/v1/chat/completions",
            json={
                "model": "dr-tulu2-subagent",
                "messages": [{"role": "user", "content": "What does astronomy study?"}],
                "stream": False,
            },
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert "stars, galaxies, and planets" in d3["choices"][0]["message"]["content"]
        report = d3["choices"][0]["message"]["content"]
        assert report.count("### Original source links") == 1
        assert "<https://example.org/stars>" in report


@pytest.mark.asyncio
async def test_cli_stream_json_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    cfg = _make_test_config(tmp_path)
    monkeypatch.setattr("drtulu_agent.subagent.runner.create_client", lambda _p: MockResearchLLM())

    code = await run_cli_prompt(
        config=cfg,
        query="What does astronomy study?",
        output_format="stream-json",
        work_dir=str(tmp_path),
    )
    assert code == 0
    lines = [json.loads(ln) for ln in capsys.readouterr().out.strip().splitlines()]
    assert lines[-1]["type"] == "result"
    assert lines[-1]["canonical_answer"] == "stars, galaxies, and planets"
    assert "<https://example.org/stars>" in lines[-1]["result"]
