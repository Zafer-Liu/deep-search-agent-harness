"""Rollout-scoped document references, page cache (WebAssetStore), and research ledger."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field


class DocumentReferenceError(ValueError):
    """Invalid model-supplied document reference or browse command."""


class DocumentReferences:
    """Stable rollout-local aliases (`doc1`, `doc2`, ...) compatible with DR-Tulu2."""

    def __init__(self, urls: dict[str, str] | None = None) -> None:
        self.urls: dict[str, str] = dict(urls or {})
        self._ids_by_url: dict[str, str] = {
            url: reference for reference, url in self.urls.items()
        }

    def register(self, url: str) -> str:
        if url not in self._ids_by_url:
            reference = f"doc{len(self.urls) + 1}"
            self.urls[reference] = url
            self._ids_by_url[url] = reference
        return self._ids_by_url[url]

    def get_doc_id(self, url: str) -> str | None:
        return self._ids_by_url.get(url)

    def resolve_command(self, command: str) -> str:
        match = re.fullmatch(r"\s*browse\s+([^\s|]+)(\s*\|[^\r\n]*)?\s*", command)
        if match is None or "\n" in command or "\r" in command:
            raise DocumentReferenceError(
                "Use browse docN, optionally followed by a single-line pipeline."
            )
        reference = match[1]
        if not re.fullmatch(r"doc[1-9][0-9]*", reference):
            raise DocumentReferenceError(
                "browse requires a document ID from search (for example doc1), not a URL."
            )
        if reference not in self.urls:
            raise DocumentReferenceError(
                f"Unknown document ID {reference}. Use an ID returned by search in this rollout."
            )
        pipeline = match[2].strip()[1:].lstrip() if match[2] else ""
        return f"browse {self.urls[reference]}" + (f" | {pipeline}" if pipeline else "")

    def snapshot(self) -> dict[str, str]:
        return dict(self.urls)


@dataclass
class SourceRecord:
    url: str
    title: str = ""
    snippet: str = ""
    doc_id: str = ""
    discovered_at: float = field(default_factory=time.time)
    inspected: bool = False  # At least one non-empty excerpt was returned, not fact-checked.
    inspect_count: int = 0
    content_chars: int = 0
    last_excerpt: str = ""


@dataclass
class QueryRecord:
    query: str
    hit_count: int
    top_urls: list[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)


class WebAssetStore:
    """In-memory rollout page cache + live research ledger for TUI & Context Recovery."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pages: dict[str, tuple[str, str]] = {}  # url -> (title, content)
        self._sources: dict[str, SourceRecord] = {}
        self._queries: list[QueryRecord] = []
        self.documents = DocumentReferences()
        self.search_calls: int = 0
        self.webterminal_calls: int = 0
        self.tool_failures: int = 0

    def reset(self) -> None:
        with self._lock:
            self._pages.clear()
            self._sources.clear()
            self._queries.clear()
            self.documents = DocumentReferences()
            self.search_calls = 0
            self.webterminal_calls = 0
            self.tool_failures = 0

    def get_page(self, url: str) -> tuple[str, str] | None:
        with self._lock:
            return self._pages.get(url)

    def put_page(self, url: str, title: str, content: str) -> None:
        with self._lock:
            self._pages[url] = (title, content)
            rec = self._sources.get(url)
            if rec is None:
                doc_id = self.documents.register(url)
                rec = SourceRecord(url=url, title=title, doc_id=doc_id)
                self._sources[url] = rec
            if title and not rec.title:
                rec.title = title
            rec.content_chars = len(content)

    def record_search_hit(self, url: str, title: str, snippet: str, use_doc_id: bool = False) -> str:
        with self._lock:
            doc_id = self.documents.register(url)
            rec = self._sources.get(url)
            if rec is None:
                rec = SourceRecord(
                    url=url,
                    title=title,
                    snippet=snippet,
                    doc_id=doc_id,
                )
                self._sources[url] = rec
            else:
                if title and not rec.title:
                    rec.title = title
                if snippet and not rec.snippet:
                    rec.snippet = snippet
            return doc_id if use_doc_id else url

    def reset_call_counters(self) -> None:
        with self._lock:
            self.search_calls = 0
            self.webterminal_calls = 0
            self.tool_failures = 0

    def record_search_attempt(self) -> None:
        with self._lock:
            self.search_calls += 1

    def record_browse_attempt(self) -> None:
        with self._lock:
            self.webterminal_calls += 1

    def record_query(self, query: str, hit_count: int, top_urls: list[str]) -> None:
        with self._lock:
            self._queries.append(
                QueryRecord(query=query, hit_count=hit_count, top_urls=list(top_urls[:5]))
            )

    def record_inspection(self, url: str, excerpt: str) -> None:
        excerpt = excerpt.strip()
        if not excerpt:
            return
        with self._lock:
            rec = self._sources.get(url)
            if rec is None:
                doc_id = self.documents.register(url)
                rec = SourceRecord(url=url, doc_id=doc_id)
                self._sources[url] = rec
            rec.inspected = True
            rec.inspect_count += 1
            rec.last_excerpt = excerpt[:400]

    def record_failure(self) -> None:
        with self._lock:
            self.tool_failures += 1

    def list_sources(self) -> list[SourceRecord]:
        with self._lock:
            items = list(self._sources.values())
        items.sort(key=lambda s: (not s.inspected, s.discovered_at))
        return items

    def list_queries(self) -> list[QueryRecord]:
        with self._lock:
            return list(self._queries)

    @property
    def cached_page_count(self) -> int:
        with self._lock:
            return len(self._pages)
