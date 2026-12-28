"""Language-agnostic JSON schema parser, Decimal validator, and gateway solver."""

from __future__ import annotations

import ipaddress
import json
import math
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Any

from .ir import (
    BusIR,
    EnumIR,
    GatewayHopIR,
    MAX_FRAME_BYTES,
    MessageIR,
    NetworkIR,
    NodeIR,
    SchemaError,
    SignalIR,
)

_CAN_FD_DLCS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)
_CAN_STD_ID_MAX = (1 << 11) - 1
_ENUM_VAL_MAX = (1 << 31) - 1
_IDENT_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*$")
_UPPER_ALPHA_RE = re.compile(r"^[A-Z]+$")

_ALLOWED_UDP_BUS_KEYS = {"transport", "multicast_group", "port", "max_frame_bytes"}
_ALLOWED_CAN_BUS_KEYS = {"transport", "max_frame_bytes"}
_ALLOWED_NODE_KEYS = {"buses", "gateway"}
_ALLOWED_SIGNAL_KEYS = {
    "name",
    "rx_nodes",
    "enum",
    "min",
    "max",
    "resolution",
    "offset",
    "discrete",
    "default",
    "unit",
    "mia_ms",
    "start_bit",
}
_NUMERIC_ONLY_SIGNAL_KEYS = ("min", "max", "resolution", "offset", "discrete", "unit")
_ALLOWED_MESSAGE_KEYS = {"name", "tx_node", "buses", "id", "period_ms", "length_bytes", "e2e", "signals"}
_ALLOWED_E2E_KEYS = {"counter", "checksum", "checksum_seed"}


def _check_ident(name: Any, kind: str) -> str:
    if not isinstance(name, str) or not _IDENT_RE.match(name):
        raise SchemaError(f"Invalid {kind} identifier: {name!r}")
    return name


def _check_upper_alpha(name: Any, kind: str) -> str:
    if not isinstance(name, str) or not _UPPER_ALPHA_RE.match(name):
        raise SchemaError(f"{kind} name must contain only uppercase letters (A-Z): {name!r}")
    return name


def _check_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    extra = sorted(set(obj.keys()) - allowed)
    if extra:
        raise SchemaError(f"{label} has unknown or over-defining fields: {extra}")


def _parse_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchemaError(f"{label} must be an integer, got {value!r}")
    return value


