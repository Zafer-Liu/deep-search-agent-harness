"""Slash commands package exports."""

from drtulu_agent.commands.completion import CompletionPopup
from drtulu_agent.commands.handlers import ALL_COMMANDS, register_all_commands
from drtulu_agent.commands.registry import (
    Command,
    CommandContext,
    CommandRegistry,
    CommandType,
    UIController,
    complete_command,
    parse_command,
)

__all__ = [
    "ALL_COMMANDS",
    "Command",
    "CommandContext",
    "CommandRegistry",
    "CommandType",
    "CompletionPopup",
    "UIController",
    "complete_command",
    "parse_command",
    "register_all_commands",
]
