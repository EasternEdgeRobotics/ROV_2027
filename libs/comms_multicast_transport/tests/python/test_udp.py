"""Tests for eer_comms_multicast_transport codec, PeerTracker, and auto-flush batching."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_TRANSPORT_ROOT = Path(__file__).resolve().parents[2]
_COMMS_ROOT = _TRANSPORT_ROOT.parent / "comms"
sys.path.insert(0, str(_COMMS_ROOT / "python"))
sys.path.insert(0, str(_TRANSPORT_ROOT / "python"))

from eer_comms.frame import CAN_FLAG_FD, CanFrame  # noqa: E402
from eer_comms_multicast_transport import (  # noqa: E402
    MAX_DATAGRAM_BYTES,
    PeerTracker,
    UdpHeader,
    UdpMulticastBus,
    decode_datagram,
    encode_datagram,
)


class _FakeSocket:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendto(self, data: bytes, _addr: tuple[str, int]) -> int:
        self.sent.append(data)
        return len(data)

    def recvfrom(self, _bufsize: int) -> tuple[bytes, tuple[str, int]]:
        if not self.sent:
            raise BlockingIOError
        return self.sent.pop(0), ("127.0.0.1", 5000)

    def close(self) -> None:
        pass


class MulticastTransportTests(unittest.TestCase):
    def test_golden_wire_parity_with_c(self) -> None:
        f0 = CanFrame(can_id=0x100, data=bytes([0xC8, 0x2A]), flags=0)
        f1 = CanFrame(can_id=0x300, data=bytes([0x11, 0x22, 0x33, 0x44]), flags=CAN_FLAG_FD)

        raw = encode_datagram(0x0007, 0x11223344, 42, [f0, f1])
        expected = bytes(
            [
                0x01, 0x02, 0x07, 0x00,
                0x44, 0x33, 0x22, 0x11,
                0x2A, 0x00, 0x00, 0x00,
                0x00, 0x01, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00, 0xC8, 0x2A,
                0x00, 0x03, 0x00, 0x00, 0x04, 0x00, 0x02, 0x00, 0x11, 0x22, 0x33, 0x44,
            ]
        )
        self.assertEqual(raw, expected)

        hdr, frames = decode_datagram(raw)
        self.assertEqual(hdr, UdpHeader(1, 2, 0x0007, 0x11223344, 42))
        self.assertEqual(frames, [f0, f1])

        # Malformed datagrams rejected.
        with self.assertRaises(ValueError):
            decode_datagram(raw[:-1])
        with self.assertRaises(ValueError):
            decode_datagram(raw + b"\x00")
        with self.assertRaises(ValueError):
            decode_datagram(bytes([2]) + raw[1:])

    def test_peer_tracker_self_echo_wrap_and_reboot(self) -> None:
        tracker = PeerTracker(local_sender_id=1)
        self.assertFalse(tracker.accept(UdpHeader(1, 1, 1, 100, 1)))
        self.assertTrue(tracker.accept(UdpHeader(1, 1, 2, 0xAAAA, 10)))
        self.assertFalse(tracker.accept(UdpHeader(1, 1, 2, 0xAAAA, 10)))
        self.assertFalse(tracker.accept(UdpHeader(1, 1, 2, 0xAAAA, 9)))
        self.assertTrue(tracker.accept(UdpHeader(1, 1, 2, 0xAAAA, 15)))
        # 32-bit wrap
        self.assertTrue(tracker.accept(UdpHeader(1, 1, 3, 0xBBBB, 0xFFFFFFFF)))
        self.assertTrue(tracker.accept(UdpHeader(1, 1, 3, 0xBBBB, 0)))
        self.assertFalse(tracker.accept(UdpHeader(1, 1, 3, 0xBBBB, 0xFFFFFFFF)))
        # Reboot (new session_id)
        self.assertTrue(tracker.accept(UdpHeader(1, 1, 2, 0xCCCC, 1)))

    def test_queue_auto_flush_and_buffered_recv(self) -> None:
        fake = _FakeSocket()
        tx_bus = UdpMulticastBus.__new__(UdpMulticastBus)
        tx_bus._group_ip = "239.255.42.1"
        tx_bus._port = 5000
        tx_bus._sender_id = 1
        tx_bus._session_id = 0x12345678
        tx_bus._tx_seq = 0
        tx_bus._tx_queue = []
        tx_bus._tx_bytes = 12
        tx_bus._rx_queue = __import__("collections").deque()
        tx_bus._peers = PeerTracker(1)
        tx_bus._sock = fake  # type: ignore[assignment]

        rx_bus = UdpMulticastBus.__new__(UdpMulticastBus)
        rx_bus._sender_id = 2
        rx_bus._rx_queue = __import__("collections").deque()
        rx_bus._peers = PeerTracker(2)
        rx_bus._sock = fake  # type: ignore[assignment]

        # Queue 25 max-size (64-byte) frames -> each is 72 bytes -> 19 fit in 1400B -> auto-flushes!
        sent_frames = [CanFrame(can_id=0x100 + i, data=bytes([i]) * 64) for i in range(25)]
        for f in sent_frames:
            tx_bus.queue(f)
        self.assertEqual(len(fake.sent), 1)
        self.assertLessEqual(len(fake.sent[0]), MAX_DATAGRAM_BYTES)

        tx_bus.flush()
        self.assertEqual(len(fake.sent), 2)

        received: list[CanFrame] = []
        while (f := rx_bus.recv()) is not None:
            received.append(f)
        self.assertEqual(received, sent_frames)

    def test_exact_1400_boundary_variable_lengths_and_zero_loss(self) -> None:
        fake = _FakeSocket()
        tx_bus = UdpMulticastBus.__new__(UdpMulticastBus)
        tx_bus._group_ip = "239.255.42.1"
        tx_bus._port = 5000
        tx_bus._sender_id = 1
        tx_bus._session_id = 0xCAFEBABE
        tx_bus._tx_seq = 0
        tx_bus._tx_queue = []
        tx_bus._tx_bytes = 12
        tx_bus._rx_queue = __import__("collections").deque()
        tx_bus._peers = PeerTracker(1)
        tx_bus._sock = fake  # type: ignore[assignment]

        rx_bus = UdpMulticastBus.__new__(UdpMulticastBus)
        rx_bus._sender_id = 2
        rx_bus._rx_queue = __import__("collections").deque()
        rx_bus._peers = PeerTracker(2)
        rx_bus._sock = fake  # type: ignore[assignment]

        # 19 * (8 + 64) + 12 hdr = 1380 B; + 1 * (8 + 12) = exact 1400 B (no auto-flush yet).
        expected: list[CanFrame] = []
        for i in range(19):
            f = CanFrame(can_id=0x200 + i, data=bytes([i]) * 64)
            tx_bus.queue(f)
            expected.append(f)
        exact = CanFrame(can_id=0x2FF, data=bytes(range(12)))
        tx_bus.queue(exact)
        expected.append(exact)
        self.assertEqual(len(fake.sent), 0)
        self.assertEqual(tx_bus._tx_bytes, MAX_DATAGRAM_BYTES)

        # Next 0-byte frame (8 B) overflows 1400 -> auto-flushes exact 1400B datagram and keeps 0-byte frame.
        zero = CanFrame(can_id=0x300, data=b"")
        tx_bus.queue(zero)
        expected.append(zero)
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(len(fake.sent[0]), MAX_DATAGRAM_BYTES)
        self.assertEqual(len(tx_bus._tx_queue), 1)

        # Mixed variable-length burst across multiple auto-flushes (300 frames, including 0..64B).
        lengths = (0, 1, 7, 8, 12, 32, 64)
        for i in range(300):
            n = lengths[i % len(lengths)]
            f = CanFrame(can_id=0x400 + i, data=bytes((i + b) & 0xFF for b in range(n)))
            tx_bus.queue(f)
            expected.append(f)
        tx_bus.flush()

        # Empty flush is a no-op.
        dgram_count = len(fake.sent)
        seq_after = tx_bus._tx_seq
        tx_bus.flush()
        self.assertEqual(len(fake.sent), dgram_count)
        self.assertEqual(tx_bus._tx_seq, seq_after)

        # Every datagram respects MAX_DATAGRAM_BYTES, and all 321 frames arrive in exact order with zero loss.
        for d in fake.sent:
            self.assertLessEqual(len(d), MAX_DATAGRAM_BYTES)
        received: list[CanFrame] = []
        while (f := rx_bus.recv()) is not None:
            received.append(f)
        self.assertEqual(received, expected)


if __name__ == "__main__":
    unittest.main()
