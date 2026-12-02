"""Two-layer research-aware context compression for DR-Tulu2.

Layer 1: Single & aggregate tool-result spilling to disk before entering history
         (keeps vLLM prefix cache byte-stable).
Layer 2: Dual-threshold auto-compact + manual `/compact [focus]` with:
         - UsageAnchor real API token accounting + tail delta estimation
         - CompactCircuitBreaker protection on soft threshold, forced bypass on hard threshold
         - Tail message preservation with tool_use/tool_result pair alignment
         - ResearchRecoveryState preserving source excerpts, doc_id mappings, and search ledger
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from drtulu_agent.config import CompactConfig
from drtulu_agent.conversation import (
    ConversationManager,
    Message,
    ToolResultBlock,
    estimate_tokens,
)
from drtulu_agent.tools.document_refs import WebAssetStore

PERSISTED_TAG = "<persisted-output>"
_RECOVERY_CHARS_PER_TOKEN = 3.5

RESEARCH_SUMMARY_PROMPT = """\
CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.
- Do NOT call `search`, `webterminal`, or ANY other tool.
- You already have all gathered research context in the conversation above.
- Output an <analysis> block followed by a structured <summary> block.

Your task is to compress the research trajectory so far into a high-precision, lossless-for-evidence research summary so you can continue investigating without losing verified facts, citations, or repeating already-tried dead-end queries.

First wrap your reasoning in <analysis>...</analysis> to chronologically review user questions, search queries tried, pages inspected, verified facts/quotes/numbers, and remaining gaps.

Then output your final summary inside <summary>...</summary> with these exact sections:

<summary>
1. Research Question & User Intent:
   [Exact question(s), constraints, and required output format]

2. Verified Evidence & Citations:
   - [Exact fact, quote, number, or date] — Source: [URL or docN]
   - [...]

3. Search Queries Executed & Dead Ends (Do NOT Repeat):
   - [Query] -> [Outcome: useful URLs found OR dead end / duplicate]

4. Unverified Leads (Candidate URLs not yet inspected):
   - [URL or docN] — [Snippet lead & what to check]

5. Current Synthesis & Remaining Gaps:
   [What is already proven vs. what exact piece of evidence is still missing]

6. Immediate Next Step:
   [The exact next focused search or webterminal command to run, or readiness to write final answer]
</summary>

