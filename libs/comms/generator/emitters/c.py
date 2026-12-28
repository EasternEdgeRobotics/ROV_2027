"""C99 per-node code emitter."""

from __future__ import annotations

from collections.abc import Iterable

from ..ir import MessageIR, NetworkIR, SchemaError, SignalIR
from .base import CodeWriter, Emitter

_UINT8_MAX = (1 << 8) - 1
_UINT16_MAX = (1 << 16) - 1
_UINT32_MAX = (1 << 32) - 1
_UINT64_MAX = (1 << 64) - 1
_INT8_MIN, _INT8_MAX = -(1 << 7), (1 << 7) - 1
_INT16_MIN, _INT16_MAX = -(1 << 15), (1 << 15) - 1
_INT32_MIN, _INT32_MAX = -(1 << 31), (1 << 31) - 1
_INT64_MIN, _INT64_MAX = -(1 << 63), (1 << 63) - 1
_FLT_MIN = 1.1754943508222875e-38
_FLT_MAX = 3.4028234663852886e+38

_TYPE_BOUNDS: dict[str, tuple[int, int]] = {
    "uint8_t": (0, _UINT8_MAX),
    "uint16_t": (0, _UINT16_MAX),
    "uint32_t": (0, _UINT32_MAX),
    "uint64_t": (0, _UINT64_MAX),
    "int8_t": (_INT8_MIN, _INT8_MAX),
    "int16_t": (_INT16_MIN, _INT16_MAX),
    "int32_t": (_INT32_MIN, _INT32_MAX),
    "int64_t": (_INT64_MIN, _INT64_MAX),
}


_RESERVED_C_TYPES = frozenset(
    {
        "eer_bus_t",
        "eer_comms_tx_t",
        "eer_comms_rx_t",
        "eer_comms_rx_mia_t",
        "eer_comms_tx_msg_t",
        "eer_comms_rx_msg_t",
        "eer_comms_node_t",
        "eer_can_frame_t",
        "eer_rx_meta_t",
    }
)


