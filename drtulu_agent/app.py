"""DR-Tulu2 Textual Interactive Terminal Research Panel."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time as _time
from pathlib import Path
from typing import Any, Callable

from rich.markup import escape
from rich.text import Text as RichText
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message as TMessage
from textual.theme import Theme
from textual.widgets import Markdown, Static, TextArea

from drtulu_agent import __version__
from drtulu_agent.agent import (
    BudgetWarningEvent,
    CompactNotification,
    ErrorEvent,
    LoopComplete,
    ResearchAgent,
    RetryEvent,
    StreamText,
    ThinkingText,
    ToolResultEvent,
    ToolUseEvent,
    TurnComplete,
    UsageEvent,
)
from drtulu_agent.branding import PROJECT_NAME
from drtulu_agent.client import (
    EndpointHealth,
    LLMClient,
    LLMError,
    check_endpoints_health,
    create_client,
)
from drtulu_agent.commands import (
    CommandContext,
    CommandRegistry,
    CompletionPopup,
    complete_command,
    parse_command,
    register_all_commands,
)
from drtulu_agent.config import AppConfig, ResearchMode, load_config
from drtulu_agent.context import compute_compact_threshold
from drtulu_agent.conversation import ConversationManager, Message
from drtulu_agent.memory import Session, SessionManager, make_compact_boundary
from drtulu_agent.subagent import SubagentRunner, format_task_notification
from drtulu_agent.tools import WebAssetStore, create_research_registry
from drtulu_agent.tools.subagent_tool import SubResearchTool
from drtulu_agent.vllm_launcher import VLLMLauncher, VLLMStartStatus

MAX_TRUNCATED_LINES = 18
MAX_AT_REF_BYTES = 10_240
_AT_REF_RE = re.compile(r"@([\w./_\-]+(?:\.[\w]+)*)")
_SKIP_DIRS = {".git", ".venv", "hfenv", "wsl", "models", "__pycache__", ".drtulu", "node_modules"}

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
RESEARCH_VERBS = [
    "Searching",
    "Investigating",
    "Cross-checking",
    "Synthesizing",
    "Verifying",
    "Triangulating",
    "Scrutinizing",
    "Corroborating",
    "Excavating",
    "Distilling",
]

_MODE_CYCLE = list(ResearchMode)
_MODE_BADGE_STYLES = {
    ResearchMode.STANDARD: ("#7dcfff", "standard"),
    ResearchMode.DOC_ID: ("#9ece6a", "doc_id"),
    ResearchMode.FAST: ("#e0af68", "fast"),
    ResearchMode.EXHAUSTIVE: ("#bb9af7", "exhaustive"),
}

_DRTULU_THEME = Theme(
    name="drtulu-dark",
    primary="#7dcfff",
    secondary="#bb9af7",
    accent="#e0af68",
    background="#14161d",
    surface="#181b24",
    panel="#1a1d27",
    dark=True,
)


def scan_files_for_at(prefix: str, work_dir: str, limit: int = 10) -> list[str]:
    matches: list[str] = []
    base = os.path.join(work_dir, os.path.dirname(prefix)) if "/" in prefix else work_dir
    name_prefix = os.path.basename(prefix).lower()
    if not os.path.isdir(base):
        return matches
    try:
        for entry in sorted(os.listdir(base)):
            if entry in _SKIP_DIRS or entry.startswith("."):
                continue
            if entry.lower().startswith(name_prefix):
                rel = os.path.join(os.path.dirname(prefix), entry) if "/" in prefix else entry
                if os.path.isdir(os.path.join(base, entry)):
                    rel += "/"
                matches.append(rel.replace("\\", "/"))
                if len(matches) >= limit:
                    break
    except OSError:
        pass
    return matches


def expand_at_refs(text: str, work_dir: str) -> str:
    def _replace(m: re.Match[str]) -> str:
        rel_path = m.group(1)
        full_path = os.path.join(work_dir, rel_path)
        if not os.path.isfile(full_path):
            return m.group(0)
        try:
            with open(full_path, encoding="utf-8", errors="replace") as fh:
                content = fh.read(MAX_AT_REF_BYTES)
            return f"[Referenced File: {rel_path}]\n```\n{content}\n```"
        except OSError:
            return m.group(0)

    return _AT_REF_RE.sub(_replace, text)


# ---------------------------------------------------------------------------
# Interactive Chat Widgets
# ---------------------------------------------------------------------------


class ChatInput(TextArea):
    BINDINGS = [
        Binding("enter", "submit", "Submit", priority=True),
        Binding("shift+enter", "newline", "Newline", priority=True),
        Binding("ctrl+j", "newline", "Newline", priority=True),
        Binding("tab", "complete", "Complete", priority=True),
        Binding("escape", "dismiss_popup", "Dismiss", priority=True),
        Binding("up", "nav_up", "History Up", priority=True),
        Binding("down", "nav_down", "History Down", priority=True),
    ]

    class Submitted(TMessage):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class TabComplete(TMessage):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class AtFileRequest(TMessage):
        def __init__(self, prefix: str) -> None:
            super().__init__()
            self.prefix = prefix

    class SlashMenuUpdate(TMessage):
        def __init__(self, prefix: str | None) -> None:
            super().__init__()
            self.prefix = prefix

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.cursor_blink = False
        self._history: list[str] = []
        self._history_index: int = -1
        self._history_draft: str = ""
        self._history_file: Path | None = None

    def load_history(self, work_dir: str) -> None:
        self._history_file = Path(work_dir) / ".drtulu" / "history"
        if self._history_file.exists():
            try:
                lines = self._history_file.read_text(encoding="utf-8").splitlines()
                self._history = [ln for ln in lines if ln.strip()]
            except OSError:
                pass

    def _persist_entry(self, text: str) -> None:
        if self._history_file is None:
            return
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self._history_file, "a", encoding="utf-8") as fh:
                fh.write(text.replace("\n", " ") + "\n")
        except OSError:
            pass

    def _popup(self) -> CompletionPopup | None:
        try:
            return self.app.query_one(CompletionPopup)
        except Exception:
            return None

    def action_submit(self) -> None:
        popup = self._popup()
        if popup is not None and popup.is_visible:
            selected = popup.get_selected()
            popup.hide()
            if selected:
                self._history.append(selected)
                self._persist_entry(selected)
                self._history_index = -1
                self._history_draft = ""
                self.post_message(self.Submitted(selected))
                self.clear()
                return
        text = self.text.strip()
        if text:
            self._history.append(text)
            self._persist_entry(text)
            self._history_index = -1
            self._history_draft = ""
            self.post_message(self.Submitted(text))
            self.clear()

    def action_newline(self) -> None:
        self.insert("\n")

    def action_complete(self) -> None:
        popup = self._popup()
        if popup is not None and popup.is_visible:
            selected = popup.get_selected()
            if selected:
                popup.hide()
                self.clear()
                self.insert(selected + " ")
            return
        text = self.text.strip()
        if text.startswith("/"):
            self.post_message(self.TabComplete(text))
        else:
            self.insert("  ")

    def action_dismiss_popup(self) -> None:
        popup = self._popup()
        if popup is not None and popup.is_visible:
            popup.hide()
        else:
            # Propagate Esc to cancel running rollout
            if hasattr(self.app, "action_cancel"):
                self.app.action_cancel()

    def action_nav_up(self) -> None:
        popup = self._popup()
        if popup is not None and popup.is_visible:
            popup.move_up()
            return
        if not self._history:
            return
        if self._history_index == -1:
            self._history_draft = self.text
            self._history_index = len(self._history) - 1
        elif self._history_index > 0:
            self._history_index -= 1
        else:
            return
        self.clear()
        self.insert(self._history[self._history_index])

    def action_nav_down(self) -> None:
        popup = self._popup()
        if popup is not None and popup.is_visible:
            popup.move_down()
            return
        if self._history_index == -1:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self.clear()
            self.insert(self._history[self._history_index])
        else:
            self._history_index = -1
            self.clear()
            self.insert(self._history_draft)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        text = self.text
        if text.startswith("/") and self._history_index < 0:
            prefix = text[1:]
            if " " not in prefix and "\n" not in prefix:
                self.post_message(self.SlashMenuUpdate(prefix))
            else:
                self.post_message(self.SlashMenuUpdate(None))
        else:
            self.post_message(self.SlashMenuUpdate(None))

        at_idx = text.rfind("@")
        if at_idx >= 0:
            after = text[at_idx + 1 :]
            if after and " " not in after and "\n" not in after:
                self.post_message(self.AtFileRequest(after))


class ThinkingBlockWidget(Static, can_focus=True):
    """Collapsible chain-of-thought display for Qwen3.5 `reasoning_content`."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._text = ""
        self._collapsed = True
        self._done = False
        self._start = _time.monotonic()
        self._elapsed = 0.0

    def append_thought(self, delta: str) -> None:
        self._text += delta
        self._refresh_view()

    def finish(self) -> None:
        if not self._done:
            self._done = True
            self._elapsed = _time.monotonic() - self._start
            self._refresh_view()

    def toggle(self) -> None:
        self._collapsed = not self._collapsed
        self._refresh_view()

    def _refresh_view(self) -> None:
        if not self._text.strip():
            self.display = False
            return
        self.display = True
        lines = [ln.strip() for ln in self._text.strip().splitlines() if ln.strip()]
        elapsed = self._elapsed if self._done else (_time.monotonic() - self._start)
        if self._collapsed:
            preview = escape(lines[-1][:95] + ("…" if len(lines[-1]) > 95 else "")) if lines else ""
            status = f"Thought for {elapsed:.1f}s" if self._done else f"Thinking ({elapsed:.1f}s)"
            self.update(f"  💭 [bold]{status}[/] [dim](ctrl+t to expand)[/] — {preview}")
        else:
            header = f"  ▼ 💭 [bold]Chain of Thought ({elapsed:.1f}s)[/] [dim](ctrl+t to collapse)[/]"
            body = "\n".join(f"    {escape(ln)}" for ln in self._text.strip().splitlines())
            self.update(f"{header}\n{body}")

    def on_click(self) -> None:
        self.toggle()


