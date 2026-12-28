"""Typed Python per-node code emitter."""

from __future__ import annotations

import builtins
import keyword
from enum import IntEnum

from ..ir import MessageIR, NetworkIR, SchemaError, SignalIR
from .base import CodeWriter, Emitter


_RESERVED_PY_NAMES = frozenset(dir(builtins)) | frozenset(
    {
        "annotations",
        "math",
        "dataclass",
        "IntEnum",
        "CanFrame",
        "RxMeta",
        "CAN_FLAG_EXTENDED",
        "CAN_FLAG_FD",
        "crc8_sae_j1850",
        "monotonic_ms",
        "NODE_NAME",
        "Bus",
        "TxMsg",
        "RxMsg",
        "CommsTx",
        "CommsRx",
        "CommsRxMia",
        "CommsNode",
    }
)
_RESERVED_PY_ENUM_MEMBERS = frozenset(dir(IntEnum)) | frozenset({"mro", "name", "value"})


class PythonEmitter(Emitter):
    name = "python"
    reserved_keywords = frozenset(keyword.kwlist)

    def validate_network(self, net: NetworkIR) -> None:
        super().validate_network(net)
        for enum_ir in net.enums.values():
            if enum_ir.name in _RESERVED_PY_NAMES:
                raise SchemaError(
                    f"Enum {enum_ir.name!r} collides with reserved Python symbol {enum_ir.name!r}"
                )
            for member_name, _ in enum_ir.values:
                if member_name in _RESERVED_PY_ENUM_MEMBERS:
                    raise SchemaError(
                        f"Enum {enum_ir.name!r} member {member_name!r} collides with reserved IntEnum attribute"
                    )

        for msg in net.messages:
            for cname in self.msg_constant_names(msg):
                if cname in net.enums:
                    raise SchemaError(f"Enum {cname!r} collides with Python constant {cname!r}")
            for sig in msg.signals:
                for cname in self.sig_constant_names(sig):
                    if cname in net.enums:
                        raise SchemaError(f"Enum {cname!r} collides with Python constant {cname!r}")
                self.validate_ieee754_double(sig)

    def type_for(self, sig: SignalIR) -> str:
        if sig.enum_type is not None:
            return sig.enum_type
        if not sig.discrete:
            return "float"
        if int(sig.minimum) == 0 and int(sig.maximum) == 1:
            return "bool"
        return "int"

    def _emit_node_unchecked(self, net: NetworkIR, node_name: str) -> dict[str, str]:
        net.require_node(node_name)
        return {f"eer_comms_{node_name.lower()}.py": self._emit_module(net, node_name)}

    def _format_default(self, sig: SignalIR, net: NetworkIR) -> str:
        if sig.enum_type is not None:
            enum_ir = net.enums[sig.enum_type]
            member = enum_ir.member_of(int(sig.default))
            assert member is not None
            return f"{enum_ir.name}.{member}"
        ptype = self.type_for(sig)
        if ptype == "bool":
            return "True" if int(sig.default) != 0 else "False"
        if ptype == "int":
            return str(int(sig.default))
        v = float(sig.default)
        return "0.0" if v == 0.0 else repr(v)

    @staticmethod
    def _emit_pack_bits(w: CodeWriter, start_bit: int, bits: int) -> None:
        for byte_idx, bit_in_byte, raw_shift, width in Emitter.intel_byte_chunks(start_bit, bits):
            mask = (1 << width) - 1
            shifted = "raw" if raw_shift == 0 else f"(raw >> {raw_shift})"
            masked = f"({shifted} & 0x{mask:02X})"
            placed = masked if bit_in_byte == 0 else f"({masked} << {bit_in_byte})"
            w.line(f"buf[{byte_idx}] |= {placed}")

    @staticmethod
    def _emit_unpack_bits(w: CodeWriter, start_bit: int, bits: int) -> None:
        terms: list[str] = []
        for byte_idx, bit_in_byte, raw_shift, width in Emitter.intel_byte_chunks(start_bit, bits):
            mask = (1 << width) - 1
            byte_expr = f"frame.data[{byte_idx}]"
            if bit_in_byte == 0 and width == 8:
                piece = byte_expr
            elif bit_in_byte == 0:
                piece = f"({byte_expr} & 0x{mask:02X})"
            elif bit_in_byte + width == 8:
                piece = f"({byte_expr} >> {bit_in_byte})"
            else:
                piece = f"(({byte_expr} >> {bit_in_byte}) & 0x{mask:02X})"
            terms.append(piece if raw_shift == 0 else f"({piece} << {raw_shift})")
        w.line("raw = " + " | ".join(terms))

    def _emit_pack_signal(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        sname = sig.name.upper()
        w.line(f"# {sig.name}: {self.signal_summary(sig)}")
        if sig.enum_type is not None:
            default_lit = self._format_default(sig, net)
            w.line(f"enum_val = tx.{sig.name}")
            w.line("if isinstance(enum_val, bool) or not isinstance(enum_val, int):")
            w.line(f"    raw = int({default_lit})")
            w.line("else:")
            w.line("    try:")
            w.line(f"        raw = int({sig.enum_type}(enum_val))")
            w.line("    except ValueError:")
            w.line(f"        raw = int({default_lit})")
            self._emit_pack_bits(w, sig.start_bit, sig.bits)
        elif sig.discrete:
            res, off = int(sig.resolution), int(sig.offset)
            w.line(f"physical_value = int(tx.{sig.name})")
            w.line(f"if physical_value < SIG_MIN_{sname}:")
            w.line(f"    physical_value = SIG_MIN_{sname}")
            w.line(f"elif physical_value > SIG_MAX_{sname}:")
            w.line(f"    physical_value = SIG_MAX_{sname}")
            diff_expr = "physical_value" if off == 0 else f"(physical_value - SIG_OFFSET_{sname})"
            if res == 1:
                w.line(f"raw = {diff_expr}")
            else:
                w.line(f"raw = ({diff_expr} + (SIG_RES_{sname} // 2)) // SIG_RES_{sname}")
                w.line(f"if raw > SIG_RAW_MAX_{sname}:")
                w.line(f"    raw = SIG_RAW_MAX_{sname}")
            self._emit_pack_bits(w, sig.start_bit, sig.bits)
        else:
            w.line(f"physical_value = float(tx.{sig.name})")
            w.line(f"if math.isnan(physical_value) or physical_value < SIG_MIN_{sname}:")
            w.line(f"    physical_value = SIG_MIN_{sname}")
            w.line(f"elif physical_value > SIG_MAX_{sname}:")
            w.line(f"    physical_value = SIG_MAX_{sname}")
            shifted = "physical_value" if float(sig.offset) == 0.0 else f"(physical_value - SIG_OFFSET_{sname})"
            w.line(f"scaled = {shifted} / SIG_RES_{sname}")
            if sig.bits >= 53:
                w.line(
                    f"raw = 0 if scaled <= 0.0 else min(SIG_RAW_MAX_{sname}, "
                    f"int(scaled) if scaled >= 4503599627370496.0 else int(math.floor(scaled + 0.5)))"
                )
            else:
                w.line(
                    f"raw = 0 if scaled <= 0.0 else min(SIG_RAW_MAX_{sname}, int(math.floor(scaled + 0.5)))"
                )
            self._emit_pack_bits(w, sig.start_bit, sig.bits)

    def _emit_unpack_signal(self, w: CodeWriter, net: NetworkIR, sig: SignalIR) -> None:
        ptype = self.type_for(sig)
        sname = sig.name.upper()
        w.line(f"# {sig.name}: {self.signal_summary(sig)}")
        self._emit_unpack_bits(w, sig.start_bit, sig.bits)
        if sig.enum_type is not None:
            default_lit = self._format_default(sig, net)
            w.line("try:")
            w.line(f"    node.rx.{sig.name} = {sig.enum_type}(raw)")
            w.line("except ValueError:")
            w.line(f"    node.rx.{sig.name} = {default_lit}")
            w.line(f"node.rx_mia.{sig.name} = False")
            return
        if sig.discrete:
            res, off = int(sig.resolution), int(sig.offset)
            scaled = "raw" if res == 1 else f"(raw * SIG_RES_{sname})"
            expr = scaled if off == 0 else f"({scaled} + SIG_OFFSET_{sname})"
            if ptype == "bool":
                w.line(f"node.rx.{sig.name} = {expr} != 0")
            else:
                w.line(f"node.rx.{sig.name} = {expr}")
        else:
            scaled = f"(raw * SIG_RES_{sname})"
            phys = scaled if float(sig.offset) == 0.0 else f"({scaled} + SIG_OFFSET_{sname})"
            w.line(f"node.rx.{sig.name} = {phys}")
        w.line(f"node.rx_mia.{sig.name} = False")

    def _emit_pack_fn(self, w: CodeWriter, net: NetworkIR, msg: MessageIR) -> None:
        m_enum = msg.name.upper()
        is_can_fd = any(net.buses[b].transport == "can_fd" for b in msg.tx_buses)
        sig = "tx: CommsTx, counter: int" if msg.e2e_counter else "tx: CommsTx"
        with w.block(f"def _pack_{m_enum.lower()}({sig}) -> CanFrame:"):
            w.line(f"buf = bytearray(MSG_LEN_{m_enum})")
            if msg.e2e_counter:
                ctr_byte = 1 if msg.e2e_checksum else 0
                ctr_bits = "8..11" if msg.e2e_checksum else "0..3"
                w.line()
                w.line(f"# E2E 4-bit rolling counter (bits {ctr_bits}).")
                w.line(f"buf[{ctr_byte}] |= counter & 0x0F")
            for sig_ir in msg.signals:
                w.line()
                self._emit_pack_signal(w, net, sig_ir)
            if msg.e2e_checksum:
                w.line()
                w.line("# E2E SAE-J1850 CRC-8 checksum (bits 0..7) over can_id + data[1..len-1].")
                w.line(f"buf[0] = crc8_sae_j1850(MSG_CRC_SEED_{m_enum}, MSG_ID_{m_enum}, buf[1:])")
            w.line()
            flags_expr = "CAN_FLAG_FD" if is_can_fd else "0"
            w.line(f"return CanFrame(can_id=MSG_ID_{m_enum}, data=bytes(buf), flags={flags_expr})")
        w.line()
        w.line()

    def _emit_unpack_fn(self, w: CodeWriter, net: NetworkIR, msg: MessageIR, node_name: str) -> None:
        m_enum = msg.name.upper()
        with w.block(f"def _unpack_{m_enum.lower()}(node: CommsNode, frame: CanFrame) -> None:"):
            first = True
            for sig in msg.signals:
                if node_name in sig.rx_nodes:
                    if not first:
                        w.line()
                    first = False
                    self._emit_unpack_signal(w, net, sig)
        w.line()
        w.line()

    def _emit_module(self, net: NetworkIR, node_name: str) -> str:
        node = net.require_node(node_name)
        tx_msgs = net.tx_messages(node_name)
        rx_msgs = net.rx_messages(node_name)
        tx_sigs = net.tx_signals(node_name)
        rx_sigs = net.rx_signals(node_name)

        w = CodeWriter()
        w.lines(
            [
                f'"""Generated CAN comms module for node {node_name!r}. Do not edit."""',
                "",
                "from __future__ import annotations",
                "",
            ]
        )
        if any(not s.discrete for s in tx_sigs):
            w.line("import math")
        frame_imports = ["CanFrame", "RxMeta"]
        if rx_msgs:
            frame_imports.extend(["CAN_FLAG_EXTENDED", "monotonic_ms"])
        if any(net.buses[b].transport == "can_fd" for m in tx_msgs for b in m.tx_buses):
            frame_imports.append("CAN_FLAG_FD")
        if any(m.e2e_checksum for m in tx_msgs) or any(m.e2e_checksum for m in rx_msgs):
            frame_imports.append("crc8_sae_j1850")
        frame_imports.sort()

        w.lines(
            [
                "from dataclasses import dataclass",
                "from enum import IntEnum",
                "",
                "from eer_comms.frame import (",
                *[f"    {name}," for name in frame_imports],
                ")",
                "",
                f'NODE_NAME = "{node_name}"',
                "",
                "",
            ]
        )

        with w.block("class Bus(IntEnum):"):
            w.line('"""Buses connected to this node."""')
            w.line()
            for i, bname in enumerate(node.buses):
                w.line(f"{bname.upper()} = {i}")
        w.line()
        w.line()

        for enum_ir in net.used_enums(node_name):
            with w.block(f"class {enum_ir.name}(IntEnum):"):
                for member_name, val in enum_ir.values:
                    w.line(f"{member_name} = {val}")
            w.line()
            w.line()

        relevant = net.relevant_messages(node_name)
        if relevant:
            w.line("# Message CAN IDs, payload lengths (bytes), periods (ms), and TX bus masks.")
            for i, msg in enumerate(relevant):
                if i > 0:
                    w.line()
                w.line(f"# {msg.name}")
                m_enum = msg.name.upper()
                w.line(f"MSG_ID_{m_enum} = {msg.can_id}")
                w.line(f"MSG_LEN_{m_enum} = {msg.length_bytes}")
                w.line(f"MSG_PERIOD_MS_{m_enum} = {msg.period_ms}")
                if msg.e2e_checksum:
                    w.line(f"MSG_CRC_SEED_{m_enum} = 0x{msg.checksum_seed:02X}")
                if msg.tx_node == node_name:
                    mask = " | ".join(
                        f"(1 << Bus.{b.upper()})" for b in msg.tx_buses
                    )
                    w.line(f"MSG_TX_BUS_MASK_{m_enum} = {mask}")
            w.line()

        if rx_sigs:
            w.line("# Signal missing-in-action (MIA) timeouts (ms).")
            for sig in rx_sigs:
                w.line(f"SIG_MIA_MS_{sig.name.upper()} = {sig.mia_ms}")
            w.line()

        numeric_sigs = [s for s in (tx_sigs + rx_sigs) if s.enum_type is None]
        if numeric_sigs:
            w.line("# Signal bounds and wire scaling constants.")
            for i, sig in enumerate(numeric_sigs):
                if i > 0:
                    w.line()
                w.line(f"# {sig.name}")
                sname = sig.name.upper()
                if sig.discrete:
                    w.line(f"SIG_MIN_{sname} = {int(sig.minimum)}")
                    w.line(f"SIG_MAX_{sname} = {int(sig.maximum)}")
                    w.line(f"SIG_OFFSET_{sname} = {int(sig.offset)}")
                    w.line(f"SIG_RES_{sname} = {int(sig.resolution)}")
                    w.line(f"SIG_RAW_MAX_{sname} = {sig.raw_max}")
                else:
                    w.line(f"SIG_MIN_{sname} = {float(sig.minimum)!r}")
                    w.line(f"SIG_MAX_{sname} = {float(sig.maximum)!r}")
                    w.line(f"SIG_OFFSET_{sname} = {float(sig.offset)!r}")
                    w.line(f"SIG_RES_{sname} = {float(sig.resolution)!r}")
                    w.line(f"SIG_RAW_MAX_{sname} = {sig.raw_max}")
            w.line()
        w.line()

        with w.block("class TxMsg(IntEnum):"):
            if tx_msgs:
                for i, msg in enumerate(tx_msgs):
                    w.line(f"{msg.name.upper()} = {i}")
            else:
                w.line("pass")
        w.line()
        w.line()

        with w.block("class RxMsg(IntEnum):"):
            if rx_msgs:
                for i, msg in enumerate(rx_msgs):
                    w.line(f"{msg.name.upper()} = {i}")
            else:
                w.line("pass")
        w.line()
        w.line()

        w.line("@dataclass(slots=True)")
        with w.block("class CommsTx:"):
            if tx_sigs:
                for i, msg in enumerate(tx_msgs):
                    if i > 0:
                        w.line()
                    w.line(f"# {msg.name}")
                    for sig in msg.signals:
                        w.line(f"{sig.name}: {self.type_for(sig)} = {self._format_default(sig, net)}  # {self.signal_summary(sig)}")
            else:
                w.line("pass")
        w.line()
        w.line()

        w.line("@dataclass(slots=True)")
        with w.block("class CommsRx:"):
            if rx_sigs:
                for i, msg in enumerate(rx_msgs):
                    if i > 0:
                        w.line()
                    w.line(f"# {msg.name}")
                    for sig in msg.signals:
                        if node_name in sig.rx_nodes:
                            w.line(f"{sig.name}: {self.type_for(sig)} = {self._format_default(sig, net)}  # {self.signal_summary(sig)}")
            else:
                w.line("pass")
        w.line()
        w.line()

        w.line("@dataclass(slots=True)")
        with w.block("class CommsRxMia:"):
            if rx_sigs:
                for i, msg in enumerate(rx_msgs):
                    if i > 0:
                        w.line()
                    w.line(f"# {msg.name}")
                    for sig in msg.signals:
                        if node_name in sig.rx_nodes:
                            w.line(f"{sig.name}: bool = True")
            else:
                w.line("pass")
        w.line()
        w.line()

        for msg in tx_msgs:
            self._emit_pack_fn(w, net, msg)
        for msg in rx_msgs:
            self._emit_unpack_fn(w, net, msg, node_name)

        with w.block("class CommsNode:"):
            with w.block("def __init__(self) -> None:"):
                w.line('"""Initialize signals to schema defaults; all RX signals start MIA."""')
                w.line("self.tx = CommsTx()")
                w.line("self.rx = CommsRx()")
                w.line("self.rx_mia = CommsRxMia()")
                w.line(f"self.tx_counter: list[int] = [0] * {len(tx_msgs)}")
                w.line(f"self.rx_meta: list[RxMeta] = [RxMeta() for _ in range({len(rx_msgs)})]")
            w.line()

            with w.block("def tx_frame(self, msg: TxMsg) -> CanFrame:"):
                w.line('"""Pack a TX message from self.tx into a CanFrame."""')
                if not tx_msgs:
                    w.line("raise KeyError(f'Node has no TX messages: {msg!r}')")
                else:
                    for i, msg in enumerate(tx_msgs):
                        m_enum = msg.name.upper()
                        kw = "if" if i == 0 else "elif"
                        with w.block(f"{kw} msg == TxMsg.{m_enum}:"):
                            if msg.e2e_counter:
                                w.line(f"counter = self.tx_counter[TxMsg.{m_enum}]")
                                w.line(f"self.tx_counter[TxMsg.{m_enum}] = (counter + 1) & 0x0F")
                                w.line(f"return _pack_{m_enum.lower()}(self.tx, counter)")
                            else:
                                w.line(f"return _pack_{m_enum.lower()}(self.tx)")
                    w.line()
                    w.line("raise KeyError(f'Unknown TX message: {msg!r}')")
            w.line()

            with w.block(
                "def rx_frame(self, src_bus: Bus, frame: CanFrame, now_ms: int | None = None) -> bool:"
            ):
                w.line('"""Unpack a standard-ID frame if it arrived on the expected bus with exact length."""')
                if not rx_msgs:
                    w.line("return False")
                else:
                    w.line("if (frame.flags & CAN_FLAG_EXTENDED) != 0:")
                    w.line("    return False")
                    w.line()
                    w.line("timestamp_ms = monotonic_ms() if now_ms is None else now_ms")
                    w.line()
                    for i, msg in enumerate(rx_msgs):
                        m_enum = msg.name.upper()
                        kw = "if" if i == 0 else "elif"
                        expected_bus = msg.rx_arrival_bus[node_name].upper()
                        with w.block(f"{kw} frame.can_id == MSG_ID_{m_enum}:"):
                            with w.block(
                                f"if src_bus != Bus.{expected_bus} or frame.len != MSG_LEN_{m_enum}:"
                            ):
                                w.line("return False")
                            w.line(f"meta = self.rx_meta[RxMsg.{m_enum}]")
                            fail_checks: list[str] = []
                            if msg.e2e_checksum:
                                w.line(
                                    f"expected_crc = crc8_sae_j1850("
                                    f"MSG_CRC_SEED_{m_enum}, frame.can_id, frame.data[1:])"
                                )
                                fail_checks.append("frame.data[0] != expected_crc")
                            if msg.e2e_counter:
                                ctr_byte = 1 if msg.e2e_checksum else 0
                                w.line(f"counter = frame.data[{ctr_byte}] & 0x0F")
                                fail_checks.append("(meta.received and counter == meta.last_counter)")
                            if fail_checks:
                                with w.block(f"if {' or '.join(fail_checks)}:"):
                                    w.line("return False")
                            w.line(f"_unpack_{m_enum.lower()}(self, frame)")
                            if msg.e2e_counter:
                                w.line("meta.last_counter = counter")
                            w.line("meta.received = True")
                            w.line("meta.last_rx_ms = timestamp_ms")
                            w.line("return True")
                    w.line()
                    w.line("return False")
            w.line()

            with w.block("def eval_mia(self, now_ms: int | None = None) -> None:"):
                w.line('"""Flag signals whose parent message has not been received within its MIA timeout."""')
                if not rx_sigs:
                    w.line("return")
                else:
                    w.line("timestamp_ms = monotonic_ms() if now_ms is None else now_ms")
                    for msg in rx_msgs:
                        w.line()
                        w.line(f"# {msg.name}")
                        w.line(f"meta = self.rx_meta[RxMsg.{msg.name.upper()}]")
                        w.line("age_ms = timestamp_ms - meta.last_rx_ms")
                        for sig in msg.signals:
                            if node_name in sig.rx_nodes:
                                w.line(
                                    f"self.rx_mia.{sig.name} = (not meta.received) or (age_ms >= SIG_MIA_MS_{sig.name.upper()})"
                                )

            if node.gateway:
                w.line()
                gw_routes = net.gateway_routes(node_name)
                msg_by_id = {m.can_id: m for m in net.messages}
                w.line("@staticmethod")
                with w.block("def gateway_mask(src_bus: Bus, can_id: int) -> int:"):
                    w.line('"""Return bitmask of destination buses to forward a frame received on src_bus."""')
                    if not gw_routes:
                        w.line("return 0")
                    else:
                        first_src = True
                        for src_bus, by_id in gw_routes.items():
                            kw = "if" if first_src else "elif"
                            first_src = False
                            src_enum = src_bus.upper()
                            with w.block(f"{kw} src_bus == Bus.{src_enum}:"):
                                for j, (cid, dsts) in enumerate(sorted(by_id.items())):
                                    ckw = "if" if j == 0 else "elif"
                                    m_enum = msg_by_id[cid].name.upper()
                                    mask_expr = " | ".join(
                                        f"(1 << Bus.{d.upper()})" for d in dsts
                                    )
                                    with w.block(f"{ckw} can_id == MSG_ID_{m_enum}:"):
                                        w.line(f"return {mask_expr}")
                        w.line()
                        w.line("return 0")

        return w.render()
