"""Headless Textual Pilot tests for DRTuluApp interactive terminal panel."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, AsyncIterator

import pytest

from drtulu_agent.app import (
    ChatInput,
    DRTuluApp,
    ThinkingBlockWidget,
    ToolCallBlock,
)
from drtulu_agent.client import LLMClient
from drtulu_agent.config import AppConfig, ResearchMode, ToolsServiceConfig
from drtulu_agent.conversation import ConversationManager
from drtulu_agent.tools.base import (
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingComplete,
    ThinkingDelta,
    ToolCallComplete,
)


class PilotMockLLM(LLMClient):
    def __init__(self) -> None:
        self.calls = 0

    async def stream(
        self,
        conversation: ConversationManager,
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        *,
        summary_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        if summary_mode:
            yield TextDelta("<summary>Compressed astronomy research context.</summary>")
            yield StreamEnd(stop_reason="end_turn", input_tokens=100, output_tokens=30)
            return

        self.calls += 1
        if self.calls % 2 == 1:
            yield ThinkingDelta("Searching local demo corpus for astronomy.")
            yield ThinkingComplete(thinking="Searching local demo corpus for astronomy.")
            yield ToolCallComplete(
                tool_id=f"c_{self.calls}",
                tool_name="search",
                arguments={"query": "astronomy"},
            )
            yield StreamEnd(stop_reason="tool_calls", input_tokens=250, output_tokens=40)
        else:
            yield ThinkingDelta("Formulating verified answer.")
            yield ThinkingComplete(thinking="Formulating verified answer.")
            yield TextDelta("Astronomy studies **stars, galaxies, and planets**.")
            yield StreamEnd(stop_reason="end_turn", input_tokens=420, output_tokens=55)


def _make_ui_config(tmp_path: Path) -> AppConfig:
    (tmp_path / "corpus.jsonl").write_text(
        json.dumps({
            "docid": "1",
            "url": "https://example.org/stars",
            "title": "Astronomy",
            "contents": "Astronomy studies stars, galaxies, and planets.",
        }) + "\n",
        encoding="utf-8",
    )
    return AppConfig(
        tools=ToolsServiceConfig(
            search_url="http://127.0.0.1:59997/search",
            terminal_url="http://127.0.0.1:59997/terminal",
            health_url="http://127.0.0.1:59997/health",
            max_retries=1,
            timeout=0.2,
            enable_local_fallback=True,
            fallback_corpus_path="corpus.jsonl",
        )
    )


@pytest.mark.asyncio
async def test_tui_interactive_flow_commands_and_shortcuts(tmp_path: Path):
    cfg = _make_ui_config(tmp_path)
    app = DRTuluApp(
        config=cfg,
        work_dir=str(tmp_path),
        client_factory=PilotMockLLM,
        probe_endpoints_on_mount=False,
    )

    async with app.run_test(size=(120, 38)) as pilot:
        await pilot.pause()

        # 1. Verify initial layout & Inspector panel visible
        inspector = app.query_one("#inspector-panel")
        assert inspector.display is True

        # 2. Cycle mode via Shift+Tab: standard -> doc_id -> fast
        assert app.agent is not None
        assert app.agent.mode == ResearchMode.STANDARD
        await pilot.press("shift+tab")
        assert app.agent.mode == ResearchMode.DOC_ID
        await pilot.press("shift+tab")
        assert app.agent.mode == ResearchMode.FAST
        await pilot.press("shift+tab")
        assert app.agent.mode == ResearchMode.STANDARD

        # 3. Toggle Inspector sidebar via Ctrl+B
        await pilot.press("ctrl+b")
        assert inspector.display is False
        await pilot.press("ctrl+b")
        assert inspector.display is True

        # 4. Submit a research question and verify ThinkingBlock + ToolCallBlock + Sources update
        chat_input = app.query_one("#chat-input", ChatInput)
        chat_input.insert("What does astronomy study?")
        await pilot.press("enter")
        for _ in range(20):
            await pilot.pause(0.05)
            if not app._streaming:
                break

        tool_blocks = list(app.query(ToolCallBlock))
        thinking_blocks = [tb for tb in app.query(ThinkingBlockWidget) if tb.display]
        assert len(tool_blocks) == 1
        assert len(thinking_blocks) >= 1
        assert len(app.asset_store.list_sources()) == 1

        # 5. Expand/collapse tool block (Ctrl+O) and thinking block (Ctrl+T)
        assert tool_blocks[0]._collapsed is True
        await pilot.press("ctrl+o")
        assert tool_blocks[0]._collapsed is False

        assert thinking_blocks[0]._collapsed is True
        await pilot.press("ctrl+t")
        assert thinking_blocks[0]._collapsed is False

        # 6. Run `/compact --force astronomy` slash command and verify compaction counter increments
        chat_input.insert("/compact --force astronomy")
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert app.agent.recovery_state.compaction_count == 1

        # Exports the saved reply, not compacted context, reasoning, or tool results.
        await app._dispatch_input("/report")
        report, = (tmp_path / "reports").glob("*.md")
        assert report.read_bytes() == b"Astronomy studies **stars, galaxies, and planets**.\n"
