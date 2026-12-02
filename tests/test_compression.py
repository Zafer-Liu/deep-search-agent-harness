"""Comprehensive tests for Two-Layer Research Context Compression & Session CompactBoundary Resume."""

from __future__ import annotations

from pathlib import Path
from typing import Any, AsyncIterator

import pytest

from drtulu_agent.client import LLMClient
from drtulu_agent.config import CompactConfig
from drtulu_agent.context import (
    PERSISTED_TAG,
    CompactCircuitBreaker,
    CompactEvent,
    ResearchRecoveryState,
    apply_tool_result_budget,
    auto_compact,
    compute_keep_start_index,
    ensure_session_dir,
    maybe_persist_single_result,
)
from drtulu_agent.conversation import (
    ConversationManager,
    Message,
    ToolResultBlock,
    ToolUseBlock,
)
from drtulu_agent.memory import SessionManager, make_compact_boundary
from drtulu_agent.tools import WebAssetStore
from drtulu_agent.tools.base import StreamEnd, StreamEvent, TextDelta


class FakeSummaryClient(LLMClient):
    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.calls = 0
        self.last_system = ""

    async def stream(
        self,
        conversation: ConversationManager,
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        *,
        summary_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        self.calls += 1
        self.last_system = system
        assert summary_mode is True
        assert tools is None
        if self.calls <= self.fail_times:
            raise RuntimeError("Simulated upstream failure")
        yield TextDelta(
            "<think>organizing facts</think>\n"
            "<analysis>Checked astronomy sources.</analysis>\n"
            "<summary>\n"
            "1. Research Question: What year did Hubble launch?\n"
            "2. Verified Evidence: Hubble launched on April 24, 1990 — Source: https://example.org/hubble\n"
            "</summary>"
        )
        yield StreamEnd(stop_reason="end_turn", input_tokens=400, output_tokens=80)


def test_layer1_single_and_aggregate_spill(tmp_path: Path):
    sdir = ensure_session_dir(str(tmp_path), "sess1")
    cfg = CompactConfig(max_single_tool_chars=2500, aggregate_turn_char_limit=3500, preview_chars=200)
    exempt: set[str] = set()

    big = "A" * 4000
    preview, was_spilled = maybe_persist_single_result("call_big", big, sdir, cfg, exempt)
    assert was_spilled is True
    assert PERSISTED_TAG in preview
    assert (sdir / "call_big.txt").read_text(encoding="utf-8") == big
    assert "call_big" in exempt

    # Parallel batch where each item <= 2500, but sum (2000 + 2200 + 400 = 4600) > 3500
    batch = [
        ToolResultBlock(tool_use_id="c1", content="X" * 2000),
        ToolResultBlock(tool_use_id="c2", content="Y" * 2200),
        ToolResultBlock(tool_use_id="c3", content="Z" * 400),
    ]
    spilled_cnt = apply_tool_result_budget(batch, sdir, cfg, exempt)
    assert spilled_cnt >= 1
    assert sum(len(b.content) for b in batch) <= cfg.aggregate_turn_char_limit
    # Largest item (c2) should be spilled first
    assert PERSISTED_TAG in batch[1].content


def test_keep_start_never_orphans_tool_result():
    cfg = CompactConfig(keep_recent_tokens=50, min_keep_messages=1, keep_max_tokens=5000)
    msgs = [
        Message(role="user", content="Initial question " * 40),
        Message(role="assistant", content="First reply " * 40),
        Message(
            role="assistant",
            content="",
            tool_uses=[ToolUseBlock(tool_use_id="tu_9", tool_name="search", arguments={"query": "abc"})],
        ),
        Message(
            role="user",
            content="",
            tool_results=[ToolResultBlock(tool_use_id="tu_9", content="Result payload " * 30)],
        ),
    ]
    idx = compute_keep_start_index(msgs, cfg)
    # Even if token budget landed on index 3 (tool_result), alignment MUST pull it back to index 2 (tool_use)!
    assert idx <= 2
    assert not (msgs[idx].role == "user" and msgs[idx].tool_results)


@pytest.mark.asyncio
async def test_layer2_auto_compact_recovery_and_session_resume(tmp_path: Path):
    sdir = ensure_session_dir(str(tmp_path), "sess2")
    cfg = CompactConfig(
        summary_output_reserve=1_000,
        auto_safety_margin=1_000,
        manual_safety_margin=200,
        keep_recent_tokens=150,
        min_keep_messages=2,
        keep_max_tokens=2_000,
        min_summarize_prefix_tokens=100,
    )
    conv = ConversationManager()
    conv.add_user_message("Investigate Hubble Space Telescope launch date and orbit.")
    for i in range(6):
        conv.add_assistant_message(
            "",
            tool_uses=[ToolUseBlock(tool_use_id=f"c_{i}", tool_name="search", arguments={"query": f"hubble {i}"})],
        )
        conv.add_tool_results_message(
            [ToolResultBlock(tool_use_id=f"c_{i}", content=f"Snippet evidence block {i} " * 80)]
        )
    conv.add_user_message("Now verify exact launch date.")

    # Populate WebAssetStore & RecoveryState to verify preservation across compaction
    store = WebAssetStore()
    store.record_search_hit("https://example.org/hubble", "Hubble NASA", "Launched 1990", use_doc_id=True)
    store.put_page("https://example.org/hubble", "Hubble NASA", "Launched April 24, 1990.")
    store.record_inspection("https://example.org/hubble", excerpt="Launched April 24, 1990.")
    store.record_query("hubble launch date", 1, ["https://example.org/hubble"])

    recovery = ResearchRecoveryState()
    breaker = CompactCircuitBreaker(max_failures=3)
    client = FakeSummaryClient()

    # Anchor usage above soft threshold (context_window=5000 -> soft=3000)
    conv.record_usage_anchor(input_tokens=3600, output_tokens=200)

    ev = await auto_compact(
        conv,
        client,
        context_window=5_000,
        session_dir=sdir,
        cfg=cfg,
        focus_hint="Hubble launch date",
        breaker=breaker,
        recovery=recovery,
        asset_store=store,
        tool_schemas=[{"name": "search", "description": "Find candidate web sources"}],
    )
    assert isinstance(ev, CompactEvent)
    assert ev.before_tokens >= 3800
    assert ev.after_tokens < ev.before_tokens
    assert ev.preserved_sources == 1
    assert recovery.compaction_count == 1
    assert "Hubble launch date" in client.last_system

    # Verify compressed first message includes summary + doc1 registry + inspected ledger + query ledger
    head_msg = conv.history[0].content
    assert "April 24, 1990" in head_msg
    assert "doc1" in head_msg
    assert "https://example.org/hubble" in head_msg
    assert "hubble launch date" in head_msg

    # Verify Session persistence & resume from CompactBoundary
    sm = SessionManager(str(tmp_path))
    sess = sm.create()
    sid = sess.session_id
    sess.append(Message(role="user", content="Old pre-compact message that should NOT replay"))
    assert ev.boundary is not None
    sess.append_record(make_compact_boundary(ev.boundary.summary, ev.boundary.keep))
    sess.append(Message(role="assistant", content="Post-compact final synthesis."))
    sess.close()

    resumed = sm.resume(sid)
    assert resumed is not None
    resumed.session.close()
    joined = "\n".join(m.content for m in resumed.messages)
    assert "Old pre-compact message" not in joined
    assert "April 24, 1990" in joined
    assert "Post-compact final synthesis." in joined


@pytest.mark.asyncio
async def test_circuit_breaker_trips_on_soft_but_bypasses_on_hard(tmp_path: Path):
    sdir = ensure_session_dir(str(tmp_path), "sess3")
    cfg = CompactConfig(
        summary_output_reserve=1_000,
        auto_safety_margin=1_500,
        manual_safety_margin=300,
        keep_recent_tokens=50,
        min_keep_messages=1,
        min_summarize_prefix_tokens=50,
    )
    conv = ConversationManager()
    for i in range(6):
        conv.add_user_message(f"Question {i} " * 40)
        conv.add_assistant_message(f"Answer {i} " * 40)

    breaker = CompactCircuitBreaker(max_failures=2)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.is_open()

    # Soft region (window=5000 -> soft=2500, hard=3700): current=3000 -> blocked by open breaker!
    conv.record_usage_anchor(input_tokens=3000, output_tokens=0)
    soft_res = await auto_compact(
        conv, FakeSummaryClient(), context_window=5_000, session_dir=sdir, cfg=cfg, breaker=breaker
    )
    assert isinstance(soft_res, str) and "circuit breaker" in soft_res.lower()

    # Hard region: current=4200 >= 3700 -> bypasses open circuit breaker and succeeds!
    conv.record_usage_anchor(input_tokens=4200, output_tokens=0)
    hard_res = await auto_compact(
        conv, FakeSummaryClient(), context_window=5_000, session_dir=sdir, cfg=cfg, breaker=breaker
    )
    assert isinstance(hard_res, CompactEvent)
    assert not breaker.is_open()  # Reset on success!