REMINDER: Respond with plain text ONLY (<analysis> then <summary>). Do NOT call any tools."""


@dataclass
class CompactBoundary:
    """Structured Layer-2 compaction boundary for session persistence & resume."""

    summary: str
    keep: list[Message]


@dataclass
class CompactEvent:
    before_tokens: int
    after_tokens: int
    preserved_sources: int = 0
    boundary: CompactBoundary | None = None


@dataclass
class CompactCircuitBreaker:
    max_failures: int = 3
    consecutive_failures: int = field(default=0, init=False)

    def record_failure(self) -> None:
        self.consecutive_failures += 1

    def record_success(self) -> None:
        self.consecutive_failures = 0

    def is_open(self) -> bool:
        return self.consecutive_failures >= self.max_failures


# ---------------------------------------------------------------------------
# Session Spill Directory Management (Layer 1)
# ---------------------------------------------------------------------------


def spill_dir(work_dir: str, session_id: str = "") -> Path:
    sid = session_id or "default"
    return Path(work_dir) / ".drtulu" / "sessions" / sid / "tool-results"


def ensure_session_dir(work_dir: str, session_id: str = "") -> Path:
    d = spill_dir(work_dir, session_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def cleanup_tool_results(session_dir: Path) -> None:
    if session_dir.exists():
        shutil.rmtree(session_dir, ignore_errors=True)
        session_dir.mkdir(parents=True, exist_ok=True)


def persist_tool_result(tool_use_id: str, content: str, session_dir: Path) -> Path:
    safe_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in tool_use_id) or "tool"
    file_path = session_dir / f"{safe_id}.txt"
    try:
        fd = os.open(str(file_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except FileExistsError:
        pass
    return file_path


def make_persisted_preview(content: str, file_path: Path, preview_chars: int = 2_000) -> str:
    size_kb = max(1, len(content) // 1024)
    preview = content[:preview_chars]
    more = "\n..." if len(content) > preview_chars else ""
    return (
        f"{PERSISTED_TAG}\n"
        f"Tool output too large ({size_kb}KB); full output saved to:\n"
        f"{file_path}\n\n"
        f"Tip: Use `webterminal` with a focused `rg -n -i '<pattern>'` or `sed -n 'X,Yp'` pipeline "
        f"to extract exact evidence lines instead of dumping full pages.\n\n"
        f"Preview (first {preview_chars} chars):\n"
        f"{preview}{more}\n"
        f"</persisted-output>"
    )


def is_focused_pipeline_exempt(tool_name: str, arguments: Mapping[str, Any]) -> bool:
    """Exempt focused narrow pipelines (e.g. `head -n 20`, `wc -l`) only if small;
    primarily protects explicit spill readbacks."""
    if tool_name != "webterminal":
        return False
    cmd = str(arguments.get("command") or "")
    return ".drtulu" in cmd and "tool-results" in cmd


def maybe_persist_single_result(
    tool_use_id: str,
    text: str,
    session_dir: Path,
    cfg: CompactConfig,
    exempt_ids: set[str] | None = None,
) -> tuple[str, bool]:
    """Spill a single oversized tool output before it enters conversation history.
    Returns (final_text, was_spilled)."""
    if exempt_ids is not None and tool_use_id in exempt_ids:
        return text, False
    if len(text) <= cfg.max_single_tool_chars:
        return text, False
    try:
        fp = persist_tool_result(tool_use_id, text, session_dir)
    except OSError:
        if exempt_ids is not None:
            exempt_ids.add(tool_use_id)
        return text, False
    if exempt_ids is not None:
        exempt_ids.add(tool_use_id)
    return make_persisted_preview(text, fp, cfg.preview_chars), True


def apply_tool_result_budget(
    tool_results: list[ToolResultBlock],
    session_dir: Path,
    cfg: CompactConfig,
    exempt_ids: set[str] | None = None,
) -> int:
    """Enforce aggregate character budget across a batch of parallel tool results.
    Returns number of results spilled in this batch."""
    exempt = exempt_ids or set()
    total = sum(len(tr.content) for tr in tool_results)
    if total <= cfg.aggregate_turn_char_limit:
        return 0

    spilled = 0
    ranked = sorted(tool_results, key=lambda tr: len(tr.content), reverse=True)
    for tr in ranked:
        if total <= cfg.aggregate_turn_char_limit:
            break
        if tr.tool_use_id in exempt:
            continue
        if len(tr.content) <= cfg.preview_chars:
            continue
        preview_candidate = make_persisted_preview(
            tr.content, session_dir / f"{tr.tool_use_id}.txt", cfg.preview_chars
        )
        if len(preview_candidate) >= len(tr.content):
            continue
        try:
            fp = persist_tool_result(tr.tool_use_id, tr.content, session_dir)
        except OSError:
            continue
        preview = make_persisted_preview(tr.content, fp, cfg.preview_chars)
        total -= len(tr.content) - len(preview)
        tr.content = preview
        spilled += 1
    return spilled


# ---------------------------------------------------------------------------
# Layer 2: Research Recovery State & Tail Preservation
# ---------------------------------------------------------------------------


@dataclass
class EvidenceNote:
    url: str
    command: str
    excerpt: str
    timestamp: float


class ResearchRecoveryState:
    """Per-agent state surviving Layer-2 compaction so verified sources,
    doc_id mappings, and recent page inspections are never forgotten."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inspections: dict[str, EvidenceNote] = {}
        self.spilled_tool_results: int = 0
        self.compaction_count: int = 0

    def record_inspection(self, url: str, command: str, excerpt: str) -> None:
        if not url:
            return
        with self._lock:
            self._inspections[url] = EvidenceNote(
                url=url,
                command=command,
                excerpt=excerpt[:1200],
                timestamp=time.time(),
            )

    def record_spill(self, count: int = 1) -> None:
        with self._lock:
            self.spilled_tool_results += count

    def record_compaction(self) -> None:
        with self._lock:
            self.compaction_count += 1

    def snapshot_inspections(self, limit: int = 8) -> list[EvidenceNote]:
        with self._lock:
            notes = list(self._inspections.values())
        notes.sort(key=lambda n: n.timestamp, reverse=True)
        return notes[:limit]


