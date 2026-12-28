"""Transport-agnostic Python CAN frame types."""

from __future__ import annotations

import time
from dataclasses import dataclass

MAX_FRAME_BYTES = 64
CAN_FLAG_EXTENDED = 1 << 0
CAN_FLAG_FD = 1 << 1


def monotonic_ms() -> int:
    return time.monotonic_ns() // 1_000_000


def crc8_sae_j1850(seed: int, can_id: int, payload: bytes | bytearray) -> int:
    """SAE-J1850 CRC-8 (poly 0x1D) over can_id (2 bytes LE) and payload, initialized with seed."""
    crc = seed & 0xFF
    for byte in (can_id & 0xFF, (can_id >> 8) & 0xFF):
        crc ^= byte
        for _ in range(8):
            if (crc & 0x80) != 0:
                crc = ((crc << 1) ^ 0x1D) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    for byte in payload:
        crc ^= byte
        for _ in range(8):
            if (crc & 0x80) != 0:
                crc = ((crc << 1) ^ 0x1D) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


@dataclass(frozen=True, slots=True)
class CanFrame:
    can_id: int
    data: bytes
    flags: int = 0

    @property
    def len(self) -> int:
        return len(self.data)


@dataclass(slots=True)
class RxMeta:
    received: bool = False
    last_counter: int = 0
    last_rx_ms: int = 0
