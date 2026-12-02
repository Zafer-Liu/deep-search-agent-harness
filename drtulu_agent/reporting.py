"""Render original source URLs recorded by the harness, not guessed by the model."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from drtulu_agent.tools.document_refs import SourceRecord

SOURCE_LINKS_HEADING = "### Original source links"
_DOC_ID_RE = re.compile(r"doc[1-9][0-9]*")


def _is_markdown_web_url(url: str) -> bool:
    # Never interpolate untrusted URLs containing Markdown delimiters or credentials.
    if not url or any(c.isspace() or ord(c) < 32 or c in '<>\\"' for c in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and parts.username is None
    except ValueError:
        return False


def build_source_appendix(sources: Iterable[SourceRecord]) -> str:
    """Build a display-only appendix for sources that returned non-empty excerpts."""
    rows: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if not source.inspected or source.url in seen or not _is_markdown_web_url(source.url):
            continue
        seen.add(source.url)
        label = f"`{source.doc_id}` — " if _DOC_ID_RE.fullmatch(source.doc_id) else ""
        rows.append(f"- {label}<{source.url}>")

    if not rows:
        return ""
    return (
        f"\n\n---\n\n{SOURCE_LINKS_HEADING}\n\n"
        "_Pages that returned excerpts in this run; the list does not verify the report's claims._\n\n"
        + "\n".join(rows)
    )