def _approx_tokens(s: str) -> int:
    return int(len(s) / _RECOVERY_CHARS_PER_TOKEN) if s else 0


def _truncate_by_tokens(s: str, token_budget: int) -> str:
    if token_budget <= 0 or not s or _approx_tokens(s) <= token_budget:
        return s
    max_chars = int(token_budget * _RECOVERY_CHARS_PER_TOKEN)
    return s[:max_chars] + "\n… (truncated)"


def build_research_recovery_attachment(
    recovery: ResearchRecoveryState | None,
    asset_store: WebAssetStore | None,
    tool_schemas: list[Mapping[str, Any]] | None,
) -> tuple[str, int]:
    """Build post-compaction recovery attachment & return (attachment_markdown, preserved_source_count)."""
    sections: list[str] = []
    preserved_sources = 0

    if asset_store is not None:
        doc_map = asset_store.documents.snapshot()
        if doc_map:
            lines = ["## Active Document ID Registry (Rollout-Local)\n"]
            for doc_id, url in list(doc_map.items())[:40]:
                lines.append(f"- `{doc_id}` -> {url}\n")
            if len(doc_map) > 40:
                lines.append(f"- … ({len(doc_map) - 40} additional document IDs registered)\n")
            sections.append("".join(lines))

        sources = asset_store.list_sources()
        inspected = [s for s in sources if s.inspected]
        preserved_sources = len(sources)
        if inspected:
            lines = ["## Inspected Sources Ledger (Cached in WebAssetStore)\n"]
            for s in inspected[:10]:
                label = f"`{s.doc_id}` ({s.url})" if s.doc_id else s.url
                title = f" — **{s.title}**" if s.title else ""
                lines.append(f"### {label}{title} (inspected {s.inspect_count}x)\n")
                if s.last_excerpt:
                    excerpt = _truncate_by_tokens(s.last_excerpt, 350)
                    lines.append(f"```\n{excerpt}\n```\n")
            sections.append("".join(lines))

        queries = asset_store.list_queries()
        if queries:
            lines = ["## Search Queries Already Executed (Avoid Exact Duplicates)\n"]
            for q in queries[-20:]:
                lines.append(f"- `{q.query}` ({q.hit_count} hits)\n")
            sections.append("".join(lines))

    if recovery is not None and not sections:
        notes = recovery.snapshot_inspections(limit=6)
        if notes:
            preserved_sources = len(notes)
            lines = ["## Recent WebTerminal Inspections\n"]
            for n in notes:
                lines.append(f"### {n.url} (`{n.command}`)\n```\n{_truncate_by_tokens(n.excerpt, 400)}\n```\n")
            sections.append("".join(lines))

    if tool_schemas:
        lines = ["## Available Tools\n"]
        for t in tool_schemas:
            name = t.get("name") or (t.get("function", {}) if isinstance(t.get("function"), dict) else {}).get("name")
            desc = t.get("description") or (t.get("function", {}) if isinstance(t.get("function"), dict) else {}).get("description", "")
            first_line = next((ln.strip() for ln in str(desc).splitlines() if ln.strip()), "")
            if name:
                lines.append(f"- `{name}`: {first_line}\n" if first_line else f"- `{name}`\n")
        sections.append("".join(lines))

    if not sections:
        return "", preserved_sources

    sections.append(
        "## Recovery Note\n"
        "All cached pages remain in `WebAssetStore`; you can re-run `webterminal` with focused "
        "`rg`/`sed` pipelines to verify exact quotes without re-fetching."
    )
    return "\n".join(sections), preserved_sources


