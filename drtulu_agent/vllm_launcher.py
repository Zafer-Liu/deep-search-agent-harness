"""Automatic WSL2 vLLM launcher, keepalive manager, and readiness monitor for DR-Tulu2."""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from drtulu_agent.config import ProviderConfig, VLLMAutoStartConfig

log = logging.getLogger(__name__)


@dataclass
class VLLMStartStatus:
    state: str  # "online" | "starting" | "failed" | "disabled"
    detail: str
    elapsed_s: float = 0.0
    log_tail: str = ""


class VLLMLauncher:
    """Manages local DR-Tulu2-4B vLLM lifecycle inside WSL2 (`drtulu2` distro).

    - Idempotent: checks `http://127.0.0.1:8000/v1/models` first; does nothing if already online.
    - Starts `dockerd` + `drtulu2-inference` container with `--host 0.0.0.0` so Windows
      `127.0.0.1:8000` reaches WSL2 NAT reliably.
    - Keeps a lightweight WSL keepalive process while running so Windows WSL2 does not
      auto-terminate the idle `drtulu2` distro right after startup.
    """

    def __init__(
        self,
        provider: ProviderConfig,
        cfg: VLLMAutoStartConfig,
        work_dir: str = ".",
    ) -> None:
        self.provider = provider
        self.cfg = cfg
        self.work_dir = Path(work_dir)
        self._keepalive_proc: subprocess.Popen[bytes] | None = None
        self._starting: bool = False
        self._start_time: float = 0.0
        self._last_error: str = ""

    @property
    def is_local_endpoint(self) -> bool:
        url = self.provider.base_url.lower()
        return "127.0.0.1" in url or "localhost" in url

    @property
    def is_starting(self) -> bool:
        return self._starting

    @property
    def log_file(self) -> Path:
        p = Path(self.cfg.log_path)
        return p if p.is_absolute() else (self.work_dir / p)

    @property
    def status_file(self) -> Path:
        return self.log_file.parent / "launcher.status"

    async def is_online(self, timeout: float = 2.0) -> tuple[bool, str]:
        models_url = self.provider.base_url.rstrip("/") + "/models"
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.get(models_url)
                if resp.status_code == 200:
                    data = resp.json()
                    ids = [
                        m.get("id", "")
                        for m in data.get("data", [])
                        if isinstance(m, dict)
                    ]
                    return True, f"online ({', '.join(ids) if ids else self.provider.model})"
                return False, f"HTTP {resp.status_code}"
        except Exception:
            return False, "offline"

    def read_log_tail(self, lines: int = 8) -> str:
        lf = self.log_file
        if not lf.is_file():
            return ""
        try:
            raw = lf.read_text(encoding="utf-8", errors="replace").splitlines()
            non_empty = [ln.strip() for ln in raw if ln.strip()]
            return "\n".join(non_empty[-lines:])
        except OSError:
            return ""

    def read_progress_hint(self) -> str:
        tail = self.read_log_tail(lines=6)
        if tail:
            low = tail.lower()
            if "application startup complete" in low:
                return "startup complete"
            if "capturing cudagraph" in low or "cuda graph" in low:
                return "capturing CUDA graphs…"
            if "loading safetensors" in low or "loading weights" in low:
                return "loading model weights…"
            if "initializing" in low or "starting vllm" in low:
                return "initializing vLLM engine…"
            last_line = tail.splitlines()[-1]
            return last_line[:58] + ("…" if len(last_line) > 58 else "")

        try:
            marker = self.status_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            marker = ""
        if marker == "STARTING_DOCKERD":
            return "starting WSL dockerd…"
        if marker == "SYNCING_MODEL_EXT4":
            return "caching 8.5GB model to fast WSL ext4 (one-time)…"
        if marker == "STARTING_VLLM":
            return "creating vLLM GPU container…"
        if marker.startswith("TRIGGERED:"):
            return "vLLM container booted; loading weights…"
        if marker.startswith("ERROR:"):
            return marker
        return "starting WSL dockerd & vLLM…"

    def _build_start_cmd(self) -> list[str]:
        script = f"{self.cfg.wsl_root.rstrip('/')}/scripts/start-vllm.sh"
        args = [
            script,
            self.cfg.host_bind,
            str(self.cfg.gpu_memory_utilization),
            str(self.cfg.max_model_len),
            "1" if self.cfg.start_demo_tools else "0",
        ]
        if sys.platform == "win32":
            return ["wsl", "-d", self.cfg.wsl_distro, "--", "bash", *args]
        return ["bash", *args]

    def _ensure_wsl_keepalive(self) -> None:
        if sys.platform != "win32" or shutil.which("wsl") is None:
            return
        if self._keepalive_proc is not None and self._keepalive_proc.poll() is None:
            return
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._keepalive_proc = subprocess.Popen(
                ["wsl", "-d", self.cfg.wsl_distro, "--", "sleep", "infinity"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError as exc:
            log.debug("WSL keepalive spawn skipped: %s", exc)

    def close(self) -> None:
        if self._keepalive_proc is not None and self._keepalive_proc.poll() is None:
            try:
                self._keepalive_proc.terminate()
            except OSError:
                pass
        self._keepalive_proc = None

    async def trigger_start(self) -> VLLMStartStatus:
        """Start WSL2 dockerd + vLLM container if not already running (non-blocking once triggered)."""
        if not self.cfg.enabled:
            return VLLMStartStatus(state="disabled", detail="vllm_autostart disabled in config")
        if not self.is_local_endpoint:
            return VLLMStartStatus(state="disabled", detail="remote LLM endpoint configured")

        ok, detail = await self.is_online()
        if ok:
            self._starting = False
            return VLLMStartStatus(state="online", detail=detail)

        if sys.platform == "win32" and shutil.which("wsl") is None:
            return VLLMStartStatus(state="failed", detail="`wsl` command not found on Windows")

        self._starting = True
        self._start_time = time.monotonic()
        self._last_error = ""

        # Clear stale status marker and spawn detached WSL launcher (keeps WSL distro awake & streams model.log)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.status_file.write_text("INIT", encoding="utf-8")
        except OSError:
            pass

        cmd = self._build_start_cmd()
        launcher_err_log = self.log_file.parent / "launcher.log"

        try:
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            log_fh = open(launcher_err_log, "wb")  # noqa: SIM115
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
            log_fh.close()
            self._keepalive_proc = proc
        except Exception as exc:
            self._starting = False
            self._last_error = str(exc)
            return VLLMStartStatus(state="failed", detail=str(exc))

        # Brief 3s sanity check to catch immediate launch failures without blocking TUI progress updates
        for _ in range(6):
            try:
                marker = self.status_file.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                marker = ""
            if marker.startswith("ERROR:"):
                self._starting = False
                self._last_error = marker[6:].strip()
                return VLLMStartStatus(state="failed", detail=self._last_error)
            if proc.poll() is not None and proc.returncode != 0:
                self._starting = False
                err_txt = ""
                try:
                    err_txt = (
                        launcher_err_log.read_bytes()
                        .replace(b"\x00", b"")
                        .decode("utf-8", errors="replace")
                        .strip()
                    )
                except OSError:
                    pass
                self._last_error = err_txt or f"launcher exited with code {proc.returncode}"
                return VLLMStartStatus(state="failed", detail=self._last_error)
            await asyncio.sleep(0.5)

        return VLLMStartStatus(
            state="starting",
            detail=self.read_progress_hint(),
            elapsed_s=time.monotonic() - self._start_time,
        )

    async def wait_until_ready(
        self,
        timeout_s: float | None = None,
        poll_interval_s: float = 3.0,
        on_progress: Callable[[VLLMStartStatus], None] | None = None,
    ) -> VLLMStartStatus:
        """Poll `/v1/models` until vLLM is ready or timeout expires."""
        limit = timeout_s if timeout_s is not None else float(self.cfg.startup_timeout_s)
        t0 = self._start_time or time.monotonic()
        deadline = t0 + limit

        while time.monotonic() < deadline:
            ok, detail = await self.is_online(timeout=2.0)
            elapsed = time.monotonic() - t0
            if ok:
                self._starting = False
                st = VLLMStartStatus(state="online", detail=detail, elapsed_s=elapsed)
                if on_progress:
                    on_progress(st)
                return st

            hint = self.read_progress_hint()
            if hint.startswith("ERROR:"):
                self._starting = False
                return VLLMStartStatus(
                    state="failed",
                    detail=hint[6:].strip(),
                    elapsed_s=elapsed,
                    log_tail=self.read_log_tail(lines=8),
                )
            st = VLLMStartStatus(
                state="starting",
                detail=f"{hint} ({elapsed:.0f}s)",
                elapsed_s=elapsed,
                log_tail=self.read_log_tail(lines=4),
            )
            if on_progress:
                on_progress(st)
            await asyncio.sleep(poll_interval_s)

        self._starting = False
        return VLLMStartStatus(
            state="failed",
            detail=f"vLLM did not become ready within {int(limit)}s. Check logs/model.log.",
            elapsed_s=time.monotonic() - t0,
            log_tail=self.read_log_tail(lines=8),
        )

    async def stop(self) -> tuple[bool, str]:
        """Stop vLLM containers in WSL."""
        self._starting = False
        self.close()
        stop_script = self.cfg.stop_script or f"{self.cfg.wsl_root.rstrip('/')}/scripts/stop-stack.sh"
        cmd = ["bash", stop_script]
        if sys.platform == "win32":
            cmd = ["wsl", "-d", self.cfg.wsl_distro, "--exec", *cmd]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.wait_for(proc.communicate(), timeout=150.0)
            ok = proc.returncode == 0
            message = (out if ok else err or out).decode("utf-8", errors="replace").strip()
            return ok, message or ("Stopped" if ok else f"Stop script exited with code {proc.returncode}")
        except TimeoutError:
            return False, "Timed out waiting for the stop script; check WSL container status."
        except OSError as exc:
            return False, str(exc)