def _parse_decimal(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise SchemaError(f"{label} must be a number, got {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise SchemaError(f"{label} must be finite, got {value!r}")
    if isinstance(value, Decimal):
        dec = value
    else:
        try:
            dec = Decimal(str(value))
        except InvalidOperation as exc:
            raise SchemaError(f"{label} is not a valid decimal: {value!r}") from exc
    if not dec.is_finite():
        raise SchemaError(f"{label} must be finite, got {value!r}")
    return dec


def _is_exact_int(d: Decimal) -> bool:
    return d == d.to_integral_value()


def _parse_u8(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise SchemaError(f"{label} cannot be a bool")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = int(value, 0)
        except ValueError as exc:
            raise SchemaError(f"{label} is not a valid integer/hex string: {value!r}") from exc
    else:
        raise SchemaError(f"{label} must be an integer or hex string, got {value!r}")
    if not (0 <= parsed <= 255):
        raise SchemaError(f"{label} {parsed} out of uint8 range (0..255)")
    return parsed


def _parse_can_id(value: Any, msg_name: str) -> int:
    if isinstance(value, bool):
        raise SchemaError(f"Message {msg_name!r} id cannot be a bool")
    if isinstance(value, int):
        can_id = value
    elif isinstance(value, str):
        try:
            can_id = int(value, 0)
        except ValueError as exc:
            raise SchemaError(f"Message {msg_name!r} has invalid id {value!r}") from exc
    else:
        raise SchemaError(f"Message {msg_name!r} id must be int or hex string, got {value!r}")
    if not (0 <= can_id <= _CAN_STD_ID_MAX):
        raise SchemaError(
            f"Message {msg_name!r} CAN ID {can_id:#x} outside 11-bit range 0..{_CAN_STD_ID_MAX:#x}"
        )
    return can_id


def _round_can_fd_dlc(length_bytes: int) -> int:
    for dlc in _CAN_FD_DLCS:
        if length_bytes <= dlc:
            return dlc
    raise SchemaError(f"CAN-FD frame length {length_bytes} exceeds 64 bytes")


def _check_bipartite_gateway_acyclic(
    buses: dict[str, BusIR], nodes: dict[str, NodeIR]
) -> None:
    """Verify the undirected bipartite graph (buses <-> gateway nodes) is acyclic."""
    adj: dict[tuple[str, str], list[tuple[str, str]]] = {("bus", b): [] for b in buses}
    for n in nodes.values():
        if not n.gateway:
            continue
        g_key = ("gw", n.name)
        adj[g_key] = []
        for b in n.buses:
            b_key = ("bus", b)
            adj[g_key].append(b_key)
            adj[b_key].append(g_key)

    visited: set[tuple[str, str]] = set()
    for start in adj:
        if start in visited:
            continue
        stack: list[tuple[tuple[str, str], tuple[str, str] | None]] = [(start, None)]
        while stack:
            curr, parent = stack.pop()
            if curr in visited:
                raise SchemaError(f"Gateway cycle detected involving {curr[0]} {curr[1]!r}")
            visited.add(curr)
            for nxt in adj[curr]:
                if nxt == parent:
                    continue
                if nxt in visited:
                    raise SchemaError(
                        f"Gateway cycle detected between {curr[0]} {curr[1]!r} "
                        f"and {nxt[0]} {nxt[1]!r}"
                    )
                stack.append((nxt, curr))


def _parse_buses(buses_raw: Any) -> dict[str, BusIR]:
    if not isinstance(buses_raw, dict) or not buses_raw:
        raise SchemaError("'buses' must be a non-empty object")

    buses: dict[str, BusIR] = {}
    seen_endpoints: set[tuple[str, int]] = set()
    for bus_name, spec in buses_raw.items():
        _check_upper_alpha(bus_name, "Bus")
        if not isinstance(spec, dict):
            raise SchemaError(f"Bus {bus_name!r} must be an object")

        transport = spec.get("transport", "udp_multicast")
        if transport not in ("udp_multicast", "can", "can_fd"):
            raise SchemaError(f"Bus {bus_name!r} has unsupported transport {transport!r}")

        allowed = _ALLOWED_UDP_BUS_KEYS if transport == "udp_multicast" else _ALLOWED_CAN_BUS_KEYS
        _check_keys(spec, allowed, f"bus {bus_name!r}")

        multicast_group = ""
        port = 0
        if transport == "udp_multicast":
            if "multicast_group" not in spec or not isinstance(spec["multicast_group"], str):
                raise SchemaError(f"Bus {bus_name!r} with transport 'udp_multicast' must specify string 'multicast_group'")
            if "port" not in spec:
                raise SchemaError(f"Bus {bus_name!r} with transport 'udp_multicast' must specify 'port'")
            multicast_group = spec["multicast_group"]
            port = _parse_int(spec["port"], f"bus {bus_name!r} port")
            try:
                addr = ipaddress.IPv4Address(multicast_group)
            except ValueError as exc:
                raise SchemaError(
                    f"Bus {bus_name!r} has invalid multicast_group {multicast_group!r}"
                ) from exc
            if not addr.is_multicast:
                raise SchemaError(
                    f"Bus {bus_name!r} multicast_group {multicast_group!r} is not in 224.0.0.0/4"
                )
            if not (1 <= port <= 65535):
                raise SchemaError(f"Bus {bus_name!r} port {port} outside 1..65535")
            endpoint = (multicast_group, port)
            if endpoint in seen_endpoints:
                raise SchemaError(
                    f"Bus {bus_name!r} reuses multicast endpoint {multicast_group}:{port} already claimed by another bus"
                )
            seen_endpoints.add(endpoint)

        default_max = 8 if transport == "can" else MAX_FRAME_BYTES
        max_frame_bytes = _parse_int(
            spec.get("max_frame_bytes", default_max), f"bus {bus_name!r} max_frame_bytes"
        )
        if not (1 <= max_frame_bytes <= MAX_FRAME_BYTES):
            raise SchemaError(
                f"Bus {bus_name!r} max_frame_bytes must be in 1..{MAX_FRAME_BYTES}, "
                f"got {max_frame_bytes}"
            )
        if transport == "can" and max_frame_bytes > 8:
            raise SchemaError(f"Classical CAN bus {bus_name!r} cannot exceed 8 bytes")

        buses[bus_name] = BusIR(
            name=bus_name,
            transport=transport,
            multicast_group=multicast_group,
            port=port,
            max_frame_bytes=max_frame_bytes,
        )
    return buses


def _parse_nodes(nodes_raw: Any, buses: dict[str, BusIR]) -> dict[str, NodeIR]:
    if not isinstance(nodes_raw, dict) or not nodes_raw:
        raise SchemaError("'nodes' must be a non-empty object")

    nodes: dict[str, NodeIR] = {}
    for node_name, spec in nodes_raw.items():
        _check_upper_alpha(node_name, "Node")
        if node_name in buses:
            raise SchemaError(f"Node {node_name!r} cannot have the same name as a bus")
        if not isinstance(spec, dict):
            raise SchemaError(f"Node {node_name!r} must be an object")
        _check_keys(spec, _ALLOWED_NODE_KEYS, f"node {node_name!r}")

        node_buses_raw = spec.get("buses")
        if not isinstance(node_buses_raw, list) or not node_buses_raw:
            raise SchemaError(f"Node {node_name!r} must list at least one bus")
        node_buses: list[str] = []
        for bus_name in node_buses_raw:
            if not isinstance(bus_name, str) or bus_name not in buses:
                raise SchemaError(f"Node {node_name!r} references unknown bus {bus_name!r}")
            if bus_name in node_buses:
                raise SchemaError(f"Node {node_name!r} lists duplicate bus {bus_name!r}")
            node_buses.append(bus_name)

        gateway = spec.get("gateway", False)
        if not isinstance(gateway, bool):
            raise SchemaError(f"Node {node_name!r} gateway must be a boolean")
        if gateway and len(node_buses) < 2:
            raise SchemaError(f"Gateway node {node_name!r} must connect to at least 2 buses")
        nodes[node_name] = NodeIR(name=node_name, buses=tuple(node_buses), gateway=gateway)
    return nodes


def _parse_enums(enums_raw: Any) -> dict[str, EnumIR]:
    if enums_raw is None:
        return {}
    if not isinstance(enums_raw, dict):
        raise SchemaError("'enums' must be an object")

    enums: dict[str, EnumIR] = {}
    seen_enum_lower: set[str] = set()
    for enum_name, members_raw in enums_raw.items():
        _check_ident(enum_name, "enum")
        if enum_name.lower() in seen_enum_lower:
            raise SchemaError(f"Duplicate or case-colliding enum {enum_name!r}")
        seen_enum_lower.add(enum_name.lower())

        if not isinstance(members_raw, dict) or not members_raw:
            raise SchemaError(f"Enum {enum_name!r} must be a non-empty object")

        members: list[tuple[str, int]] = []
        seen_member_lower: set[str] = set()
        seen_values: set[int] = set()
        for member_name, raw_val in members_raw.items():
            _check_ident(member_name, f"enum {enum_name!r} member")
            if member_name.lower() in seen_member_lower:
                raise SchemaError(
                    f"Enum {enum_name!r} has duplicate or case-colliding member {member_name!r}"
                )
            seen_member_lower.add(member_name.lower())

            val = _parse_int(raw_val, f"enum {enum_name!r} member {member_name!r}")
            if not (0 <= val <= _ENUM_VAL_MAX):
                raise SchemaError(
                    f"Enum {enum_name!r} member {member_name!r} value {val} outside 0..{_ENUM_VAL_MAX}"
                )
            if val in seen_values:
                raise SchemaError(
                    f"Enum {enum_name!r} has duplicate value {val} on member {member_name!r}"
                )
            seen_values.add(val)
            members.append((member_name, val))

        max_value = max(v for _, v in members)
        bits = max(1, max_value.bit_length())
        enums[enum_name] = EnumIR(
            name=enum_name,
            values=tuple(members),
            max_value=max_value,
            bits=bits,
        )
    return enums


def _parse_signal(
    spec: Any,
    tx_node: str,
    msg_name: str,
    period_ms: int,
    default_start_bit: int,
    e2e_header_bits: int,
    nodes: dict[str, NodeIR],
    enums: dict[str, EnumIR],
    seen_sig_lower: set[str],
) -> SignalIR:
    if not isinstance(spec, dict):
        raise SchemaError(f"Message {msg_name!r} signal entry must be an object")
    _check_keys(spec, _ALLOWED_SIGNAL_KEYS, f"message {msg_name!r} signal")

    signal_name = _check_ident(spec.get("name"), "signal")
    full_name = _check_ident(f"{tx_node}_{signal_name}", "prefixed signal")
    if full_name.lower() in seen_sig_lower:
        raise SchemaError(f"Duplicate or case-colliding signal {full_name!r}")
    seen_sig_lower.add(full_name.lower())

    if "start_bit" in spec:
        start_bit = _parse_int(spec["start_bit"], f"signal {full_name!r} start_bit")
        if start_bit < 0 or start_bit >= MAX_FRAME_BYTES * 8:
            raise SchemaError(
                f"Signal {full_name!r} start_bit ({start_bit}) must be in 0..{MAX_FRAME_BYTES * 8 - 1}"
            )
        if start_bit < e2e_header_bits:
            raise SchemaError(
                f"Signal {full_name!r} start_bit ({start_bit}) overlaps E2E header (bits 0..{e2e_header_bits - 1})"
            )
    else:
        start_bit = default_start_bit

    rx_raw = spec.get("rx_nodes", [])
    if not isinstance(rx_raw, list):
        raise SchemaError(f"Signal {full_name!r} rx_nodes must be a list")
    rx_nodes: list[str] = []
    for rx in rx_raw:
        if not isinstance(rx, str) or rx not in nodes:
            raise SchemaError(f"Signal {full_name!r} has unknown rx_node {rx!r}")
        if rx == tx_node:
            raise SchemaError(
                f"Signal {full_name!r} cannot list its tx_node {tx_node!r} in rx_nodes"
            )
        if rx in rx_nodes:
            raise SchemaError(f"Signal {full_name!r} lists duplicate rx_node {rx!r}")
        rx_nodes.append(rx)

    if "mia_ms" not in spec:
        raise SchemaError(f"Signal {full_name!r} must specify 'mia_ms'")
    mia_ms = _parse_int(spec["mia_ms"], f"signal {full_name!r} mia_ms")
    if mia_ms < 1:
        raise SchemaError(f"Signal {full_name!r} mia_ms must be >= 1")
    if mia_ms <= period_ms:
        raise SchemaError(
            f"Signal {full_name!r} mia_ms ({mia_ms}) must be > "
            f"message {msg_name!r} period_ms ({period_ms})"
        )

    if "enum" in spec:
        forbidden = [k for k in _NUMERIC_ONLY_SIGNAL_KEYS if k in spec]
        if forbidden:
            raise SchemaError(
                f"Enum signal {full_name!r} cannot specify numeric fields {forbidden}"
            )
        enum_name = spec["enum"]
        if not isinstance(enum_name, str) or enum_name not in enums:
            raise SchemaError(f"Signal {full_name!r} references unknown enum {enum_name!r}")
        enum_ir = enums[enum_name]
        if "default" in spec:
            default_member = spec["default"]
            if not isinstance(default_member, str):
                raise SchemaError(
                    f"Enum signal {full_name!r} default must be an enum member name string, got {default_member!r}"
                )
            default_val = enum_ir.value_of(default_member)
            if default_val is None:
                raise SchemaError(
                    f"Enum signal {full_name!r} default {default_member!r} is not a member of enum {enum_name!r}"
                )
        else:
            default_val = 0 if enum_ir.member_of(0) is not None else min(v for _, v in enum_ir.values)

        min_val = min(v for _, v in enum_ir.values)
        return SignalIR(
            signal_name=signal_name,
            name=full_name,
            tx_node=tx_node,
            rx_nodes=tuple(rx_nodes),
            minimum=Decimal(min_val),
            maximum=Decimal(enum_ir.max_value),
            resolution=Decimal(1),
            offset=Decimal(0),
            discrete=True,
            default=Decimal(default_val),
            unit="",
            mia_ms=mia_ms,
            bits=enum_ir.bits,
            raw_max=enum_ir.max_value,
            start_bit=start_bit,
            enum_type=enum_name,
        )

    if "min" not in spec or "max" not in spec:
        raise SchemaError(f"Signal {full_name!r} must specify both 'min' and 'max'")
    minimum = _parse_decimal(spec["min"], f"signal {full_name!r} min")
    maximum = _parse_decimal(spec["max"], f"signal {full_name!r} max")
    if minimum >= maximum:
        raise SchemaError(
            f"Signal {full_name!r} min ({minimum}) must be < max ({maximum})"
        )

    resolution = _parse_decimal(
        spec.get("resolution", 1), f"signal {full_name!r} resolution"
    )
    if resolution <= 0:
        raise SchemaError(f"Signal {full_name!r} resolution must be > 0, got {resolution}")

    offset = (
        _parse_decimal(spec["offset"], f"signal {full_name!r} offset")
        if "offset" in spec
        else minimum
    )
    if offset > minimum:
        raise SchemaError(
            f"Signal {full_name!r} offset ({offset}) must be <= min ({minimum})"
        )

    default_fallback = Decimal(0) if minimum <= Decimal(0) <= maximum else minimum
    default = (
        _parse_decimal(spec["default"], f"signal {full_name!r} default")
        if "default" in spec
        else default_fallback
    )
    if not (minimum <= default <= maximum):
        raise SchemaError(
            f"Signal {full_name!r} default ({default}) outside [{minimum}, {maximum}]"
        )

    all_int = all(_is_exact_int(x) for x in (resolution, offset, minimum, maximum, default))
    if "discrete" in spec:
        discrete = spec["discrete"]
        if not isinstance(discrete, bool):
            raise SchemaError(f"Signal {full_name!r} discrete must be a boolean")
        if discrete and not all_int:
            raise SchemaError(
                f"Signal {full_name!r} sets discrete=true but min/max/default/resolution/offset "
                f"are not exact integers"
            )
    else:
        discrete = all_int

    span_steps = (maximum - offset) / resolution
    raw_max = int(span_steps.to_integral_value(rounding=ROUND_CEILING))
    bits = max(1, raw_max.bit_length())
    if bits > 64:
        raise SchemaError(f"Signal {full_name!r} requires {bits} bits (> 64 CAN wire limit)")

    unit_raw = spec.get("unit", "")
    if not isinstance(unit_raw, str) or "\n" in unit_raw or "\r" in unit_raw:
        raise SchemaError(f"Signal {full_name!r} unit must be a single-line string, got {unit_raw!r}")

    return SignalIR(
        signal_name=signal_name,
        name=full_name,
        tx_node=tx_node,
        rx_nodes=tuple(rx_nodes),
        minimum=minimum,
        maximum=maximum,
        resolution=resolution,
        offset=offset,
        discrete=discrete,
        default=default,
        unit=unit_raw,
        mia_ms=mia_ms,
        bits=bits,
        raw_max=raw_max,
        start_bit=start_bit,
    )


def _parse_messages(
    messages_raw: Any,
    buses: dict[str, BusIR],
    nodes: dict[str, NodeIR],
    enums: dict[str, EnumIR],
) -> tuple[MessageIR, ...]:
    if not isinstance(messages_raw, list) or not messages_raw:
        raise SchemaError("'messages' must be a non-empty list")

    seen_msg_lower: set[str] = set()
    seen_sig_lower: set[str] = set()
    seen_ids: set[int] = set()
    messages: list[MessageIR] = []

    for idx, msg in enumerate(messages_raw):
        if not isinstance(msg, dict):
            raise SchemaError(f"messages[{idx}] must be an object")
        _check_keys(msg, _ALLOWED_MESSAGE_KEYS, f"messages[{idx}]")

        msg_name = _check_ident(msg.get("name"), "message")
        tx_node = msg.get("tx_node")
        if not isinstance(tx_node, str) or tx_node not in nodes:
            raise SchemaError(f"Message {msg_name!r} has unknown tx_node {tx_node!r}")

        canonical = f"{tx_node}_{msg_name}"
        if canonical.lower() in seen_msg_lower:
            raise SchemaError(f"Duplicate or case-colliding message name {canonical!r}")
        seen_msg_lower.add(canonical.lower())

        can_id = _parse_can_id(msg.get("id"), canonical)
        if can_id in seen_ids:
            raise SchemaError(f"Duplicate CAN ID {can_id:#x} on message {canonical!r}")
        seen_ids.add(can_id)

        period_ms = _parse_int(msg.get("period_ms"), f"message {canonical!r} period_ms")
        if period_ms < 1:
            raise SchemaError(f"Message {canonical!r} period_ms must be >= 1")

        message_buses_raw = msg.get("buses")
        if not isinstance(message_buses_raw, list) or not message_buses_raw:
            raise SchemaError(f"Message {canonical!r} must specify a non-empty 'buses' list")
        message_buses: list[str] = []
        for bus_name in message_buses_raw:
            if not isinstance(bus_name, str) or bus_name not in buses:
                raise SchemaError(f"Message {canonical!r} references unknown bus {bus_name!r}")
            if bus_name in message_buses:
                raise SchemaError(f"Message {canonical!r} lists duplicate bus {bus_name!r}")
            message_buses.append(bus_name)

        e2e_counter = False
        e2e_checksum = False
        checksum_seed = 0
        if "e2e" in msg:
            e2e_raw = msg["e2e"]
            if not isinstance(e2e_raw, dict):
                raise SchemaError(f"Message {canonical!r} 'e2e' must be an object")
            _check_keys(e2e_raw, _ALLOWED_E2E_KEYS, f"message {canonical!r} e2e")
            e2e_counter = e2e_raw.get("counter", False)
            e2e_checksum = e2e_raw.get("checksum", False)
            if not isinstance(e2e_counter, bool):
                raise SchemaError(f"Message {canonical!r} e2e.counter must be a boolean")
            if not isinstance(e2e_checksum, bool):
                raise SchemaError(f"Message {canonical!r} e2e.checksum must be a boolean")
            if not e2e_counter and not e2e_checksum:
                raise SchemaError(f"Message {canonical!r} 'e2e' must enable 'counter', 'checksum', or both")
            if e2e_checksum:
                checksum_seed = _parse_u8(
                    e2e_raw.get("checksum_seed", 0), f"message {canonical!r} e2e.checksum_seed"
                )
            elif "checksum_seed" in e2e_raw:
                raise SchemaError(f"Message {canonical!r} specifies 'checksum_seed' without e2e.checksum=true")

        sigs_raw = msg.get("signals")
        if not isinstance(sigs_raw, list) or not sigs_raw:
            raise SchemaError(f"Message {canonical!r} must list at least one signal")

        all_rx_nodes: list[str] = []
        e2e_header_bits = (8 if e2e_checksum else 0) + (4 if e2e_counter else 0)
        if e2e_checksum:
            e2e_crc_name = f"{canonical}_checksum"
            if e2e_crc_name.lower() in seen_sig_lower:
                raise SchemaError(f"E2E checksum signal {e2e_crc_name!r} collides with another signal")
            seen_sig_lower.add(e2e_crc_name.lower())
        if e2e_counter:
            e2e_ctr_name = f"{canonical}_counter"
            if e2e_ctr_name.lower() in seen_sig_lower:
                raise SchemaError(f"E2E counter signal {e2e_ctr_name!r} collides with another signal")
            seen_sig_lower.add(e2e_ctr_name.lower())
        bit_cursor = e2e_header_bits
        used_bits = (1 << e2e_header_bits) - 1
        max_end_bit = e2e_header_bits
        msg_signals: list[SignalIR] = []

        for sig_spec in sigs_raw:
            sig = _parse_signal(
                sig_spec,
                tx_node,
                canonical,
                period_ms,
                bit_cursor,
                e2e_header_bits,
                nodes,
                enums,
                seen_sig_lower,
            )
            sig_mask = ((1 << sig.bits) - 1) << sig.start_bit
            if (used_bits & sig_mask) != 0:
                raise SchemaError(
                    f"Signal {sig.name!r} (bits {sig.start_bit}..{sig.start_bit + sig.bits - 1}) "
                    f"overlaps another signal in message {canonical!r}"
                )
            used_bits |= sig_mask
            for rx in sig.rx_nodes:
                if rx not in all_rx_nodes:
                    all_rx_nodes.append(rx)
            msg_signals.append(sig)
            end_bit = sig.start_bit + sig.bits
            if end_bit > max_end_bit:
                max_end_bit = end_bit
            bit_cursor = max(bit_cursor, end_bit)

        min_bytes = (max_end_bit + 7) // 8
        if "length_bytes" in msg:
            length_bytes = _parse_int(msg["length_bytes"], f"message {canonical!r} length_bytes")
            if length_bytes not in _CAN_FD_DLCS:
                raise SchemaError(
                    f"Message {canonical!r} length_bytes ({length_bytes}) must be a valid CAN/CAN-FD DLC {_CAN_FD_DLCS}"
                )
            if length_bytes < min_bytes:
                raise SchemaError(
                    f"Message {canonical!r} length_bytes ({length_bytes}) is smaller than required {min_bytes} bytes"
                )
        else:
            length_bytes = _round_can_fd_dlc(min_bytes)

        for bus_name in message_buses:
            if length_bytes > buses[bus_name].max_frame_bytes:
                raise SchemaError(
                    f"Message {canonical!r} needs {length_bytes} bytes, exceeding "
                    f"bus {bus_name!r} max_frame_bytes={buses[bus_name].max_frame_bytes}"
                )

        tx_node_ir = nodes[tx_node]
        tx_buses = tuple(b for b in message_buses if b in tx_node_ir.buses)
        gw_buses = tuple(b for b in message_buses if b not in tx_node_ir.buses)
        if not tx_buses:
            raise SchemaError(
                f"Message {canonical!r} tx_node {tx_node!r} is not connected to any bus in {message_buses}"
            )

        hops: list[GatewayHopIR] = []
        for dst_bus in gw_buses:
            candidates = [
                GatewayHopIR(gateway_node=node.name, src_bus=src_bus, dst_bus=dst_bus)
                for src_bus in tx_buses
                for node in nodes.values()
                if node.gateway and src_bus in node.buses and dst_bus in node.buses
            ]
            if not candidates:
                raise SchemaError(
                    f"Message {canonical!r} bus {dst_bus!r} has no 1-hop gateway from "
                    f"tx_buses {tx_buses} (only 1-hop gateway routes are supported)"
                )
            if len(candidates) > 1:
                raise SchemaError(
                    f"Message {canonical!r} bus {dst_bus!r} has ambiguous gateway routes: "
                    f"{candidates}"
                )
            hops.append(candidates[0])

        rx_arrival_bus: dict[str, str] = {}
        for rx_name in all_rx_nodes:
            rx_node_ir = nodes[rx_name]
            direct = [b for b in tx_buses if b in rx_node_ir.buses]
            via_gw = [b for b in gw_buses if b in rx_node_ir.buses]
            if len(direct) == 1:
                rx_arrival_bus[rx_name] = direct[0]
            elif len(direct) > 1:
                raise SchemaError(
                    f"rx_node {rx_name!r} receives message {canonical!r} on multiple tx_buses {direct}"
                )
            elif len(via_gw) == 1:
                rx_arrival_bus[rx_name] = via_gw[0]
            elif len(via_gw) > 1:
                raise SchemaError(
                    f"rx_node {rx_name!r} receives message {canonical!r} on multiple gateway buses {via_gw}"
                )
            else:
                raise SchemaError(
                    f"rx_node {rx_name!r} is not connected to any bus in message {canonical!r} buses {message_buses}"
                )

        messages.append(
            MessageIR(
                msg_name=msg_name,
                name=canonical,
                can_id=can_id,
                tx_node=tx_node,
                buses=tuple(message_buses),
                tx_buses=tx_buses,
                gw_buses=gw_buses,
                gateway_hops=tuple(hops),
                rx_arrival_bus=rx_arrival_bus,
                period_ms=period_ms,
                length_bytes=length_bytes,
                signals=tuple(msg_signals),
                e2e_counter=e2e_counter,
                e2e_checksum=e2e_checksum,
                checksum_seed=checksum_seed,
            )
        )

    overlap = seen_msg_lower & seen_sig_lower
    if overlap:
        raise SchemaError(f"Message and signal names collide: {sorted(overlap)}")

    return tuple(messages)


def parse_network(data: dict[str, Any]) -> NetworkIR:
    if not isinstance(data, dict):
        raise SchemaError("Top-level schema must be a JSON object")
    _check_keys(data, {"buses", "nodes", "enums", "messages"}, "root")

    buses = _parse_buses(data.get("buses"))
    nodes = _parse_nodes(data.get("nodes"), buses)
    enums = _parse_enums(data.get("enums"))
    _check_bipartite_gateway_acyclic(buses, nodes)
    messages = _parse_messages(data.get("messages"), buses, nodes, enums)
    return NetworkIR(buses=buses, nodes=nodes, messages=messages, enums=enums)


def load_network(path: str | Path) -> NetworkIR:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f, parse_float=Decimal)
    return parse_network(data)
