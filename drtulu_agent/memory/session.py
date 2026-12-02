"""JSONL Session persistence with CompactBoundary support for seamless resume."""

from __future__ import annotations

import json
import random
import string
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Any

from drtulu_agent.conversation import Message, ToolResultBlock, ToolUseBlock

SESSIONS_DIR = ".drtulu/sessions"
DEFAULT_MAX_AGE_DAYS = 30
TITLE_MAX_LENGTH = 60
TYPE_COMPACT_BOUNDARY = "compact_boundary"

RESUME_SUMMARY_PREFIX = (
    "[Compressed Research Context] Earlier research turns were summarized to free context window space:\n\n"
)


def _tool_uses_to_dicts(message: Message) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tu in message.tool_uses or []:
        d: dict[str, Any] = {"tool_use_id": tu.tool_use_id, "tool_name": tu.tool_name}
        if tu.arguments:
            d["arguments"] = tu.arguments
        out.append(d)
    return out


def _tool_results_to_dicts(message: Message) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tr in message.tool_results or []:
        d: dict[str, Any] = {"tool_use_id": tr.tool_use_id, "content": tr.content}
        if tr.is_error:
            d["is_error"] = tr.is_error
        out.append(d)
    return out


@dataclass
class SessionRecord:
    role: str
    content: Any
    timestamp: datetime
    type: str | None = None
    tool_uses: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    report_appendix: str = ""

    def is_compact_boundary(self) -> bool:
        return self.type == TYPE_COMPACT_BOUNDARY

    def to_jsonl(self) -> str:
        data: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
            "ts": int(self.timestamp.timestamp()),
        }
        if self.type:
            data["type"] = self.type
        if self.tool_uses:
            data["tool_uses"] = self.tool_uses
        if self.tool_results:
            data["tool_results"] = self.tool_results
        if self.report_appendix:
            data["report_appendix"] = self.report_appendix
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_jsonl(cls, line: str) -> SessionRecord | None:
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict) or "role" not in data:
            return None
        ts_raw = data.get("ts")
        ts = (
            datetime.fromtimestamp(ts_raw, tz=timezone.utc)
            if isinstance(ts_raw, (int, float))
            else datetime.now(timezone.utc)
        )
        return cls(
            role=data["role"],
            content=data.get("content", ""),
            timestamp=ts,
            type=data.get("type"),
            tool_uses=data.get("tool_uses") or [],
            tool_results=data.get("tool_results") or [],
            report_appendix=data.get("report_appendix") or "",
        )

    @classmethod
    def from_message(cls, message: Message) -> SessionRecord:
        return cls(
            role=message.role,
            content=message.content,
            timestamp=datetime.now(timezone.utc),
            tool_uses=_tool_uses_to_dicts(message),
            tool_results=_tool_results_to_dicts(message),
            report_appendix=message.report_appendix,
        )

    def to_message(self) -> Message:
        return Message(
            role=self.role,
            content=self.content if isinstance(self.content, str) else "",
            report_appendix=self.report_appendix if isinstance(self.report_appendix, str) else "",
            tool_uses=[
                ToolUseBlock(
                    tool_use_id=tu.get("tool_use_id", ""),
                    tool_name=tu.get("tool_name", ""),
                    arguments=tu.get("arguments", {}),
                )
                for tu in self.tool_uses
            ],
            tool_results=[
                ToolResultBlock(
                    tool_use_id=tr.get("tool_use_id", ""),
                    content=tr.get("content", ""),
                    is_error=tr.get("is_error", False),
                )
                for tr in self.tool_results
            ],
        )


def make_compact_boundary(summary: str, keep: list[Message]) -> SessionRecord:
    keep_dicts = []
    for msg in keep:
        d: dict[str, Any] = {"role": msg.role, "content": msg.content}
        tus = _tool_uses_to_dicts(msg)
        trs = _tool_results_to_dicts(msg)
        if tus:
            d["tool_uses"] = tus
        if trs:
            d["tool_results"] = trs
        if msg.report_appendix:
            d["report_appendix"] = msg.report_appendix
        keep_dicts.append(d)
    return SessionRecord(
        role="system",
        content={"summary": summary, "keep": keep_dicts},
        timestamp=datetime.now(timezone.utc),
        type=TYPE_COMPACT_BOUNDARY,
    )


def parse_compact_boundary(record: SessionRecord) -> tuple[str, list[Message]]:
    content = record.content
    if not isinstance(content, dict):
        return "", []
    summary = str(content.get("summary", ""))
    keep_raw = content.get("keep", [])
    keep_messages: list[Message] = []
    for item in keep_raw if isinstance(keep_raw, list) else []:
        if not isinstance(item, dict) or "role" not in item:
            continue
        keep_messages.append(
            SessionRecord(
                role=item["role"],
                content=item.get("content", ""),
                timestamp=record.timestamp,
                tool_uses=item.get("tool_uses") or [],
                tool_results=item.get("tool_results") or [],
                report_appendix=item.get("report_appendix") or "",
            ).to_message()
        )
    return summary, keep_messages


def records_to_messages(records: list[SessionRecord]) -> list[Message]:
    messages: list[Message] = []
    for record in records:
        if record.is_compact_boundary():
            summary, keep_messages = parse_compact_boundary(record)
            messages.append(Message(role="user", content=RESUME_SUMMARY_PREFIX + summary))
            messages.extend(keep_messages)
            continue
        if record.role not in ("user", "assistant"):
            continue
        messages.append(record.to_message())
    return messages


