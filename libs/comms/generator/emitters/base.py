"""Base emitter interface and shared formatting utilities."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from ..ir import NetworkIR, SchemaError, SignalIR


def to_upper_snake(name: str) -> str:
    s1 = re.sub(r"([^_])([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).upper()


def signal_summary(sig: SignalIR) -> str:
    """Single-line summary for struct/dataclass field comments."""
    end_bit = sig.start_bit + sig.bits - 1
    if sig.enum_type is not None:
        return f"bits {sig.start_bit}..{end_bit} ({sig.bits}-bit), enum {sig.enum_type}"
    unit = f" {sig.unit}" if sig.unit else ""
    parts = [
        f"bits {sig.start_bit}..{end_bit} ({sig.bits}-bit)",
        f"range {sig.minimum.normalize():f}..{sig.maximum.normalize():f}{unit}",
    ]
    if not (sig.discrete and sig.resolution == 1):
        parts.append(f"resolution {sig.resolution.normalize():f}")
    if sig.offset != 0:
        parts.append(f"offset {sig.offset.normalize():f}")
    return ", ".join(parts)


def signal_doc_lines(sig: SignalIR) -> tuple[str, ...]:
    """Multi-line comment lines describing a signal's wire layout and physical scaling."""
    end_bit = sig.start_bit + sig.bits - 1
    if sig.enum_type is not None:
        return (
            sig.name,
            f"  wire layout: bits {sig.start_bit}..{end_bit} ({sig.bits}-bit)",
            f"  enum:        {sig.enum_type}",
        )
    unit = f" {sig.unit}" if sig.unit else ""
    phys_parts = [f"{sig.minimum.normalize():f}..{sig.maximum.normalize():f}{unit}"]
    if sig.discrete and sig.resolution == 1:
        phys_parts.append("discrete integer")
    else:
        phys_parts.append(f"resolution {sig.resolution.normalize():f}")
    if sig.offset != 0:
        phys_parts.append(f"offset {sig.offset.normalize():f}")
    return (
        sig.name,
        f"  wire layout: bits {sig.start_bit}..{end_bit} ({sig.bits}-bit)",
        f"  physical:    {', '.join(phys_parts)}",
    )


def intel_byte_chunks(start_bit: int, bits: int) -> list[tuple[int, int, int, int]]:
    """Return (byte_idx, bit_in_byte, raw_shift, width) chunks for Intel (little-endian) bit layout."""
    chunks: list[tuple[int, int, int, int]] = []
    pos = start_bit
    raw_shift = 0
    remaining = bits
    while remaining > 0:
        byte_idx = pos // 8
        bit_in_byte = pos % 8
        width = min(8 - bit_in_byte, remaining)
        chunks.append((byte_idx, bit_in_byte, raw_shift, width))
        pos += width
        raw_shift += width
        remaining -= width
    return chunks


class CodeWriter:
    """Indentation-aware line buffer for clean code emission."""

    def __init__(self, indent_str: str = "    ") -> None:
        self._indent_str = indent_str
        self._level = 0
        self._lines: list[str] = []

    def line(self, text: str = "") -> None:
        self._lines.append(f"{self._indent_str * self._level}{text}" if text else "")

    def lines(self, items: Iterable[str]) -> None:
        for item in items:
            self.line(item)

    @contextmanager
    def block(self, header: str, footer: str = "") -> Iterator[None]:
        self.line(header)
        self._level += 1
        try:
            yield
        finally:
            self._level -= 1
            if footer:
                self.line(footer)

    def render(self) -> str:
        return "\n".join(self._lines) + "\n"


class Emitter:
    """Base class for target-language and artifact emitters."""

    name: str = ""
    reserved_keywords: frozenset[str] = frozenset()

    def validate_network(self, net: NetworkIR) -> None:
        """Check identifiers against this emitter's reserved keywords."""
        if not self.reserved_keywords:
            return
        for b in net.buses:
            if b in self.reserved_keywords:
                raise SchemaError(f"Bus {b!r} is a reserved {self.name} keyword")
        for n in net.nodes:
            if n in self.reserved_keywords:
                raise SchemaError(f"Node {n!r} is a reserved {self.name} keyword")
        for enum_ir in net.enums.values():
            if enum_ir.name in self.reserved_keywords:
                raise SchemaError(f"Enum {enum_ir.name!r} is a reserved {self.name} keyword")
            for member_name, _ in enum_ir.values:
                if member_name in self.reserved_keywords:
                    raise SchemaError(
                        f"Enum {enum_ir.name!r} member {member_name!r} is a reserved {self.name} keyword"
                    )
        for m in net.messages:
            if m.msg_name in self.reserved_keywords or m.name in self.reserved_keywords:
                raise SchemaError(f"Message {m.name!r} is a reserved {self.name} keyword")
            for s in m.signals:
                if s.signal_name in self.reserved_keywords or s.name in self.reserved_keywords:
                    raise SchemaError(f"Signal {s.name!r} is a reserved {self.name} keyword")

    def _emit_node_unchecked(self, net: NetworkIR, node_name: str) -> dict[str, str]:
        raise NotImplementedError(f"Emitter {self.name!r} does not support per-node emission")

    def emit_node(self, net: NetworkIR, node_name: str) -> dict[str, str]:
        self.validate_network(net)
        return self._emit_node_unchecked(net, node_name)

    def emit_network(self, net: NetworkIR) -> dict[str, str]:
        self.validate_network(net)
        files: dict[str, str] = {}
        for node_name in net.nodes:
            files.update(self._emit_node_unchecked(net, node_name))
        return files


def write_files(files: dict[str, str], out_dir: Path) -> list[Path]:
    """Write generated {relative_path: content} files only when content changed."""
    written: list[Path] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_text(encoding="utf-8") != content:
            target.write_text(content, encoding="utf-8")
        written.append(target)
    return written
