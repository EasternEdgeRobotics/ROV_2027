"""Language-agnostic JSON schema parser and NetworkIR builder."""

from __future__ import annotations

import json
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .ir import (
    BusIR,
    EnumIR,
    MessageIR,
    NetworkIR,
    NodeIR,
    SchemaError,
    SignalIR,
)
from .routing import check_bipartite_gateway_acyclic, solve_message_routing
from .schema import (
    BusSchema,
    CAN_FD_DLCS,
    EnumSchema,
    EnumSignalSchema,
    MessageSchema,
    NetworkSchema,
    NodeSchema,
    SignalSchema,
    UdpBusSchema,
)


def _is_exact_int(d: Decimal) -> bool:
    return d == d.to_integral_value()


def _round_can_fd_dlc(length_bytes: int) -> int:
    for dlc in CAN_FD_DLCS:
        if length_bytes <= dlc:
            return dlc
    raise SchemaError(f"CAN-FD frame length {length_bytes} exceeds 64 bytes")


def _build_buses(raw_buses: list[BusSchema]) -> dict[str, BusIR]:
    buses: dict[str, BusIR] = {}
    seen_endpoints: set[tuple[str, int]] = set()
    for spec in raw_buses:
        if spec.name in buses:
            raise SchemaError(f"Duplicate bus {spec.name!r}")
        if isinstance(spec, UdpBusSchema):
            endpoint = (spec.options.multicast_group, spec.options.port)
            if endpoint in seen_endpoints:
                raise SchemaError(
                    f"Bus {spec.name!r} reuses multicast endpoint "
                    f"{spec.options.multicast_group}:{spec.options.port} already claimed by another bus"
                )
            seen_endpoints.add(endpoint)
            buses[spec.name] = BusIR(
                name=spec.name,
                transport=spec.transport,
                multicast_group=spec.options.multicast_group,
                port=spec.options.port,
                max_frame_bytes=spec.max_frame_bytes,
            )
        else:
            assert spec.max_frame_bytes is not None
            buses[spec.name] = BusIR(
                name=spec.name,
                transport=spec.transport,
                multicast_group="",
                port=0,
                max_frame_bytes=spec.max_frame_bytes,
            )
    return buses


def _build_nodes(raw_nodes: list[NodeSchema], buses: dict[str, BusIR]) -> dict[str, NodeIR]:
    nodes: dict[str, NodeIR] = {}
    for spec in raw_nodes:
        if spec.name in nodes:
            raise SchemaError(f"Duplicate node {spec.name!r}")
        if spec.name in buses:
            raise SchemaError(f"Node {spec.name!r} cannot have the same name as a bus")
        for bus_name in spec.buses:
            if bus_name not in buses:
                raise SchemaError(f"Node {spec.name!r} references unknown bus {bus_name!r}")
        nodes[spec.name] = NodeIR(name=spec.name, buses=tuple(spec.buses), gateway=spec.gateway)
    return nodes


def _build_enums(raw_enums: list[EnumSchema]) -> dict[str, EnumIR]:
    enums: dict[str, EnumIR] = {}
    seen_enum_lower: set[str] = set()
    for spec in raw_enums:
        if spec.name.lower() in seen_enum_lower:
            raise SchemaError(f"Duplicate or case-colliding enum {spec.name!r}")
        seen_enum_lower.add(spec.name.lower())

        seen_member_lower: set[str] = set()
        seen_values: set[int] = set()
        members: list[tuple[str, int]] = []
        for member_name, val in spec.values.items():
            if member_name.lower() in seen_member_lower:
                raise SchemaError(
                    f"Enum {spec.name!r} has duplicate or case-colliding member {member_name!r}"
                )
            seen_member_lower.add(member_name.lower())
            if val in seen_values:
                raise SchemaError(
                    f"Enum {spec.name!r} has duplicate value {val} on member {member_name!r}"
                )
            seen_values.add(val)
            members.append((member_name, val))

        max_value = max(v for _, v in members)
        enums[spec.name] = EnumIR(
            name=spec.name,
            values=tuple(members),
            max_value=max_value,
            bits=max(1, max_value.bit_length()),
        )
    return enums