@dataclass
class SessionMeta:
    id: str
    title: str = ""
    summary: str = ""
    message_count: int = 0
    total_tokens: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_active: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def save(self, path: Path) -> None:
        data = {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "message_count": self.message_count,
            "total_tokens": self.total_tokens,
            "created_at": self.created_at.isoformat(),
            "last_active": self.last_active.isoformat(),
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> SessionMeta | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                id=data["id"],
                title=data.get("title", ""),
                summary=data.get("summary", ""),
                message_count=data.get("message_count", 0),
                total_tokens=data.get("total_tokens", 0),
                created_at=datetime.fromisoformat(data["created_at"]),
                last_active=datetime.fromisoformat(data["last_active"]),
            )
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            return None


class Session:
    def __init__(
        self,
        session_id: str,
        file: IO[str],
        meta: SessionMeta,
        sessions_dir: Path,
    ) -> None:
        self.session_id = session_id
        self._file = file
        self.meta = meta
        self._sessions_dir = sessions_dir

    @property
    def transcript_path(self) -> Path:
        return self._sessions_dir / f"{self.session_id}.jsonl"

    def latest_report(self) -> str:
        """Read the latest final assistant reply, even if context was compacted."""
        report = ""
        with self.transcript_path.open(encoding="utf-8") as transcript:
            for line in transcript:
                record = SessionRecord.from_jsonl(line)
                if (
                    record is not None
                    and record.role == "assistant"
                    and not record.type
                    and not record.tool_uses
                    and not record.tool_results
                    and isinstance(record.content, str)
                    and record.content.strip()
                ):
                    report = record.to_message().display_content
        return report

    def append(self, message: Message) -> None:
        record = SessionRecord.from_message(message)
        self._file.write(record.to_jsonl() + "\n")
        self._file.flush()
        self.meta.message_count += 1
        self.meta.last_active = datetime.now(timezone.utc)
        if not self.meta.title and message.role == "user" and message.content:
            self.meta.title = message.content[:TITLE_MAX_LENGTH].replace("\n", " ")
        self.meta.save(self._sessions_dir / f"{self.session_id}.meta")

    def append_record(self, record: SessionRecord) -> None:
        self._file.write(record.to_jsonl() + "\n")
        self._file.flush()
        self.meta.last_active = datetime.now(timezone.utc)
        self.meta.save(self._sessions_dir / f"{self.session_id}.meta")

    def close(self) -> None:
        if self._file and not self._file.closed:
            self._file.flush()
            self._file.close()


@dataclass
class ResumeResult:
    session: Session
    messages: list[Message]
    last_active: datetime


def _generate_session_id() -> str:
    now = datetime.now()
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f"session_{now.strftime('%Y%m%d_%H%M%S')}_{suffix}"


class SessionManager:
    def __init__(self, work_dir: str) -> None:
        self._sessions_dir = Path(work_dir) / SESSIONS_DIR
        self._sessions_dir.mkdir(parents=True, exist_ok=True)

    def create(self) -> Session:
        session_id = _generate_session_id()
        jsonl_path = self._sessions_dir / f"{session_id}.jsonl"
        meta = SessionMeta(id=session_id)
        meta.save(self._sessions_dir / f"{session_id}.meta")
        file = open(jsonl_path, "a", encoding="utf-8")  # noqa: SIM115
        return Session(
            session_id=session_id,
            file=file,
            meta=meta,
            sessions_dir=self._sessions_dir,
        )

    def list(self) -> list[SessionMeta]:
        metas: list[SessionMeta] = []
        for meta_path in self._sessions_dir.glob("*.meta"):
            meta = SessionMeta.load(meta_path)
            if meta is not None:
                metas.append(meta)
        metas.sort(key=lambda m: m.last_active, reverse=True)
        return metas

    def resume(self, session_id: str) -> ResumeResult | None:
        jsonl_path = self._sessions_dir / f"{session_id}.jsonl"
        meta_path = self._sessions_dir / f"{session_id}.meta"
        if not jsonl_path.exists():
            # Support prefix matching for convenience in `/session resume <short_id>`
            matches = [p for p in self._sessions_dir.glob("*.jsonl") if session_id in p.stem]
            if len(matches) == 1:
                jsonl_path = matches[0]
                session_id = jsonl_path.stem
                meta_path = self._sessions_dir / f"{session_id}.meta"
            else:
                return None

        meta = SessionMeta.load(meta_path) or SessionMeta(id=session_id)
        records: list[SessionRecord] = []
        with open(jsonl_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = SessionRecord.from_jsonl(line)
                if rec is not None:
                    records.append(rec)

        last_boundary = -1
        for i, rec in enumerate(records):
            if rec.is_compact_boundary():
                last_boundary = i
        if last_boundary >= 0:
            records = records[last_boundary:]

        messages = records_to_messages(records)
        for m in messages:
            m.persisted = True

        file = open(jsonl_path, "a", encoding="utf-8")  # noqa: SIM115
        session = Session(
            session_id=session_id,
            file=file,
            meta=meta,
            sessions_dir=self._sessions_dir,
        )
        return ResumeResult(session=session, messages=messages, last_active=meta.last_active)

    def delete(self, session_id: str) -> bool:
        jsonl_path = self._sessions_dir / f"{session_id}.jsonl"
        meta_path = self._sessions_dir / f"{session_id}.meta"
        deleted = False
        for p in (jsonl_path, meta_path):
            if p.exists():
                p.unlink()
                deleted = True
        return deleted

    def cleanup(self, max_age_days: int = DEFAULT_MAX_AGE_DAYS) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        removed = 0
        for meta_path in list(self._sessions_dir.glob("*.meta")):
            meta = SessionMeta.load(meta_path)
            if meta is not None and meta.last_active < cutoff:
                self.delete(meta.id)
                removed += 1
        return removed
