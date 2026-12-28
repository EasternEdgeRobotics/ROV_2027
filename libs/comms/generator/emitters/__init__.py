"""Registry of available code emitters."""

from __future__ import annotations

from .base import CodeWriter, Emitter, to_upper_snake, write_files
from .c import CEmitter
from .dbc import DbcEmitter
from .html import HtmlEmitter
from .python import PythonEmitter

EMITTERS: dict[str, type[Emitter]] = {
    CEmitter.name: CEmitter,
    DbcEmitter.name: DbcEmitter,
    HtmlEmitter.name: HtmlEmitter,
    PythonEmitter.name: PythonEmitter,
}


def available_targets() -> tuple[str, ...]:
    return tuple(sorted(EMITTERS.keys()))


def get_emitter(target: str) -> Emitter:
    if target not in EMITTERS:
        raise KeyError(
            f"Unknown emitter target {target!r}; available: {available_targets()}"
        )
    return EMITTERS[target]()


__all__ = [
    "CEmitter",
    "CodeWriter",
    "DbcEmitter",
    "EMITTERS",
    "Emitter",
    "HtmlEmitter",
    "PythonEmitter",
    "available_targets",
    "get_emitter",
    "to_upper_snake",
    "write_files",
]