def _build_signal(
    spec: SignalSchema,
    tx_node: str,
    msg_name: str,
    period_ms: int,
    default_start_bit: int,
    e2e_header_bits: int,
    nodes: dict[str, NodeIR],
    enums: dict[str, EnumIR],
    seen_sig_lower: set[str],
) -> SignalIR:
    full_name = f"{tx_node}_{spec.name}"
    if full_name.lower() in seen_sig_lower:
        raise SchemaError(f"Duplicate or case-colliding signal {full_name!r}")
    seen_sig_lower.add(full_name.lower())

    start_bit = default_start_bit if spec.start_bit is None else spec.start_bit
    if start_bit < e2e_header_bits:
        raise SchemaError(
            f"Signal {full_name!r} start_bit ({start_bit}) overlaps E2E header (bits 0..{e2e_header_bits - 1})"
        )

    rx_nodes: list[str] = []
    for rx in spec.rx_nodes:
        if rx not in nodes:
            raise SchemaError(f"Signal {full_name!r} has unknown rx_node {rx!r}")
        if rx == tx_node:
            raise SchemaError(
                f"Signal {full_name!r} cannot list its tx_node {tx_node!r} in rx_nodes"
            )
        if rx in rx_nodes:
            raise SchemaError(f"Signal {full_name!r} lists duplicate rx_node {rx!r}")
        rx_nodes.append(rx)

    if spec.mia_ms <= period_ms:
        raise SchemaError(
            f"Signal {full_name!r} mia_ms ({spec.mia_ms}) must be > "
            f"message {msg_name!r} period_ms ({period_ms})"
        )

    if isinstance(spec, EnumSignalSchema):
        if spec.enum not in enums:
            raise SchemaError(f"Signal {full_name!r} references unknown enum {spec.enum!r}")
        enum_ir = enums[spec.enum]
        if spec.default is not None:
            default_val = enum_ir.value_of(spec.default)
            if default_val is None:
                raise SchemaError(
                    f"Enum signal {full_name!r} default {spec.default!r} is not a member of enum {spec.enum!r}"
                )
        else:
            default_val = 0 if enum_ir.member_of(0) is not None else min(v for _, v in enum_ir.values)

        return SignalIR(
            signal_name=spec.name,
            name=full_name,
            tx_node=tx_node,
            rx_nodes=tuple(rx_nodes),
            minimum=Decimal(min(v for _, v in enum_ir.values)),
            maximum=Decimal(enum_ir.max_value),
            resolution=Decimal(1),
            offset=Decimal(0),
            discrete=True,
            default=Decimal(default_val),
            unit="",
            mia_ms=spec.mia_ms,
            bits=enum_ir.bits,
            raw_max=enum_ir.max_value,
            start_bit=start_bit,
            enum_type=spec.enum,
        )

    offset = spec.min if spec.offset is None else spec.offset
    default_fallback = Decimal(0) if spec.min <= Decimal(0) <= spec.max else spec.min
    default = default_fallback if spec.default is None else spec.default

    all_int = all(_is_exact_int(x) for x in (spec.resolution, offset, spec.min, spec.max, default))
    if spec.discrete is not None:
        if spec.discrete and not all_int:
            raise SchemaError(
                f"Signal {full_name!r} sets discrete=true but min/max/default/resolution/offset "
                f"are not exact integers"
            )
        discrete = spec.discrete
    else:
        discrete = all_int

    span_steps = (spec.max - offset) / spec.resolution
    raw_max = int(span_steps.to_integral_value(rounding=ROUND_CEILING))
    bits = max(1, raw_max.bit_length())
    if bits > 64:
        raise SchemaError(f"Signal {full_name!r} requires {bits} bits (> 64 CAN wire limit)")

    return SignalIR(
        signal_name=spec.name,
        name=full_name,
        tx_node=tx_node,
        rx_nodes=tuple(rx_nodes),
        minimum=spec.min,
        maximum=spec.max,
        resolution=spec.resolution,
        offset=offset,
        discrete=discrete,
        default=default,
        unit=spec.unit,
        mia_ms=spec.mia_ms,
        bits=bits,
        raw_max=raw_max,
        start_bit=start_bit,
    )


