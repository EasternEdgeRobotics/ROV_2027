#include <eer/comms_multicast_transport/udp.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(cond)                                                              \
    do {                                                                         \
        if (!(cond)) {                                                           \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);      \
            exit(1);                                                             \
        }                                                                        \
    } while (0)

static void test_encode_decode_batch(void) {
    eer_can_frame_t tx[2];
    memset(tx, 0, sizeof(tx));

    tx[0].can_id = 0x100u;
    tx[0].len = 2u;
    tx[0].flags = 0u;
    tx[0].data[0] = 0xC8u;
    tx[0].data[1] = 0x2Au;

    tx[1].can_id = 0x300u;
    tx[1].len = 4u;
    tx[1].flags = EER_CAN_FLAG_FD;
    tx[1].data[0] = 0x11u;
    tx[1].data[1] = 0x22u;
    tx[1].data[2] = 0x33u;
    tx[1].data[3] = 0x44u;

    uint8_t buf[EER_UDP_MAX_DATAGRAM_BYTES];
    size_t encoded_len = 0u;
    CHECK(eer_udp_encode_datagram(
        0x0007u, UINT32_C(0x11223344), UINT32_C(42), tx, 2u, buf, sizeof(buf), &encoded_len));
    // 12-byte header + (8 + 2) + (8 + 4) = 34 bytes.
    CHECK(encoded_len == 34u);

    // Verify exact little-endian wire layout (matches Python test).
    const uint8_t expected[34] = {
        // Header: version=1, count=2, sender_id=0x0007, session_id=0x11223344, seq=42
        0x01u, 0x02u, 0x07u, 0x00u,
        0x44u, 0x33u, 0x22u, 0x11u,
        0x2Au, 0x00u, 0x00u, 0x00u,
        // Frame 0: can_id=0x100, len=2, flags=0, res=0, data=[0xC8, 0x2A]
        0x00u, 0x01u, 0x00u, 0x00u, 0x02u, 0x00u, 0x00u, 0x00u, 0xC8u, 0x2Au,
        // Frame 1: can_id=0x300, len=4, flags=FD(2), res=0, data=[0x11, 0x22, 0x33, 0x44]
        0x00u, 0x03u, 0x00u, 0x00u, 0x04u, 0x00u, 0x02u, 0x00u, 0x11u, 0x22u, 0x33u, 0x44u,
    };
    CHECK(memcmp(buf, expected, 34u) == 0);

    eer_udp_header_t hdr;
    eer_can_frame_t rx[4];
    size_t rx_count = 0u;
    CHECK(eer_udp_decode_datagram(buf, encoded_len, &hdr, rx, 4u, &rx_count));
    CHECK(hdr.version == EER_UDP_WIRE_VERSION);
    CHECK(hdr.frame_count == 2u);
    CHECK(hdr.sender_id == 0x0007u);
    CHECK(hdr.session_id == UINT32_C(0x11223344));
    CHECK(hdr.seq == UINT32_C(42));
    CHECK(rx_count == 2u);
    CHECK(rx[0].can_id == 0x100u && rx[0].len == 2u && rx[0].data[0] == 0xC8u && rx[0].data[1] == 0x2Au);
    CHECK(rx[1].can_id == 0x300u && rx[1].len == 4u && rx[1].flags == EER_CAN_FLAG_FD);
    CHECK(rx[1].data[0] == 0x11u && rx[1].data[3] == 0x44u);

    // Reject truncated, trailing garbage, bad version, and small out buffer.
    CHECK(!eer_udp_decode_datagram(buf, encoded_len - 1u, &hdr, rx, 4u, &rx_count));
    buf[encoded_len] = 0x00u;
    CHECK(!eer_udp_decode_datagram(buf, encoded_len + 1u, &hdr, rx, 4u, &rx_count));
    CHECK(!eer_udp_decode_datagram(buf, encoded_len, &hdr, rx, 1u, &rx_count));
    buf[0] = 2u;
    CHECK(!eer_udp_decode_datagram(buf, encoded_len, &hdr, rx, 4u, &rx_count));

    // Encode negative cases: frame_count == 0, frame_count > 255, len > 64, out_cap too small.
    CHECK(!eer_udp_encode_datagram(1u, 1u, 1u, tx, 0u, buf, sizeof(buf), &encoded_len));
    CHECK(!eer_udp_encode_datagram(1u, 1u, 1u, tx, 256u, buf, sizeof(buf), &encoded_len));
    CHECK(!eer_udp_encode_datagram(1u, 1u, 1u, tx, 2u, buf, 33u, &encoded_len));
    eer_can_frame_t bad_len = tx[0];
    bad_len.len = 65u;
    CHECK(!eer_udp_encode_datagram(1u, 1u, 1u, &bad_len, 1u, buf, sizeof(buf), &encoded_len));

    // Non-zero frame.reserved is always zeroed on the wire.
    eer_can_frame_t dirty = tx[0];
    dirty.reserved = 0xFFu;
    CHECK(eer_udp_encode_datagram(1u, 1u, 1u, &dirty, 1u, buf, sizeof(buf), &encoded_len));
    CHECK(buf[12 + 7] == 0u);
}

