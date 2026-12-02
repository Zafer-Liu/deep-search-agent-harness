"""Built-in slash command handlers for the DR-Tulu2 Interactive Research TUI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from drtulu_agent.agent import CompactNotification, ErrorEvent
from drtulu_agent.branding import PROJECT_NAME
from drtulu_agent.client import check_endpoints_health
from drtulu_agent.commands.registry import Command, CommandContext, CommandRegistry
from drtulu_agent.config import ResearchMode
from drtulu_agent.context import compute_compact_threshold
from drtulu_agent.conversation import ConversationManager, estimate_tokens
from drtulu_agent.memory.session import make_compact_boundary
from drtulu_agent.subagent.runner import ResearchRequest


async def handle_help(ctx: CommandContext) -> None:
    reg: CommandRegistry | None = ctx.extra.get("registry")
    lines = [
        f"{PROJECT_NAME} — Commands & Shortcuts",
        "──────────────────────────────────────────────────────────",
    ]
    if reg:
        for cmd in reg.list_commands():
            aliases = ", ".join(f"/{a}" for a in cmd.aliases)
            head = f"/{cmd.name}" + (f" ({aliases})" if aliases else "")
            lines.append(f"  {head:<24} {cmd.description}")
    lines.extend([
        "",
        "Keyboard Shortcuts:",
        "  Enter          Submit query / command",
        "  Shift+Enter    Insert newline (or Ctrl+J)",
        "  Shift+Tab      Cycle research mode (standard / doc_id / fast / exhaustive)",
        "  Ctrl+O         Expand / collapse all tool call & subagent blocks",
        "  Ctrl+T         Expand / collapse thinking chain-of-thought blocks",
        "  Ctrl+B         Show / hide right-hand Research Inspector sidebar",
        "  Esc            Cancel active rollout / dismiss popup",
        "  Ctrl+C         Quit panel",
    ])
    ctx.ui.add_system_message("\n".join(lines))


async def handle_compact(ctx: CommandContext) -> None:
    if ctx.agent is None:
        ctx.ui.add_system_message("Agent is not initialized.")
        return

    raw_args = ctx.args.strip()
    force = False
    focus_parts: list[str] = []
    for tok in raw_args.split():
        if tok in ("--force", "-f"):
            force = True
        else:
            focus_parts.append(tok)
    focus_hint = " ".join(focus_parts)

    curr_tokens = ctx.conversation.current_tokens()
    if curr_tokens < 1_000 and not force and len(ctx.conversation.history) < 4:
        ctx.ui.add_system_message(
            f"Current context is small ({curr_tokens:,} tokens, {len(ctx.conversation.history)} msgs). "
            "Pass `/compact --force [focus]` to force summarization anyway."
        )
        return

    ctx.ui.add_system_message(
        f"Compacting research context ({curr_tokens:,} tokens)"
        + (f" with focus: '{focus_hint}'…" if focus_hint else "…")
    )
    res = await ctx.agent.manual_compact(
        ctx.conversation, focus_hint=focus_hint, force=force or True
    )
    if isinstance(res, CompactNotification):
        if ctx.session is not None and res.boundary is not None:
            ctx.session.append_record(
                make_compact_boundary(res.boundary.summary, res.boundary.keep)
            )
            for msg in ctx.conversation.history:
                msg.persisted = True
        ctx.ui.add_system_message(f"⚡ {res.message}")
        ctx.ui.refresh_ui_panels()
    elif isinstance(res, ErrorEvent):
        ctx.ui.add_system_message(f"Compact skipped/failed: {res.message}")


async def handle_context(ctx: CommandContext) -> None:
    if ctx.agent is None:
        return
    win = ctx.agent.context_window
    curr = ctx.conversation.current_tokens()
    est = estimate_tokens(ctx.conversation.history)
    cfg = ctx.agent.compact_config
    soft = compute_compact_threshold(win, cfg, manual=False)
    hard = compute_compact_threshold(win, cfg, manual=True)
    pct = (curr / win * 100) if win else 0.0
    rec = ctx.agent.recovery_state
    store = ctx.agent.asset_store

    lines = [
        "Context & Two-Layer Compression Status",
        "──────────────────────────────────────",
        f"  Active Context      : {curr:,} / {win:,} tokens ({pct:.1f}%)",
        f"  API Usage Anchor    : {ctx.conversation.baseline_tokens:,} tokens @ msg #{ctx.conversation.anchor_count} (raw char est: {est:,})",
        f"  History Messages    : {len(ctx.conversation.history)}",
        f"  Layer-1 Spill Limit : {cfg.max_single_tool_chars:,} chars/call · {cfg.aggregate_turn_char_limit:,} chars/turn",
        f"  Layer-1 Spilled     : {rec.spilled_tool_results} large tool outputs persisted to disk",
        f"  Layer-2 Soft / Hard : {soft:,} / {hard:,} tokens",
        f"  Layer-2 Compactions : {rec.compaction_count} (breaker failures: {ctx.agent.compact_breaker.consecutive_failures}/{ctx.agent.compact_breaker.max_failures})",
        f"  Recovery Ledger     : {len(store.list_sources())} sources · {store.cached_page_count} cached pages · {len(store.list_queries())} queries",
    ]
    ctx.ui.add_system_message("\n".join(lines))


async def handle_sources(ctx: CommandContext) -> None:
    if ctx.agent is None:
        return
    sources = ctx.agent.asset_store.list_sources()
    if not sources:
        ctx.ui.add_system_message("No sources discovered in this session yet.")
        return
    with_excerpts = sum(s.inspected for s in sources)
    lines = [
        f"Sources ({with_excerpts}/{len(sources)} with excerpts)",
        "────────────────────────────────────────────",
    ]
    for s in sources[:30]:
        if s.inspected:
            badge = f"✓ excerpt ({s.inspect_count}x)"
        elif s.content_chars:
            badge = "○ fetched, no excerpt"
        else:
            badge = "○ search lead"
        doc_tag = f"[{s.doc_id}] " if s.doc_id else ""
        title = f" — {s.title[:60]}" if s.title else ""
        lines.append(f"  {badge:<18} {doc_tag}{s.url}{title}")
    if len(sources) > 30:
        lines.append(f"  … and {len(sources) - 30} more sources.")
    ctx.ui.add_system_message("\n".join(lines))


async def handle_report(ctx: CommandContext) -> None:
    if ctx.args:
        ctx.ui.add_system_message("Usage: /report")
        return
    report = ctx.session.latest_report() if ctx.session is not None else ""
    if not report:
        ctx.ui.add_system_message("No completed report in this session yet.")
        return

    report_dir: Path = ctx.extra["report_dir"]
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"drtulu-report-{datetime.now():%Y%m%d-%H%M%S-%f}.md"
    markdown = report.replace("\r\n", "\n").replace("\r", "\n").rstrip() + "\n"
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(markdown)
    ctx.ui.add_system_message(f"Markdown report exported: {path.resolve()}")


async def handle_subagent(ctx: CommandContext) -> None:
    if ctx.subagent_runner is None:
        ctx.ui.add_system_message("SubagentRunner is not available.")
        return
    raw = ctx.args.strip()
    if not raw:
        ctx.ui.add_system_message(
            "Usage: `/subagent [--bg] <research question>`\n"
            "  Runs an isolated DR-Tulu2 subagent with its own context window & compression."
        )
        return

    bg_mode = False
    if raw.startswith("--bg "):
        bg_mode = True
        query = raw[5:].strip()
    else:
        query = raw

    req = ResearchRequest(
        query=query,
        mode=ctx.agent.mode if ctx.agent else ResearchMode.STANDARD,
        parent_id=ctx.agent.agent_id if ctx.agent else None,
        trace_id=(ctx.agent.trace_id or ctx.agent.agent_id) if ctx.agent else None,
    )
    if bg_mode:
        tid = ctx.subagent_runner.launch_background(req, name=query[:32])
        ctx.ui.add_system_message(
            f"🚀 Launched background subagent task `{tid}` for: {query}\n"
            "Check progress with `/tasks` or in the right-hand Inspector panel."
        )
        ctx.ui.refresh_ui_panels()
        return

    ctx.ui.add_system_message(f"🤖 Running isolated DR-Tulu2 subagent: {query} …")
    res = await ctx.subagent_runner.run(req)
    ctx.ui.add_system_message(res.format_for_parent_agent())
    ctx.ui.refresh_ui_panels()


async def handle_tasks(ctx: CommandContext) -> None:
    if ctx.subagent_runner is None:
        return
    tm = ctx.subagent_runner.task_manager
    parts = ctx.args.strip().split()
    if len(parts) >= 2 and parts[0] in ("cancel", "kill", "stop"):
        ok = tm.cancel(parts[1])
        ctx.ui.add_system_message(
            f"Cancelled task `{parts[1]}`." if ok else f"Task `{parts[1]}` not found or not running."
        )
        ctx.ui.refresh_ui_panels()
        return

    tasks = tm.list_tasks()
    if not tasks:
        ctx.ui.add_system_message("No background subagent tasks launched yet. Try `/subagent --bg <query>`.")
        return
    lines = ["Subagent Tasks", "──────────────"]
    for t in tasks:
        lines.append(
            f"  [{t.id}] {t.status:<10} {t.elapsed_s:>5.1f}s · "
            f"{t.progress.tool_call_count} tools · {t.progress.sources_count} src · {t.query[:55]}"
        )
    ctx.ui.add_system_message("\n".join(lines))


async def handle_trace(ctx: CommandContext) -> None:
    if ctx.subagent_runner is None:
        return
    tree_str = ctx.subagent_runner.trace_manager.format_tree()
    ctx.ui.add_system_message("Subagent Execution Trace\n────────────────────────\n" + tree_str)


async def handle_session(ctx: CommandContext) -> None:
    sm = ctx.session_manager
    if sm is None:
        ctx.ui.add_system_message("SessionManager not initialized.")
        return

    parts = ctx.args.strip().split(maxsplit=1)
    sub = parts[0].lower() if parts else "list"
    arg = parts[1].strip() if len(parts) > 1 else ""

    if sub == "list":
        metas = sm.list()
        if not metas:
            ctx.ui.add_system_message("No saved sessions.")
            return
        cur_id = ctx.session.session_id if ctx.session else ""
        lines = ["Saved Research Sessions", "───────────────────────"]
        for m in metas[:15]:
            mark = "● " if m.id == cur_id else "  "
            title = m.title or "(empty)"
            lines.append(f"{mark}{m.id}  ({m.message_count} msgs)  {title}")
        lines.append("\nUse `/session new` or `/session resume <session_id>`.")
        ctx.ui.add_system_message("\n".join(lines))

    elif sub == "new":
        if ctx.session:
            ctx.session.close()
        new_sess = sm.create()
        set_session = ctx.extra.get("set_session")
        set_conv = ctx.extra.get("set_conversation")
        if callable(set_session):
            set_session(new_sess)
        if callable(set_conv):
            set_conv(ConversationManager())
        if ctx.agent:
            ctx.agent.asset_store.reset()
            ctx.agent.reset_rollout_counters()
        ctx.ui.clear_chat_ui()
        ctx.ui.refresh_ui_panels()
        ctx.ui.add_system_message(f"Started new research session: {new_sess.session_id}")

    elif sub == "resume":
        if not arg:
            ctx.ui.add_system_message("Usage: `/session resume <session_id>`")
            return
        resumed = sm.resume(arg)
        if resumed is None:
            ctx.ui.add_system_message(f"Session '{arg}' not found.")
            return
        if ctx.session:
            ctx.session.close()
        new_conv = ConversationManager(history=resumed.messages)
        set_session = ctx.extra.get("set_session")
        set_conv = ctx.extra.get("set_conversation")
        render_restored = ctx.extra.get("render_restored")
        if callable(set_session):
            set_session(resumed.session)
        if callable(set_conv):
            set_conv(new_conv)
        ctx.ui.clear_chat_ui()
        if callable(render_restored):
            await render_restored(resumed.messages)
        ctx.ui.refresh_ui_panels()
        ctx.ui.add_system_message(
            f"Resumed session `{resumed.session.session_id}` ({len(resumed.messages)} messages loaded)."
        )

    elif sub == "delete":
        if not arg:
            ctx.ui.add_system_message("Usage: `/session delete <session_id>`")
            return
        ok = sm.delete(arg)
        ctx.ui.add_system_message(f"Deleted session '{arg}'." if ok else f"Session '{arg}' not found.")

    else:
        ctx.ui.add_system_message("Usage: `/session [list | new | resume <id> | delete <id>]`")


async def handle_mode(ctx: CommandContext) -> None:
    if ctx.agent is None:
        return
    arg = ctx.args.strip().lower()
    if not arg:
        modes = [m.value for m in ResearchMode]
        cur = ctx.agent.mode.value
        ctx.ui.add_system_message(
            f"Current mode: `{cur}`. Available modes: {', '.join(modes)} (use `/mode <name>` or `Shift+Tab`)."
        )
        return
    if ctx.extra.get("research_active"):
        ctx.ui.add_system_message("Finish or cancel the active research before changing mode.")
        return
    try:
        new_mode = ResearchMode(arg)
    except ValueError:
        choices = ", ".join(mode.value for mode in ResearchMode)
        ctx.ui.add_system_message(f"Unknown mode '{arg}'. Choose from: {choices}.")
        return
    ctx.agent.set_mode(new_mode)
    ctx.ui.refresh_ui_panels()
    ctx.ui.add_system_message(
        f"Switched research mode to `{new_mode.value}` "
        f"(max_tool_calls={ctx.agent.effective_max_tool_calls})."
    )


async def handle_panel(ctx: CommandContext) -> None:
    visible = ctx.ui.toggle_inspector()
    ctx.ui.add_system_message(
        f"Research Inspector sidebar {'shown' if visible else 'hidden'} (shortcut: Ctrl+B)."
    )


async def handle_status(ctx: CommandContext) -> None:
    app_cfg = ctx.extra.get("app_config")
    lines = [f"{PROJECT_NAME} — Status", "──────────────────────────────"]
    if app_cfg is not None:
        health = await check_endpoints_health(app_cfg.primary_provider, app_cfg.tools)
        m_icon = "●" if health.model_ok else "○"
        t_icon = "●" if health.tools_ok else "◐"
        lines.append(f"  vLLM Endpoint  : {m_icon} {health.model_url} — {health.model_detail}")
        lines.append(f"  Tools Endpoint : {t_icon} {health.tools_url} — {health.tools_detail}")
    if ctx.agent is not None:
        curr = ctx.conversation.current_tokens()
        win = ctx.agent.context_window
        pct = (curr / win * 100) if win else 0.0
        lines.extend([
            f"  Research Mode  : {ctx.agent.mode.value}",
            f"  Context Window : {curr:,} / {win:,} tokens ({pct:.1f}%)",
            f"  Cumulative Tok : {ctx.agent.total_input_tokens:,} in / {ctx.agent.total_output_tokens:,} out",
            f"  Tool Budget    : {ctx.agent.tool_calls_executed} / {ctx.agent.effective_max_tool_calls} calls",
            f"  Sources Ledger : {len(ctx.agent.asset_store.list_sources())} discovered · {ctx.agent.asset_store.cached_page_count} cached",
            f"  Compactions    : {ctx.agent.recovery_state.compaction_count} Layer-2 · {ctx.agent.recovery_state.spilled_tool_results} Layer-1 spills",
        ])
    if ctx.session is not None:
        lines.append(f"  Active Session : {ctx.session.session_id}")
    ctx.ui.add_system_message("\n".join(lines))


async def handle_mcp(ctx: CommandContext) -> None:
    app_cfg = ctx.extra.get("app_config")
    if app_cfg is None:
        ctx.ui.add_system_message("Config unavailable.")
        return

    tcfg = app_cfg.tools
    arg = ctx.args.strip()
    if arg.lower().startswith("test"):
        test_q = arg[4:].strip() or "Python Textual framework"
        if not tcfg.use_zhipu_mcp:
            ctx.ui.add_system_message("Zhipu Search MCP is not active in `tools` config.")
            return
        from drtulu_agent.mcp_client import ZhipuWebMCPBridge

        ctx.ui.add_system_message(f"🔎 Testing Zhipu Search MCP with query: '{test_q}' …")
        bridge = ZhipuWebMCPBridge(
            api_key=tcfg.resolve_zhipu_key(),
            search_mcp_url=tcfg.zhipu_search_mcp_url,
            reader_mcp_url=tcfg.zhipu_reader_mcp_url,
        )
        hits = await bridge.search(test_q, num_results=3)
        lines = [f"Zhipu Search MCP returned {len(hits)} hits:"]
        for h in hits:
            lines.append(f"  • {h['title']} — {h['url']}\n    {h['snippet'][:120]}…")
        ctx.ui.add_system_message("\n".join(lines))
        return

    lines = ["External MCP Search & Reader Status", "───────────────────────────────────"]
    lines.append(f"  Active Search Backend : {tcfg.search_backend} (Zhipu MCP active: {tcfg.use_zhipu_mcp})")
    if tcfg.use_zhipu_mcp:
        from drtulu_agent.mcp_client import ZhipuWebMCPBridge

        bridge = ZhipuWebMCPBridge(
            api_key=tcfg.resolve_zhipu_key(),
            search_mcp_url=tcfg.zhipu_search_mcp_url,
            reader_mcp_url=tcfg.zhipu_reader_mcp_url,
        )
        st = await bridge.check_health()
        s_icon = "●" if st.search_ok else "✗"
        r_icon = "●" if st.reader_ok else "✗"
        lines.append(f"  web-search-prime      : {s_icon} {st.search_url} — {st.search_detail}")
        lines.append(f"  web-reader            : {r_icon} {st.reader_url} — {st.reader_detail}")
        lines.append("\nTip: Run `/mcp test <query>` to test live web search right now.")
    else:
        lines.append("  Zhipu MCP Key         : (not set)")
    ctx.ui.add_system_message("\n".join(lines))


async def handle_vllm(ctx: CommandContext) -> None:
    launcher = ctx.extra.get("vllm_launcher")
    if launcher is None:
        ctx.ui.add_system_message("VLLMLauncher is not available.")
        return

    sub = ctx.args.strip().lower() or "status"
    if sub == "start":
        trigger = ctx.extra.get("trigger_vllm_autostart")
        if callable(trigger):
            trigger()
        else:
            st = await launcher.trigger_start()
            ctx.ui.add_system_message(f"vLLM start: {st.state} — {st.detail}")
        return

    if sub == "stop":
        ctx.ui.add_system_message("Stopping vLLM containers in WSL…")
        ok, msg = await launcher.stop()
        ctx.ui.add_system_message(f"{'✓' if ok else '✗'} {msg}")
        refresh = ctx.extra.get("refresh_health")
        if callable(refresh):
            refresh()
        return

    if sub == "logs":
        tail = launcher.read_log_tail(lines=20)
        ctx.ui.add_system_message(
            f"logs/model.log (last 20 lines)\n──────────────────────────────\n{tail or '(log file not created yet)'}"
        )
        return

    ok, detail = await launcher.is_online()
    hint = launcher.read_progress_hint() if not ok else detail
    lines = [
        "Local vLLM Server Status",
        "────────────────────────",
        f"  Endpoint   : {'●' if ok else '○'} {launcher.provider.base_url} — {detail}",
        f"  WSL Distro : {launcher.cfg.wsl_distro} (autostart={'on' if launcher.cfg.enabled else 'off'})",
        f"  Progress   : {hint}",
        "\nUsage: `/vllm [status | start | stop | logs]`",
    ]
    ctx.ui.add_system_message("\n".join(lines))


async def handle_clear(ctx: CommandContext) -> None:
    ctx.conversation.replace_history([])
    if ctx.agent is not None:
        ctx.agent.asset_store.reset()
        ctx.agent.reset_rollout_counters()
    ctx.ui.clear_chat_ui()
    ctx.ui.refresh_ui_panels()
    ctx.ui.add_system_message("Cleared conversation history and research source cache.")


ALL_COMMANDS = [
    Command("help", "Show all slash commands & keyboard shortcuts", handle_help, aliases=["h"]),
    Command("compact", "Compress context window (/compact [focus] [--force])", handle_compact, aliases=["c"]),
    Command("context", "Inspect Layer-1/Layer-2 context & token anchor details", handle_context, aliases=["ctx"]),
    Command("sources", "List source URLs and pages with excerpts", handle_sources, aliases=["src"]),
    Command("report", "Export the latest completed report as Markdown", handle_report),
    Command("subagent", "Delegate query to an isolated DR-Tulu2 subagent (/subagent [--bg] <q>)", handle_subagent, aliases=["sub"]),
    Command("tasks", "View or cancel background subagent tasks (/tasks [cancel <id>])", handle_tasks, aliases=["t"]),
    Command("trace", "Display parent-child subagent execution & token trace tree", handle_trace),
    Command("session", "Manage sessions (/session [list|new|resume <id>|delete <id>])", handle_session, aliases=["sess"]),
    Command("mode", "Select standard, doc_id, fast, or exhaustive", handle_mode, aliases=["m"]),
    Command("panel", "Toggle right-hand Research Inspector sidebar (Ctrl+B)", handle_panel, aliases=["p"]),
    Command("mcp", "Inspect or test Zhipu Search & Reader MCP (/mcp [test <q>])", handle_mcp),
    Command("vllm", "Manage local WSL vLLM server (/vllm [status|start|stop|logs])", handle_vllm),
    Command("status", "Probe vLLM (:8000) & Search/MCP health and budgets", handle_status, aliases=["s"]),
    Command("clear", "Clear current chat and reset rollout state", handle_clear),
]


def register_all_commands(registry: CommandRegistry) -> None:
    for cmd in ALL_COMMANDS:
        registry.register_sync(cmd)
