"""Explicit user commands for saved memory; never parse model-generated text.

The trusted chat surface may call this only with text submitted by its user.
Return None for ordinary conversation so unrelated messages follow normal flow.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .saved_memory import SavedMemory, SavedMemoryStore

_PROJECT = re.compile(r"remember project ([^:\n]+):\s*([^=\n]+)=(.+)", re.I)
_PREFERENCE = re.compile(r"remember ([^=\n]+)=(.+)", re.I)
_FORGET = re.compile(r"forget memory ([1-9][0-9]*)", re.I)


@dataclass(frozen=True)
class MemoryCommandResult:
    action: str
    records: tuple[SavedMemory, ...] = ()
    deleted: bool | None = None


def dispatch_user_memory_command(
    text: str, store: SavedMemoryStore
) -> MemoryCommandResult | None:
    """Handle a narrow explicit command grammar, not conversational inference.

    The result is for local presentation to the user only; it must not become
    a model message, remote prompt, or connector payload.
    """
    if not isinstance(text, str):
        raise TypeError("user text must be a string")
    text = text.strip()
    if text.casefold() == "show saved memory":
        return MemoryCommandResult("show", tuple(store.list()))
    match = _FORGET.fullmatch(text)
    if match:
        if len(match[1]) > 19 or int(match[1]) > 2**63 - 1:
            raise ValueError("memory ID is out of range")
        return MemoryCommandResult("forget", deleted=store.delete(int(match[1])))
    match = _PROJECT.fullmatch(text)
    if match:
        record = store.save(kind="project_fact", scope=match[1], key=match[2], value=match[3])
        return MemoryCommandResult("remember", (record,))
    # Do not accidentally treat a malformed project command as a preference.
    if text.casefold().startswith("remember project "):
        return None
    match = _PREFERENCE.fullmatch(text)
    if match:
        record = store.save(kind="preference", scope="global", key=match[1], value=match[2])
        return MemoryCommandResult("remember", (record,))
    return None
