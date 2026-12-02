"""Configuration management for Deep Search Agent Harness."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

_ENV_VAR_RE = re.compile(r"\$\{([^}]+)\}")


def resolve_env_vars(value: str) -> str:
    return _ENV_VAR_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)


class ResearchMode(str, Enum):
    """Operating mode of the DR-Tulu2 research agent."""

    STANDARD = "standard"  # Full 150-call budget, raw URL browsing
    DOC_ID = "doc_id"      # Strict rollout-local doc1..docN reference mode
    FAST = "fast"          # Fast subagent mode (compact 25-call budget)
    EXHAUSTIVE = "exhaustive"  # Attempt every unique search candidate in this request.


@dataclass
class SamplingConfig:
    """Sampling defaults aligned with DR-Tulu2 official Qwen3.5 release."""

    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 20
    min_p: float = 0.0
    presence_penalty: float = 1.5
    repetition_penalty: float = 1.0

    def to_extra_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if self.top_k > 0:
            body["top_k"] = self.top_k
        if self.min_p >= 0.0:
            body["min_p"] = self.min_p
        if self.presence_penalty != 0.0:
            body["presence_penalty"] = self.presence_penalty
        if self.repetition_penalty != 1.0:
            body["repetition_penalty"] = self.repetition_penalty
        return body


@dataclass
class ProviderConfig:
    """LLM endpoint configuration (defaults to local vLLM serving DR-Tulu2-4B)."""

    name: str = "dr-tulu2-local"
    protocol: str = "openai-compat"
    base_url: str = "http://127.0.0.1:8000/v1"
    model: str = "/model"
    api_key: str = "local"
    thinking: bool = True
    thinking_retention: str = "tool_cycle"  # "tool_cycle" | "all" | "none"
    context_window: int = 131_072
    max_output_tokens: int = 16_384
    sampling: SamplingConfig = field(default_factory=SamplingConfig)
    _fetched_context_window: int = field(default=0, repr=False)

    def resolve_api_key(self) -> str:
        if self.api_key:
            resolved = resolve_env_vars(self.api_key)
            if resolved and not resolved.startswith("${"):
                return resolved
        if self.protocol == "anthropic":
            return os.environ.get("ANTHROPIC_API_KEY", "")
        return (
            os.environ.get("VLLM_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or "local"
        )

    def set_fetched_context_window(self, window: int) -> None:
        if window > 0:
            self._fetched_context_window = window

    def get_context_window(self) -> int:
        if self.context_window > 0:
            return self.context_window
        if self._fetched_context_window > 0:
            return self._fetched_context_window
        lower = self.model.lower()
        if "tulu" in lower or "qwen" in lower or "/model" in lower:
            return 131_072
        if "claude" in lower:
            return 200_000
        return 128_000

    def get_max_output_tokens(self) -> int:
        if self.max_output_tokens > 0:
            return self.max_output_tokens
        return 16_384 if self.thinking else 8_192


@dataclass
class MCPServerEntry:
    """External MCP server configuration (supports streamable-http and stdio)."""

    name: str
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    trust_env: bool = False


@dataclass
class ToolsServiceConfig:
    """DR-Tulu2 search and webterminal backend endpoints and budgets.

    `search_backend` options:
    - `"zhipu-mcp"`: Live web via Zhipu `web-search-prime` + `web-reader` Remote MCP servers
    - `"drtulu-http"`: Local BM25 / Serper+Jina service at `search_url` (:1214)
    - `"auto"`: Uses `zhipu-mcp` when `zhipu_api_key` is set, otherwise `drtulu-http` + local fallback
    """

    search_backend: str = "auto"  # "zhipu-mcp" | "drtulu-http" | "auto"
    zhipu_api_key: str = ""
    zhipu_search_mcp_url: str = "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
    zhipu_reader_mcp_url: str = "https://open.bigmodel.cn/api/mcp/web_reader/mcp"
    zhipu_content_size: str = "medium"
    zhipu_location: str = "cn"
    search_url: str = "http://127.0.0.1:1214/search"
    terminal_url: str = "http://127.0.0.1:1214/terminal"
    health_url: str = "http://127.0.0.1:1214/health"
    num_results: int = 10
    terminal_truncation: int = 10_000
    timeout: float = 65.0
    max_retries: int = 2
    max_tool_calls: int = 150
    max_turns: int = 152
    fast_max_tool_calls: int = 25
    token_budget_warning_fraction: float = 0.10
    turn_budget_warning_fraction: float = 0.10
    enable_local_fallback: bool = True
    fallback_corpus_path: str = "demo/corpus.jsonl"

    def resolve_zhipu_key(self) -> str:
        raw = resolve_env_vars(self.zhipu_api_key).strip()
        if raw and not raw.startswith("${"):
            return raw
        return os.environ.get("ZHIPU_API_KEY", "").strip()

    @property
    def use_zhipu_mcp(self) -> bool:
        if self.search_backend == "zhipu-mcp":
            return bool(self.resolve_zhipu_key())
        if self.search_backend == "auto":
            return bool(self.resolve_zhipu_key())
        return False


@dataclass
class CompactConfig:
    """Two-layer context compression settings for 128K research sessions."""

    max_single_tool_chars: int = 24_000
    aggregate_turn_char_limit: int = 80_000
    preview_chars: int = 2_000

    summary_output_reserve: int = 12_000
    auto_safety_margin: int = 12_000
    manual_safety_margin: int = 3_000
    keep_recent_tokens: int = 8_000
    min_keep_messages: int = 4
    keep_max_tokens: int = 32_000
    min_summarize_prefix_tokens: int = 1_500
    circuit_breaker_max_failures: int = 3


@dataclass
class SubagentServerConfig:
    """Settings when DR-Tulu2 runs as an HTTP or MCP subagent server."""

    host: str = "127.0.0.1"
    port: int = 18080
    default_max_tool_calls: int = 40
    max_concurrency: int = 4


@dataclass
class VLLMAutoStartConfig:
    """Auto-start settings for local DR-Tulu2-4B vLLM inside WSL2."""

    enabled: bool = True
    wsl_distro: str = "drtulu2"
    # Fixed checkout paths for the reference Windows/WSL deployment.
    # When relocating it, update these settings and the WSL scripts' ROOT together.
    wsl_root: str = "/mnt/d/dr-tulu2"
    stop_script: str = "/mnt/d/dr-tulu2/scripts/stop-stack.sh"
    log_path: str = "logs/model.log"
    host_bind: str = "0.0.0.0"
    gpu_memory_utilization: float = 0.65
    max_model_len: int = 131_072
    start_demo_tools: bool = False
    startup_timeout_s: int = 600


@dataclass
class AppConfig:
    providers: list[ProviderConfig] = field(default_factory=lambda: [ProviderConfig()])
    research_mode: ResearchMode = ResearchMode.STANDARD
    tools: ToolsServiceConfig = field(default_factory=ToolsServiceConfig)
    compact: CompactConfig = field(default_factory=CompactConfig)
    subagent_server: SubagentServerConfig = field(default_factory=SubagentServerConfig)
    vllm_autostart: VLLMAutoStartConfig = field(default_factory=VLLMAutoStartConfig)
    mcp_servers: list[MCPServerEntry] = field(default_factory=list)

    @property
    def primary_provider(self) -> ProviderConfig:
        return self.providers[0] if self.providers else ProviderConfig()


def _parse_provider(raw: dict[str, Any]) -> ProviderConfig:
    sampling_raw = raw.get("sampling") or {}
    sampling = SamplingConfig(
        temperature=float(sampling_raw.get("temperature", 1.0)),
        top_p=float(sampling_raw.get("top_p", 0.95)),
        top_k=int(sampling_raw.get("top_k", 20)),
        min_p=float(sampling_raw.get("min_p", 0.0)),
        presence_penalty=float(sampling_raw.get("presence_penalty", 1.5)),
        repetition_penalty=float(sampling_raw.get("repetition_penalty", 1.0)),
    )
    return ProviderConfig(
        name=str(raw.get("name", "dr-tulu2-local")),
        protocol=str(raw.get("protocol", "openai-compat")),
        base_url=resolve_env_vars(str(raw.get("base_url", "http://127.0.0.1:8000/v1"))),
        model=resolve_env_vars(str(raw.get("model", "/model"))),
        api_key=str(raw.get("api_key", "local")),
        thinking=bool(raw.get("thinking", True)),
        thinking_retention=str(raw.get("thinking_retention", "tool_cycle")),
        context_window=int(raw.get("context_window", 131_072)),
        max_output_tokens=int(raw.get("max_output_tokens", 16_384)),
        sampling=sampling,
    )


def _extract_bearer_token(headers: dict[str, str]) -> str:
    for k, v in headers.items():
        if k.lower() == "authorization":
            resolved = resolve_env_vars(str(v)).strip()
            if resolved.lower().startswith("bearer "):
                return resolved[7:].strip()
            return resolved
    return ""


def load_config(path: Path | str | None = None, work_dir: str | Path | None = None) -> AppConfig:
    base_dir = Path(work_dir) if work_dir else Path.cwd()
    candidates: list[Path] = []
    if path is not None:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Config file not found: {p}")
        candidates.append(p)
    else:
        candidates.extend([
            Path.home() / ".drtulu" / "config.yaml",
            base_dir / ".drtulu" / "config.yaml",
            base_dir / ".drtulu" / "config.local.yaml",
        ])

    merged_raw: dict[str, Any] = {}
    for candidate in candidates:
        if candidate.is_file():
            loaded = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict):
                merged_raw.update(loaded)

    providers_raw = merged_raw.get("providers")
    if isinstance(providers_raw, list) and providers_raw:
        providers = [_parse_provider(p) for p in providers_raw if isinstance(p, dict)]
    else:
        default_provider = ProviderConfig(
            base_url=os.environ.get("DRTULU_MODEL_URL", "http://127.0.0.1:8000/v1"),
            model=os.environ.get("DRTULU_MODEL_NAME", "/model"),
            api_key=os.environ.get("DRTULU_API_KEY", "local"),
            context_window=int(os.environ.get("DRTULU_CONTEXT_WINDOW", "131072")),
        )
        providers = [default_provider]

    mcp_entries: list[MCPServerEntry] = []
    inferred_zhipu_key = ""
    inferred_search_mcp_url = ""
    inferred_reader_mcp_url = ""
    for item in merged_raw.get("mcp_servers") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        entry = MCPServerEntry(
            name=str(item["name"]),
            url=resolve_env_vars(str(item["url"])) if item.get("url") else None,
            headers={str(k): str(v) for k, v in (item.get("headers") or {}).items()},
            command=str(item["command"]) if item.get("command") else None,
            args=[str(a) for a in (item.get("args") or [])],
            env={str(k): str(v) for k, v in (item.get("env") or {}).items()},
            trust_env=bool(item.get("trust_env", False)),
        )
        mcp_entries.append(entry)
        if entry.url and "web_search_prime" in entry.url:
            inferred_search_mcp_url = entry.url
            tok = _extract_bearer_token(entry.headers)
            if tok:
                inferred_zhipu_key = tok
        elif entry.url and "web_reader" in entry.url:
            inferred_reader_mcp_url = entry.url
            if not inferred_zhipu_key:
                tok = _extract_bearer_token(entry.headers)
                if tok:
                    inferred_zhipu_key = tok

    tools_raw = merged_raw.get("tools") or {}
    search_root = os.environ.get("DRTULU_SEARCH_ROOT", "").rstrip("/")
    default_search = f"{search_root}/search" if search_root else "http://127.0.0.1:1214/search"
    default_terminal = f"{search_root}/terminal" if search_root else "http://127.0.0.1:1214/terminal"
    default_health = f"{search_root}/health" if search_root else "http://127.0.0.1:1214/health"

    zhipu_key = str(tools_raw.get("zhipu_api_key") or inferred_zhipu_key or os.environ.get("ZHIPU_API_KEY", ""))

    tools_cfg = ToolsServiceConfig(
        search_backend=str(tools_raw.get("search_backend", "auto")),
        zhipu_api_key=zhipu_key,
        zhipu_search_mcp_url=str(
            tools_raw.get("zhipu_search_mcp_url")
            or inferred_search_mcp_url
            or "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
        ),
        zhipu_reader_mcp_url=str(
            tools_raw.get("zhipu_reader_mcp_url")
            or inferred_reader_mcp_url
            or "https://open.bigmodel.cn/api/mcp/web_reader/mcp"
        ),
        zhipu_content_size=str(tools_raw.get("zhipu_content_size", "medium")),
        zhipu_location=str(tools_raw.get("zhipu_location", "cn")),
        search_url=resolve_env_vars(str(tools_raw.get("search_url", default_search))),
        terminal_url=resolve_env_vars(str(tools_raw.get("terminal_url", default_terminal))),
        health_url=resolve_env_vars(str(tools_raw.get("health_url", default_health))),
        num_results=int(tools_raw.get("num_results", 10)),
        terminal_truncation=int(tools_raw.get("terminal_truncation", 10_000)),
        timeout=float(tools_raw.get("timeout", 65.0)),
        max_retries=int(tools_raw.get("max_retries", 2)),
        max_tool_calls=int(tools_raw.get("max_tool_calls", 150)),
        max_turns=int(tools_raw.get("max_turns", 152)),
        fast_max_tool_calls=int(tools_raw.get("fast_max_tool_calls", 25)),
        token_budget_warning_fraction=float(tools_raw.get("token_budget_warning_fraction", 0.10)),
        turn_budget_warning_fraction=float(tools_raw.get("turn_budget_warning_fraction", 0.10)),
        enable_local_fallback=bool(tools_raw.get("enable_local_fallback", True)),
        fallback_corpus_path=str(tools_raw.get("fallback_corpus_path", "demo/corpus.jsonl")),
    )

    compact_raw = merged_raw.get("compact") or {}
    compact_cfg = CompactConfig(
        max_single_tool_chars=int(compact_raw.get("max_single_tool_chars", 24_000)),
        aggregate_turn_char_limit=int(compact_raw.get("aggregate_turn_char_limit", 80_000)),
        preview_chars=int(compact_raw.get("preview_chars", 2_000)),
        summary_output_reserve=int(compact_raw.get("summary_output_reserve", 12_000)),
        auto_safety_margin=int(compact_raw.get("auto_safety_margin", 12_000)),
        manual_safety_margin=int(compact_raw.get("manual_safety_margin", 3_000)),
        keep_recent_tokens=int(compact_raw.get("keep_recent_tokens", 8_000)),
        min_keep_messages=int(compact_raw.get("min_keep_messages", 4)),
        keep_max_tokens=int(compact_raw.get("keep_max_tokens", 32_000)),
        min_summarize_prefix_tokens=int(compact_raw.get("min_summarize_prefix_tokens", 1_500)),
        circuit_breaker_max_failures=int(compact_raw.get("circuit_breaker_max_failures", 3)),
    )

    server_raw = merged_raw.get("subagent_server") or {}
    server_cfg = SubagentServerConfig(
        host=str(server_raw.get("host", "127.0.0.1")),
        port=int(server_raw.get("port", 18080)),
        default_max_tool_calls=int(server_raw.get("default_max_tool_calls", 40)),
        max_concurrency=int(server_raw.get("max_concurrency", 4)),
    )

    vllm_raw = merged_raw.get("vllm_autostart") or {}
    # Keep the default WSL paths here in sync with VLLMAutoStartConfig above.
    vllm_cfg = VLLMAutoStartConfig(
        enabled=bool(vllm_raw.get("enabled", True)),
        wsl_distro=str(vllm_raw.get("wsl_distro", "drtulu2")),
        wsl_root=str(vllm_raw.get("wsl_root", "/mnt/d/dr-tulu2")),
        stop_script=str(vllm_raw.get("stop_script", "/mnt/d/dr-tulu2/scripts/stop-stack.sh")),
        log_path=str(vllm_raw.get("log_path", "logs/model.log")),
        host_bind=str(vllm_raw.get("host_bind", "0.0.0.0")),
        gpu_memory_utilization=float(vllm_raw.get("gpu_memory_utilization", 0.65)),
        max_model_len=int(vllm_raw.get("max_model_len", 131_072)),
        start_demo_tools=bool(vllm_raw.get("start_demo_tools", False)),
        startup_timeout_s=int(vllm_raw.get("startup_timeout_s", 600)),
    )

    mode_str = str(merged_raw.get("research_mode", "standard"))
    try:
        mode = ResearchMode(mode_str)
    except ValueError:
        mode = ResearchMode.STANDARD

    return AppConfig(
        providers=providers,
        research_mode=mode,
        tools=tools_cfg,
        compact=compact_cfg,
        subagent_server=server_cfg,
        vllm_autostart=vllm_cfg,
        mcp_servers=mcp_entries,
    )