class CEmitter(Emitter):
    name = "c"
    reserved_keywords = frozenset(
        {
            "alignas", "alignof", "and", "and_eq", "asm", "auto", "bitand", "bitor",
            "bool", "break", "case", "catch", "char", "char8_t", "char16_t", "char32_t",
            "class", "compl", "concept", "const", "consteval", "constexpr", "constinit",
            "const_cast", "continue", "co_await", "co_return", "co_yield", "decltype",
            "default", "delete", "do", "double", "dynamic_cast", "else", "enum",
            "explicit", "export", "extern", "false", "float", "for", "friend", "goto",
            "if", "inline", "int", "long", "mutable", "namespace", "new", "noexcept",
            "not", "not_eq", "nullptr", "operator", "or", "or_eq", "private",
            "protected", "public", "register", "reinterpret_cast", "requires",
            "restrict", "return", "short", "signed", "sizeof", "static",
            "static_assert", "static_cast", "struct", "switch", "template", "this",
            "thread_local", "throw", "true", "try", "typedef", "typeid", "typename",
            "union", "unsigned", "using", "virtual", "void", "volatile", "wchar_t",
            "while", "xor", "xor_eq",
        }
    )

    def validate_network(self, net: NetworkIR) -> None:
        super().validate_network(net)
        for node in net.nodes.values():
            if len(node.buses) > 32:
                raise SchemaError(f"Node {node.name!r} has more than 32 buses (uint32_t mask limit)")

        seen_symbols: set[str] = {
            "EER_BUS_COUNT",
            "EER_TX_MSG_COUNT",
            "EER_RX_MSG_COUNT",
            "EER_COMMS_NODE_NAME",
            "EER_COMMS_MAX_FRAME_BYTES",
            "EER_CAN_FLAG_EXTENDED",
            "EER_CAN_FLAG_FD",
        }
        for bname in net.buses:
            if bname == "COUNT":
                raise SchemaError(f"Bus {bname!r} collides with reserved enum EER_BUS_COUNT")
            seen_symbols.add(f"EER_BUS_{bname}")

        for enum_ir in net.enums.values():
            ctype = self._enum_ctype(enum_ir.name)
            if ctype in _RESERVED_C_TYPES:
                raise SchemaError(f"Enum {enum_ir.name!r} collides with reserved C type {ctype!r}")
            for member_name, _ in enum_ir.values:
                enumerator = self._enum_member(enum_ir.name, member_name)
                if enumerator in seen_symbols:
                    raise SchemaError(
                        f"Enum {enum_ir.name!r} member {member_name!r} collides with C symbol {enumerator!r}"
                    )
                seen_symbols.add(enumerator)

        for msg in net.messages:
            m_enum = msg.name.upper()
            if m_enum == "MSG_COUNT":
                raise SchemaError(f"Message {msg.name!r} collides with reserved enum sentinel")
            for sym in (f"EER_TX_{m_enum}", f"EER_RX_{m_enum}", *self.msg_constant_names(msg, "EER_")):
                if sym in seen_symbols:
                    raise SchemaError(f"Message {msg.name!r} collides with C symbol {sym!r}")
            if msg.period_ms > _UINT32_MAX:
                raise SchemaError(f"Message {msg.name!r} period_ms exceeds uint32_t")

            for sig in msg.signals:
                for sym in self.sig_constant_names(sig, "EER_"):
                    if sym in seen_symbols:
                        raise SchemaError(f"Signal {sig.name!r} collides with C symbol {sym!r}")
                if sig.mia_ms > _UINT32_MAX:
                    raise SchemaError(f"Signal {sig.name!r} mia_ms exceeds uint32_t")

                if sig.discrete:
                    lo, hi = int(sig.minimum), int(sig.maximum)
                    res, off = int(sig.resolution), int(sig.offset)
                    if off < _INT64_MIN or off > _UINT64_MAX:
                        raise SchemaError(f"Discrete signal {sig.name!r} offset out of 64-bit range")
                    if res > _UINT64_MAX:
                        raise SchemaError(f"Discrete signal {sig.name!r} resolution exceeds uint64_t")
                    if hi - off > _UINT64_MAX:
                        raise SchemaError(f"Discrete signal {sig.name!r} span exceeds uint64_t")
                    unpacked_max = self._unpacked_max(sig)
                    if lo >= 0:
                        if unpacked_max > _UINT64_MAX:
                            raise SchemaError(f"Discrete signal {sig.name!r} exceeds uint64_t on unpack")
                    else:
                        if lo < _INT64_MIN or unpacked_max > _INT64_MAX:
                            raise SchemaError(f"Discrete signal {sig.name!r} exceeds int64_t on unpack")
                else:
                    self.validate_ieee754_double(sig)

    def _enum_ctype(self, enum_name: str) -> str:
        return f"eer_{enum_name.lower()}_t"

    def _enum_member(self, enum_name: str, member_name: str) -> str:
        return f"EER_{enum_name.upper()}_{member_name.upper()}"

    def _bus_mask(self, buses: Iterable[str]) -> str:
        return " | ".join(f"(UINT32_C(1) << EER_BUS_{b.upper()})" for b in buses)

    def _unpacked_max(self, sig: SignalIR) -> int:
        return sig.raw_max * int(sig.resolution) + int(sig.offset)

    def type_for(self, sig: SignalIR) -> str:
        if sig.enum_type is not None:
            return self._enum_ctype(sig.enum_type)
        if not sig.discrete:
            fits_float = (
                sig.bits <= 24
                and float(sig.resolution) >= _FLT_MIN
                and abs(float(sig.maximum - sig.offset)) <= _FLT_MAX
                and all(
                    abs(float(v)) <= _FLT_MAX
                    for v in (sig.minimum, sig.maximum, sig.offset, sig.resolution, sig.default)
                )
            )
            return "float" if fits_float else "double"
        lo = int(sig.minimum)
        hi = max(int(sig.maximum), self._unpacked_max(sig))
        if lo == 0 and hi == 1:
            return "bool"
        for ctype, (tmin, tmax) in _TYPE_BOUNDS.items():
            if lo >= tmin and hi <= tmax:
                return ctype
        return "uint64_t" if lo >= 0 else "int64_t"

    def _emit_node_unchecked(self, net: NetworkIR, node_name: str) -> dict[str, str]:
        net.require_node(node_name)
        stem = f"eer_comms_{node_name.lower()}"
        header_name = f"{stem}.h"
        source_name = f"{stem}.c"
        return {
            header_name: self._emit_header(net, node_name),
            source_name: self._emit_source(net, node_name, header_name),
        }

    def _uint_lit(self, v: int, use_64: bool = False) -> str:
        return f"UINT64_C({v})" if use_64 else f"UINT32_C({v})"

    def _int_lit(self, v: int, use_64: bool = False) -> str:
        macro = "INT64_C" if use_64 else "INT32_C"
        lo = _INT64_MIN if use_64 else _INT32_MIN
        hi = _INT64_MAX if use_64 else _INT32_MAX
        if v == lo:
            return f"(-{macro}({hi}) - 1)"
        if v < 0:
            return f"({macro}({v}))"
        return f"{macro}({v})"

    def _needs_64bit_raw(self, sig: SignalIR) -> bool:
        """Return True when pack/unpack temporaries must use 64-bit integers to avoid overflow.

        Keeping normal signals on 32-bit temporaries avoids software 64-bit math on 32-bit MCUs.
        """
        if not sig.discrete:
            return sig.bits > 32
        lo, hi = int(sig.minimum), int(sig.maximum)
        res, off = int(sig.resolution), int(sig.offset)
        if sig.bits > 32 or res > _UINT32_MAX or off < _INT32_MIN or off > _UINT32_MAX:
            return True
        if hi - off > _UINT32_MAX:
            return True
        unpacked_max = self._unpacked_max(sig)
        if lo >= 0:
            return unpacked_max > _UINT32_MAX
        return lo < _INT32_MIN or unpacked_max > _INT32_MAX

    def _double_lit(self, v: float) -> str:
        if v == 0.0:
            return "0.0"
        s = repr(v)
        if "." not in s and "e" not in s and "E" not in s:
            s += ".0"
        return s

    def _float_lit(self, v: float, is_float: bool) -> str:
        s = self._double_lit(v)
        lit = f"{s}f" if is_float else s
        return f"({lit})" if v < 0.0 else lit

    def _format_default(self, sig: SignalIR, net: NetworkIR) -> str:
        if sig.enum_type is not None:
            enum_ir = net.enums[sig.enum_type]
            member = enum_ir.member_of(int(sig.default))
            assert member is not None
            return self._enum_member(enum_ir.name, member)
        ctype = self.type_for(sig)
        if not sig.discrete:
            s = self._double_lit(float(sig.default))
            return f"{s}f" if ctype == "float" else s
        val = int(sig.default)
        if ctype == "bool":
            return "true" if val != 0 else "false"
        if ctype in ("uint32_t", "uint64_t"):
            return self._uint_lit(val, ctype == "uint64_t")
        if ctype in ("int32_t", "int64_t"):
            return self._int_lit(val, ctype == "int64_t")
        return f"{val}u" if ctype.startswith("uint") else f"{val}"

    def _emit_header_enums(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        node = net.require_node(node_name)
        w.line("// Buses connected to this node.")
        with w.block("typedef enum {", "} eer_bus_t;"):
            for i, bname in enumerate(node.buses):
                w.line(f"EER_BUS_{bname.upper()} = {i},")
            w.line(f"EER_BUS_COUNT = {len(node.buses)}")
        w.line()

        used_enums = net.used_enums(node_name)
        if used_enums:
            w.line("// Signal enumerations.")
            for enum_ir in used_enums:
                with w.block("typedef enum {", f"}} {self._enum_ctype(enum_ir.name)};"):
                    for j, (member_name, val) in enumerate(enum_ir.values):
                        comma = "," if j + 1 < len(enum_ir.values) else ""
                        w.line(f"{self._enum_member(enum_ir.name, member_name)} = {val}{comma}")
                w.line()

    def _emit_header_macros(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        tx_sigs = net.tx_signals(node_name)
        rx_sigs = net.rx_signals(node_name)
        relevant = net.relevant_messages(node_name)
        if relevant:
            w.line("// Message CAN IDs, payload lengths (bytes), periods (ms), and TX bus masks.")
            for i, msg in enumerate(relevant):
                if i > 0:
                    w.line()
                w.line(f"// {msg.name}")
                m_enum = msg.name.upper()
                w.line(f"#define EER_MSG_ID_{m_enum} UINT32_C({msg.can_id})")
                w.line(f"#define EER_MSG_LEN_{m_enum} {msg.length_bytes}u")
                w.line(f"#define EER_MSG_PERIOD_MS_{m_enum} UINT32_C({msg.period_ms})")
                if msg.e2e_checksum:
                    w.line(f"#define EER_MSG_CRC_SEED_{m_enum} 0x{msg.checksum_seed:02X}u")
                if msg.tx_node == node_name:
                    w.line(f"#define EER_MSG_TX_BUS_MASK_{m_enum} ({self._bus_mask(msg.tx_buses)})")
            w.line()

        if rx_sigs:
            w.line("// Signal missing-in-action (MIA) timeouts (ms).")
            for sig in rx_sigs:
                w.line(f"#define EER_SIG_MIA_MS_{sig.name.upper()} UINT32_C({sig.mia_ms})")
            w.line()

        numeric_sigs = [s for s in (tx_sigs + rx_sigs) if s.enum_type is None]
        if numeric_sigs:
            w.line("// Signal bounds and wire scaling constants.")
            for i, sig in enumerate(numeric_sigs):
                if i > 0:
                    w.line()
                w.line(f"// {sig.name}")
                sname = sig.name.upper()
                ctype = self.type_for(sig)
                use_64 = self._needs_64bit_raw(sig)
                if sig.discrete:
                    lo, hi = int(sig.minimum), int(sig.maximum)
                    res, off = int(sig.resolution), int(sig.offset)
                    bound_lit = self._uint_lit if (ctype != "bool" and ctype.startswith("uint")) else self._int_lit
                    off_lit = self._uint_lit(off, use_64) if off >= 0 else self._int_lit(off, use_64)
                    w.line(f"#define EER_SIG_MIN_{sname} {bound_lit(lo, use_64)}")
                    w.line(f"#define EER_SIG_MAX_{sname} {bound_lit(hi, use_64)}")
                    w.line(f"#define EER_SIG_OFFSET_{sname} {off_lit}")
                    w.line(f"#define EER_SIG_RES_{sname} {self._uint_lit(res, use_64)}")
                    w.line(f"#define EER_SIG_RAW_MAX_{sname} {self._uint_lit(sig.raw_max, use_64)}")
                else:
                    is_float = ctype == "float"
                    w.line(f"#define EER_SIG_MIN_{sname} {self._float_lit(float(sig.minimum), is_float)}")
                    w.line(f"#define EER_SIG_MAX_{sname} {self._float_lit(float(sig.maximum), is_float)}")
                    w.line(f"#define EER_SIG_OFFSET_{sname} {self._float_lit(float(sig.offset), is_float)}")
                    w.line(f"#define EER_SIG_RES_{sname} {self._float_lit(float(sig.resolution), is_float)}")
                    w.line(f"#define EER_SIG_RAW_MAX_{sname} {self._uint_lit(sig.raw_max, use_64)}")
            w.line()

    def _emit_msg_enum(self, w: CodeWriter, type_name: str, prefix: str, msgs: tuple[MessageIR, ...]) -> None:
        with w.block("typedef enum {", f"}} {type_name};"):
            for i, msg in enumerate(msgs):
                w.line(f"{prefix}_{msg.name.upper()} = {i},")
            w.line(f"{prefix}_MSG_COUNT = {len(msgs)}")
        w.line()

    def _emit_signal_struct(
        self,
        w: CodeWriter,
        type_name: str,
        msgs: tuple[MessageIR, ...],
        rx_node: str | None = None,
        mia_only: bool = False,
    ) -> None:
        with w.block("typedef struct {", f"}} {type_name};"):
            if not msgs:
                w.line("uint8_t _unused;")
            else:
                for i, msg in enumerate(msgs):
                    if i > 0:
                        w.line()
                    w.line(f"// {msg.name}")
                    for sig in msg.signals:
                        if rx_node is not None and rx_node not in sig.rx_nodes:
                            continue
                        if mia_only:
                            w.line(f"bool {sig.name};")
                        else:
                            w.line(f"{self.type_for(sig)} {sig.name};  // {self.signal_summary(sig)}")
        w.line()

    def _emit_header_structs(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        tx_msgs = net.tx_messages(node_name)
        rx_msgs = net.rx_messages(node_name)

        self._emit_signal_struct(w, "eer_comms_tx_t", tx_msgs)
        self._emit_signal_struct(w, "eer_comms_rx_t", rx_msgs, rx_node=node_name)
        self._emit_signal_struct(w, "eer_comms_rx_mia_t", rx_msgs, rx_node=node_name, mia_only=True)
        self._emit_msg_enum(w, "eer_comms_tx_msg_t", "EER_TX", tx_msgs)
        self._emit_msg_enum(w, "eer_comms_rx_msg_t", "EER_RX", rx_msgs)

        with w.block("typedef struct {", "} eer_comms_node_t;"):
            w.line("eer_comms_tx_t     tx;")
            w.line("eer_comms_rx_t     rx;")
            w.line("eer_comms_rx_mia_t rx_mia;")
            w.line(f"uint8_t            tx_counter[{max(1, len(tx_msgs))}];")
            w.line(f"eer_rx_meta_t      rx_meta[{max(1, len(rx_msgs))}];")
        w.line()

    def _emit_header(self, net: NetworkIR, node_name: str) -> str:
        node = net.require_node(node_name)
        w = CodeWriter()
        w.lines(
            [
                f"// Generated from comms schema for node '{node_name}'. Do not edit.",
                "#pragma once",
                "",
                "#include <eer/comms/frame.h>",
                "",
                "#include <stdbool.h>",
                "#include <stddef.h>",
                "#include <stdint.h>",
                "",
                "#ifdef __cplusplus",
                'extern "C" {',
                "#endif",
                "",
                f'#define EER_COMMS_NODE_NAME "{node_name}"',
                "",
            ]
        )

        self._emit_header_enums(w, net, node_name)
        self._emit_header_macros(w, net, node_name)
        self._emit_header_structs(w, net, node_name)

        w.lines(
            [
                "void eer_comms_init(eer_comms_node_t* node);",
                "bool eer_comms_tx_frame(",
                "    eer_comms_node_t* node,",
                "    eer_comms_tx_msg_t msg,",
                "    eer_can_frame_t* out_frame);",
                "bool eer_comms_rx_frame(",
                "    eer_comms_node_t* node,",
                "    eer_bus_t src_bus,",
                "    const eer_can_frame_t* frame,",
                "    uint64_t now_ms);",
                "void eer_comms_eval_mia(eer_comms_node_t* node, uint64_t now_ms);",
            ]
        )
        if node.gateway:
            w.line("uint32_t eer_comms_gateway_mask(eer_bus_t src_bus, uint32_t can_id);")

        w.lines(["", "#ifdef __cplusplus", "}", "#endif"])
        return w.render()

    def _emit_pack_bits(self, w: CodeWriter, start_bit: int, bits: int, use_64: bool) -> None:
        lit = "UINT64_C" if use_64 else "UINT32_C"
        for byte_idx, bit_in_byte, raw_shift, width in self.intel_byte_chunks(start_bit, bits):
            mask = (1 << width) - 1
            shifted = "raw" if raw_shift == 0 else f"(raw >> {raw_shift}u)"
            masked = f"({shifted} & {lit}(0x{mask:02X}))"
            placed = masked if bit_in_byte == 0 else f"({masked} << {bit_in_byte}u)"
            w.line(f"out_frame->data[{byte_idx}] |= (uint8_t){placed};")

    def _emit_unpack_bits(self, w: CodeWriter, start_bit: int, bits: int, use_64: bool) -> None:
        raw_type = "uint64_t" if use_64 else "uint32_t"
        lit = "UINT64_C" if use_64 else "UINT32_C"
        terms: list[str] = []
        for byte_idx, bit_in_byte, raw_shift, width in self.intel_byte_chunks(start_bit, bits):
            mask = (1 << width) - 1
            byte_u = f"({raw_type})frame->data[{byte_idx}]"
            if bit_in_byte == 0 and width == 8:
                piece = byte_u
            elif bit_in_byte == 0:
                piece = f"({byte_u} & {lit}(0x{mask:02X}))"
            elif bit_in_byte + width == 8:
                piece = f"({byte_u} >> {bit_in_byte}u)"
            else:
                piece = f"(({byte_u} >> {bit_in_byte}u) & {lit}(0x{mask:02X}))"
            terms.append(piece if raw_shift == 0 else f"({piece} << {raw_shift}u)")
        if len(terms) == 1:
            w.line(f"{raw_type} raw = {terms[0]};")
        else:
            w.line(f"{raw_type} raw = " + " | ".join(terms) + ";")

    def _emit_pack_enum(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        assert sig.enum_type is not None
        enum_ir = net.enums[sig.enum_type]
        default_lit = self._format_default(sig, net)
        w.line(f"uint32_t raw = (uint32_t){default_lit};")
        with w.block(f"switch (tx->{sig.name}) {{", "}"):
            for member_name, _ in enum_ir.values:
                w.line(f"case {self._enum_member(enum_ir.name, member_name)}:")
            w.line(f"    raw = (uint32_t)tx->{sig.name};")
            w.line("    break;")
            w.line("default:")
            w.line("    break;")
        self._emit_pack_bits(w, sig.start_bit, sig.bits, False)

    def _emit_pack_discrete(self, w: CodeWriter, sig: SignalIR, ctype: str, use_64: bool) -> None:
        sname = sig.name.upper()
        raw_type = "uint64_t" if use_64 else "uint32_t"
        signed_type = "int64_t" if use_64 else "int32_t"
        lo, hi = int(sig.minimum), int(sig.maximum)
        res, off = int(sig.resolution), int(sig.offset)
        min_macro = f"EER_SIG_MIN_{sname}"
        max_macro = f"EER_SIG_MAX_{sname}"
        off_macro = f"EER_SIG_OFFSET_{sname}"
        res_macro = f"EER_SIG_RES_{sname}"
        off_u = off_macro if off >= 0 else f"({raw_type}){off_macro}"

        if ctype == "bool":
            v_expr = f"(tx->{sig.name} ? {self._uint_lit(1, use_64)} : {self._uint_lit(0, use_64)})"
            diff_expr = v_expr if off == 0 else f"({v_expr} - {off_u})"
        else:
            type_min, type_max = _TYPE_BOUNDS[ctype]
            is_unsigned = ctype.startswith("uint")
            needs_clamp = (lo > type_min) or (hi < type_max)
            if is_unsigned and not needs_clamp:
                v_expr = f"({raw_type})tx->{sig.name}"
                diff_expr = v_expr if off == 0 else f"({v_expr} - {off_u})"
            else:
                val_type = raw_type if is_unsigned else signed_type
                w.line(f"{val_type} physical_value = ({val_type})tx->{sig.name};")
                if lo > type_min:
                    with w.block(f"if (physical_value < {min_macro}) {{", "}"):
                        w.line(f"physical_value = {min_macro};")
                if hi < type_max:
                    with w.block(f"if (physical_value > {max_macro}) {{", "}"):
                        w.line(f"physical_value = {max_macro};")
                cast_val = "physical_value" if is_unsigned else f"({raw_type})physical_value"
                diff_expr = cast_val if off == 0 else f"({cast_val} - {off_u})"

        if res == 1:
            w.line(f"{raw_type} raw = {diff_expr};")
        else:
            half_up = self._uint_lit(res - (res // 2), use_64)
            one = self._uint_lit(1, use_64)
            zero = self._uint_lit(0, use_64)
            w.line(f"{raw_type} offset_value = {diff_expr};")
            w.line(
                f"{raw_type} raw = (offset_value / {res_macro}) + "
                f"(((offset_value % {res_macro}) >= {half_up}) ? {one} : {zero});"
            )
            with w.block(f"if (raw > EER_SIG_RAW_MAX_{sname}) {{", "}"):
                w.line(f"raw = EER_SIG_RAW_MAX_{sname};")
        self._emit_pack_bits(w, sig.start_bit, sig.bits, use_64)

    def _emit_pack_float(self, w: CodeWriter, sig: SignalIR, ctype: str, use_64: bool) -> None:
        sname = sig.name.upper()
        raw_type = "uint64_t" if use_64 else "uint32_t"
        is_float = ctype == "float"
        round_fn = "roundf" if is_float else "round"
        zero_lit = "0.0f" if is_float else "0.0"
        min_macro = f"EER_SIG_MIN_{sname}"
        max_macro = f"EER_SIG_MAX_{sname}"
        off_macro = f"EER_SIG_OFFSET_{sname}"
        res_macro = f"EER_SIG_RES_{sname}"
        raw_max_macro = f"EER_SIG_RAW_MAX_{sname}"

        w.line(f"{ctype} physical_value = tx->{sig.name};")
        with w.block(f"if (!(physical_value >= {min_macro})) {{", "}"):
            w.line(f"physical_value = {min_macro};")
        with w.block(f"else if (physical_value > {max_macro}) {{", "}"):
            w.line(f"physical_value = {max_macro};")
        shifted = "physical_value" if float(sig.offset) == 0.0 else f"(physical_value - {off_macro})"
        w.line(f"{ctype} scaled = {shifted} / {res_macro};")
        w.line(f"{raw_type} raw = {self._uint_lit(0, use_64)};")
        with w.block(f"if (scaled > {zero_lit}) {{", "}"):
            w.line(f"{ctype} rounded = {round_fn}(scaled);")
            w.line(
                f"raw = (rounded >= ({ctype}){raw_max_macro}) ? {raw_max_macro} : ({raw_type})rounded;"
            )
        self._emit_pack_bits(w, sig.start_bit, sig.bits, use_64)

    def _emit_pack_signal(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        w.line(f"// {sig.name}: {self.signal_summary(sig)}")
        with w.block("{", "}"):
            if sig.enum_type is not None:
                self._emit_pack_enum(w, net, sig)
            elif sig.discrete:
                self._emit_pack_discrete(w, sig, self.type_for(sig), self._needs_64bit_raw(sig))
            else:
                self._emit_pack_float(w, sig, self.type_for(sig), self._needs_64bit_raw(sig))

    def _emit_unpack_signal(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        ctype = self.type_for(sig)
        sname = sig.name.upper()
        use_64 = self._needs_64bit_raw(sig)
        raw_type = "uint64_t" if use_64 else "uint32_t"
        signed_type = "int64_t" if use_64 else "int32_t"
        off_macro = f"EER_SIG_OFFSET_{sname}"
        res_macro = f"EER_SIG_RES_{sname}"
        w.line(f"// {sig.name}: {self.signal_summary(sig)}")
        with w.block("{", "}"):
            if sig.enum_type is not None:
                enum_ir = net.enums[sig.enum_type]
                default_lit = self._format_default(sig, net)
                self._emit_unpack_bits(w, sig.start_bit, sig.bits, False)
                with w.block("switch (raw) {", "}"):
                    for member_name, _ in enum_ir.values:
                        w.line(f"case (uint32_t){self._enum_member(enum_ir.name, member_name)}:")
                    w.line(f"    node->rx.{sig.name} = ({ctype})raw;")
                    w.line("    break;")
                    w.line("default:")
                    w.line(f"    node->rx.{sig.name} = {default_lit};")
                    w.line("    break;")
                w.line(f"node->rx_mia.{sig.name} = false;")
                return
            self._emit_unpack_bits(w, sig.start_bit, sig.bits, use_64)
            if sig.discrete:
                res, off = int(sig.resolution), int(sig.offset)
                off_u = off_macro if off >= 0 else f"({raw_type}){off_macro}"
                scaled = "raw" if res == 1 else f"(raw * {res_macro})"
                expr = scaled if off == 0 else f"({scaled} + {off_u})"
                if ctype == "bool":
                    w.line(f"node->rx.{sig.name} = (({signed_type}){expr} != 0);")
                elif ctype.startswith("uint"):
                    w.line(f"node->rx.{sig.name} = ({ctype}){expr};")
                else:
                    w.line(f"node->rx.{sig.name} = ({ctype})({signed_type}){expr};")
            else:
                scaled = f"(({ctype})raw * {res_macro})"
                phys = scaled if float(sig.offset) == 0.0 else f"({scaled} + {off_macro})"
                w.line(f"node->rx.{sig.name} = {phys};")
            w.line(f"node->rx_mia.{sig.name} = false;")

    def _emit_pack_fn(self, w: CodeWriter, net: NetworkIR, msg: MessageIR) -> None:
        m_enum = msg.name.upper()
        is_can_fd = any(net.buses[b].transport == "can_fd" for b in msg.tx_buses)
        sig_params = (
            "const eer_comms_tx_t* tx, uint8_t counter, eer_can_frame_t* out_frame"
            if msg.e2e_counter
            else "const eer_comms_tx_t* tx, eer_can_frame_t* out_frame"
        )
        with w.block(f"static void pack_{m_enum.lower()}({sig_params}) {{", "}"):
            w.line(f"out_frame->can_id = EER_MSG_ID_{m_enum};")
            w.line(f"out_frame->len = EER_MSG_LEN_{m_enum};")
            w.line(f"out_frame->flags = {'EER_CAN_FLAG_FD' if is_can_fd else '0u'};")
            w.line("out_frame->reserved = 0u;")
            w.line(f"memset(out_frame->data, 0, EER_MSG_LEN_{m_enum});")
            if msg.e2e_counter:
                ctr_byte = 1 if msg.e2e_checksum else 0
                ctr_bits = "8..11" if msg.e2e_checksum else "0..3"
                w.line()
                w.line(f"// E2E 4-bit rolling counter (bits {ctr_bits}).")
                w.line(f"out_frame->data[{ctr_byte}] |= (uint8_t)(counter & 0x0Fu);")
            for sig in msg.signals:
                w.line()
                self._emit_pack_signal(w, net, sig)
            if msg.e2e_checksum:
                w.line()
                w.line("// E2E SAE-J1850 CRC-8 checksum (bits 0..7) over can_id + data[1..len-1].")
                w.line(
                    f"out_frame->data[0] = eer_crc8_sae_j1850("
                    f"EER_MSG_CRC_SEED_{m_enum}, EER_MSG_ID_{m_enum}, "
                    f"&out_frame->data[1], (uint16_t)(EER_MSG_LEN_{m_enum} - 1u));"
                )
        w.line()

    def _emit_unpack_fn(self, w: CodeWriter, net: NetworkIR, msg: MessageIR, node_name: str) -> None:
        m_enum = msg.name.upper()
        with w.block(
            f"static void unpack_{m_enum.lower()}(eer_comms_node_t* node, const eer_can_frame_t* frame) {{",
            "}",
        ):
            first = True
            for sig in msg.signals:
                if node_name in sig.rx_nodes:
                    if not first:
                        w.line()
                    first = False
                    self._emit_unpack_signal(w, net, sig)
        w.line()

    def _emit_gateway_mask(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        gw_routes = net.gateway_routes(node_name)
        msg_by_id = {m.can_id: m for m in net.messages}
        w.line("// Return bitmask of destination buses to forward a frame received on src_bus.")
        with w.block("uint32_t eer_comms_gateway_mask(eer_bus_t src_bus, uint32_t can_id) {", "}"):
            w.line("uint32_t mask = 0u;")
            if not gw_routes:
                w.line("(void)src_bus;")
                w.line("(void)can_id;")
            else:
                with w.block("switch (src_bus) {", "}"):
                    for src_bus, by_id in gw_routes.items():
                        src_enum = src_bus.upper()
                        with w.block(f"case EER_BUS_{src_enum}:"):
                            with w.block("switch (can_id) {", "}"):
                                for cid, dsts in sorted(by_id.items()):
                                    m_enum = msg_by_id[cid].name.upper()
                                    with w.block(f"case EER_MSG_ID_{m_enum}:"):
                                        w.line(f"mask = {self._bus_mask(dsts)};")
                                        w.line("break;")
                                with w.block("default:"):
                                    w.line("break;")
                            w.line("break;")
                    with w.block("default:"):
                        w.line("break;")
            w.line("return mask;")
        w.line()

    def _emit_init_fn(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        tx_sigs = net.tx_signals(node_name)
        rx_sigs = net.rx_signals(node_name)
        w.line("// Initialize signals to schema defaults; all RX signals start MIA until received.")
        with w.block("void eer_comms_init(eer_comms_node_t* node) {", "}"):
            with w.block("if (node != NULL) {", "}"):
                w.line("memset(node, 0, sizeof(*node));")
                nonzero_tx = [s for s in tx_sigs if s.default != 0]
                if nonzero_tx:
                    w.line()
                    for sig in nonzero_tx:
                        w.line(f"node->tx.{sig.name} = {self._format_default(sig, net)};")
                nonzero_rx = [s for s in rx_sigs if s.default != 0]
                if nonzero_rx:
                    w.line()
                    for sig in nonzero_rx:
                        w.line(f"node->rx.{sig.name} = {self._format_default(sig, net)};")
                if rx_sigs:
                    w.line()
                    for sig in rx_sigs:
                        w.line(f"node->rx_mia.{sig.name} = true;")
        w.line()

    def _emit_tx_frame_fn(self, w: CodeWriter, tx_msgs: tuple[MessageIR, ...]) -> None:
        with w.block(
            "bool eer_comms_tx_frame(eer_comms_node_t* node, eer_comms_tx_msg_t msg, eer_can_frame_t* out_frame) {",
            "}",
        ):
            w.line("bool ok = false;")
            if not tx_msgs:
                w.line("(void)node;")
                w.line("(void)msg;")
                w.line("(void)out_frame;")
            else:
                with w.block("if ((node != NULL) && (out_frame != NULL)) {", "}"):
                    with w.block("switch (msg) {", "}"):
                        for msg in tx_msgs:
                            m_enum = msg.name.upper()
                            with w.block(f"case EER_TX_{m_enum}:"):
                                if msg.e2e_counter:
                                    w.line(
                                        f"pack_{m_enum.lower()}(&node->tx, node->tx_counter[EER_TX_{m_enum}], out_frame);"
                                    )
                                    w.line(
                                        f"node->tx_counter[EER_TX_{m_enum}] = "
                                        f"(uint8_t)((node->tx_counter[EER_TX_{m_enum}] + 1u) & 0x0Fu);"
                                    )
                                else:
                                    w.line(f"pack_{m_enum.lower()}(&node->tx, out_frame);")
                                w.line("ok = true;")
                                w.line("break;")
                        with w.block("default:"):
                            w.line("break;")
            w.line("return ok;")
        w.line()

    def _emit_rx_frame_fn(self, w: CodeWriter, rx_msgs: tuple[MessageIR, ...], node_name: str) -> None:
        w.line("// Unpack a standard-ID frame if it arrived on the expected bus with exact length.")
        with w.block(
            "bool eer_comms_rx_frame(eer_comms_node_t* node, eer_bus_t src_bus, const eer_can_frame_t* frame, uint64_t now_ms) {",
            "}",
        ):
            if not rx_msgs:
                w.line("(void)node;")
                w.line("(void)src_bus;")
                w.line("(void)frame;")
                w.line("(void)now_ms;")
                w.line("return false;")
            else:
                has_counter_rx = any(m.e2e_counter for m in rx_msgs)
                w.line("eer_comms_rx_msg_t rx_msg = EER_RX_MSG_COUNT;")
                if has_counter_rx:
                    w.line("uint8_t rx_counter = 0u;")
                w.line()
                with w.block(
                    "if ((node != NULL) && (frame != NULL) && ((frame->flags & EER_CAN_FLAG_EXTENDED) == 0u)) {",
                    "}",
                ):
                    with w.block("switch (frame->can_id) {", "}"):
                        for msg in rx_msgs:
                            m_enum = msg.name.upper()
                            expected_bus = msg.rx_arrival_bus[node_name].upper()
                            with w.block(f"case EER_MSG_ID_{m_enum}:"):
                                with w.block(
                                    f"if ((src_bus == EER_BUS_{expected_bus}) && (frame->len == EER_MSG_LEN_{m_enum})) {{",
                                    "}",
                                ):
                                    checks: list[str] = []
                                    if msg.e2e_checksum:
                                        w.line(
                                            f"uint8_t expected_crc = eer_crc8_sae_j1850("
                                            f"EER_MSG_CRC_SEED_{m_enum}, frame->can_id, "
                                            f"&frame->data[1], (uint16_t)(frame->len - 1u));"
                                        )
                                        checks.append("(frame->data[0] == expected_crc)")
                                    if msg.e2e_counter:
                                        ctr_byte = 1 if msg.e2e_checksum else 0
                                        w.line(f"uint8_t counter = (uint8_t)(frame->data[{ctr_byte}] & 0x0Fu);")
                                        w.line(
                                            f"bool counter_ok = (!node->rx_meta[EER_RX_{m_enum}].received) || "
                                            f"(counter != node->rx_meta[EER_RX_{m_enum}].last_counter);"
                                        )
                                        checks.append("counter_ok")
                                    if checks:
                                        with w.block(f"if ({' && '.join(checks)}) {{", "}"):
                                            w.line(f"unpack_{m_enum.lower()}(node, frame);")
                                            w.line(f"rx_msg = EER_RX_{m_enum};")
                                            if msg.e2e_counter:
                                                w.line("rx_counter = counter;")
                                    else:
                                        w.line(f"unpack_{m_enum.lower()}(node, frame);")
                                        w.line(f"rx_msg = EER_RX_{m_enum};")
                                w.line("break;")
                        with w.block("default:"):
                            w.line("break;")
                w.line()
                with w.block("if (rx_msg != EER_RX_MSG_COUNT) {", "}"):
                    w.line("node->rx_meta[rx_msg].received = true;")
                    if has_counter_rx:
                        w.line("node->rx_meta[rx_msg].last_counter = rx_counter;")
                    w.line("node->rx_meta[rx_msg].last_rx_ms = now_ms;")
                w.line()
                w.line("return (rx_msg != EER_RX_MSG_COUNT);")
        w.line()

    def _emit_eval_mia_fn(
        self,
        w: CodeWriter,
        rx_msgs: tuple[MessageIR, ...],
        node_name: str,
    ) -> None:
        w.line("// Flag signals whose parent message has not been received within its MIA timeout.")
        with w.block("void eer_comms_eval_mia(eer_comms_node_t* node, uint64_t now_ms) {", "}"):
            if not rx_msgs:
                w.line("(void)node;")
                w.line("(void)now_ms;")
            else:
                with w.block("if (node != NULL) {", "}"):
                    for i, msg in enumerate(rx_msgs):
                        if i > 0:
                            w.line()
                        m_enum = msg.name.upper()
                        w.line(f"// {msg.name}")
                        with w.block("{", "}"):
                            w.line(f"const eer_rx_meta_t* meta = &node->rx_meta[EER_RX_{m_enum}];")
                            w.line("bool elapsed_valid = meta->received && (now_ms >= meta->last_rx_ms);")
                            w.line("uint64_t age_ms = elapsed_valid ? (now_ms - meta->last_rx_ms) : UINT64_C(0);")
                            for sig in msg.signals:
                                if node_name in sig.rx_nodes:
                                    w.line(
                                        f"node->rx_mia.{sig.name} = (!meta->received) || "
                                        f"(elapsed_valid && (age_ms >= (uint64_t)EER_SIG_MIA_MS_{sig.name.upper()}));"
                                    )
        w.line()

    def _emit_source(self, net: NetworkIR, node_name: str, header_name: str) -> str:
        node = net.require_node(node_name)
        tx_msgs = net.tx_messages(node_name)
        rx_msgs = net.rx_messages(node_name)
        tx_sigs = net.tx_signals(node_name)

        w = CodeWriter()
        w.line(f"// Generated from comms schema for node '{node_name}'. Do not edit.")
        w.line(f'#include "{header_name}"')
        w.line()
        if any(not s.discrete for s in tx_sigs):
            w.line("#include <math.h>")
        w.line("#include <string.h>")
        w.line()

        for msg in tx_msgs:
            self._emit_pack_fn(w, net, msg)
        for msg in rx_msgs:
            self._emit_unpack_fn(w, net, msg, node_name)

        self._emit_init_fn(w, net, node_name)
        self._emit_tx_frame_fn(w, tx_msgs)
        self._emit_rx_frame_fn(w, rx_msgs, node_name)
        self._emit_eval_mia_fn(w, rx_msgs, node_name)
        if node.gateway:
            self._emit_gateway_mask(w, net, node_name)

        return w.render()