static void test_peer_accept_ordering_and_reboot(void) {
    eer_udp_peer_t peers[EER_UDP_MAX_PEERS];
    memset(peers, 0, sizeof(peers));

    const uint16_t local_id = 1u;

    // Self-echo dropped.
    eer_udp_header_t self_hdr = {1u, 1u, local_id, UINT32_C(100), UINT32_C(1)};
    CHECK(!eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &self_hdr));

    // First packet from sender 2 accepted.
    eer_udp_header_t h1 = {1u, 1u, 2u, UINT32_C(0xAAAA), UINT32_C(10)};
    CHECK(eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h1));

    // Duplicate & older packets dropped.
    CHECK(!eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h1));
    eer_udp_header_t h_old = {1u, 1u, 2u, UINT32_C(0xAAAA), UINT32_C(9)};
    CHECK(!eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_old));

    // Newer packet accepted (even with gap).
    eer_udp_header_t h_next = {1u, 1u, 2u, UINT32_C(0xAAAA), UINT32_C(15)};
    CHECK(eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_next));

    // 32-bit sequence wrap-around: 0xFFFFFFFF -> 0 -> 1.
    eer_udp_header_t h_max = {1u, 1u, 3u, UINT32_C(0xBBBB), UINT32_C(0xFFFFFFFF)};
    CHECK(eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_max));
    eer_udp_header_t h_wrap = {1u, 1u, 3u, UINT32_C(0xBBBB), UINT32_C(0)};
    CHECK(eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_wrap));
    CHECK(!eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_max));

    // Sender reboot (new session_id) resets sequence immediately even if seq=1 < 15.
    eer_udp_header_t h_reboot = {1u, 1u, 2u, UINT32_C(0xCCCC), UINT32_C(1)};
    CHECK(eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_reboot));
    CHECK(!eer_udp_accept_datagram(peers, EER_UDP_MAX_PEERS, local_id, &h_reboot));

    // Peer table overflow: after filling all EER_UDP_MAX_PEERS slots, a new sender is dropped.
    eer_udp_peer_t full_peers[EER_UDP_MAX_PEERS];
    memset(full_peers, 0, sizeof(full_peers));
    for (uint16_t sid = 2u; sid < (uint16_t)(2u + EER_UDP_MAX_PEERS); ++sid) {
        eer_udp_header_t hp = {1u, 1u, sid, UINT32_C(1), UINT32_C(1)};
        CHECK(eer_udp_accept_datagram(full_peers, EER_UDP_MAX_PEERS, local_id, &hp));
    }
    eer_udp_header_t overflow = {1u, 1u, (uint16_t)(2u + EER_UDP_MAX_PEERS), UINT32_C(1), UINT32_C(1)};
    CHECK(!eer_udp_accept_datagram(full_peers, EER_UDP_MAX_PEERS, local_id, &overflow));
}

int main(void) {
    test_encode_decode_batch();
    test_peer_accept_ordering_and_reboot();
    printf("eer_udp_test_codec: PASS\n");
    return 0;
}
