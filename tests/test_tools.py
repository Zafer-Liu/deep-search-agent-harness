"""Tests for DR-Tulu2 tools (search, webterminal, doc_id references, pipelines) & Qwen3.5 serialization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from drtulu_agent.config import ResearchMode, ToolsServiceConfig
from drtulu_agent.conversation import (
    ConversationManager,
    Message,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    ensure_tool_pairing,
)
from drtulu_agent.serialization import build_chat_completion_messages
from drtulu_agent.tools import (
    DocumentReferenceError,
    DocumentReferences,
    SearchParams,
    SearchTool,
    WebAssetStore,
    WebTerminalParams,
    WebTerminalTool,
    execute_local_pipeline,
)


def test_document_references_register_and_resolve():
    refs = DocumentReferences()
    assert refs.register("https://example.org/stars") == "doc1"
    assert refs.register("https://example.org/stars") == "doc1"
    assert refs.register("https://example.org/planets") == "doc2"

    resolved = refs.resolve_command("browse doc1 | rg -n -i 'galaxy'")
    assert resolved == "browse https://example.org/stars | rg -n -i 'galaxy'"

    with pytest.raises(DocumentReferenceError):
        refs.resolve_command("browse https://example.org/stars")

    with pytest.raises(DocumentReferenceError):
        refs.resolve_command("browse doc99")


def test_local_pipeline_rg_head_tail_sed_wc():
    sample = "\n".join([
        "Title: Astronomy Overview",
        "Astronomy studies stars, galaxies, and planets.",
        "Cosmology studies the origin of the universe.",
        "Astrophysics applies physics to stars.",
    ]) + "\n"

    ok, out, err, code = execute_local_pipeline(sample, "rg -n -i 'stars' | head -n 1")
    assert ok and code == 0 and err == ""
    assert out == "2:Astronomy studies stars, galaxies, and planets.\n"

    ok2, out2, _, _ = execute_local_pipeline(sample, "sed -n '3,4p'")
    assert ok2
    assert "Cosmology" in out2 and "Astrophysics" in out2

    ok3, out3, _, _ = execute_local_pipeline(sample, "wc -l")
    assert ok3 and out3.strip() == "4"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (r'grep -n "融资\|Step\|Model" | head -n 2', "1:融资消息\n2:Step 3\n"),
        ("grep -Ein '融资|step'", "1:融资消息\n2:Step 3\n"),
        ("grep -n 'A|B'", "4:A|B\n"),
        ("grep -Fn 'A|B'", "4:A|B\n"),
        ("grep -n '[|]'", "4:A|B\n"),
        ("rg -n '融资|Step'", "1:融资消息\n2:Step 3\n"),
    ],
)
def test_local_pipeline_grep_regex_modes(command: str, expected: str):
    sample = "融资消息\nStep 3\nModel details\nA|B\nA and B\n"
    assert execute_local_pipeline(sample, command) == (True, expected, "", 0)


@pytest.mark.asyncio
async def test_browse_counts_attempts_but_only_tracks_evidence_returned(tmp_path: Path, monkeypatch):
    url = "https://example.org/stars"
    store = WebAssetStore()
    store.put_page(url, "Stars", "Stars and planets.\n")
    tool = WebTerminalTool(ToolsServiceConfig(), store, str(tmp_path))

    async def local_pipeline(content, pipeline):
        return (*execute_local_pipeline(content, pipeline), 0.0)

    monkeypatch.setattr(tool, "_run_pipeline", local_pipeline)
    empty = await tool.execute(WebTerminalParams(command=f"browse {url} | grep galaxy"))
    assert not empty.is_error and json.loads(empty.output)["exit_code"] == 1
    assert store.cached_page_count == 1
    assert not store.list_sources()[0].inspected

    invalid = await tool.execute(WebTerminalParams(command=f"browse {url} | grep -E '('"))
    assert invalid.is_error and not store.list_sources()[0].inspected

    hit = await tool.execute(WebTerminalParams(command=f"browse {url} | grep Stars"))
    assert not hit.is_error
    assert store.webterminal_calls == 3 and store.tool_failures == 1
    assert store.list_sources()[0].inspect_count == 1
    assert store.list_sources()[0].last_excerpt == "Stars and planets."


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["ReadTimeout", "403 Forbidden"])
async def test_zhipu_reader_fallback_keeps_direct_http_failure(monkeypatch, failure: str):
    import httpx

    from drtulu_agent.mcp_client import ZhipuWebMCPBridge

    async def reader_error(*args):
        return True, "unavailable"

    def handle_http(request):
        if failure == "ReadTimeout":
            raise httpx.ReadTimeout("", request=request)
        return httpx.Response(403)

    async_client = httpx.AsyncClient

    def mock_client(**kwargs):
        return async_client(transport=httpx.MockTransport(handle_http), **kwargs)

    bridge = ZhipuWebMCPBridge(api_key="test-key")
    monkeypatch.setattr(bridge._reader_client, "call_tool", reader_error)
    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    with pytest.raises(RuntimeError) as err:
        await bridge.fetch_page("https://example.org/page")
    assert f"Direct HTTP: {failure}" in str(err.value)
    assert "Zhipu Reader: tool returned an error" in str(err.value)


@pytest.mark.asyncio
async def test_search_and_webterminal_local_fallback(tmp_path: Path):
    corpus_file = tmp_path / "corpus.jsonl"
    corpus_file.write_text(
        json.dumps({
            "docid": "1",
            "url": "https://example.org/stars",
            "title": "Astronomy",
            "contents": "Astronomy studies stars, galaxies, and planets.\nHubble launched in 1990.",
        }) + "\n",
        encoding="utf-8",
    )

    cfg = ToolsServiceConfig(
        search_url="http://127.0.0.1:59999/search",
        terminal_url="http://127.0.0.1:59999/terminal",
        max_retries=1,
        timeout=0.3,
        enable_local_fallback=True,
        fallback_corpus_path="corpus.jsonl",
    )
    store = WebAssetStore()
    search_tool = SearchTool(cfg, asset_store=store, work_dir=str(tmp_path), mode=ResearchMode.DOC_ID)
    term_tool = WebTerminalTool(cfg, asset_store=store, work_dir=str(tmp_path), mode=ResearchMode.DOC_ID)

    s_res = await search_tool.execute(SearchParams(query="astronomy stars"))
    assert not s_res.is_error
    assert "ID: doc1" in s_res.output
    assert search_tool.used_fallback is True

    t_res = await term_tool.execute(WebTerminalParams(command="browse doc1 | rg -n '1990'"))
    assert not t_res.is_error
    payload = json.loads(t_res.output)
    assert payload["success"] is True
    assert "2:Hubble launched in 1990." in payload["stdout"]
    assert store.cached_page_count == 1
    assert store.list_sources()[0].inspected is True


def test_qwen35_tool_cycle_thinking_retention_and_pairing():
    conv = ConversationManager()
    # Turn 1 (completed user turn)
    conv.add_user_message("First question")
    conv.add_assistant_message(
        "First answer",
        thinking_blocks=[ThinkingBlock(thinking="Old turn thought should be stripped")],
    )
    # Turn 2 (active tool cycle)
    conv.add_user_message("Second question")
    conv.add_assistant_message(
        "",
        tool_uses=[ToolUseBlock(tool_use_id="call_1", tool_name="search", arguments={"query": "q2"})],
        thinking_blocks=[ThinkingBlock(thinking="Active cycle thought MUST be kept")],
    )
    # Intentionally omit tool_result to also verify ensure_tool_pairing!
    paired = ensure_tool_pairing(conv.get_messages())
    wire = build_chat_completion_messages(paired, thinking_retention="tool_cycle")

    # Old turn assistant message has no reasoning_content
    assert "reasoning_content" not in wire[1]
    # Active tool cycle assistant message retains reasoning_content
    assert wire[3]["reasoning_content"] == "Active cycle thought MUST be kept"
    # Dangling tool_use got paired synthetic tool error message
    assert wire[4]["role"] == "tool"
    assert wire[4]["tool_call_id"] == "call_1"


def test_zhipu_mcp_double_json_unwrap_and_config_inference(tmp_path: Path):
    from drtulu_agent.config import load_config
    from drtulu_agent.mcp_client import unwrap_mcp_json

    double_encoded = json.dumps(
        json.dumps([{"title": "Textual", "link": "https://textual.textualize.io", "content": "TUI"}])
    )
    unwrapped = unwrap_mcp_json(double_encoded)
    assert isinstance(unwrapped, list) and unwrapped[0]["link"] == "https://textual.textualize.io"

    cfg_file = tmp_path / "cfg.yaml"
    cfg_file.write_text(
        "mcp_servers:\n"
        "  - name: web-search-prime\n"
        "    url: https://open.bigmodel.cn/api/mcp/web_search_prime/mcp\n"
        "    headers:\n"
        '      Authorization: "Bearer test_key_123"\n',
        encoding="utf-8",
    )
    cfg = load_config(path=cfg_file, work_dir=tmp_path)
    assert cfg.tools.use_zhipu_mcp is True
    assert cfg.tools.resolve_zhipu_key() == "test_key_123"