def _build_messages(
    raw_messages: list[MessageSchema],
    buses: dict[str, BusIR],
    nodes: dict[str, NodeIR],
    enums: dict[str, EnumIR],
) -> tuple[MessageIR, ...]:
    seen_msg_lower: set[str] = set()
    seen_sig_lower: set[str] = set()
    seen_ids: set[int] = set()
    messages: list[MessageIR] = []

    for msg in raw_messages:
        if msg.tx_node not in nodes:
            raise SchemaError(f"Message {msg.name!r} has unknown tx_node {msg.tx_node!r}")

        canonical = f"{msg.tx_node}_{msg.name}"
        if canonical.lower() in seen_msg_lower:
            raise SchemaError(f"Duplicate or case-colliding message name {canonical!r}")
        seen_msg_lower.add(canonical.lower())

        if msg.id in seen_ids:
            raise SchemaError(f"Duplicate CAN ID {msg.id:#x} on message {canonical!r}")
        seen_ids.add(msg.id)

        for bus_name in msg.buses:
            if bus_name not in buses:
                raise SchemaError(f"Message {canonical!r} references unknown bus {bus_name!r}")

        e2e_counter = msg.e2e.counter if msg.e2e else False
        e2e_checksum = msg.e2e.checksum if msg.e2e else False
        checksum_seed = (msg.e2e.checksum_seed or 0) if (msg.e2e and e2e_checksum) else 0

        e2e_header_bits = (8 if e2e_checksum else 0) + (4 if e2e_counter else 0)
        for enabled, suffix in ((e2e_checksum, "checksum"), (e2e_counter, "counter")):
            if enabled:
                e2e_name = f"{canonical}_{suffix}"
                if e2e_name.lower() in seen_sig_lower:
                    raise SchemaError(f"E2E {suffix} signal {e2e_name!r} collides with another signal")
                seen_sig_lower.add(e2e_name.lower())

        bit_cursor = e2e_header_bits
        used_bits = (1 << e2e_header_bits) - 1
        max_end_bit = e2e_header_bits
        all_rx_nodes: list[str] = []
        msg_signals: list[SignalIR] = []

        for sig_spec in msg.signals:
            sig = _build_signal(
                sig_spec,
                msg.tx_node,
                canonical,
                msg.period_ms,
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
            max_end_bit = max(max_end_bit, end_bit)
            bit_cursor = max(bit_cursor, end_bit)

        min_bytes = (max_end_bit + 7) // 8
        if msg.length_bytes is not None:
            if msg.length_bytes < min_bytes:
                raise SchemaError(
                    f"Message {canonical!r} length_bytes ({msg.length_bytes}) is smaller than required {min_bytes} bytes"
                )
            length_bytes = msg.length_bytes
        else:
            length_bytes = _round_can_fd_dlc(min_bytes)

        for bus_name in msg.buses:
            if length_bytes > buses[bus_name].max_frame_bytes:
                raise SchemaError(
                    f"Message {canonical!r} needs {length_bytes} bytes, exceeding "
                    f"bus {bus_name!r} max_frame_bytes={buses[bus_name].max_frame_bytes}"
                )

        tx_buses, gw_buses, hops, rx_arrival_bus = solve_message_routing(
            canonical, msg.tx_node, msg.buses, all_rx_nodes, nodes
        )
        messages.append(
            MessageIR(
                msg_name=msg.name,
                name=canonical,
                can_id=msg.id,
                tx_node=msg.tx_node,
                buses=tuple(msg.buses),
                tx_buses=tx_buses,
                gw_buses=gw_buses,
                gateway_hops=hops,
                rx_arrival_bus=rx_arrival_bus,
                period_ms=msg.period_ms,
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
    try:
        schema = NetworkSchema.model_validate(data)
    except ValidationError as exc:
        raise SchemaError(str(exc)) from exc

    buses = _build_buses(schema.buses)
    nodes = _build_nodes(schema.nodes, buses)
    enums = _build_enums(schema.enums)
    check_bipartite_gateway_acyclic(buses, nodes)
    messages = _build_messages(schema.messages, buses, nodes, enums)
    return NetworkIR(buses=buses, nodes=nodes, messages=messages, enums=enums)


def load_network(path: str | Path) -> NetworkIR:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f, parse_float=Decimal)
    return parse_network(data)
