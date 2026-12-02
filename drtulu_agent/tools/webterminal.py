"""DR-Tulu2 `webterminal` tool with rollout page cache and safe pure-Python pipeline fallback."""

from __future__ import annotations

import json
import re
import shlex
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from drtulu_agent.config import ResearchMode, ToolsServiceConfig
from drtulu_agent.tools.base import Tool, ToolResult
from drtulu_agent.tools.document_refs import DocumentReferenceError, WebAssetStore
from drtulu_agent.tools.search import LocalCorpusFallback

_BROWSE_RE = re.compile(r"^\s*browse\s+([^\s|]+)(?:\s*\|\s*(.+))?\s*$")
_BRE_OPERATORS = frozenset("(){}+?|")
_BRE_TOKENS = re.compile(r"\[\^?\]?(?:\\.|[^\\\]])*\]|\\.|[(){}+?|]")
_GREP_MODES = {"F": "fixed", "G": "basic", "E": "extended", "P": "extended"}


def _is_public_web_url(url: str) -> bool:
    """Reject private-address literals and non-web schemes for automatic reads."""
    if not url or len(url) > 4096 or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".").lower()
        if parts.scheme not in ("http", "https") or not host or parts.username is not None:
            return False
        # Validate a nonempty port when one is present.
        _ = parts.port
    except ValueError:
        return False

    try:
        address = ip_address(host)
    except ValueError:
        return (
            "." in host
            and not host.endswith((".localhost", ".local", ".internal"))
            and not re.fullmatch(r"[0-9.]+", host)
        )
    return address.is_global and not address.is_multicast and not address.is_reserved


def _translate_basic_regex(pattern: str) -> str:
    """Translate common GNU grep BRE operators without changing character classes."""
    def translate(match: re.Match[str]) -> str:
        token = match[0]
        if token.startswith("\\") and token[1] in _BRE_OPERATORS:
            return token[1]
        if token in _BRE_OPERATORS:
            return re.escape(token)
        return token

    return _BRE_TOKENS.sub(translate, pattern)


def _split_pipeline_stages(pipeline: str) -> list[list[str]]:
    """Split a shell pipeline (`rg -n foo | head -n 40`) into argv stages safely."""
    sentinel = "\ue100"
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in pipeline:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
            continue
        if ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None
            buf.append(ch)
        elif ch == "|" and quote is None:
            buf.append(sentinel)
        else:
            buf.append(ch)
    stages: list[list[str]] = []
    for raw_stage in "".join(buf).split(sentinel):
        s = raw_stage.strip()
        if not s:
            continue
        stages.append(shlex.split(s, posix=True))
    return stages


