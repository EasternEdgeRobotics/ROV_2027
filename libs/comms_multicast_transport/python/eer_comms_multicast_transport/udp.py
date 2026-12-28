"""Batched UDP multicast transport for eer_comms CanFrame objects."""

from __future__ import annotations

import ipaddress
import os
import socket
import struct
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from eer_comms.frame import MAX_FRAME_BYTES, CanFrame

WIRE_VERSION = 1
HEADER_BYTES = 12
FRAME_HEADER_BYTES = 8
MAX_DATAGRAM_BYTES = 1400

_HEADER_STRUCT = struct.Struct("<BBHII")
_FRAME_STRUCT = struct.Struct("<IHBB")


@dataclass(frozen=True, slots=True)
class UdpHeader:
    version: int
    frame_count: int
    sender_id: int
    session_id: int
    seq: int


def encode_datagram(
    sender_id: int,
    session_id: int,
    seq: int,
    frames: Sequence[CanFrame],
) -> bytes:
    """Encode 1..255 CanFrames into a single batched UDP datagram (<= 1400 bytes)."""
    if not (1 <= len(frames) <= 255):
        raise ValueError(f"frame_count must be in 1..255, got {len(frames)}")

    parts = [
        _HEADER_STRUCT.pack(
            WIRE_VERSION,
            len(frames),
            sender_id & 0xFFFF,
            session_id & 0xFFFFFFFF,
            seq & 0xFFFFFFFF,
        )
    ]
    total = HEADER_BYTES
    for frame in frames:
        if frame.len > MAX_FRAME_BYTES:
            raise ValueError(f"Frame length {frame.len} exceeds {MAX_FRAME_BYTES}")
        total += FRAME_HEADER_BYTES + frame.len
        if total > MAX_DATAGRAM_BYTES:
            raise ValueError(f"Datagram size {total} exceeds {MAX_DATAGRAM_BYTES} bytes")
        parts.append(_FRAME_STRUCT.pack(frame.can_id, frame.len, frame.flags, 0))
        if frame.data:
            parts.append(frame.data)
    return b"".join(parts)


def decode_datagram(data: bytes | bytearray | memoryview) -> tuple[UdpHeader, list[CanFrame]]:
    """Decode and strictly validate a batched UDP datagram."""
    view = memoryview(data)
    if len(view) < HEADER_BYTES:
        raise ValueError("Datagram shorter than 12-byte header")

    version, frame_count, sender_id, session_id, seq = _HEADER_STRUCT.unpack_from(view, 0)
    if version != WIRE_VERSION or frame_count < 1:
        raise ValueError(f"Invalid header: version={version}, frame_count={frame_count}")

    offset = HEADER_BYTES
    frames: list[CanFrame] = []
    for _ in range(frame_count):
        if offset + FRAME_HEADER_BYTES > len(view):
            raise ValueError("Truncated frame record header")
        can_id, payload_len, flags, _reserved = _FRAME_STRUCT.unpack_from(view, offset)
        offset += FRAME_HEADER_BYTES
        if payload_len > MAX_FRAME_BYTES or offset + payload_len > len(view):
            raise ValueError(f"Invalid or truncated frame payload length {payload_len}")
        payload = bytes(view[offset : offset + payload_len])
        offset += payload_len
        frames.append(CanFrame(can_id=can_id, data=payload, flags=flags))

    if offset != len(view):
        raise ValueError(f"Trailing bytes in datagram ({len(view) - offset} extra)")

    return UdpHeader(version, frame_count, sender_id, session_id, seq), frames


