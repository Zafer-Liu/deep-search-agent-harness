"""DR-Tulu2 `search` tool connecting to BM25 / Web Search service with local corpus fallback."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from drtulu_agent.config import ResearchMode, ToolsServiceConfig
from drtulu_agent.tools.base import Tool, ToolResult
from drtulu_agent.tools.document_refs import WebAssetStore

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]", re.IGNORECASE)


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text)]


class LocalCorpusFallback:
    """Lightweight in-process BM25 fallback over JSONL corpus when :1214 is offline."""

    def __init__(self, corpus_path: Path) -> None:
        self.corpus_path = corpus_path
        self.docs: list[dict[str, str]] = []
        self.doc_tokens: list[Counter[str]] = []
        self.doc_lens: list[int] = []
        self.df: Counter[str] = Counter()
        self.avgdl: float = 1.0
        self.by_url: dict[str, dict[str, str]] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.corpus_path.is_file():
            return
        for idx, line in enumerate(
            self.corpus_path.read_text(encoding="utf-8", errors="replace").splitlines(),
            start=1,
        ):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            docid = str(rec.get("docid") or rec.get("id") or idx)
            url = str(rec.get("url") or rec.get("link") or f"local://{docid}")
            text = str(rec.get("contents") or rec.get("text") or rec.get("content") or "")
            if not text:
                continue
            title = str(rec.get("title") or text.splitlines()[0][:120] or docid).strip()
            doc = {"docid": docid, "url": url, "title": title, "content": text}
            self.docs.append(doc)
            self.by_url[url.rstrip("/")] = doc
            toks = _tokenize(f"{title} {text}")
            counts = Counter(toks)
            self.doc_tokens.append(counts)
            self.doc_lens.append(len(toks))
            for term in counts:
                self.df[term] += 1
        if self.doc_lens:
            self.avgdl = sum(self.doc_lens) / len(self.doc_lens)

    def search(self, query: str, num_results: int = 10) -> list[dict[str, Any]]:
        self._ensure_loaded()
        if not self.docs:
            return []
        q_terms = _tokenize(query)
        n_docs = len(self.docs)
        k1, b = 1.2, 0.75
        scored: list[tuple[float, int]] = []
        for idx, counts in enumerate(self.doc_tokens):
            dl = self.doc_lens[idx] or 1
            score = 0.0
            for term in q_terms:
                tf = counts.get(term, 0)
                if tf == 0:
                    continue
                df = self.df.get(term, 0)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * dl / self.avgdl)
                score += idf * (tf * (k1 + 1.0)) / denom
            if score > 0:
                scored.append((score, idx))
        scored.sort(reverse=True)
        out: list[dict[str, Any]] = []
        for pos, (score, idx) in enumerate(scored[:num_results], start=1):
            doc = self.docs[idx]
            snippet = doc["content"][:280].replace("\n", " ").strip()
            out.append(
                {
                    "url": doc["url"],
                    "link": doc["url"],
                    "title": doc["title"],
                    "snippet": snippet,
                    "docid": doc["docid"],
                    "score": round(score, 4),
                    "position": pos,
                }
            )
        return out

    def get_by_url(self, url: str) -> dict[str, str] | None:
        self._ensure_loaded()
        return self.by_url.get(url.rstrip("/"))


class SearchParams(BaseModel):
    query: str = Field(description="Focused web or corpus search query.")


class SearchTool(Tool):
    name = "search"
    description = (
        "Find candidate web sources for a query.\n\n"
        "Use this for discovery. The returned titles and snippets help select "
        "candidate URLs, but must not be treated as verified source evidence."
    )
    params_model = SearchParams
    category = "read"

    def __init__(
        self,
        config: ToolsServiceConfig,
        asset_store: WebAssetStore,
        work_dir: str = ".",
        mode: ResearchMode = ResearchMode.STANDARD,
    ) -> None:
        self.config = config
        self.asset_store = asset_store
        self.work_dir = work_dir
        self.mode = mode
        self._fallback = LocalCorpusFallback(Path(work_dir) / config.fallback_corpus_path)
        self._zhipu_bridge: Any = None
        if config.use_zhipu_mcp:
            from drtulu_agent.mcp_client import ZhipuWebMCPBridge

            self._zhipu_bridge = ZhipuWebMCPBridge(
                api_key=config.resolve_zhipu_key(),
                search_mcp_url=config.zhipu_search_mcp_url,
                reader_mcp_url=config.zhipu_reader_mcp_url,
                timeout=min(35.0, config.timeout),
                content_size=config.zhipu_content_size,
                location=config.zhipu_location,
            )
        self.used_fallback: bool = False
        self.active_backend: str = "zhipu-mcp" if self._zhipu_bridge else "drtulu-http"
        self._sync_description()

    def set_mode(self, mode: ResearchMode) -> None:
        self.mode = mode
        self._sync_description()

    def _sync_description(self) -> None:
        if self.mode == ResearchMode.DOC_ID:
            self.description = (
                "Find candidate documents for a query. Titles and snippets are leads, "
                "not verified evidence. Results include stable document IDs such as doc1. "
                "Inspect them with webterminal."
            )
        else:
            self.description = (
                "Find candidate web sources for a query.\n\n"
                "Use this for discovery. The returned titles and snippets help select "
                "candidate URLs, but must not be treated as verified source evidence."
            )

    def is_concurrency_safe(self, args: dict[str, Any]) -> bool:
        return True

    async def _fetch_remote(self, query: str) -> list[dict[str, Any]]:
        if self._zhipu_bridge is not None:
            results = await self._zhipu_bridge.search(query, num_results=self.config.num_results)
            self.used_fallback = False
            self.active_backend = "zhipu-mcp"
            return results

        payload = {
            "mode": "query",
            "query": query,
            "num_results": self.config.num_results,
        }
        is_local = "127.0.0.1" in self.config.search_url or "localhost" in self.config.search_url
        last_exc: Exception | None = None
        for _ in range(max(1, self.config.max_retries)):
            try:
                async with httpx.AsyncClient(
                    timeout=self.config.timeout, trust_env=not is_local
                ) as client:
                    resp = await client.post(self.config.search_url, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                inner = data.get("data") if isinstance(data, dict) else None
                if isinstance(inner, dict):
                    results = inner.get("organic") or inner.get("results") or []
                elif isinstance(data, dict):
                    results = data.get("results") or []
                else:
                    results = []
                self.used_fallback = False
                self.active_backend = "drtulu-http"
                return [r for r in results if isinstance(r, dict)]
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        return []

    async def execute(self, params: BaseModel, *, result_limit: int | None = None) -> ToolResult:
        p: SearchParams = params  # type: ignore[assignment]
        self.asset_store.record_search_attempt()
        query = p.query.strip()
        if not query:
            self.asset_store.record_failure()
            return ToolResult(output="Error: search query must not be empty.", is_error=True)

        results: list[dict[str, Any]]
        try:
            results = await self._fetch_remote(query)
        except Exception as exc:
            if self.config.enable_local_fallback:
                results = self._fallback.search(query, self.config.num_results)
                self.used_fallback = True
            else:
                self.asset_store.record_failure()
                return ToolResult(
                    output=f"search execution request failed: {type(exc).__name__}: {exc}",
                    is_error=True,
                )

        if result_limit is not None:
            results = results[:result_limit]

        use_doc_id = self.mode == ResearchMode.DOC_ID
        top_urls: list[str] = []
        rendered: list[str] = []

        for item in results:
            title = str(item.get("title") or "Untitled result").strip()
            snippet = str(item.get("snippet") or item.get("description") or "").strip()
            url = str(item.get("link") or item.get("url") or "").strip()
            lines = [f"**{title}**"]
            if snippet:
                lines.append(snippet)
            if url:
                top_urls.append(url)
                ref = self.asset_store.record_search_hit(
                    url=url, title=title, snippet=snippet, use_doc_id=use_doc_id
                )
                lines.append(f"ID: {ref}" if use_doc_id else f"Source: {url}")
            rendered.append("\n".join(lines))

        self.asset_store.record_query(query, len(results), top_urls)

        if not rendered:
            return ToolResult(output=json.dumps({"results": [], "query": query}, ensure_ascii=False))
        return ToolResult(output="\n\n".join(rendered), candidate_urls=top_urls)
