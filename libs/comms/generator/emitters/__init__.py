"""Registry of available code emitters."""

from __future__ import annotations

from .base import Emitter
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
