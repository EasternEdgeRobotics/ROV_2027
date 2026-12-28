#define _POSIX_C_SOURCE 200809L

#include <eer/comms_multicast_transport/udp.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(cond)                                                              \
    do {                                                                         \
        if (!(cond)) {                                                           \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);      \
            exit(1);                                                             \
        }                                                                        \
    } while (0)

static void sleep_ms(long ms) {
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (ms % 1000) * 1000000L;
    (void)nanosleep(&ts, NULL);
}

static bool recv_with_timeout(eer_udp_bus_t* bus, eer_can_frame_t* out, int timeout_ms) {
    for (int elapsed = 0; elapsed < timeout_ms; elapsed += 5) {
        if (eer_udp_bus_recv(bus, out)) {
            return true;
        }
        sleep_ms(5);
    }
    return false;
}

int main(void) {
    const char* group_ip = "239.255.42.99";
    const uint16_t port = 15432u;
    const char* iface = "127.0.0.1";

    eer_udp_bus_t tx_bus;
    eer_udp_bus_t rx_bus;
    CHECK(eer_udp_bus_open(&tx_bus, group_ip, port, 1u, iface));
    CHECK(eer_udp_bus_open(&rx_bus, group_ip, port, 2u, iface));

    // 1. Batch 25 max-size (64B) frames -> forces auto-flush at 19 frames + 6 on flush().
    for (uint32_t i = 0u; i < 25u; ++i) {
        eer_can_frame_t f;
        memset(&f, 0, sizeof(f));
        f.can_id = 0x100u + i;
        f.len = 64u;
        f.flags = EER_CAN_FLAG_FD;
        memset(f.data, (int)(i + 1u), 64u);
        CHECK(eer_udp_bus_queue(&tx_bus, &f));
    }
    CHECK(eer_udp_bus_flush(&tx_bus));

    // Sender must drop its own multicast loopback echo.
    eer_can_frame_t echo;
    sleep_ms(20);
    CHECK(!eer_udp_bus_recv(&tx_bus, &echo));

    // Receiver gets all 25 frames in order with exact payload and flags.
    for (uint32_t i = 0u; i < 25u; ++i) {
        eer_can_frame_t rx;
        CHECK(recv_with_timeout(&rx_bus, &rx, 1000));
        CHECK(rx.can_id == 0x100u + i);
        CHECK(rx.len == 64u);
        CHECK(rx.flags == EER_CAN_FLAG_FD);
        for (size_t b = 0u; b < 64u; ++b) {
            CHECK(rx.data[b] == (uint8_t)(i + 1u));
        }
    }
    // No extra frames left.
    CHECK(!eer_udp_bus_recv(&rx_bus, &echo));

    // 2. Exact 1400-byte boundary test:
    //    19 * (8 + 64) = 1368 + 12 hdr = 1380 B; + 1 * (8 + 12) = 1400 B (must NOT auto-flush).
    //    Then a 0-byte frame (8 B) -> 1408 > 1400 -> MUST auto-flush the 1400 B datagram and keep the 0-byte frame.
    uint32_t seq_before = tx_bus.tx_seq;
    for (uint32_t i = 0u; i < 19u; ++i) {
        eer_can_frame_t f;
        memset(&f, 0, sizeof(f));
        f.can_id = 0x200u + i;
        f.len = 64u;
        f.data[0] = (uint8_t)i;
        CHECK(eer_udp_bus_queue(&tx_bus, &f));
    }
    eer_can_frame_t exact_fit;
    memset(&exact_fit, 0, sizeof(exact_fit));
    exact_fit.can_id = 0x2FFu;
    exact_fit.len = 12u;
    exact_fit.data[0] = 0xAAu;
    exact_fit.data[11] = 0x55u;
    CHECK(eer_udp_bus_queue(&tx_bus, &exact_fit));
    CHECK(tx_bus.tx_len == EER_UDP_MAX_DATAGRAM_BYTES);
    CHECK(tx_bus.tx_frame_count == 20u);
    CHECK(tx_bus.tx_seq == seq_before);  // still queued, no auto-flush yet

    // Next 0-byte frame forces auto-flush of the exact 1400-byte datagram and queues into the next datagram.
    eer_can_frame_t zero_frame;
    memset(&zero_frame, 0, sizeof(zero_frame));
    zero_frame.can_id = 0x300u;
    zero_frame.len = 0u;
    CHECK(eer_udp_bus_queue(&tx_bus, &zero_frame));
    CHECK(tx_bus.tx_seq == seq_before + 1u);
    CHECK(tx_bus.tx_frame_count == 1u);
    CHECK(tx_bus.tx_len == EER_UDP_HEADER_BYTES + EER_UDP_FRAME_HEADER_BYTES);

    // Oversized frame (> 64B) is rejected without losing the queued zero_frame.
    eer_can_frame_t too_big;
    memset(&too_big, 0, sizeof(too_big));
    too_big.can_id = 0x301u;
    too_big.len = 65u;
    CHECK(!eer_udp_bus_queue(&tx_bus, &too_big));
    CHECK(tx_bus.tx_frame_count == 1u);

    CHECK(eer_udp_bus_flush(&tx_bus));
    CHECK(tx_bus.tx_seq == seq_before + 2u);
    // Empty flush is a no-op (does not advance tx_seq).
    CHECK(eer_udp_bus_flush(&tx_bus));
    CHECK(tx_bus.tx_seq == seq_before + 2u);

    // Verify all 21 frames (19x64B + 1x12B + 1x0B) arrive in exact order with zero loss.
    for (uint32_t i = 0u; i < 19u; ++i) {
        eer_can_frame_t rx;
        CHECK(recv_with_timeout(&rx_bus, &rx, 1000));
        CHECK(rx.can_id == 0x200u + i && rx.len == 64u && rx.data[0] == (uint8_t)i);
    }
    eer_can_frame_t rx_fit;
    CHECK(recv_with_timeout(&rx_bus, &rx_fit, 1000));
    CHECK(rx_fit.can_id == 0x2FFu && rx_fit.len == 12u && rx_fit.data[0] == 0xAAu && rx_fit.data[11] == 0x55u);
    eer_can_frame_t rx_zero;
    CHECK(recv_with_timeout(&rx_bus, &rx_zero, 1000));
    CHECK(rx_zero.can_id == 0x300u && rx_zero.len == 0u);
    CHECK(!eer_udp_bus_recv(&rx_bus, &echo));

    // 3. Variable-length burst across multiple auto-flushes (120 mixed frames: 0, 1, 7, 8, 12, 32, 64B).
    const uint16_t lens[7] = {0u, 1u, 7u, 8u, 12u, 32u, 64u};
    for (uint32_t i = 0u; i < 120u; ++i) {
        eer_can_frame_t f;
        memset(&f, 0, sizeof(f));
        f.can_id = 0x400u + i;
        f.len = lens[i % 7u];
        for (uint16_t b = 0u; b < f.len; ++b) {
            f.data[b] = (uint8_t)((i + b) & 0xFFu);
        }
        CHECK(eer_udp_bus_queue(&tx_bus, &f));
    }
    CHECK(eer_udp_bus_flush(&tx_bus));

    for (uint32_t i = 0u; i < 120u; ++i) {
        eer_can_frame_t rx;
        CHECK(recv_with_timeout(&rx_bus, &rx, 1000));
        uint16_t exp_len = lens[i % 7u];
        CHECK(rx.can_id == 0x400u + i);
        CHECK(rx.len == exp_len);
        for (uint16_t b = 0u; b < exp_len; ++b) {
            CHECK(rx.data[b] == (uint8_t)((i + b) & 0xFFu));
        }
    }
    CHECK(!eer_udp_bus_recv(&rx_bus, &echo));

    // 4. Simulate sender reboot: close and reopen (new session_id, seq resets to 1).
    eer_udp_bus_close(&tx_bus);
    CHECK(eer_udp_bus_open(&tx_bus, group_ip, port, 1u, iface));

    eer_can_frame_t post_reboot;
    memset(&post_reboot, 0, sizeof(post_reboot));
    post_reboot.can_id = 0x200u;
    post_reboot.len = 3u;
    post_reboot.data[0] = 0xDEu;
    post_reboot.data[1] = 0xADu;
    post_reboot.data[2] = 0x42u;
    CHECK(eer_udp_bus_send(&tx_bus, &post_reboot));

    eer_can_frame_t rx_reboot;
    CHECK(recv_with_timeout(&rx_bus, &rx_reboot, 1000));
    CHECK(rx_reboot.can_id == 0x200u);
    CHECK(rx_reboot.len == 3u);
    CHECK(rx_reboot.data[0] == 0xDEu && rx_reboot.data[1] == 0xADu && rx_reboot.data[2] == 0x42u);

    eer_udp_bus_close(&tx_bus);
    eer_udp_bus_close(&rx_bus);

    printf("eer_udp_test_loopback: PASS\n");
    return 0;
}