class PeerTracker:
    """Tracks (session_id, seq) per sender_id to drop self-echo, stale, and duplicate datagrams."""

    def __init__(self, local_sender_id: int) -> None:
        self._local_sender_id = local_sender_id & 0xFFFF
        self._peers: dict[int, tuple[int, int]] = {}

    def accept(self, header: UdpHeader) -> bool:
        if header.sender_id == self._local_sender_id:
            return False
        prev = self._peers.get(header.sender_id)
        if prev is None or prev[0] != header.session_id:
            self._peers[header.sender_id] = (header.session_id, header.seq)
            return True
        delta = (header.seq - prev[1]) & 0xFFFFFFFF
        if 0 < delta < 0x80000000:
            self._peers[header.sender_id] = (header.session_id, header.seq)
            return True
        return False


class UdpMulticastBus:
    """Non-blocking batched UDP multicast bus with queue/flush TX and single-frame recv()."""

    def __init__(
        self,
        group_ip: str,
        port: int,
        sender_id: int,
        iface_ip: str = "0.0.0.0",
    ) -> None:
        addr = ipaddress.IPv4Address(group_ip)
        if not addr.is_multicast:
            raise ValueError(f"{group_ip!r} is not an IPv4 multicast address")
        if not (1 <= port <= 65535):
            raise ValueError(f"Invalid UDP port {port}")

        self._group_ip = group_ip
        self._port = port
        self._sender_id = sender_id & 0xFFFF
        self._session_id = int.from_bytes(os.urandom(4), "little") or 1
        self._tx_seq = 0
        self._tx_queue: list[CanFrame] = []
        self._tx_bytes = HEADER_BYTES
        self._rx_queue: deque[CanFrame] = deque()
        self._peers = PeerTracker(self._sender_id)

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", port))
            mreq = socket.inet_aton(group_ip) + socket.inet_aton(iface_ip)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            if hasattr(socket, "IP_MULTICAST_ALL"):
                try:
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_ALL, 0)
                except OSError:
                    pass
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", 1))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", 1))
            if iface_ip != "0.0.0.0":
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface_ip))
            sock.setblocking(False)
        except Exception:
            sock.close()
            raise
        self._sock: socket.socket | None = sock

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def __enter__(self) -> UdpMulticastBus:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def queue(self, frame: CanFrame) -> None:
        """Append frame to TX batch; auto-flushes when datagram would exceed 1400 bytes."""
        if self._sock is None:
            raise RuntimeError("UdpMulticastBus is closed")
        if frame.len > MAX_FRAME_BYTES:
            raise ValueError(f"Frame length {frame.len} exceeds {MAX_FRAME_BYTES}")
        record_len = FRAME_HEADER_BYTES + frame.len
        if len(self._tx_queue) == 255 or (self._tx_bytes + record_len) > MAX_DATAGRAM_BYTES:
            self.flush()
        self._tx_queue.append(frame)
        self._tx_bytes += record_len

    def flush(self) -> None:
        """Send all queued TX frames in a single UDP datagram."""
        if not self._tx_queue or self._sock is None:
            return
        self._tx_seq = (self._tx_seq + 1) & 0xFFFFFFFF
        datagram = encode_datagram(self._sender_id, self._session_id, self._tx_seq, self._tx_queue)
        try:
            self._sock.sendto(datagram, (self._group_ip, self._port))
        finally:
            self._tx_queue.clear()
            self._tx_bytes = HEADER_BYTES

    def send(self, frame: CanFrame) -> None:
        """Queue and immediately flush a single frame."""
        self.queue(frame)
        self.flush()

    def recv(self) -> CanFrame | None:
        """Non-blocking: return next CanFrame from buffered or newly received valid datagrams."""
        if self._rx_queue:
            return self._rx_queue.popleft()
        if self._sock is None:
            return None

        while True:
            try:
                data, _ = self._sock.recvfrom(MAX_DATAGRAM_BYTES + 1)
            except BlockingIOError:
                return None
            if len(data) > MAX_DATAGRAM_BYTES:
                continue
            try:
                header, frames = decode_datagram(data)
            except ValueError:
                continue
            if not self._peers.accept(header):
                continue
            self._rx_queue.extend(frames)
            return self._rx_queue.popleft()
