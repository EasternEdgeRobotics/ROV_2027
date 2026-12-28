"""Vector DBC per-bus emitter."""

from __future__ import annotations

from decimal import Decimal

from ..ir import BusIR, MessageIR, NetworkIR, SchemaError, SignalIR
from .base import CodeWriter, Emitter

_DBC_INT_MAX = (1 << 31) - 1

_DBC_KEYWORDS = frozenset(
    {
        "VERSION",
        "NS_",
        "BS_",
        "BU_",
        "BO_",
        "SG_",
        "EV_",
        "CM_",
        "BA_DEF_",
        "BA_",
        "BA_DEF_DEF_",
        "VAL_",
        "VAL_TABLE_",
        "SIG_VALTYPE_",
        "BO_TX_BU_",
        "Vector__XXX",
    }
)


def _fmt_dec(d: Decimal) -> str:
    norm = d.normalize()
    if norm == 0:
        return "0"
    return format(norm, "f")


def _escape_dbc_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


class DbcEmitter(Emitter):
    name = "dbc"
    reserved_keywords = _DBC_KEYWORDS

    def validate_network(self, net: NetworkIR) -> None:
        super().validate_network(net)
        for msg in net.messages:
            if msg.period_ms > _DBC_INT_MAX:
                raise SchemaError(
                    f"Message {msg.name!r} period_ms ({msg.period_ms}) exceeds DBC GenMsgCycleTime max ({_DBC_INT_MAX})"
                )

    def emit_network(self, net: NetworkIR) -> dict[str, str]:
        self.validate_network(net)
        return {
            f"{bus.name.lower()}.dbc": self._emit_bus(net, bus)
            for bus in net.buses.values()
        }

    def _emit_bus(self, net: NetworkIR, bus: BusIR) -> str:
        msgs = [m for m in net.messages if bus.name in m.buses]
        is_fd_bus = bus.transport == "can_fd" or bus.max_frame_bytes > 8

        # Collect all nodes connected to this bus or referenced by messages on it.
        bus_nodes: list[str] = []
        for node in net.nodes.values():
            if bus.name in node.buses and node.name not in bus_nodes:
                bus_nodes.append(node.name)
        for msg in msgs:
            if msg.tx_node not in bus_nodes:
                bus_nodes.append(msg.tx_node)
            for sig in msg.signals:
                for rx in sig.rx_nodes:
                    if rx not in bus_nodes:
                        bus_nodes.append(rx)

        w = CodeWriter()
        w.lines(
            [
                'VERSION ""',
                "",
                "NS_ :",
                "    CM_",
                "    BA_DEF_",
                "    BA_",
                "    VAL_",
                "    BA_DEF_DEF_",
                "    VAL_TABLE_",
                "    SIG_VALTYPE_",
                "    BO_TX_BU_",
                "",
                "BS_:",
                "",
                f"BU_: {' '.join(bus_nodes)}",
                "",
            ]
        )

        for msg in msgs:
            self._emit_message(w, msg)
            w.line()

        self._emit_attributes(w, bus, msgs, is_fd_bus)
        self._emit_value_tables(w, net, msgs)
        return w.render()

    @staticmethod
    def _emit_message(w: CodeWriter, msg: MessageIR) -> None:
        w.line(f"BO_ {msg.can_id} {msg.name}: {msg.length_bytes} {msg.tx_node}")
        e2e_rx = ",".join(msg.rx_arrival_bus.keys()) if msg.rx_arrival_bus else "Vector__XXX"
        if msg.e2e_checksum:
            w.line(f' SG_ {msg.name}_checksum : 0|8@1+ (1,0) [0|255] "" {e2e_rx}')
        if msg.e2e_counter:
            ctr_bit = 8 if msg.e2e_checksum else 0
            w.line(f' SG_ {msg.name}_counter : {ctr_bit}|4@1+ (1,0) [0|15] "" {e2e_rx}')
        for sig in msg.signals:
            receivers = ",".join(sig.rx_nodes) if sig.rx_nodes else "Vector__XXX"
            scale = _fmt_dec(sig.resolution)
            offset = _fmt_dec(sig.offset)
            lo = _fmt_dec(sig.minimum)
            hi = _fmt_dec(sig.maximum)
            unit = _escape_dbc_str(sig.unit)
            w.line(
                f' SG_ {sig.name} : {sig.start_bit}|{sig.bits}@1+ '
                f'({scale},{offset}) [{lo}|{hi}] "{unit}" {receivers}'
            )

    @staticmethod
    def _emit_attributes(
        w: CodeWriter, bus: BusIR, msgs: list[MessageIR], is_fd_bus: bool
    ) -> None:
        w.lines(
            [
                'BA_DEF_ "BusType" STRING ;',
                'BA_DEF_ BO_ "GenMsgCycleTime" INT 0 2147483647;',
                'BA_DEF_ BO_ "VFrameFormat" ENUM '
                '"StandardCAN","ExtendedCAN","reserved","J1939PG",'
                '"reserved","reserved","reserved","reserved",'
                '"reserved","reserved","reserved","reserved",'
                '"reserved","reserved","StandardCAN_FD","ExtendedCAN_FD";',
                'BA_DEF_DEF_ "BusType" "";',
                'BA_DEF_DEF_ "GenMsgCycleTime" 0;',
                'BA_DEF_DEF_ "VFrameFormat" "StandardCAN";',
                f'BA_ "BusType" "{"CAN FD" if is_fd_bus else "CAN"}";',
            ]
        )
        for msg in msgs:
            w.line(f'BA_ "GenMsgCycleTime" BO_ {msg.can_id} {msg.period_ms};')
            if is_fd_bus or msg.length_bytes > 8:
                w.line(f'BA_ "VFrameFormat" BO_ {msg.can_id} 14;')

    @staticmethod
    def _emit_value_tables(w: CodeWriter, net: NetworkIR, msgs: list[MessageIR]) -> None:
        val_lines: list[str] = []
        for msg in msgs:
            for sig in msg.signals:
                if sig.enum_type is None:
                    continue
                enum_ir = net.enums[sig.enum_type]
                pairs = " ".join(
                    f'{val} "{_escape_dbc_str(member)}"' for member, val in enum_ir.values
                )
                val_lines.append(f"VAL_ {msg.can_id} {sig.name} {pairs} ;")
        if val_lines:
            w.line()
            w.lines(val_lines)