def compute_compact_threshold(
    context_window: int, cfg: CompactConfig, manual: bool = False
) -> int:
    effective = context_window - cfg.summary_output_reserve
    margin = cfg.manual_safety_margin if manual else cfg.auto_safety_margin
    return max(2_000, effective - margin)


def _align_keep_start_to_tool_pair(messages: list[Message], keep_start: int) -> int:
    """Walk `keep_start` backward so we never keep an orphan tool_result without its assistant tool_use."""
    while 0 < keep_start < len(messages):
        msg = messages[keep_start]
        if msg.role == "user" and msg.tool_results:
            prev = messages[keep_start - 1]
            if prev.role == "assistant" and prev.tool_uses:
                keep_start -= 1
                continue
        break
    return keep_start


def compute_keep_start_index(messages: list[Message], cfg: CompactConfig) -> int:
    """Determine index of the first recent message preserved verbatim during Layer-2 compaction."""
    n = len(messages)
    if n == 0:
        return 0

    kept_tokens = 0
    kept_count = 0
    keep_start = n

    for i in range(n - 1, -1, -1):
        tok = estimate_tokens([messages[i]])
        if kept_count > 0 and kept_tokens + tok > cfg.keep_max_tokens:
            break
        kept_tokens += tok
        kept_count += 1
        keep_start = i
        if kept_tokens >= cfg.keep_recent_tokens and kept_count >= cfg.min_keep_messages:
            break

    return _align_keep_start_to_tool_pair(messages, keep_start)


def _group_messages_by_turn(messages: list[Message]) -> list[list[Message]]:
    groups: list[list[Message]] = []
    current: list[Message] = []
    for msg in messages:
        current.append(msg)
        if msg.role == "assistant" and not msg.tool_uses:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def extract_summary(llm_output: str) -> str:
    # Strip any <think>...</think> blocks first
    import re
    cleaned = re.sub(r"<think>.*?</think>", "", llm_output, flags=re.DOTALL).strip()
    start = cleaned.find("<summary>")
    end = cleaned.find("</summary>")
    if start != -1 and end != -1 and end > start:
        return cleaned[start + len("<summary>") : end].strip()
    # If <analysis> exists without closing </summary>, strip <analysis>...</analysis>
    cleaned = re.sub(r"<analysis>.*?</analysis>", "", cleaned, flags=re.DOTALL).strip()
    return cleaned or llm_output.strip()


def build_compact_messages(
    summary: str,
    attachment: str = "",
    has_keep_tail: bool = False,
    transcript_path: str = "",
) -> list[Message]:
    content = (
        "[Compressed Research Context] Earlier research turns were summarized to free context window space:\n\n"
        + summary
    )
    if has_keep_tail:
        content += "\n\n(Recent messages and active tool steps follow verbatim below.)"
    if transcript_path:
        content += f"\n\nFull pre-compaction session log on disk: {transcript_path}"
    if attachment:
        content += "\n\n---\n\n" + attachment
    return [Message(role="user", content=content)]


