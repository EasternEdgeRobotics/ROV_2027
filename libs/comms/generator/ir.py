"""Language-agnostic Intermediate Representation (IR) for comms networks."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

MAX_FRAME_BYTES = 64


class SchemaError(ValueError):
    """Raised when a comms schema violates any bus, topology, or signal rule."""


@dataclass(frozen=True)
class BusIR:
    name: str
    transport: str
    multicast_group: str
    port: int
    max_frame_bytes: int


@dataclass(frozen=True)
class NodeIR:
    name: str
    buses: tuple[str, ...]
    gateway: bool


@dataclass(frozen=True)
class EnumIR:
    name: str
    values: tuple[tuple[str, int], ...]
    max_value: int
    bits: int

    def value_of(self, member_name: str) -> int | None:
        for name, val in self.values:
            if name == member_name:
                return val
        return None

    def member_of(self, int_value: int) -> str | None:
        for name, val in self.values:
            if val == int_value:
                return name
        return None


@dataclass(frozen=True)
class SignalIR:
    signal_name: str
    name: str  # canonical <tx_node>_<signal_name>
    tx_node: str
    rx_nodes: tuple[str, ...]
    minimum: Decimal
    maximum: Decimal
    resolution: Decimal
    offset: Decimal
    discrete: bool
    default: Decimal
    unit: str
    mia_ms: int
    bits: int
    raw_max: int
    start_bit: int
    enum_type: str | None = None


@dataclass(frozen=True)
class GatewayHopIR:
    gateway_node: str
    src_bus: str
    dst_bus: str


@dataclass(frozen=True)
class MessageIR:
    msg_name: str
    name: str  # canonical <tx_node>_<msg_name>
    can_id: int
    tx_node: str
    buses: tuple[str, ...]
    tx_buses: tuple[str, ...]
    gw_buses: tuple[str, ...]
    gateway_hops: tuple[GatewayHopIR, ...]
    rx_arrival_bus: dict[str, str]
    period_ms: int
    length_bytes: int
    signals: tuple[SignalIR, ...]
    e2e_counter: bool = False
    e2e_checksum: bool = False
    checksum_seed: int = 0


@dataclass(frozen=True)
class NetworkIR:
    buses: dict[str, BusIR]
    nodes: dict[str, NodeIR]
    messages: tuple[MessageIR, ...]
    enums: dict[str, EnumIR] = field(default_factory=dict)

    def require_node(self, node_name: str) -> NodeIR:
        if node_name not in self.nodes:
            raise SchemaError(f"Unknown node {node_name!r}")
        return self.nodes[node_name]

    def tx_messages(self, node_name: str) -> tuple[MessageIR, ...]:
        self.require_node(node_name)
        return tuple(m for m in self.messages if m.tx_node == node_name)

    def rx_messages(self, node_name: str) -> tuple[MessageIR, ...]:
        self.require_node(node_name)
        return tuple(m for m in self.messages if node_name in m.rx_arrival_bus)

    def tx_signals(self, node_name: str) -> tuple[SignalIR, ...]:
        return tuple(s for m in self.tx_messages(node_name) for s in m.signals)

    def rx_signals(self, node_name: str) -> tuple[SignalIR, ...]:
        return tuple(
            s for m in self.rx_messages(node_name) for s in m.signals if node_name in s.rx_nodes
        )

    def used_enums(self, node_name: str) -> tuple[EnumIR, ...]:
        """Enums referenced by TX or RX signals of node_name, in schema order."""
        used = {
            s.enum_type
            for s in (*self.tx_signals(node_name), *self.rx_signals(node_name))
            if s.enum_type is not None
        }
        return tuple(e for name, e in self.enums.items() if name in used)

    def gateway_routes(self, node_name: str) -> dict[str, dict[int, tuple[str, ...]]]:
        """Returns {src_bus: {can_id: (dst_bus, ...)}} for a gateway node."""
        self.require_node(node_name)
        routes: dict[str, dict[int, list[str]]] = {}
        for msg in self.messages:
            for hop in msg.gateway_hops:
                if hop.gateway_node != node_name:
                    continue
                by_id = routes.setdefault(hop.src_bus, {})
                dsts = by_id.setdefault(msg.can_id, [])
                if hop.dst_bus not in dsts:
                    dsts.append(hop.dst_bus)
        return {
            src: {cid: tuple(dsts) for cid, dsts in by_id.items()}
            for src, by_id in routes.items()
        }

    def relevant_messages(self, node_name: str) -> tuple[MessageIR, ...]:
        """All messages transmitted, received, or gatewayed by node_name."""
        node = self.require_node(node_name)
        gw_ids = (
            {cid for by_id in self.gateway_routes(node_name).values() for cid in by_id}
            if node.gateway
            else set()
        )
        return tuple(
            m
            for m in self.messages
            if m.tx_node == node_name or node_name in m.rx_arrival_bus or m.can_id in gw_ids
        )
