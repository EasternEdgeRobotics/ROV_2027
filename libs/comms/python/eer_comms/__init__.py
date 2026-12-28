"""Shared Python frame types for generated eer_comms node modules."""

from .frame import (
    CAN_FLAG_EXTENDED,
    CAN_FLAG_FD,
    MAX_FRAME_BYTES,
    CanFrame,
    RxMeta,
    crc8_sae_j1850,
    monotonic_ms,
)

__all__ = [
    "CAN_FLAG_EXTENDED",
    "CAN_FLAG_FD",
    "CanFrame",
    "MAX_FRAME_BYTES",
    "RxMeta",
    "crc8_sae_j1850",
    "monotonic_ms",
]