def _tool_title(tool_name: str, arguments: dict[str, Any]) -> str:
    if tool_name == "search":
        q = str(arguments.get("query") or "")
        short = q[:68] + "…" if len(q) > 68 else q
        return f'Search: "{short}"'
    if tool_name == "webterminal":
        cmd = str(arguments.get("command") or "")
        short = cmd[:76] + "…" if len(cmd) > 76 else cmd
        return f"WebTerminal: {short}"
    return tool_name


def _format_tool_detail(
    tool_name: str, arguments: dict[str, Any], output: str, spilled: bool = False
) -> str:
    parts: list[str] = []
    if spilled:
        parts.append("    [yellow]⚡ Large output persisted to disk (Layer-1 spill)[/]")

    if tool_name == "webterminal":
        parts.append(f"    [dim]$ {escape(str(arguments.get('command', '')))}[/]")
        try:
            data = json.loads(output)
            if isinstance(data, dict):
                stdout = str(data.get("stdout") or "")
                stderr = str(data.get("stderr") or "")
                trunc = bool(data.get("truncated"))
                if stderr:
                    parts.append(f"    [red]STDERR: {escape(stderr[:300])}[/]")
                elif data.get("success") and not stdout.strip():
                    parts.append("    [dim]Page fetched; the filter returned no excerpt.[/]")
                out_lines = stdout.splitlines()
                for ln in out_lines[:MAX_TRUNCATED_LINES]:
                    parts.append(f"    {escape(ln)}")
                if len(out_lines) > MAX_TRUNCATED_LINES:
                    parts.append(
                        f"    [dim]… ({len(out_lines) - MAX_TRUNCATED_LINES} more lines)[/]"
                    )
                if trunc:
                    parts.append(
                        f"    [yellow]… (truncated {data.get('truncated_characters', 0):,} chars at terminal limit)[/]"
                    )
                return "\n".join(parts)
        except json.JSONDecodeError:
            pass

    lines = output.splitlines()
    for ln in lines[:MAX_TRUNCATED_LINES]:
        parts.append(f"    {escape(ln)}")
    if len(lines) > MAX_TRUNCATED_LINES:
        parts.append(f"    [dim]… ({len(lines) - MAX_TRUNCATED_LINES} more lines)[/]")
    return "\n".join(parts)


