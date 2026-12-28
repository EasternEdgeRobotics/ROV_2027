#!/usr/bin/env python3
"""Unified CLI entry point for libs/comms code generation."""

from __future__ import annotations

import argparse
from pathlib import Path

from .emitters import available_targets, get_emitter, write_files
from .parser import load_network


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True, type=Path, help="Path to JSON schema")
    parser.add_argument(
        "--target",
        required=True,
        choices=available_targets(),
        help="Target emitter",
    )
    parser.add_argument(
        "--node",
        default=None,
        help="Generate for a single node (omit to generate all nodes)",
    )
    parser.add_argument("--out-dir", required=True, type=Path, help="Output directory")
    args = parser.parse_args(argv)

    net = load_network(args.schema)
    emitter = get_emitter(args.target)
    files = (
        emitter.emit_node(net, args.node)
        if args.node is not None
        else emitter.emit_network(net)
    )
    write_files(files, args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