def execute_local_pipeline(contents: str, pipeline: str) -> tuple[bool, str, str, int]:
    """Pure-Python execution of standard DR-Tulu2 inspection pipelines (`rg`, `grep`, `head`, `tail`, `sed`, `wc`, `cat`).

    Used automatically when the Docker `/terminal` container at :1214 is offline.
    Never spawns host shell processes, keeping execution fast, cross-platform (Windows/Linux), and safe.
    """
    if not pipeline.strip():
        return True, contents, "", 0

    try:
        stages = _split_pipeline_stages(pipeline)
    except ValueError as exc:
        return False, "", f"Pipeline syntax error: {exc}", 2

    current = contents
    for argv in stages:
        if not argv:
            continue
        cmd = Path(argv[0]).name.lower()
        args = argv[1:]

        if cmd == "cat":
            if "-n" in args:
                lines = current.splitlines()
                current = "\n".join(f"{i:6d}\t{line}" for i, line in enumerate(lines, 1))
                if current:
                    current += "\n"
            continue

        elif cmd in ("head", "tail"):
            count = 10
            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-n", "--lines") and i + 1 < len(args):
                    try:
                        count = abs(int(args[i + 1]))
                    except ValueError:
                        return False, "", f"{cmd}: invalid line count '{args[i + 1]}'", 1
                    i += 2
                elif a.startswith("-n") and len(a) > 2:
                    count = abs(int(a[2:]))
                    i += 1
                elif a.startswith("--lines="):
                    count = abs(int(a.split("=", 1)[1]))
                    i += 1
                elif re.fullmatch(r"-[0-9]+", a):
                    count = abs(int(a[1:]))
                    i += 1
                elif a in ("-c", "--bytes") and i + 1 < len(args):
                    bcount = abs(int(args[i + 1]))
                    current = current[:bcount] if cmd == "head" else current[-bcount:]
                    count = -1
                    i += 2
                else:
                    i += 1
            if count >= 0:
                lines = current.splitlines(keepends=True)
                selected = lines[:count] if cmd == "head" else lines[-count:] if count > 0 else []
                current = "".join(selected)

        elif cmd in ("rg", "grep", "egrep", "fgrep"):
            ignore_case = False
            line_numbers = False
            invert = False
            regex_mode = {"grep": "basic", "fgrep": "fixed"}.get(cmd, "extended")
            before_ctx = 0
            after_ctx = 0
            max_count = 0
            count_only = False
            patterns: list[str] = []

            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-i", "--ignore-case"):
                    ignore_case = True
                elif a in ("-n", "--line-number"):
                    line_numbers = True
                elif a in ("-v", "--invert-match"):
                    invert = True
                elif a == "--fixed-strings":
                    regex_mode = "fixed"
                elif a == "--basic-regexp":
                    regex_mode = "basic"
                elif a in ("--extended-regexp", "--perl-regexp"):
                    regex_mode = "extended"
                elif a in ("-c", "--count"):
                    count_only = True
                elif a in ("-C", "--context") and i + 1 < len(args):
                    before_ctx = after_ctx = max(0, int(args[i + 1]))
                    i += 1
                elif a.startswith("-C") and a[2:].isdigit():
                    before_ctx = after_ctx = int(a[2:])
                elif a in ("-A", "--after-context") and i + 1 < len(args):
                    after_ctx = max(0, int(args[i + 1]))
                    i += 1
                elif a in ("-B", "--before-context") and i + 1 < len(args):
                    before_ctx = max(0, int(args[i + 1]))
                    i += 1
                elif a in ("-m", "--max-count") and i + 1 < len(args):
                    max_count = max(0, int(args[i + 1]))
                    i += 1
                elif a in ("-e", "--regexp") and i + 1 < len(args):
                    patterns.append(args[i + 1])
                    i += 1
                elif a.startswith("-") and len(a) > 1 and all(f in "invFEGPc" for f in a[1:]):
                    for flag in a[1:]:
                        if flag == "i":
                            ignore_case = True
                        elif flag == "n":
                            line_numbers = True
                        elif flag == "v":
                            invert = True
                        elif flag in _GREP_MODES:
                            regex_mode = _GREP_MODES[flag]
                        elif flag == "c":
                            count_only = True
                elif not a.startswith("-"):
                    patterns.append(a)
                i += 1

            if not patterns:
                return False, "", f"{cmd}: missing search pattern", 2

            if regex_mode == "fixed":
                patterns = [re.escape(p) for p in patterns]
            elif regex_mode == "basic":
                patterns = [_translate_basic_regex(p) for p in patterns]
            flags = re.IGNORECASE if ignore_case else 0
            try:
                regexes = [re.compile(p, flags) for p in patterns]
            except re.error as exc:
                return False, "", f"{cmd}: regex parse error: {exc}", 2

            lines = current.splitlines()
            matched_indices: list[int] = []
            for idx, line in enumerate(lines):
                hit = any(regex.search(line) for regex in regexes)
                if invert:
                    hit = not hit
                if hit:
                    matched_indices.append(idx)
                    if max_count and len(matched_indices) >= max_count:
                        break

            if count_only:
                current = f"{len(matched_indices)}\n"
                continue

            if not matched_indices:
                return True, "", "", 1

            include_set: set[int] = set()
            for m_idx in matched_indices:
                for k in range(max(0, m_idx - before_ctx), min(len(lines), m_idx + after_ctx + 1)):
                    include_set.add(k)
            matched_set = set(matched_indices)
            out_lines: list[str] = []
            for idx in sorted(include_set):
                if line_numbers:
                    sep = ":" if idx in matched_set else "-"
                    out_lines.append(f"{idx + 1}{sep}{lines[idx]}")
                else:
                    out_lines.append(lines[idx])
            current = "\n".join(out_lines) + ("\n" if out_lines else "")

        elif cmd == "sed":
            # Support common `sed -n '10,50p'` / `sed -n '25p'`
            expr = args[-1] if args else ""
            m_range = re.fullmatch(r"(\d+),(\d+)p", expr.strip())
            m_single = re.fullmatch(r"(\d+)p", expr.strip())
            lines = current.splitlines(keepends=True)
            if m_range:
                start_l = max(1, int(m_range.group(1)))
                end_l = int(m_range.group(2))
                current = "".join(lines[start_l - 1 : end_l])
            elif m_single:
                ln = max(1, int(m_single.group(1)))
                current = lines[ln - 1] if ln <= len(lines) else ""
            else:
                return False, "", f"sed: unsupported expression '{expr}' in local fallback", 1

        elif cmd == "wc":
            if "-l" in args:
                current = f"{len(current.splitlines())}\n"
            elif "-c" in args:
                current = f"{len(current)}\n"
            else:
                l_cnt = len(current.splitlines())
                w_cnt = len(current.split())
                c_cnt = len(current)
                current = f"{l_cnt} {w_cnt} {c_cnt}\n"

        else:
            return False, "", f"required command is unavailable in local fallback: {cmd}", 127

    return True, current, "", 0