async def auto_compact(
    conversation: ConversationManager,
    client: Any,
    context_window: int,
    session_dir: Path,
    cfg: CompactConfig | None = None,
    *,
    manual: bool = False,
    force: bool = False,
    focus_hint: str = "",
    breaker: CompactCircuitBreaker | None = None,
    recovery: ResearchRecoveryState | None = None,
    asset_store: WebAssetStore | None = None,
    tool_schemas: list[Mapping[str, Any]] | None = None,
    transcript_path: str = "",
) -> CompactEvent | str | None:
    """Orchestrate Layer-2 conversation summarization when approaching context limits or invoked manually."""
    cfg = cfg or CompactConfig()
    current = conversation.current_tokens()

    if not manual:
        soft_threshold = compute_compact_threshold(context_window, cfg, manual=False)
        if current < soft_threshold:
            return None

        hard_threshold = compute_compact_threshold(context_window, cfg, manual=True)
        if current < hard_threshold and breaker is not None and breaker.is_open():
            return (
                f"Auto-compact circuit breaker open ({breaker.consecutive_failures} consecutive failures). "
                "Use `/compact` manually to retry."
            )

    effective_history = conversation.history
    if len(effective_history) < 2:
        return "Nothing to compact yet (fewer than 2 messages)." if manual else None

    if force and manual:
        # Force mode keeps only the very last turn/pair so users can test `/compact --force` on short chats
        keep_start = _align_keep_start_to_tool_pair(effective_history, max(1, len(effective_history) - 2))
    else:
        keep_start = compute_keep_start_index(effective_history, cfg)
        if manual and keep_start <= 0 and len(effective_history) > 2:
            keep_start = _align_keep_start_to_tool_pair(
                effective_history, max(1, len(effective_history) // 2)
            )

    to_summarize = effective_history[:keep_start]
    keep_tail = effective_history[keep_start:]

    if keep_start <= 0 or not to_summarize:
        return "Conversation fits inside recent keep-window; nothing to summarize." if manual else None

    if not manual and estimate_tokens(to_summarize) < cfg.min_summarize_prefix_tokens:
        return None

    before_tokens = max(current, estimate_tokens(effective_history))

    prompt_text = RESEARCH_SUMMARY_PROMPT
    if focus_hint.strip():
        prompt_text += (
            f"\n\nUSER FOCUS PRIORITY: Pay special attention to preserving all details related to: "
            f"{focus_hint.strip()}"
        )

    summary_conv = ConversationManager()
    summary_conv.history = [Message(role="user", content=prompt_text)]
    for msg in to_summarize:
        summary_conv.history.append(msg)
    summary_conv.history.append(
        Message(
            role="user",
            content="Provide your <analysis> and <summary> of the research trajectory above now. Do NOT call any tools.",
        )
    )

    from drtulu_agent.tools.base import StreamEnd, TextDelta

    llm_output: str | None = None
    for _attempt in range(3):
        try:
            collected = ""
            async for event in client.stream(
                summary_conv, system=prompt_text, tools=None, summary_mode=True
            ):
                if isinstance(event, TextDelta):
                    collected += event.text
                elif isinstance(event, StreamEnd):
                    pass
            llm_output = collected
            break
        except Exception as exc:
            err_msg = str(exc).lower()
            if ("context" in err_msg or "long" in err_msg or "maximum" in err_msg or "too many" in err_msg) and len(summary_conv.history) > 3:
                groups = _group_messages_by_turn(summary_conv.history[1:-1])
                drop_count = max(1, len(groups) // 4)
                remaining = groups[drop_count:]
                if remaining:
                    summary_conv.history = (
                        [summary_conv.history[0]]
                        + [m for g in remaining for m in g]
                        + [summary_conv.history[-1]]
                    )
                    continue
            if breaker is not None:
                breaker.record_failure()
            return f"Summary generation failed: {exc}"

    if not llm_output:
        if breaker is not None:
            breaker.record_failure()
        return "Summary generation returned empty output."

    summary = extract_summary(llm_output)
    attachment, preserved_sources = build_research_recovery_attachment(
        recovery, asset_store, tool_schemas
    )
    new_messages = build_compact_messages(
        summary=summary,
        attachment=attachment,
        has_keep_tail=bool(keep_tail),
        transcript_path=transcript_path,
    )
    new_messages.extend(keep_tail)

    conversation.replace_history(new_messages)
    cleanup_tool_results(session_dir)

    if recovery is not None:
        recovery.record_compaction()
    if breaker is not None:
        breaker.record_success()

    after_tokens = conversation.current_tokens()
    return CompactEvent(
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        preserved_sources=preserved_sources,
        boundary=CompactBoundary(summary=summary, keep=list(keep_tail)),
    )
