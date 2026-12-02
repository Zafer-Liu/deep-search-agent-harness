"""Slash command registry, parser, and tab-completion helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Protocol


class CommandType(str, Enum):
    LOCAL = "local"
    LOCAL_UI = "local_ui"


class UIController(Protocol):
    def add_system_message(self, text: str) -> None: ...
    def send_user_message(self, text: str) -> None: ...
    def toggle_inspector(self) -> bool: ...
    def clear_chat_ui(self) -> None: ...
    def refresh_ui_panels(self) -> None: ...


@dataclass
class CommandContext:
    args: str
    agent: Any
    conversation: Any
    session: Any
    session_manager: Any
    subagent_runner: Any
    ui: UIController
    extra: dict[str, Any] = field(default_factory=dict)


CommandHandler = Callable[[CommandContext], Awaitable[None]]


@dataclass
class Command:
    name: str
    description: str
    handler: CommandHandler
    aliases: list[str] = field(default_factory=list)
    usage: str = ""
    type: CommandType = CommandType.LOCAL
    hidden: bool = False


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}
        self._alias_map: dict[str, str] = {}

    def register_sync(self, command: Command) -> None:
        self._commands[command.name] = command
        for alias in command.aliases:
            self._alias_map[alias] = command.name

    def find(self, name: str) -> Command | None:
        key = name.lower()
        if key in self._commands:
            return self._commands[key]
        canon = self._alias_map.get(key)
        return self._commands.get(canon) if canon else None

    def list_commands(self) -> list[Command]:
        return [cmd for cmd in self._commands.values() if not cmd.hidden]


def parse_command(text: str) -> tuple[str, str, bool]:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return "", stripped, False
    body = stripped[1:]
    if not body:
        return "", "", True
    parts = body.split(maxsplit=1)
    cmd_name = parts[0].strip()
    cmd_args = parts[1].strip() if len(parts) > 1 else ""
    return cmd_name, cmd_args, True


def complete_command(registry: CommandRegistry, raw_prefix: str) -> list[tuple[str, str]]:
    """Return list of `(display_label, insert_value)` matching `raw_prefix`."""
    prefix = raw_prefix.lstrip("/").lower()
    matches: list[tuple[str, str]] = []
    for cmd in registry.list_commands():
        names = [cmd.name, *cmd.aliases]
        if not prefix or any(n.startswith(prefix) for n in names):
            alias_part = f" ({', '.join('/' + a for a in cmd.aliases)})" if cmd.aliases else ""
            display = f"/{cmd.name}{alias_part:<10}  {cmd.description}"
            matches.append((display, f"/{cmd.name}"))
    return matches
