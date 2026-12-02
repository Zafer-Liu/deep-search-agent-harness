"""Offline checks for report source provenance."""

from pathlib import Path

import pytest

from drtulu_agent.agent import ResearchAgent
from drtulu_agent.client import LLMClient
from drtulu_agent.conversation import ConversationManager, Message
from drtulu_agent.memory.session import SessionManager, make_compact_boundary
from drtulu_agent.reporting import SOURCE_LINKS_HEADING, build_source_appendix
from drtulu_agent.serialization import build_chat_completion_messages
from drtulu_agent.tools.base import StreamEnd, TextDelta, ToolRegistry
from drtulu_agent.tools.document_refs import SourceRecord, WebAssetStore


def test_appendix_keeps_only_safe_inspected_urls_and_maps_document_ids():
    page = SourceRecord(
        url="https://example.org/wiki/Topic_(book)?edition=2#intro",
        title="[untrusted title](https://different.example/)",
        doc_id="doc2",
        inspected=True,
    )
    appendix = build_source_appendix([
        SourceRecord(url="https://example.org/search-only", doc_id="doc1"),
        page,
        page,
        SourceRecord(url="local://fixture", inspected=True),
        SourceRecord(url="https://user:password@example.org/", inspected=True),
        SourceRecord(url="https://example.org/>\n- injected", inspected=True),
    ])
    assert SOURCE_LINKS_HEADING in appendix
    assert f"`doc2` — <{page.url}>" in appendix
    assert appendix.count(page.url) == 1
    assert "search-only" not in appendix
    assert "untrusted title" not in appendix
    assert "password" not in appendix
    assert "local://" not in appendix
    assert "injected" not in appendix


def test_no_appendix_for_search_results_without_excerpts():
    assert build_source_appendix([SourceRecord(url="https://example.org/")]) == ""


def test_report_links_survive_session_resume_without_entering_model_context(tmp_path: Path):
    store = SessionManager(work_dir=str(tmp_path))
    session = store.create()
    answer = Message(
        role="assistant",
        content="A source-backed research result [doc1].",
        report_appendix=build_source_appendix([
            SourceRecord(url="https://example.org/evidence", doc_id="doc1", inspected=True)
        ]),
    )
    try:
        session.append(answer)
        session.append_record(make_compact_boundary("A summary", [answer]))
        assert session.latest_report() == answer.display_content
    finally:
        session.close()

    resumed = store.resume(session.session_id)
    assert resumed is not None
    try:
        assert resumed.messages[-1].display_content == answer.display_content
        model_messages = build_chat_completion_messages(resumed.messages, thinking_retention="none")
        assert model_messages[-1]["content"] == answer.content
    finally:
        resumed.session.close()


@pytest.mark.asyncio
async def test_research_completion_only_links_pages_read_in_that_run(tmp_path: Path):
    assets = WebAssetStore()
    older = "https://example.org/earlier-request"
    reread = "https://example.org/reread"
    fresh = "https://example.org/current-request"
    search_only = "https://example.org/search-only"
    assets.record_inspection(older, "Only read in an earlier request.")
    assets.record_inspection(reread, "Earlier excerpt.")
    assets.record_search_hit(search_only, "Search result", "Snippet only.")

    class Client(LLMClient):
        async def stream(self, conversation, system="", tools=None, *, summary_mode=False):
            assets.record_inspection(reread, "Excerpt returned again from the cache.")
            assets.record_inspection(fresh, "New excerpt.")
            yield TextDelta("A completed report.")
            yield StreamEnd(stop_reason="stop", input_tokens=20, output_tokens=4)

    agent = ResearchAgent(Client(), ToolRegistry(), assets, work_dir=str(tmp_path))
    conversation = ConversationManager()
    report = await agent.run_to_completion("Research this topic.", conversation=conversation)
    assert "A completed report." in report
    assert reread in report and fresh in report
    assert older not in report and search_only not in report
    assert conversation.history[-1].content == "A completed report."