def format_terminal_tool_output(
    *,
    success: bool,
    stdout: str,
    stderr: str,
    exit_code: int,
    execution_time: float,
    truncation: int,
) -> str:
    truncated = False
    truncated_chars = 0
    if truncation > 0 and len(stdout) > truncation:
        truncated = True
        truncated_chars = len(stdout) - truncation
        stdout = stdout[:truncation]
    payload = {
        "execution_time": round(execution_time, 6),
        "exit_code": exit_code,
        "stderr": stderr,
        "stdout": stdout,
        "success": success,
        "truncated": truncated,
        "truncated_characters": truncated_chars,
    }
    return json.dumps(payload, ensure_ascii=False)


class WebTerminalParams(BaseModel):
    command: str = Field(
        description="A single-line `browse <url>` command, optionally followed by a shell pipeline such as `browse <url> | rg -n -i pattern`."
    )


class WebTerminalTool(Tool):
    name = "webterminal"
    description = (
        "Open a source URL and inspect its page contents with a terminal pipeline.\n\n"
        "Use this after search: a search snippet is only a lead. Inspect the "
        "source itself with commands such as `browse <url> | rg -n -i pattern`."
    )
    params_model = WebTerminalParams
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
        self._sync_description()

    def set_mode(self, mode: ResearchMode) -> None:
        self.mode = mode
        self._sync_description()

    def _sync_description(self) -> None:
        if self.mode == ResearchMode.DOC_ID:
            self.description = (
                "Open a document ID returned by search and inspect its content. Use browse doc1 "
                "or a focused pipeline such as browse doc1 | rg -n -i pattern. Only IDs from this rollout "
                "are accepted; URLs are not browse targets."
            )
        else:
            self.description = (
                "Open a source URL and inspect its page contents with a terminal pipeline.\n\n"
                "Use this after search: a search snippet is only a lead. Inspect the "
                "source itself with commands such as `browse <url> | rg -n -i pattern`."
            )

    def is_concurrency_safe(self, args: dict[str, Any]) -> bool:
        return True

    async def _fetch_page(self, url: str, *, automatic: bool = False) -> tuple[str, str]:
        cached = self.asset_store.get_page(url)
        if cached is not None:
            return cached

        if self._zhipu_bridge is not None:
            try:
                title, content = await self._zhipu_bridge.fetch_page(url, allow_direct_http=not automatic)
                self.asset_store.put_page(url, title, content)
                return title, content
            except Exception:
                if self.config.enable_local_fallback:
                    doc = self._fallback.get_by_url(url)
                    if doc is not None and doc["content"].strip():
                        self.asset_store.put_page(url, doc["title"], doc["content"])
                        return doc["title"], doc["content"]
                raise

        payload = {"mode": "url", "url": url}
        is_local = "127.0.0.1" in self.config.search_url or "localhost" in self.config.search_url
        try:
            async with httpx.AsyncClient(
                timeout=self.config.timeout, trust_env=not is_local
            ) as client:
                resp = await client.post(self.config.search_url, json=payload)
                if resp.status_code == 404:
                    raise FileNotFoundError(f"URL not found in corpus: {url}")
                resp.raise_for_status()
                body = resp.json()
            if isinstance(body, dict) and body.get("success") is False:
                raise RuntimeError(str(body.get("error") or f"Failed to fetch {url}"))
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(data, dict):
                raise RuntimeError(f"Invalid page payload for {url}")
            title = str(data.get("title") or "").strip()
            content = str(data.get("content") or "")
            self.asset_store.put_page(url, title, content)
            return title, content
        except FileNotFoundError:
            raise
        except Exception as exc:
            if self.config.enable_local_fallback:
                doc = self._fallback.get_by_url(url)
                if doc is not None:
                    self.used_fallback = True
                    self.asset_store.put_page(url, doc["title"], doc["content"])
                    return doc["title"], doc["content"]
                raise FileNotFoundError(f"URL not found in local fallback corpus: {url}") from exc
            raise

    async def read_candidate(self, url: str, *, excerpt_chars: int) -> ToolResult:
        """Read a search candidate without executing a model-supplied pipeline."""
        self.asset_store.record_browse_attempt()
        t0 = time.monotonic()
        stdout = stderr = ""
        try:
            async with asyncio.timeout(min(45.0, max(1.0, self.config.timeout))):
                if _is_public_web_url(url):
                    _, contents = await self._fetch_page(url, automatic=True)
                else:
                    # A URL-like identifier is safe when it names a record in the local corpus.
                    doc = self._fallback.get_by_url(url) if self.config.enable_local_fallback else None
                    if doc is None:
                        raise ValueError("Automatic reading requires a public HTTP(S) URL or a local corpus record")
                    contents = doc["content"]
                    if contents.strip():
                        self.asset_store.put_page(url, doc["title"], contents)
            stdout = contents.strip()
            if not stdout:
                raise ValueError("No readable text returned")
        except Exception as exc:
            stderr = (str(exc).strip() or type(exc).__name__)[:400]
            self.asset_store.record_failure()
        else:
            self.asset_store.record_inspection(url, excerpt=stdout[:excerpt_chars])

        return ToolResult(
            output=format_terminal_tool_output(
                success=not stderr, stdout=stdout, stderr=stderr,
                exit_code=1 if stderr else 0, execution_time=time.monotonic() - t0,
                truncation=excerpt_chars,
            ),
            is_error=bool(stderr),
        )

    async def _run_pipeline(self, contents: str, pipeline: str) -> tuple[bool, str, str, int, float]:
        t0 = time.monotonic()
        if not pipeline:
            return True, contents, "", 0, time.monotonic() - t0

        is_local = "127.0.0.1" in self.config.terminal_url or "localhost" in self.config.terminal_url
        try:
            async with httpx.AsyncClient(
                timeout=min(5.0, self.config.timeout), trust_env=not is_local
            ) as client:
                resp = await client.post(
                    self.config.terminal_url,
                    json={"command": pipeline, "contents": contents},
                )
                resp.raise_for_status()
                res = resp.json()
            self.used_fallback = False
            return (
                bool(res.get("success", res.get("exit_code", 0) == 0)),
                str(res.get("stdout") or ""),
                str(res.get("stderr") or ""),
                int(res.get("exit_code", 0)),
                float(res.get("execution_time") or (time.monotonic() - t0)),
            )
        except Exception as exc:
            if self.config.enable_local_fallback:
                self.used_fallback = True
                ok, stdout, stderr, code = execute_local_pipeline(contents, pipeline)
                return ok, stdout, stderr, code, time.monotonic() - t0
            return False, "", f"terminal service failed: {exc}", 1, time.monotonic() - t0

    async def execute(self, params: BaseModel) -> ToolResult:
        p: WebTerminalParams = params  # type: ignore[assignment]
        self.asset_store.record_browse_attempt()
        t0 = time.monotonic()
        raw_cmd = p.command

        if "\n" in raw_cmd or "\r" in raw_cmd:
            self.asset_store.record_failure()
            return ToolResult(
                output=format_terminal_tool_output(
                    success=False,
                    stdout="",
                    stderr="webterminal command must be a single line without newlines.",
                    exit_code=2,
                    execution_time=time.monotonic() - t0,
                    truncation=self.config.terminal_truncation,
                ),
                is_error=True,
            )

        resolved_cmd = raw_cmd
        if self.mode == ResearchMode.DOC_ID:
            try:
                resolved_cmd = self.asset_store.documents.resolve_command(raw_cmd)
            except DocumentReferenceError as exc:
                self.asset_store.record_failure()
                return ToolResult(
                    output=format_terminal_tool_output(
                        success=False,
                        stdout="",
                        stderr=str(exc),
                        exit_code=1,
                        execution_time=time.monotonic() - t0,
                        truncation=self.config.terminal_truncation,
                    ),
                    is_error=True,
                )

        m = _BROWSE_RE.match(resolved_cmd)
        if not m:
            self.asset_store.record_failure()
            return ToolResult(
                output=format_terminal_tool_output(
                    success=False,
                    stdout="",
                    stderr="Command must start with `browse <url>` (for example: `browse https://example.org | head -n 50`).",
                    exit_code=2,
                    execution_time=time.monotonic() - t0,
                    truncation=self.config.terminal_truncation,
                ),
                is_error=True,
            )

        url = m.group(1)
        pipeline = (m.group(2) or "").strip()

        try:
            _title, page_content = await self._fetch_page(url)
        except Exception as exc:
            self.asset_store.record_failure()
            detail = str(exc).strip() or type(exc).__name__
            return ToolResult(
                output=format_terminal_tool_output(
                    success=False,
                    stdout="",
                    stderr=f"Page fetch failed: {detail}",
                    exit_code=1,
                    execution_time=time.monotonic() - t0,
                    truncation=self.config.terminal_truncation,
                ),
                is_error=True,
            )

        ok, stdout, stderr, exit_code, elapsed = await self._run_pipeline(page_content, pipeline)
        if ok:
            self.asset_store.record_inspection(url, excerpt=stdout)
        else:
            self.asset_store.record_failure()

        formatted = format_terminal_tool_output(
            success=ok,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            execution_time=elapsed,
            truncation=self.config.terminal_truncation,
        )
        return ToolResult(output=formatted, is_error=not ok)
