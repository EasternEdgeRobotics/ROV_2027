"""C99 per-node code emitter."""

from __future__ import annotations

import math

from ..ir import EnumIR, MessageIR, NetworkIR, SchemaError, SignalIR
from .base import CodeWriter, Emitter, intel_byte_chunks, signal_doc_lines, signal_summary, to_upper_snake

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
        "alignas alignof and and_eq asm auto bitand bitor bool break case catch char "
        "char8_t char16_t char32_t class compl concept const consteval constexpr "
        "constinit const_cast continue co_await co_return co_yield decltype default "
        "delete do double dynamic_cast else enum explicit export extern false float "
        "for friend goto if inline int long mutable namespace new noexcept not not_eq "
        "nullptr operator or or_eq private protected public register reinterpret_cast "
        "requires restrict return short signed sizeof static static_assert static_cast "
        "struct switch template this thread_local throw true try typedef typeid "
        "typename union unsigned using virtual void volatile wchar_t while xor xor_eq".split()
    )

    def validate_network(self, net: NetworkIR) -> None:
        super().validate_network(net)
        for node in net.nodes.values():
            if len(node.buses) > 32:
                raise SchemaError(f"Node {node.name!r} has more than 32 buses (uint32_t mask limit)")

        seen_bus_enums: set[str] = set()
        seen_enumerators: set[str] = {
            "EER_BUS_COUNT",
            "EER_TX_MSG_COUNT",
            "EER_RX_MSG_COUNT",
            "EER_COMMS_NODE_NAME",
            "EER_COMMS_MAX_FRAME_BYTES",
            "EER_CAN_FLAG_EXTENDED",
            "EER_CAN_FLAG_FD",
        }
        for bname in net.buses:
            enum_name = to_upper_snake(bname)
            if enum_name == "COUNT":
                raise SchemaError(f"Bus {bname!r} collides with reserved enum sentinel EER_BUS_COUNT")
            if enum_name in seen_bus_enums:
                raise SchemaError(f"Bus {bname!r} collides with another bus enum EER_BUS_{enum_name}")
            seen_bus_enums.add(enum_name)
            seen_enumerators.add(f"EER_BUS_{enum_name}")

        seen_enum_types: set[str] = set()
        for enum_ir in net.enums.values():
            ctype = self._enum_ctype(enum_ir.name)
            if ctype in _RESERVED_C_TYPES:
                raise SchemaError(f"Enum {enum_ir.name!r} collides with reserved C type {ctype!r}")
            if ctype in seen_enum_types:
                raise SchemaError(f"Enum {enum_ir.name!r} collides with another enum C type {ctype!r}")
            seen_enum_types.add(ctype)
            for member_name, _ in enum_ir.values:
                enumerator = self._enum_member(enum_ir.name, member_name)
                if enumerator in seen_enumerators:
                    raise SchemaError(
                        f"Enum {enum_ir.name!r} member {member_name!r} collides with C symbol {enumerator!r}"
                    )
                seen_enumerators.add(enumerator)

        seen_msg_enums: set[str] = set()
        seen_sig_macros: set[str] = set()
        for msg in net.messages:
            m_enum = to_upper_snake(msg.name)
            if m_enum == "MSG_COUNT":
                raise SchemaError(f"Message {msg.name!r} collides with reserved enum sentinel")
            if m_enum in seen_msg_enums:
                raise SchemaError(f"Message {msg.name!r} collides with another message enum {m_enum!r}")
            seen_msg_enums.add(m_enum)
            msg_symbols = [
                f"EER_TX_{m_enum}",
                f"EER_RX_{m_enum}",
                f"EER_MSG_ID_{m_enum}",
                f"EER_MSG_LEN_{m_enum}",
                f"EER_MSG_PERIOD_MS_{m_enum}",
                f"EER_MSG_TX_BUS_MASK_{m_enum}",
            ]
            if msg.e2e_checksum:
                msg_symbols.append(f"EER_MSG_CRC_SEED_{m_enum}")
            for sym in msg_symbols:
                if sym in seen_enumerators:
                    raise SchemaError(f"Message {msg.name!r} collides with C symbol {sym!r}")
            if msg.period_ms > _UINT32_MAX:
                raise SchemaError(f"Message {msg.name!r} period_ms exceeds uint32_t")

            for sig in msg.signals:
                macro = sig.name.upper()
                if macro in seen_sig_macros:
                    raise SchemaError(f"Signal {sig.name!r} collides case-insensitively with another signal macro")
                seen_sig_macros.add(macro)
                sig_symbols = [f"EER_SIG_MIA_MS_{macro}"]
                if sig.enum_type is None:
                    sig_symbols.extend(
                        [
                            f"EER_SIG_MIN_{macro}",
                            f"EER_SIG_MAX_{macro}",
                            f"EER_SIG_OFFSET_{macro}",
                            f"EER_SIG_RES_{macro}",
                            f"EER_SIG_RAW_MAX_{macro}",
                        ]
                    )
                for sym in sig_symbols:
                    if sym in seen_enumerators:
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
                    unpacked_max = sig.raw_max * res + off
                    if lo >= 0:
                        if unpacked_max > _UINT64_MAX:
                            raise SchemaError(f"Discrete signal {sig.name!r} exceeds uint64_t on unpack")
                    else:
                        if lo < _INT64_MIN or unpacked_max > _INT64_MAX:
                            raise SchemaError(f"Discrete signal {sig.name!r} exceeds int64_t on unpack")
                else:
                    if sig.bits > 53:
                        raise SchemaError(
                            f"Continuous signal {sig.name!r} requires {sig.bits} bits (> 53-bit IEEE-754 double precision)"
                        )
                    for val in (sig.minimum, sig.maximum, sig.offset, sig.resolution, sig.default):
                        if not math.isfinite(float(val)):
                            raise SchemaError(f"Continuous signal {sig.name!r} value {val} overflows IEEE-754 double")
                    if not math.isfinite(float(sig.maximum - sig.offset)):
                        raise SchemaError(f"Continuous signal {sig.name!r} span (max - offset) overflows IEEE-754 double")
                    if float(sig.resolution) <= 0.0:
                        raise SchemaError(f"Continuous signal {sig.name!r} resolution {sig.resolution} underflows IEEE-754 double")

        overlap = seen_msg_enums & seen_sig_macros
        if overlap:
            raise SchemaError(f"Message and signal names collide in C identifiers: {sorted(overlap)}")

    @staticmethod
    def _enum_ctype(enum_name: str) -> str:
        return f"eer_{to_upper_snake(enum_name).lower()}_t"

    @staticmethod
    def _enum_member(enum_name: str, member_name: str) -> str:
        return f"EER_{to_upper_snake(enum_name)}_{to_upper_snake(member_name)}"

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
        unpacked_max = sig.raw_max * int(sig.resolution) + int(sig.offset)
        hi = max(int(sig.maximum), unpacked_max)
        if lo == 0 and hi == 1:
            return "bool"
        if lo >= 0:
            if hi <= _UINT8_MAX:
                return "uint8_t"
            if hi <= _UINT16_MAX:
                return "uint16_t"
            if hi <= _UINT32_MAX:
                return "uint32_t"
            return "uint64_t"
        if lo >= _INT8_MIN and hi <= _INT8_MAX:
            return "int8_t"
        if lo >= _INT16_MIN and hi <= _INT16_MAX:
            return "int16_t"
        if lo >= _INT32_MIN and hi <= _INT32_MAX:
            return "int32_t"
        return "int64_t"

    def _emit_node_unchecked(self, net: NetworkIR, node_name: str) -> dict[str, str]:
        net.require_node(node_name)
        stem = f"eer_comms_{node_name.lower()}"
        header_name = f"{stem}.h"
        source_name = f"{stem}.c"
        return {
            header_name: self._emit_header(net, node_name),
            source_name: self._emit_source(net, node_name, header_name),
        }

    @staticmethod
    def _uint32_lit(v: int) -> str:
        return f"UINT32_C({v})"

    @staticmethod
    def _int32_lit(v: int) -> str:
        if v == _INT32_MIN:
            return "(-INT32_C(2147483647) - 1)"
        if v < 0:
            return f"(INT32_C({v}))"
        return f"INT32_C({v})"

    @staticmethod
    def _int64_lit(v: int) -> str:
        if v == _INT64_MIN:
            return "(-INT64_C(9223372036854775807) - 1)"
        if v < 0:
            return f"(INT64_C({v}))"
        return f"INT64_C({v})"

    @staticmethod
    def _uint64_lit(v: int) -> str:
        return f"UINT64_C({v})"

    @staticmethod
    def _needs_64bit_raw(sig: SignalIR) -> bool:
        if not sig.discrete:
            return sig.bits > 32
        lo, hi = int(sig.minimum), int(sig.maximum)
        res, off = int(sig.resolution), int(sig.offset)
        if sig.bits > 32 or res > _UINT32_MAX or off < _INT32_MIN or off > _UINT32_MAX:
            return True
        if hi - off > _UINT32_MAX:
            return True
        unpacked_max = sig.raw_max * res + off
        if lo >= 0:
            return unpacked_max > _UINT32_MAX
        return lo < _INT32_MIN or unpacked_max > _INT32_MAX

    @staticmethod
    def _double_lit(v: float) -> str:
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
        if ctype == "uint32_t":
            return f"UINT32_C({val})"
        if ctype == "int32_t":
            return self._int32_lit(val)
        if ctype == "int64_t":
            return self._int64_lit(val)
        if ctype == "uint64_t":
            return self._uint64_lit(val)
        if ctype.startswith("uint"):
            return f"{val}u"
        return f"{val}"

    def _emit_header_enums(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        node = net.require_node(node_name)
        w.line("// Buses connected to this node.")
        with w.block("typedef enum {", "} eer_bus_t;"):
            for i, bname in enumerate(node.buses):
                w.line(f"EER_BUS_{to_upper_snake(bname)} = {i},")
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
                m_enum = to_upper_snake(msg.name)
                w.line(f"#define EER_MSG_ID_{m_enum} UINT32_C({msg.can_id})")
                w.line(f"#define EER_MSG_LEN_{m_enum} {msg.length_bytes}u")
                w.line(f"#define EER_MSG_PERIOD_MS_{m_enum} UINT32_C({msg.period_ms})")
                if msg.e2e_checksum:
                    w.line(f"#define EER_MSG_CRC_SEED_{m_enum} 0x{msg.checksum_seed:02X}u")
                if msg.tx_node == node_name:
                    mask = " | ".join(
                        f"(UINT32_C(1) << EER_BUS_{to_upper_snake(b)})" for b in msg.tx_buses
                    )
                    w.line(f"#define EER_MSG_TX_BUS_MASK_{m_enum} ({mask})")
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
                u_lit = self._uint64_lit if use_64 else self._uint32_lit
                s_lit = self._int64_lit if use_64 else self._int32_lit
                if sig.discrete:
                    lo, hi = int(sig.minimum), int(sig.maximum)
                    res, off = int(sig.resolution), int(sig.offset)
                    bound_lit = u_lit if (ctype != "bool" and ctype.startswith("uint")) else s_lit
                    off_lit = u_lit(off) if off >= 0 else s_lit(off)
                    w.line(f"#define EER_SIG_MIN_{sname} {bound_lit(lo)}")
                    w.line(f"#define EER_SIG_MAX_{sname} {bound_lit(hi)}")
                    w.line(f"#define EER_SIG_OFFSET_{sname} {off_lit}")
                    w.line(f"#define EER_SIG_RES_{sname} {u_lit(res)}")
                    w.line(f"#define EER_SIG_RAW_MAX_{sname} {u_lit(sig.raw_max)}")
                else:
                    is_float = ctype == "float"
                    w.line(f"#define EER_SIG_MIN_{sname} {self._float_lit(float(sig.minimum), is_float)}")
                    w.line(f"#define EER_SIG_MAX_{sname} {self._float_lit(float(sig.maximum), is_float)}")
                    w.line(f"#define EER_SIG_OFFSET_{sname} {self._float_lit(float(sig.offset), is_float)}")
                    w.line(f"#define EER_SIG_RES_{sname} {self._float_lit(float(sig.resolution), is_float)}")
                    w.line(f"#define EER_SIG_RAW_MAX_{sname} {u_lit(sig.raw_max)}")
            w.line()

    def _emit_header_structs(self, w: CodeWriter, net: NetworkIR, node_name: str) -> None:
        tx_msgs = net.tx_messages(node_name)
        rx_msgs = net.rx_messages(node_name)
        tx_sigs = net.tx_signals(node_name)
        rx_sigs = net.rx_signals(node_name)

        with w.block("typedef struct {", "} eer_comms_tx_t;"):
            if tx_sigs:
                for i, msg in enumerate(tx_msgs):
                    if i > 0:
                        w.line()
                    w.line(f"// {msg.name}")
                    for sig in msg.signals:
                        w.line(f"{self.type_for(sig)} {sig.name};  // {signal_summary(sig)}")
            else:
                w.line("uint8_t _unused;")
        w.line()

        with w.block("typedef struct {", "} eer_comms_rx_t;"):
            if rx_sigs:
                for i, msg in enumerate(rx_msgs):
                    if i > 0:
                        w.line()
                    w.line(f"// {msg.name}")
                    for sig in msg.signals:
                        if node_name in sig.rx_nodes:
                            w.line(f"{self.type_for(sig)} {sig.name};  // {signal_summary(sig)}")
            else:
                w.line("uint8_t _unused;")
        w.line()

        with w.block("typedef struct {", "} eer_comms_rx_mia_t;"):
            if rx_sigs:
                for i, msg in enumerate(rx_msgs):
                    if i > 0:
                        w.line()
                    w.line(f"// {msg.name}")
                    for sig in msg.signals:
                        if node_name in sig.rx_nodes:
                            w.line(f"bool {sig.name};")
            else:
                w.line("uint8_t _unused;")
        w.line()

        with w.block("typedef enum {", "} eer_comms_tx_msg_t;"):
            for i, msg in enumerate(tx_msgs):
                w.line(f"EER_TX_{to_upper_snake(msg.name)} = {i},")
            w.line(f"EER_TX_MSG_COUNT = {len(tx_msgs)}")
        w.line()

        with w.block("typedef enum {", "} eer_comms_rx_msg_t;"):
            for i, msg in enumerate(rx_msgs):
                w.line(f"EER_RX_{to_upper_snake(msg.name)} = {i},")
            w.line(f"EER_RX_MSG_COUNT = {len(rx_msgs)}")
        w.line()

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
        for byte_idx, bit_in_byte, raw_shift, width in intel_byte_chunks(start_bit, bits):
            mask = (1 << width) - 1
            shifted = "raw" if raw_shift == 0 else f"(raw >> {raw_shift}u)"
            masked = f"({shifted} & {lit}(0x{mask:02X}))"
            placed = masked if bit_in_byte == 0 else f"({masked} << {bit_in_byte}u)"
            w.line(f"out_frame->data[{byte_idx}] |= (uint8_t){placed};")

    def _emit_unpack_bits(self, w: CodeWriter, start_bit: int, bits: int, use_64: bool) -> None:
        raw_type = "uint64_t" if use_64 else "uint32_t"
        lit = "UINT64_C" if use_64 else "UINT32_C"
        terms: list[str] = []
        for byte_idx, bit_in_byte, raw_shift, width in intel_byte_chunks(start_bit, bits):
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

    def _emit_pack_signal(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        ctype = self.type_for(sig)
        sname = sig.name.upper()
        use_64 = self._needs_64bit_raw(sig)
        raw_type = "uint64_t" if use_64 else "uint32_t"
        signed_type = "int64_t" if use_64 else "int32_t"
        u_lit = self._uint64_lit if use_64 else self._uint32_lit
        raw_max_macro = f"EER_SIG_RAW_MAX_{sname}"
        min_macro = f"EER_SIG_MIN_{sname}"
        max_macro = f"EER_SIG_MAX_{sname}"
        off_macro = f"EER_SIG_OFFSET_{sname}"
        res_macro = f"EER_SIG_RES_{sname}"
        for line in signal_doc_lines(sig):
            w.line(f"// {line}")
        with w.block("{", "}"):
            if sig.enum_type is not None:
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
            elif sig.discrete:
                lo, hi = int(sig.minimum), int(sig.maximum)
                res, off = int(sig.resolution), int(sig.offset)
                off_u = off_macro if off >= 0 else f"({raw_type}){off_macro}"
                if ctype == "bool":
                    v_expr = f"(tx->{sig.name} ? {u_lit(1)} : {u_lit(0)})"
                    diff_expr = v_expr if off == 0 else f"({v_expr} - {off_u})"
                elif ctype.startswith("uint"):
                    type_min, type_max = _TYPE_BOUNDS[ctype]
                    needs_clamp = (lo > type_min) or (hi < type_max)
                    if needs_clamp:
                        w.line(f"{raw_type} physical_value = ({raw_type})tx->{sig.name};")
                        if lo > type_min:
                            with w.block(f"if (physical_value < {min_macro}) {{", "}"):
                                w.line(f"physical_value = {min_macro};")
                        if hi < type_max:
                            with w.block(f"if (physical_value > {max_macro}) {{", "}"):
                                w.line(f"physical_value = {max_macro};")
                        diff_expr = "physical_value" if off == 0 else f"(physical_value - {off_u})"
                    else:
                        v_expr = f"({raw_type})tx->{sig.name}"
                        diff_expr = v_expr if off == 0 else f"({v_expr} - {off_u})"
                else:
                    type_min, type_max = _TYPE_BOUNDS[ctype]
                    w.line(f"{signed_type} physical_value = ({signed_type})tx->{sig.name};")
                    if lo > type_min:
                        with w.block(f"if (physical_value < {min_macro}) {{", "}"):
                            w.line(f"physical_value = {min_macro};")
                    if hi < type_max:
                        with w.block(f"if (physical_value > {max_macro}) {{", "}"):
                            w.line(f"physical_value = {max_macro};")
                    diff_expr = f"({raw_type})physical_value" if off == 0 else f"(({raw_type})physical_value - {off_u})"

                if res == 1:
                    w.line(f"{raw_type} raw = {diff_expr};")
                else:
                    half_up = u_lit(res - (res // 2))
                    w.line(f"{raw_type} offset_value = {diff_expr};")
                    w.line(
                        f"{raw_type} raw = (offset_value / {res_macro}) + (((offset_value % {res_macro}) >= {half_up}) ? {u_lit(1)} : {u_lit(0)});"
                    )
                    with w.block(f"if (raw > {raw_max_macro}) {{", "}"):
                        w.line(f"raw = {raw_max_macro};")
                self._emit_pack_bits(w, sig.start_bit, sig.bits, use_64)
            else:
                is_float = ctype == "float"
                round_fn = "roundf" if is_float else "round"
                zero_lit = "0.0f" if is_float else "0.0"
                w.line(f"{ctype} physical_value = tx->{sig.name};")
                with w.block(f"if (!(physical_value >= {min_macro})) {{", "}"):
                    w.line(f"physical_value = {min_macro};")
                with w.block(f"else if (physical_value > {max_macro}) {{", "}"):
                    w.line(f"physical_value = {max_macro};")
                shifted = "physical_value" if float(sig.offset) == 0.0 else f"(physical_value - {off_macro})"
                w.line(f"{ctype} scaled = {shifted} / {res_macro};")
                w.line(f"{raw_type} raw = {u_lit(0)};")
                with w.block(f"if (scaled > {zero_lit}) {{", "}"):
                    w.line(f"{ctype} rounded = {round_fn}(scaled);")
                    w.line(
                        f"raw = (rounded >= ({ctype}){raw_max_macro}) ? {raw_max_macro} : ({raw_type})rounded;"
                    )
                self._emit_pack_bits(w, sig.start_bit, sig.bits, use_64)

    def _emit_unpack_signal(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        ctype = self.type_for(sig)
        sname = sig.name.upper()
        use_64 = self._needs_64bit_raw(sig)
        raw_type = "uint64_t" if use_64 else "uint32_t"
        signed_type = "int64_t" if use_64 else "int32_t"
        off_macro = f"EER_SIG_OFFSET_{sname}"
        res_macro = f"EER_SIG_RES_{sname}"
        for line in signal_doc_lines(sig):
            w.line(f"// {line}")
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
        m_enum = to_upper_snake(msg.name)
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
        m_enum = to_upper_snake(msg.name)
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
                        src_enum = to_upper_snake(src_bus)
                        with w.block(f"case EER_BUS_{src_enum}:"):
                            with w.block("switch (can_id) {", "}"):
                                for cid, dsts in sorted(by_id.items()):
                                    m_enum = to_upper_snake(msg_by_id[cid].name)
                                    mask_expr = " | ".join(
                                        f"(UINT32_C(1) << EER_BUS_{to_upper_snake(d)})"
                                        for d in dsts
                                    )
                                    with w.block(f"case EER_MSG_ID_{m_enum}:"):
                                        w.line(f"mask = {mask_expr};")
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
                            m_enum = to_upper_snake(msg.name)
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
                            m_enum = to_upper_snake(msg.name)
                            expected_bus = to_upper_snake(msg.rx_arrival_bus[node_name])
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
        rx_sigs: tuple[SignalIR, ...],
        node_name: str,
    ) -> None:
        w.line("// Flag signals whose parent message has not been received within its MIA timeout.")
        with w.block("void eer_comms_eval_mia(eer_comms_node_t* node, uint64_t now_ms) {", "}"):
            if not rx_sigs:
                w.line("(void)node;")
                w.line("(void)now_ms;")
            else:
                with w.block("if (node != NULL) {", "}"):
                    for i, msg in enumerate(rx_msgs):
                        if i > 0:
                            w.line()
                        m_enum = to_upper_snake(msg.name)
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
        rx_sigs = net.rx_signals(node_name)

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
        self._emit_eval_mia_fn(w, rx_msgs, rx_sigs, node_name)
        if node.gateway:
            self._emit_gateway_mask(w, net, node_name)

        return w.render()
