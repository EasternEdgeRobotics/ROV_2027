"""Gateway topology validation and 1-hop message route solver."""

from __future__ import annotations

from .ir import BusIR, GatewayHopIR, NodeIR, SchemaError


def check_bipartite_gateway_acyclic(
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


def solve_message_routing(
    canonical: str,
    tx_node: str,
    message_buses: list[str],
    all_rx_nodes: list[str],
    nodes: dict[str, NodeIR],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[GatewayHopIR, ...], dict[str, str]]:
    """Resolve direct TX buses, 1-hop gateway hops, and single arrival bus per RX node."""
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
                f"Message {canonical!r} bus {dst_bus!r} has ambiguous gateway routes: {candidates}"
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

    return tx_buses, gw_buses, tuple(hops), rx_arrival_bus
