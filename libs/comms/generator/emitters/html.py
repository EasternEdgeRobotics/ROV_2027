"""Jinja2 HTML network documentation bundle emitter."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..ir import BusIR, MessageIR, NetworkIR, NodeIR, SignalIR
from .base import Emitter

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


@dataclass(frozen=True)
class BitCell:
    kind: str  # "signal", "e2e-crc", "e2e-ctr", "unused"
    label: str
    bit_slice: str
    global_range: str
    colspan: int
    anchor: str
    color_idx: int


@dataclass(frozen=True)
class ByteRow:
    byte_idx: int
    bit_start: int
    bit_end: int
    cells: tuple[BitCell, ...]


@dataclass(frozen=True)
class GraphBox:
    x: int
    y: int
    w: int
    h: int
    label: str
    sublabel: str
    href: str
    kind: str  # "node" or "bus"


@dataclass(frozen=True)
class GraphEdge:
    x1: int
    y1: int
    x2: int
    y2: int


@dataclass(frozen=True)
class RoutingGraph:
    width: int
    height: int
    boxes: tuple[GraphBox, ...]
    edges: tuple[GraphEdge, ...]


def _fmt_dec(d: Decimal) -> str:
    norm = d.normalize()
    if norm == 0:
        return "0"
    return format(norm, "f")


def _e2e_summary(msg: MessageIR) -> str:
    if msg.e2e_checksum and msg.e2e_counter:
        return f"CRC-8 (0x{msg.checksum_seed:02X}) + 4-bit Counter"
    if msg.e2e_checksum:
        return f"CRC-8 (0x{msg.checksum_seed:02X})"
    if msg.e2e_counter:
        return "4-bit Counter"
    return "None"


def _sig_default_display(sig: SignalIR, net: NetworkIR) -> str:
    if sig.enum_type is not None:
        enum_ir = net.enums[sig.enum_type]
        member = enum_ir.member_of(int(sig.default))
        if member is not None:
            return f"{member} ({int(sig.default)})"
    if sig.discrete and int(sig.minimum) == 0 and int(sig.maximum) == 1:
        return "true" if int(sig.default) != 0 else "false"
    return _fmt_dec(sig.default)


def _sig_kind(sig: SignalIR) -> str:
    if sig.enum_type is not None:
        return sig.enum_type
    if sig.discrete:
        if int(sig.minimum) == 0 and int(sig.maximum) == 1:
            return "bool"
        return "uint" if sig.minimum >= 0 else "int"
    return "float"


def build_bit_grid(msg: MessageIR) -> list[ByteRow]:
    """Build byte-by-byte MSB->LSB (bit 7..0) HTML table rows with merged colspans."""
    total_bits = msg.length_bytes * 8
    # Per global bit: (kind, label, field_bit_idx, anchor, color_idx)
    bit_owner: list[tuple[str, str, int, str, int] | None] = [None] * total_bits

    if msg.e2e_checksum:
        crc_name = f"{msg.name}_checksum"
        for b in range(8):
            bit_owner[b] = ("e2e-crc", crc_name, b, f"sig-{crc_name}", -1)
    if msg.e2e_counter:
        ctr_name = f"{msg.name}_counter"
        ctr_start = 8 if msg.e2e_checksum else 0
        for b in range(4):
            bit_owner[ctr_start + b] = ("e2e-ctr", ctr_name, b, f"sig-{ctr_name}", -1)

    for idx, sig in enumerate(msg.signals):
        color_idx = idx % 8
        for b in range(sig.bits):
            bit_owner[sig.start_bit + b] = (
                "signal",
                sig.name,
                b,
                f"sig-{sig.name}",
                color_idx,
            )

    rows: list[ByteRow] = []
    for byte_idx in range(msg.length_bytes):
        cells: list[BitCell] = []
        col = 7
        while col >= 0:
            gbit = byte_idx * 8 + col
            owner = bit_owner[gbit]
            if owner is None:
                start_col = col
                while col >= 0 and bit_owner[byte_idx * 8 + col] is None:
                    col -= 1
                end_col = col + 1
                g_lo = byte_idx * 8 + end_col
                g_hi = byte_idx * 8 + start_col
                cells.append(
                    BitCell(
                        kind="unused",
                        label="",
                        bit_slice="",
                        global_range=f"{g_lo}" if g_lo == g_hi else f"{g_lo}..{g_hi}",
                        colspan=start_col - end_col + 1,
                        anchor="",
                        color_idx=-1,
                    )
                )
            else:
                kind, label, hi_field_bit, anchor, color_idx = owner
                start_col = col
                lo_field_bit = hi_field_bit
                while col >= 0:
                    cur = bit_owner[byte_idx * 8 + col]
                    if cur is None or (cur[0], cur[1], cur[3]) != (kind, label, anchor):
                        break
                    lo_field_bit = cur[2]
                    col -= 1
                end_col = col + 1
                g_lo = byte_idx * 8 + end_col
                g_hi = byte_idx * 8 + start_col
                bit_slice = (
                    f"[{hi_field_bit}]"
                    if hi_field_bit == lo_field_bit
                    else f"[{hi_field_bit}:{lo_field_bit}]"
                )
                cells.append(
                    BitCell(
                        kind=kind,
                        label=label,
                        bit_slice=bit_slice,
                        global_range=f"{g_lo}" if g_lo == g_hi else f"{g_lo}..{g_hi}",
                        colspan=start_col - end_col + 1,
                        anchor=anchor,
                        color_idx=color_idx,
                    )
                )
        rows.append(
            ByteRow(
                byte_idx=byte_idx,
                bit_start=byte_idx * 8,
                bit_end=byte_idx * 8 + 7,
                cells=tuple(cells),
            )
        )
    return rows


def build_routing_graph(msg: MessageIR) -> RoutingGraph:
    """Build a left-to-right directed bipartite SVG graph (Nodes <-> Buses) for a message."""
    gw_nodes: list[str] = []
    for hop in msg.gateway_hops:
        if hop.gateway_node not in gw_nodes:
            gw_nodes.append(hop.gateway_node)

    direct_rx = [
        rx for rx, bus in msg.rx_arrival_bus.items() if bus in msg.tx_buses
    ]
    gw_rx = [
        rx for rx, bus in msg.rx_arrival_bus.items() if bus in msg.gw_buses
    ]

    # Alternating Node / Bus columns so every edge connects a Node and a Bus.
    columns: list[list[tuple[str, str, str, str, str]]] = []
    # Entry tuple: (key, label, sublabel, href, kind)
    columns.append(
        [(f"n:{msg.tx_node}", msg.tx_node, "TX", f"../nodes/{msg.tx_node.lower()}.html", "node")]
    )
    columns.append(
        [(f"b:{b}", b, "Bus", f"../buses/{b.lower()}.html", "bus") for b in msg.tx_buses]
    )

    mid_nodes: list[tuple[str, str, str, str, str]] = []
    seen_mid: set[str] = set()
    for n in gw_nodes:
        sub = "GW / RX" if n in direct_rx else "GW"
        mid_nodes.append((f"n:{n}", n, sub, f"../nodes/{n.lower()}.html", "node"))
        seen_mid.add(n)
    for n in direct_rx:
        if n not in seen_mid:
            mid_nodes.append((f"n:{n}", n, "RX", f"../nodes/{n.lower()}.html", "node"))
            seen_mid.add(n)
    if mid_nodes:
        columns.append(mid_nodes)

    if msg.gw_buses:
        columns.append(
            [(f"b:{b}", b, "Bus", f"../buses/{b.lower()}.html", "bus") for b in msg.gw_buses]
        )
        if gw_rx:
            columns.append(
                [(f"n:{n}", n, "RX", f"../nodes/{n.lower()}.html", "node") for n in gw_rx]
            )

    max_label_len = max(len(label) for col in columns for _, label, *_ in col)
    box_w = max(128, max_label_len * 8 + 24)
    box_h = 40
    col_gap = 46
    row_gap = 14
    pad_x = 14
    pad_y = 14

    max_rows = max(len(col) for col in columns)
    total_h = pad_y * 2 + max_rows * box_h + max(0, max_rows - 1) * row_gap
    total_w = pad_x * 2 + len(columns) * box_w + max(0, len(columns) - 1) * col_gap

    coords: dict[str, GraphBox] = {}
    boxes: list[GraphBox] = []
    for c_idx, col in enumerate(columns):
        x = pad_x + c_idx * (box_w + col_gap)
        col_h = len(col) * box_h + max(0, len(col) - 1) * row_gap
        y0 = (total_h - col_h) // 2
        for r_idx, (key, label, sublabel, href, kind) in enumerate(col):
            y = y0 + r_idx * (box_h + row_gap)
            gb = GraphBox(x=x, y=y, w=box_w, h=box_h, label=label, sublabel=sublabel, href=href, kind=kind)
            coords[key] = gb
            boxes.append(gb)

    edge_pairs: list[tuple[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()

    def add_edge(src_key: str, dst_key: str) -> None:
        if (src_key, dst_key) not in seen_edges and src_key in coords and dst_key in coords:
            seen_edges.add((src_key, dst_key))
            edge_pairs.append((src_key, dst_key))

    for b in msg.tx_buses:
        add_edge(f"n:{msg.tx_node}", f"b:{b}")
    for hop in msg.gateway_hops:
        add_edge(f"b:{hop.src_bus}", f"n:{hop.gateway_node}")
        add_edge(f"n:{hop.gateway_node}", f"b:{hop.dst_bus}")
    for rx, arrival_bus in msg.rx_arrival_bus.items():
        add_edge(f"b:{arrival_bus}", f"n:{rx}")

    edges = tuple(
        GraphEdge(
            x1=coords[s].x + coords[s].w,
            y1=coords[s].y + coords[s].h // 2,
            x2=coords[d].x - 2,
            y2=coords[d].y + coords[d].h // 2,
        )
        for s, d in edge_pairs
    )
    return RoutingGraph(width=total_w, height=total_h, boxes=tuple(boxes), edges=edges)


class HtmlEmitter(Emitter):
    name = "html"

    def emit_network(self, net: NetworkIR) -> dict[str, str]:
        self.validate_network(net)
        try:
            import jinja2
        except ImportError as exc:
            raise RuntimeError(
                "HtmlEmitter requires jinja2 (run via 'uv run --project libs/comms ...')"
            ) from exc

        env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(_TEMPLATES_DIR)),
            autoescape=jinja2.select_autoescape(["html", "j2"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        env.filters["dec"] = _fmt_dec
        env.filters["hex_id"] = lambda cid: f"0x{cid:03X}"

        nav = {
            "buses": list(net.buses.values()),
            "nodes": list(net.nodes.values()),
            "messages": list(net.messages),
            "enums": list(net.enums.values()),
        }

        files: dict[str, str] = {}
        files["style.css"] = (_TEMPLATES_DIR / "style.css").read_text(encoding="utf-8")

        # Overview page
        files["index.html"] = env.get_template("index.html.j2").render(
            root="",
            active_page="index",
            nav=nav,
            net=net,
            total_signals=sum(len(m.signals) for m in net.messages),
            bus_msg_counts={
                b: sum(1 for m in net.messages if b in m.buses) for b in net.buses
            },
            node_stats={
                n: (len(net.tx_messages(n)), len(net.rx_messages(n)))
                for n in net.nodes
            },
        )

        # Enums page
        enum_usages: dict[str, list[tuple[MessageIR, SignalIR]]] = {
            e: [] for e in net.enums
        }
        for msg in net.messages:
            for sig in msg.signals:
                if sig.enum_type is not None:
                    enum_usages[sig.enum_type].append((msg, sig))
        files["enums.html"] = env.get_template("enums.html.j2").render(
            root="",
            active_page="enums",
            nav=nav,
            enums=list(net.enums.values()),
            enum_usages=enum_usages,
        )

        # Per-bus pages
        bus_tpl = env.get_template("bus.html.j2")
        for bus in net.buses.values():
            bus_msgs = [m for m in net.messages if bus.name in m.buses]
            bus_nodes = [n for n in net.nodes.values() if bus.name in n.buses]
            files[f"buses/{bus.name.lower()}.html"] = bus_tpl.render(
                root="../",
                active_page=f"bus:{bus.name}",
                nav=nav,
                bus=bus,
                bus_nodes=bus_nodes,
                bus_msgs=bus_msgs,
            )

        # Per-node pages
        node_tpl = env.get_template("node.html.j2")
        msg_by_id = {m.can_id: m for m in net.messages}
        for node in net.nodes.values():
            tx_msgs = net.tx_messages(node.name)
            rx_msgs = net.rx_messages(node.name)
            tx_rows: list[dict[str, Any]] = []
            for msg in tx_msgs:
                for sig in msg.signals:
                    tx_rows.append(
                        {
                            "msg": msg,
                            "sig": sig,
                            "kind": _sig_kind(sig),
                            "default": _sig_default_display(sig, net),
                        }
                    )
            rx_msg_rows: list[dict[str, Any]] = []
            for msg in rx_msgs:
                rx_count = sum(1 for s in msg.signals if node.name in s.rx_nodes)
                rx_msg_rows.append(
                    {
                        "msg": msg,
                        "origin_bus": msg.rx_arrival_bus[node.name],
                        "rx_count": rx_count,
                    }
                )
            rx_rows: list[dict[str, Any]] = []
            for msg in rx_msgs:
                arrival = msg.rx_arrival_bus[node.name]
                for sig in msg.signals:
                    if node.name in sig.rx_nodes:
                        rx_rows.append(
                            {
                                "msg": msg,
                                "sig": sig,
                                "arrival_bus": arrival,
                                "kind": _sig_kind(sig),
                                "default": _sig_default_display(sig, net),
                            }
                        )
            gw_rows: list[dict[str, Any]] = []
            if node.gateway:
                for src_bus, by_id in net.gateway_routes(node.name).items():
                    for cid, dsts in sorted(by_id.items()):
                        gw_rows.append(
                            {
                                "src_bus": src_bus,
                                "msg": msg_by_id[cid],
                                "dst_buses": dsts,
                            }
                        )
            files[f"nodes/{node.name.lower()}.html"] = node_tpl.render(
                root="../",
                active_page=f"node:{node.name}",
                nav=nav,
                node=node,
                tx_msgs=tx_msgs,
                tx_rows=tx_rows,
                rx_msg_rows=rx_msg_rows,
                rx_rows=rx_rows,
                gw_rows=gw_rows,
            )

        # Per-message pages
        msg_tpl = env.get_template("message.html.j2")
        for msg in net.messages:
            sig_rows: list[dict[str, Any]] = []
            msg_rx_nodes = tuple(msg.rx_arrival_bus.keys())
            if msg.e2e_checksum:
                sig_rows.append(
                    {
                        "name": f"{msg.name}_checksum",
                        "swatch_class": "bit-cell-e2e-crc",
                        "enum_type": None,
                        "kind": "uint",
                        "start_bit": 0,
                        "end_bit": 7,
                        "bits": 8,
                        "range": "[0, 255]",
                        "res": "1",
                        "offset": "0",
                        "default": "-",
                        "unit": "-",
                        "mia": "-",
                        "rx_nodes": msg_rx_nodes,
                    }
                )
            if msg.e2e_counter:
                ctr_start = 8 if msg.e2e_checksum else 0
                sig_rows.append(
                    {
                        "name": f"{msg.name}_counter",
                        "swatch_class": "bit-cell-e2e-ctr",
                        "enum_type": None,
                        "kind": "uint",
                        "start_bit": ctr_start,
                        "end_bit": ctr_start + 3,
                        "bits": 4,
                        "range": "[0, 15]",
                        "res": "1",
                        "offset": "0",
                        "default": "0",
                        "unit": "-",
                        "mia": "-",
                        "rx_nodes": msg_rx_nodes,
                    }
                )
            for idx, sig in enumerate(msg.signals):
                sig_rows.append(
                    {
                        "name": sig.name,
                        "swatch_class": f"sig-c{idx % 8}",
                        "enum_type": sig.enum_type,
                        "kind": _sig_kind(sig),
                        "start_bit": sig.start_bit,
                        "end_bit": sig.start_bit + sig.bits - 1,
                        "bits": sig.bits,
                        "range": f"[{_fmt_dec(sig.minimum)}, {_fmt_dec(sig.maximum)}]",
                        "res": _fmt_dec(sig.resolution),
                        "offset": _fmt_dec(sig.offset),
                        "default": _sig_default_display(sig, net),
                        "unit": sig.unit if sig.unit else "-",
                        "mia": f"{sig.mia_ms} ms",
                        "rx_nodes": sig.rx_nodes,
                    }
                )
            files[f"messages/{msg.name.lower()}.html"] = msg_tpl.render(
                root="../",
                active_page=f"msg:{msg.name}",
                nav=nav,
                msg=msg,
                routing_graph=build_routing_graph(msg),
                bit_rows=build_bit_grid(msg),
                sig_rows=sig_rows,
                e2e_summary=_e2e_summary(msg),
            )

        return files