class ToolCallBlock(Static, can_focus=True):
    def __init__(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.tool_name = tool_name
        self._arguments = arguments
        self._title = escape(_tool_title(tool_name, arguments))
        self._full_output = ""
        self._is_error = False
        self._elapsed = 0.0
        self._spilled = False
        self._collapsed = True
        self._loading = True
        self._render_loading()

    def _render_loading(self) -> None:
        self.update(f"  ● {self._title} …")
        self.add_class("tool-block-loading")

    def set_result(
        self, output: str, is_error: bool, elapsed: float, spilled: bool = False
    ) -> None:
        self._full_output = output
        self._is_error = is_error
        self._elapsed = elapsed
        self._spilled = spilled
        self._loading = False
        self.remove_class("tool-block-loading")
        if is_error:
            self.add_class("tool-block-error")
        self._render_state()

    def toggle(self) -> None:
        if self._loading:
            return
        self._collapsed = not self._collapsed
        self._render_state()

    def _render_state(self) -> None:
        icon = "✗" if self._is_error else "✓"
        spill_badge = " [yellow][spilled][/]" if self._spilled else ""
        header = f"  {icon} {self._title} [dim]({self._elapsed:.2f}s)[/]{spill_badge}"
        if self._collapsed:
            self.update(header + "  [dim](ctrl+o)[/]")
        else:
            detail = _format_tool_detail(
                self.tool_name, self._arguments, self._full_output, self._spilled
            )
            self.update(f"{header}\n{detail}")

    def on_click(self) -> None:
        self.toggle()


class ToolGroupSummary(Static, can_focus=True):
    def __init__(self, count: int, total_elapsed: float, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._count = count
        self._total = total_elapsed
        self._expanded = False
        self._refresh_display()

    def _refresh_display(self) -> None:
        if self._expanded:
            self.update(f"  ▼ Research step ({self._count} tool calls · {self._total:.1f}s)")
        else:
            self.update(
                f"  ● Research step ({self._count} tool calls · {self._total:.1f}s)  [dim](ctrl+o to expand)[/]"
            )

    def toggle(self) -> None:
        self._expanded = not self._expanded
        self._refresh_display()

    def on_click(self) -> None:
        self.toggle()


class SubAgentBlock(Static, can_focus=True):
    def __init__(self, description: str, query: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._label = escape((description or query)[:65])
        self._done = False
        self._is_error = False
        self._elapsed = 0.0
        self._collapsed = True
        self._preview = ""
        self.update(f"  🤖 SubResearch({self._label})\n     [dim]Running isolated DR-Tulu2 rollout…[/]")

    def set_result(self, output: str, is_error: bool, elapsed: float, spilled: bool = False) -> None:
        self._done = True
        self._is_error = is_error
        self._elapsed = elapsed
        self._preview = output[:500]
        self._render_done()

    def toggle(self) -> None:
        if not self._done:
            return
        self._collapsed = not self._collapsed
        self._render_done()

    def _render_done(self) -> None:
        icon = "✗" if self._is_error else "✓"
        if self._collapsed:
            self.update(
                f"  🤖 SubResearch({self._label})\n"
                f"     ⎿ {icon} Done ({self._elapsed:.1f}s)  [dim](ctrl+o to expand)[/]"
            )
        else:
            lines = "\n".join(f"     {escape(ln)}" for ln in self._preview.splitlines()[:14])
            self.update(
                f"  🤖 SubResearch({self._label})\n"
                f"     ⎿ {icon} Done ({self._elapsed:.1f}s)\n{lines}"
            )

    def on_click(self) -> None:
        self.toggle()


class CompactBanner(Static):
    """Visual marker in chat stream when Layer-2 context compression triggers."""

    def __init__(self, notification: CompactNotification, **kwargs: Any) -> None:
        saved = max(0, notification.before_tokens - notification.after_tokens)
        pct = int(saved / notification.before_tokens * 100) if notification.before_tokens else 0
        text = (
            f"⚡ Context Compacted: {notification.before_tokens:,} → {notification.after_tokens:,} tokens "
            f"(-{pct}%) · {notification.preserved_sources} sources preserved in recovery ledger"
        )
        super().__init__(escape(text), **kwargs)


# ---------------------------------------------------------------------------
# Main Application: DRTuluApp
# ---------------------------------------------------------------------------


class DRTuluApp(App):
    CSS_PATH = "styles.tcss"
    TITLE = PROJECT_NAME
    INLINE_PADDING = 0
    BINDINGS = [
        Binding("ctrl+c", "quit_app", "Quit", priority=True),
        Binding("escape", "cancel", "Cancel", priority=True),
        Binding("shift+tab", "cycle_mode", "Cycle Mode", priority=True),
        Binding("ctrl+o", "toggle_tool_blocks", "Toggle Tools", priority=True),
        Binding("ctrl+t", "toggle_thinking_blocks", "Toggle Thinking", priority=True),
        Binding("ctrl+b", "toggle_inspector", "Toggle Inspector", priority=True),
    ]

    def __init__(
        self,
        config: AppConfig | None = None,
        work_dir: str | None = None,
        client_factory: Callable[[], LLMClient] | None = None,
        driver_class: type | None = None,
        probe_endpoints_on_mount: bool = True,
    ) -> None:
        super().__init__(driver_class=driver_class)
        self.work_dir = work_dir or os.getcwd()
        self.app_config = config or load_config(work_dir=self.work_dir)
        self._client_factory = client_factory
        self._probe_on_mount = probe_endpoints_on_mount
        self._stop_request_path = Path(self.work_dir, ".drtulu", "stop.request")
        self._stop_request_stamp = self._read_stop_request_stamp()

        self.conversation = ConversationManager()
        self.asset_store = WebAssetStore()
        self.agent: ResearchAgent | None = None
        self.subagent_runner: SubagentRunner | None = None
        self.session_manager = SessionManager(self.work_dir)
        self.session: Session | None = None
        self.endpoint_health: EndpointHealth | None = None
        self.vllm_launcher = VLLMLauncher(
            self.app_config.primary_provider,
            self.app_config.vllm_autostart,
            work_dir=self.work_dir,
        )
        self._vllm_boot_text: str = ""

        self.command_registry = CommandRegistry()
        register_all_commands(self.command_registry)

        self._streaming = False
        self._agent_task: asyncio.Task[None] | None = None
        self._bg_poll_task: asyncio.Task[None] | None = None
        self._spinner_timer: Any = None
        self._spinner_label: Static | None = None
        self._spinner_idx = 0
        self._thinking_verb = "Researching"
        self._thinking_start = 0.0

    @staticmethod
    def _make_banner(
        model: str,
        work_dir: str,
        health: EndpointHealth | None = None,
        vllm_boot_text: str = "",
    ) -> RichText:
        t = RichText()
        t.append(f" ◈ {PROJECT_NAME} ", style="bold #7dcfff")
        t.append(f"v{__version__}   ", style="#9aa5ce")
        if health is not None:
            if health.model_ok:
                t.append("● vLLM :8000 ", style="bold #9ece6a")
            elif vllm_boot_text:
                t.append(f"◔ vLLM :8000 ({vllm_boot_text}) ", style="bold #e0af68")
            else:
                t.append("○ vLLM :8000 ", style="#f7768e")
            if health.zhipu_mcp_enabled:
                if health.tools_ok:
                    t.append("  ● Zhipu Search+Reader MCP\n", style="bold #9ece6a")
                else:
                    t.append("  ✗ Zhipu MCP Error\n", style="#f7768e")
            elif health.tools_ok:
                t.append(f"  ● Tools :1214 ({health.documents_count:,} docs)\n", style="bold #9ece6a")
            else:
                t.append("  ◐ Tools (Local Fallback)\n", style="#e0af68")
        elif vllm_boot_text:
            t.append(f"◔ vLLM :8000 ({vllm_boot_text})\n", style="bold #e0af68")
        else:
            t.append("\n")
        t.append(f"   Model: {model}   ", style="#6b7394")
        t.append(f"Workspace: {work_dir}\n", style="#6b7394")
        t.append(
            "   Type a research question, `/help` for commands, `/compact` to compress, `/subagent` to delegate",
            style="dim #6b7394",
        )
        return t

    def compose(self) -> ComposeResult:
        provider = self.app_config.primary_provider
        yield Static(self._make_banner(provider.model, self.work_dir), id="title-bar")
        with Horizontal(id="workspace-row"):
            yield VerticalScroll(id="chat-area")
            with VerticalScroll(id="inspector-panel"):
                yield Static("", id="inspector-content")
        with Vertical(id="input-area"):
            yield ChatInput(id="chat-input")
            with Horizontal(id="status-bar"):
                yield Static("", id="mode-label")
                yield Static("", id="metrics-label")
                yield Static("", id="model-label")
            yield CompletionPopup()

    def on_mount(self) -> None:
        self.register_theme(_DRTULU_THEME)
        self.theme = "drtulu-dark"
        self._initialize_agent()

        chat_input = self.query_one("#chat-input", ChatInput)
        chat_input.placeholder = "Ask a research question or type /help…"
        chat_input.load_history(self.work_dir)
        chat_input.focus()

        self.refresh_ui_panels()
        self.set_interval(0.5, self._poll_stop_request)
        if self._probe_on_mount:
            self.run_worker(self._probe_health(), exclusive=False)
            self.set_interval(5.0, self._periodic_vllm_check)
        self._bg_poll_task = asyncio.create_task(self._poll_background_tasks())

    def _read_stop_request_stamp(self) -> int | None:
        try:
            return self._stop_request_path.stat().st_mtime_ns
        except OSError:
            return None

    def _stop_requested(self) -> bool:
        stamp = self._read_stop_request_stamp()
        return stamp is not None and stamp != self._stop_request_stamp

    def _poll_stop_request(self) -> None:
        if self._stop_requested():
            self.action_quit_app()

    def _initialize_agent(self) -> None:
        provider = self.app_config.primary_provider
        client = (
            self._client_factory()
            if self._client_factory is not None
            else create_client(provider)
        )

        self.session_manager.cleanup()
        self.session = self.session_manager.create()

        registry = create_research_registry(
            self.app_config.tools,
            asset_store=self.asset_store,
            work_dir=self.work_dir,
            mode=self.app_config.research_mode,
        )

        self.agent = ResearchAgent(
            client=client,
            registry=registry,
            asset_store=self.asset_store,
            protocol=provider.protocol,
            work_dir=self.work_dir,
            context_window=provider.get_context_window(),
            mode=self.app_config.research_mode,
            tools_config=self.app_config.tools,
            compact_config=self.app_config.compact,
        )
        self.agent.session_id = self.session.session_id

        self.subagent_runner = SubagentRunner(
            config=self.app_config,
            work_dir=self.work_dir,
            client_factory=self._client_factory,
        )
        # Register root agent in trace tree & enable internal SubResearch delegation tool
        self.subagent_runner.trace_manager.create(
            agent_type="drtulu-lead",
            agent_id=self.agent.agent_id,
            trace_id=self.agent.agent_id,
            query="Interactive TUI Session",
        )
        self.agent.trace_id = self.agent.agent_id
        registry.register(SubResearchTool(self.subagent_runner, self.agent))

    def _refresh_banner(self) -> None:
        try:
            self.query_one("#title-bar", Static).update(
                self._make_banner(
                    self.app_config.primary_provider.model,
                    self.work_dir,
                    self.endpoint_health,
                    self._vllm_boot_text,
                )
            )
        except Exception:
            pass

    async def _probe_health(self, *, allow_autostart: bool = True) -> None:
        try:
            self.endpoint_health = await check_endpoints_health(
                self.app_config.primary_provider, self.app_config.tools
            )
            self._refresh_banner()
            if (
                allow_autostart
                and not self.endpoint_health.model_ok
                and self.app_config.vllm_autostart.enabled
                and self.vllm_launcher.is_local_endpoint
            ):
                await self._autostart_vllm_flow()
        except Exception:
            pass

    async def _autostart_vllm_flow(self) -> None:
        if self._stop_requested():
            return
        self._vllm_boot_text = "auto-starting WSL vLLM…"
        self._refresh_banner()
        self.add_system_message(
            "⏳ 检测到本地 vLLM (:8000) 未运行，正在后台自动拉起 WSL `drtulu2` 模型服务（权重加载约 2-3 分钟，输入 `/vllm logs` 可查看加载进度）…"
        )
        start_st = await self.vllm_launcher.trigger_start()
        if start_st.state == "online":
            self._vllm_boot_text = ""
            if self.endpoint_health:
                self.endpoint_health.model_ok = True
                self.endpoint_health.model_detail = start_st.detail
            self._refresh_banner()
            return
        if start_st.state == "failed":
            self._vllm_boot_text = ""
            self._refresh_banner()
            self._show_error(f"vLLM 自动拉起失败: {start_st.detail}")
            return

        def _on_prog(st: VLLMStartStatus) -> None:
            if st.state == "online":
                self._vllm_boot_text = ""
                if self.endpoint_health:
                    self.endpoint_health.model_ok = True
                    self.endpoint_health.model_detail = st.detail
            else:
                self._vllm_boot_text = st.detail
            self._refresh_banner()

        final_st = await self.vllm_launcher.wait_until_ready(
            poll_interval_s=3.0, on_progress=_on_prog
        )
        if final_st.state == "online":
            self._vllm_boot_text = ""
            if self.endpoint_health:
                self.endpoint_health.model_ok = True
                self.endpoint_health.model_detail = final_st.detail
            self._refresh_banner()
            self.add_system_message(
                f"✓ vLLM :8000 已自动就绪（{final_st.detail}，耗时 {final_st.elapsed_s:.0f}s），现在可以直接提问！"
            )
        else:
            self._vllm_boot_text = ""
            self._refresh_banner()
            self._show_error(
                f"vLLM 仍在后台加载中（{final_st.detail}）。容器未中断，面板会每 5 秒自动检测并在就绪后翻绿。"
            )

    def _periodic_vllm_check(self) -> None:
        if self.vllm_launcher.is_starting:
            return
        if self.endpoint_health is not None and self.endpoint_health.model_ok:
            return
        self.run_worker(self._check_vllm_reconnect(), exclusive=False)

    async def _check_vllm_reconnect(self) -> None:
        ok, detail = await self.vllm_launcher.is_online(timeout=2.0)
        if ok:
            self._vllm_boot_text = ""
            if self.endpoint_health is None:
                self.endpoint_health = await check_endpoints_health(
                    self.app_config.primary_provider, self.app_config.tools
                )
            else:
                self.endpoint_health.model_ok = True
                self.endpoint_health.model_detail = detail
            self._refresh_banner()
            self.add_system_message(f"✓ vLLM :8000 已自动重连就绪（{detail}），现在可以直接提问！")

    async def _poll_background_tasks(self) -> None:
        while True:
            await asyncio.sleep(0.8)
            if self.subagent_runner is None:
                continue
            completed = self.subagent_runner.task_manager.poll_completed()
            if completed:
                for bg in completed:
                    note = format_task_notification(bg)
                    self.conversation.add_system_reminder(note)
                    self.add_system_message(
                        f"🔔 Background subagent `{bg.id}` ({bg.status} in {bg.elapsed_s:.1f}s):\n"
                        f"{bg.result_text[:600]}"
                    )
                self.refresh_ui_panels()

    # -----------------------------------------------------------------
    # UIController Implementation & Inspector Rendering
    # -----------------------------------------------------------------

    def add_system_message(self, text: str) -> None:
        chat = self.query_one("#chat-area", VerticalScroll)
        msg = Static(escape(text), classes="system-message")
        chat.mount(msg)
        self.call_after_refresh(chat.scroll_end, animate=False)

    def _show_error(self, text: str) -> None:
        chat = self.query_one("#chat-area", VerticalScroll)
        msg = Static(f"✗ {escape(text)}", classes="error-message")
        chat.mount(msg)
        self.call_after_refresh(chat.scroll_end, animate=False)

    def send_user_message(self, text: str) -> None:
        if self._streaming or self.agent is None:
            return
        self._agent_task = asyncio.create_task(self._send_message(text))

    def toggle_inspector(self) -> bool:
        panel = self.query_one("#inspector-panel", VerticalScroll)
        panel.display = not panel.display
        if panel.display:
            self.refresh_ui_panels()
        return bool(panel.display)

    def clear_chat_ui(self) -> None:
        chat = self.query_one("#chat-area", VerticalScroll)
        chat.remove_children()

    def refresh_ui_panels(self) -> None:
        self._update_status_bar()
        self._update_inspector_panel()

    def _update_status_bar(self) -> None:
        if self.agent is None:
            return
        color, label = _MODE_BADGE_STYLES.get(self.agent.mode, ("#7dcfff", "standard"))
        self.query_one("#mode-label", Static).update(f"[bold {color}]◆ {label}[/]")

        curr = self.conversation.current_tokens()
        win = self.agent.context_window
        pct = int(curr / win * 100) if win else 0
        src_cnt = len(self.asset_store.list_sources())
        comp_cnt = self.agent.recovery_state.compaction_count
        self.query_one("#metrics-label", Static).update(
            f"Ctx: {curr:,}/{win // 1024}K ({pct}%)  ·  "
            f"Tools: {self.agent.tool_calls_executed}/{self.agent.effective_max_tool_calls}  ·  "
            f"Sources: {src_cnt}  ·  Compacts: {comp_cnt}"
        )
        p = self.app_config.primary_provider
        self.query_one("#model-label", Static).update(f"{p.model} @ {p.base_url}")

    def _update_inspector_panel(self) -> None:
        if self.agent is None:
            return
        panel = self.query_one("#inspector-content", Static)
        win = self.agent.context_window
        curr = self.conversation.current_tokens()
        ratio = min(1.0, curr / win) if win else 0.0
        bar_width = 18
        filled = int(round(ratio * bar_width))
        bar_color = "#f7768e" if ratio > 0.82 else ("#e0af68" if ratio > 0.6 else "#7dcfff")
        bar = f"[{bar_color}]{'█' * filled}[/][dim]{'░' * (bar_width - filled)}[/]"

        soft = compute_compact_threshold(win, self.agent.compact_config, manual=False)
        rec = self.agent.recovery_state
        sources = self.asset_store.list_sources()
        inspected_cnt = sum(1 for s in sources if s.inspected)

        lines: list[str] = [
            "[bold #7dcfff]◈ CONTEXT & COMPRESSION[/]",
            f"  {bar} {ratio * 100:4.1f}%",
            f"  Tokens   : {curr:,} / {win:,}",
            f"  Auto-Cmp : @ {soft:,} tok",
            f"  L1 Spill : {rec.spilled_tool_results} persisted",
            f"  L2 Cmpct : {rec.compaction_count} summaries",
            "",
            "[bold #bb9af7]◈ RESEARCH BUDGET[/]",
            f"  Mode     : {self.agent.mode.value}",
            f"  Calls    : {self.agent.tool_calls_executed} / {self.agent.effective_max_tool_calls}",
            f"  Searches : {self.asset_store.search_calls}",
            f"  Browses  : {self.asset_store.webterminal_calls}",
            f"  Failures : {self.asset_store.tool_failures} search/browse",
        ]
        coverage = self.agent.candidate_coverage
        if coverage is not None and self.agent.mode == ResearchMode.EXHAUSTIVE:
            lines.extend([
                f"  Read all : {coverage.attempted}/{coverage.candidates} attempted",
                f"  Excerpts : {coverage.with_excerpts} · {coverage.attempted - coverage.with_excerpts} unreadable",
            ])
        lines.extend([
            "",
            f"[bold #9ece6a]◈ SOURCES ({inspected_cnt}/{len(sources)} with excerpts)[/]",
            f"  Cached pages: {self.asset_store.cached_page_count}",
        ])
        if not sources:
            lines.append("  [dim](none yet)[/]")
        else:
            for s in sources[:8]:
                mark = "[#9ece6a]✓[/]" if s.inspected else "[dim]○[/]"
                short_u = s.url.replace("https://", "").replace("http://", "")
                if len(short_u) > 27:
                    short_u = short_u[:26] + "…"
                lines.append(f"  {mark} {escape(short_u)}")
            if len(sources) > 8:
                lines.append(f"  [dim]… +{len(sources) - 8} more (/sources)[/]")

        if self.subagent_runner is not None:
            tasks = self.subagent_runner.task_manager.list_tasks()
            lines.extend(["", f"[bold #e0af68]◈ SUBAGENTS ({len(tasks)})[/]"])
            if not tasks:
                lines.append("  [dim](idle — try /subagent)[/]")
            else:
                for t in tasks[-5:]:
                    t_icon = {"completed": "✓", "running": "●", "failed": "✗"}.get(t.status, "○")
                    lines.append(
                        f"  {t_icon} {escape(t.id)} {t.status} ({t.progress.tool_call_count}t)"
                    )

        panel.update("\n".join(lines))

    # -----------------------------------------------------------------
    # Actions & Keybindings
    # -----------------------------------------------------------------

    def action_quit_app(self) -> None:
        if self._agent_task is not None:
            self._agent_task.cancel()
        if self._bg_poll_task is not None:
            self._bg_poll_task.cancel()
        self.vllm_launcher.close()
        if self.session:
            self.session.close()
        self.exit()

    def action_cycle_mode(self) -> None:
        if self.agent is None or self._streaming:
            return
        idx = _MODE_CYCLE.index(self.agent.mode)
        next_mode = _MODE_CYCLE[(idx + 1) % len(_MODE_CYCLE)]
        self.agent.set_mode(next_mode)
        self.refresh_ui_panels()

    def action_toggle_inspector(self) -> None:
        self.toggle_inspector()

    def action_toggle_tool_blocks(self) -> None:
        for blk in self.query(ToolCallBlock):
            blk.toggle()
        for grp in self.query(ToolGroupSummary):
            grp.toggle()
            if grp.parent:
                for ch in grp.parent.children:
                    if isinstance(ch, ToolCallBlock):
                        ch.display = grp._expanded
        for sub in self.query(SubAgentBlock):
            sub.toggle()

    def action_toggle_thinking_blocks(self) -> None:
        for tb in self.query(ThinkingBlockWidget):
            tb.toggle()

    def action_cancel(self) -> None:
        popup = self.query_one(CompletionPopup)
        if popup.is_visible:
            popup.hide()
            self.query_one("#chat-input", ChatInput).focus()
            return
        if self._agent_task and not self._agent_task.done():
            self._agent_task.cancel()

    # -----------------------------------------------------------------
    # Slash Commands & Input Events
    # -----------------------------------------------------------------

    def _set_session(self, session: Session) -> None:
        self.session = session
        if self.agent:
            self.agent.session_id = session.session_id

    def _set_conversation(self, conv: ConversationManager) -> None:
        self.conversation = conv

    async def _render_restored_messages(self, messages: list[Message]) -> None:
        chat = self.query_one("#chat-area", VerticalScroll)
        for m in messages:
            if m.role == "user" and m.content and not m.tool_results:
                row = Vertical(classes="user-row")
                await chat.mount(row)
                rt = RichText()
                rt.append("❯ ", style="bold #7dcfff")
                rt.append(m.content[:600] + ("…" if len(m.content) > 600 else ""))
                await row.mount(Static(rt, classes="message user-message"))
            elif m.role == "assistant" and m.content:
                row = Vertical(classes="ai-row")
                await chat.mount(row)
                await row.mount(Markdown(m.display_content, classes="message ai-message"))

    def _flush_session(self) -> None:
        if not self.session:
            return
        for msg in self.conversation.history:
            if msg.persisted:
                continue
            self.session.append(msg)
            msg.persisted = True

    async def _dispatch_input(self, text: str) -> None:
        name, args, is_cmd = parse_command(text)
        if not is_cmd:
            if self._streaming or self.agent is None:
                return
            self._agent_task = asyncio.create_task(self._send_message(text))
            return

        if name == "":
            name = "help"

        cmd = self.command_registry.find(name)
        if cmd is None:
            self.add_system_message(f"Unknown command `/{name}`. Type `/help` for available commands.")
            return

        ctx = CommandContext(
            args=args,
            agent=self.agent,
            conversation=self.conversation,
            session=self.session,
            session_manager=self.session_manager,
            subagent_runner=self.subagent_runner,
            ui=self,
            extra={
                "registry": self.command_registry,
                "app_config": self.app_config,
                "vllm_launcher": self.vllm_launcher,
                "trigger_vllm_autostart": lambda: self.run_worker(self._autostart_vllm_flow(), exclusive=False),
                "refresh_health": lambda: self.run_worker(self._probe_health(allow_autostart=False), exclusive=False),
                "report_dir": Path(self.work_dir) / "reports",
                "research_active": self._streaming,
                "set_session": self._set_session,
                "set_conversation": self._set_conversation,
                "render_restored": self._render_restored_messages,
            },
        )
        try:
            await cmd.handler(ctx)
        except Exception as exc:
            self._show_error(f"Command `/{name}` failed: {exc}")

    async def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        text = event.text.strip()
        if self._streaming and not text.startswith("/"):
            if self._agent_task and not self._agent_task.done():
                self._agent_task.cancel()
                try:
                    await self._agent_task
                except (asyncio.CancelledError, Exception):
                    pass
            self._finish_streaming()
            self.add_system_message("(previous rollout interrupted)")
        await self._dispatch_input(text)

    def on_chat_input_tab_complete(self, event: ChatInput.TabComplete) -> None:
        matches = complete_command(self.command_registry, event.text)
        if not matches:
            return
        popup = self.query_one(CompletionPopup)
        if len(matches) == 1:
            inp = self.query_one("#chat-input", ChatInput)
            inp.clear()
            inp.insert(matches[0][1] + " ")
        else:
            popup.show_pairs(matches)

    def on_chat_input_slash_menu_update(self, event: ChatInput.SlashMenuUpdate) -> None:
        popup = self.query_one(CompletionPopup)
        if event.prefix is None:
            popup.hide()
            return
        matches = complete_command(self.command_registry, event.prefix)
        if matches:
            popup.show_pairs(matches)
        else:
            popup.hide()

    def on_chat_input_at_file_request(self, event: ChatInput.AtFileRequest) -> None:
        matches = scan_files_for_at(event.prefix, self.work_dir)
        if matches:
            self.query_one(CompletionPopup).show([f"@{m}" for m in matches])

    def on_completion_popup_selected(self, event: CompletionPopup.Selected) -> None:
        inp = self.query_one("#chat-input", ChatInput)
        val = event.value
        if val.startswith("@"):
            at_idx = inp.text.rfind("@")
            if at_idx >= 0:
                inp.clear()
                inp.insert(inp.text[:at_idx] + val + " ")
                inp.focus()
                return
        inp.clear()
        inp.insert(val + " ")
        inp.focus()

    # -----------------------------------------------------------------
    # Streaming Agent Execution Loop in TUI
    # -----------------------------------------------------------------

    def _start_spinner(self) -> None:
        def _tick() -> None:
            if not self._streaming or self._spinner_label is None:
                return
            self._spinner_idx = (self._spinner_idx + 1) % len(SPINNER_FRAMES)
            elapsed = _time.monotonic() - self._thinking_start
            frame = SPINNER_FRAMES[self._spinner_idx]
            self._spinner_label.update(
                f"  {frame} {self._thinking_verb}… ({elapsed:.1f}s)  [dim]Esc to cancel[/]"
            )

        self._spinner_timer = self.set_interval(0.1, _tick)

    def _finish_streaming(self) -> None:
        self._streaming = False
        if self._spinner_timer is not None:
            self._spinner_timer.stop()
            self._spinner_timer = None
        if self._spinner_label is not None:
            try:
                self._spinner_label.remove()
            except Exception:
                pass
            self._spinner_label = None
        self.refresh_ui_panels()

    async def _send_message(self, raw_text: str) -> None:
        assert self.agent is not None
        if self.vllm_launcher.is_starting:
            self.add_system_message(
                f"⏳ vLLM 正在后台加载权重（{self._vllm_boot_text or 'starting…'}），"
                "等待顶部变为绿点 `● vLLM :8000` 后再发送，或输入 `/vllm logs` 查看日志。"
            )
            return
        self._streaming = True
        self.agent.reset_rollout_counters()

        chat = self.query_one("#chat-area", VerticalScroll)
        inp = self.query_one("#chat-input", ChatInput)

        text = expand_at_refs(raw_text, self.work_dir) if "@" in raw_text else raw_text

        user_row = Vertical(classes="user-row")
        await chat.mount(user_row)
        u_rich = RichText()
        u_rich.append("❯ ", style="bold #7dcfff")
        u_rich.append(raw_text, style="bold #eceff4")
        await user_row.mount(Static(u_rich, classes="message user-message"))

        self.conversation.add_user_message(text)
        if self.session:
            self.conversation.history[-1].persisted = True
            self.session.append(Message(role="user", content=text))

        ai_row = Vertical(classes="ai-row")
        await chat.mount(ai_row)
        thinking_widget = ThinkingBlockWidget(classes="thinking-block")
        thinking_widget.display = False
        await ai_row.mount(thinking_widget)
        streaming_label: Static | None = Static("", classes="message ai-message")
        await ai_row.mount(streaming_label)

        self._thinking_start = _time.monotonic()
        self._thinking_verb = random.choice(RESEARCH_VERBS)
        self._spinner_idx = 0
        self._spinner_label = Static(
            f"  {SPINNER_FRAMES[0]} {self._thinking_verb}…",
            id="spinner-live",
        )
        await chat.mount(self._spinner_label)
        self._start_spinner()
        self.call_after_refresh(chat.scroll_end, animate=False)

        accumulated_text = ""
        tool_blocks: dict[str, ToolCallBlock | SubAgentBlock] = {}

        try:
            async for event in self.agent.run(self.conversation):
                if isinstance(event, ThinkingText):
                    thinking_widget.append_thought(event.text)
                    self.call_after_refresh(chat.scroll_end, animate=False)

                elif isinstance(event, StreamText):
                    thinking_widget.finish()
                    accumulated_text += event.text
                    if streaming_label is not None:
                        rt = RichText()
                        rt.append("◈ ", style="bold #7dcfff")
                        rt.append(accumulated_text)
                        streaming_label.update(rt)
                    self.call_after_refresh(chat.scroll_end, animate=False)

                elif isinstance(event, ToolUseEvent):
                    thinking_widget.finish()
                    if accumulated_text and streaming_label is not None:
                        await streaming_label.remove()
                        await ai_row.mount(Markdown(accumulated_text, classes="message ai-message"))
                        streaming_label = None
                        accumulated_text = ""
                    elif streaming_label is not None:
                        await streaming_label.remove()
                        streaming_label = None

                    if event.tool_name == "SubResearch":
                        blk: ToolCallBlock | SubAgentBlock = SubAgentBlock(
                            str(event.arguments.get("description") or ""),
                            str(event.arguments.get("query") or ""),
                            classes="subagent-block",
                        )
                    else:
                        blk = ToolCallBlock(
                            event.tool_name, event.arguments, classes="tool-block"
                        )
                    await ai_row.mount(blk)
                    tool_blocks[event.tool_id] = blk
                    self.refresh_ui_panels()
                    self.call_after_refresh(chat.scroll_end, animate=False)

                elif isinstance(event, ToolResultEvent):
                    blk_item = tool_blocks.get(event.tool_id)
                    if blk_item is not None:
                        blk_item.set_result(
                            event.output, event.is_error, event.elapsed, event.spilled
                        )
                    self.refresh_ui_panels()
                    self.call_after_refresh(chat.scroll_end, animate=False)

                elif isinstance(event, CompactNotification):
                    await ai_row.mount(CompactBanner(event, classes="compact-banner"))
                    if self.session and event.boundary is not None:
                        self.session.append_record(
                            make_compact_boundary(event.boundary.summary, event.boundary.keep)
                        )
                        for m in self.conversation.history:
                            m.persisted = True
                    self.refresh_ui_panels()

                elif isinstance(event, BudgetWarningEvent):
                    self.add_system_message(f"⚠ {event.message}")

                elif isinstance(event, RetryEvent):
                    self.add_system_message(f"↻ Retrying: {event.reason}")

                elif isinstance(event, UsageEvent):
                    self.refresh_ui_panels()

                elif isinstance(event, TurnComplete):
                    self._flush_session()
                    regular_blocks = [
                        b for b in tool_blocks.values()
                        if isinstance(b, ToolCallBlock) and not b._loading
                    ]
                    if len(regular_blocks) >= 3:
                        tot_t = sum(b._elapsed for b in regular_blocks)
                        grp = ToolGroupSummary(len(regular_blocks), tot_t, classes="tool-block")
                        for b in regular_blocks:
                            b.display = False
                        await ai_row.mount(grp)

                    tool_blocks.clear()
                    ai_row = Vertical(classes="ai-row")
                    await chat.mount(ai_row)
                    thinking_widget = ThinkingBlockWidget(classes="thinking-block")
                    thinking_widget.display = False
                    await ai_row.mount(thinking_widget)
                    streaming_label = Static("", classes="message ai-message")
                    await ai_row.mount(streaming_label)
                    accumulated_text = ""

                    # Keep spinner docked at the very bottom of chat stream
                    if self._spinner_label is not None:
                        await self._spinner_label.remove()
                        self._spinner_label = Static(
                            f"  {SPINNER_FRAMES[self._spinner_idx]} {self._thinking_verb}…",
                            id="spinner-live",
                        )
                        await chat.mount(self._spinner_label)

                elif isinstance(event, ErrorEvent):
                    if accumulated_text and streaming_label is not None:
                        await streaming_label.remove()
                        await ai_row.mount(Markdown(accumulated_text, classes="message ai-message"))
                        streaming_label = None
                        accumulated_text = ""
                    self._show_error(event.message)

                elif isinstance(event, LoopComplete):
                    thinking_widget.finish()
                    if streaming_label is not None:
                        await streaming_label.remove()
                        streaming_label = None
                    if event.report.strip():
                        await ai_row.mount(Markdown(event.report, classes="message ai-message"))
                    accumulated_text = ""

                    total_s = _time.monotonic() - self._thinking_start
                    src_total = len(self.asset_store.list_sources())
                    await ai_row.mount(
                        Static(
                            f"✻ Completed in {total_s:.1f}s · {event.total_turns} turns · "
                            f"{event.tool_calls_used} tool calls · {src_total} sources",
                            classes="thinking-done",
                        )
                    )
                    self._flush_session()
                    if self.session:
                        self.session.meta.total_tokens = (
                            self.agent.total_input_tokens + self.agent.total_output_tokens
                        )

            self.call_after_refresh(chat.scroll_end, animate=False)

        except asyncio.CancelledError:
            if accumulated_text and streaming_label is not None:
                await streaming_label.remove()
                await ai_row.mount(
                    Markdown(accumulated_text + "\n\n*[cancelled]*", classes="message ai-message")
                )
            self.add_system_message("Rollout cancelled.")
        except LLMError as exc:
            self._show_error(str(exc))
        finally:
            self._finish_streaming()
            inp.focus()
