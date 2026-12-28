"""Base emitter interface and shared formatting utilities."""

from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from decimal import Decimal
import math
from pathlib import Path
import textwrap

from ..ir import MessageIR, NetworkIR, SchemaError, SignalIR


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

    def raw(self, text: str) -> None:
        """Emit a dedented multi-line block at the current indentation level."""
        for line in textwrap.dedent(text).strip("\n").splitlines():
            self.line(line)

    @contextmanager
    def block(self, header: str, footer: str = "") -> Generator[None, None, None]:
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

    @staticmethod
    def fmt_decimal(d: Decimal) -> str:
        norm = d.normalize()
        return "0" if norm == 0 else format(norm, "f")

    @classmethod
    def signal_summary(cls, sig: SignalIR) -> str:
        """Single-line summary of a signal's wire layout and value domain."""
        bits = f"bits {sig.start_bit}..{sig.start_bit + sig.bits - 1} ({sig.bits}-bit)"
        if sig.enum_type is not None:
            return f"{bits}, enum {sig.enum_type}"
        unit = f" {sig.unit}" if sig.unit else ""
        parts = [bits, f"[{cls.fmt_decimal(sig.minimum)}, {cls.fmt_decimal(sig.maximum)}]{unit}"]
        if sig.resolution != 1:
            parts.append(f"res {cls.fmt_decimal(sig.resolution)}")
        if sig.offset != 0:
            parts.append(f"offset {cls.fmt_decimal(sig.offset)}")
        return ", ".join(parts)

    @staticmethod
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

    @staticmethod
    def validate_ieee754_double(sig: SignalIR) -> None:
        """Check that a continuous signal fits IEEE-754 binary64 (C double / Python float)."""
        if sig.discrete:
            return
        if sig.bits > 53:
            raise SchemaError(
                f"Continuous signal {sig.name!r} requires {sig.bits} bits (> 53-bit IEEE-754 precision)"
            )
        for val in (sig.minimum, sig.maximum, sig.offset, sig.resolution, sig.default):
            if not math.isfinite(float(val)):
                raise SchemaError(f"Continuous signal {sig.name!r} value {val} overflows IEEE-754 double")
        if not math.isfinite(float(sig.maximum - sig.offset)):
            raise SchemaError(f"Continuous signal {sig.name!r} span (max - offset) overflows IEEE-754 double")
        if float(sig.resolution) <= 0.0:
            raise SchemaError(f"Continuous signal {sig.name!r} resolution {sig.resolution} underflows IEEE-754 double")

    @staticmethod
    def msg_constant_names(msg: MessageIR, prefix: str = "") -> list[str]:
        m = msg.name.upper()
        names = [
            f"{prefix}MSG_ID_{m}",
            f"{prefix}MSG_LEN_{m}",
            f"{prefix}MSG_PERIOD_MS_{m}",
            f"{prefix}MSG_TX_BUS_MASK_{m}",
        ]
        if msg.e2e_checksum:
            names.append(f"{prefix}MSG_CRC_SEED_{m}")
        return names

    @staticmethod
    def sig_constant_names(sig: SignalIR, prefix: str = "") -> list[str]:
        s = sig.name.upper()
        names = [f"{prefix}SIG_MIA_MS_{s}"]
        if sig.enum_type is None:
            names.extend(
                [
                    f"{prefix}SIG_MIN_{s}",
                    f"{prefix}SIG_MAX_{s}",
                    f"{prefix}SIG_OFFSET_{s}",
                    f"{prefix}SIG_RES_{s}",
                    f"{prefix}SIG_RAW_MAX_{s}",
                ]
            )
        return names

    @staticmethod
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
