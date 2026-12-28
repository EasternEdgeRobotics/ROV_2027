#define _POSIX_C_SOURCE 200809L

#include "eer_comms_frontend.h"
#include <eer/comms_multicast_transport/udp.h>

#include <math.h>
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

// Live C FRONTEND node used by test_udp_interop.py over real UDP multicast loopback:
//   1. Packs LedControl + PilotInput (E2E CRC+counter) into one multicast batch and sends.
//   2. Waits for Python ROVCORE to reply with PowerTelemetry (DLC=8) + SystemStatus (enums).
//   3. Verifies decoded values in C and exits 0.
int main(int argc, char** argv) {
    const char* group_ip = (argc > 1) ? argv[1] : "239.255.42.99";
    const uint16_t port = (argc > 2) ? (uint16_t)atoi(argv[2]) : 15433u;
    const char* iface = "127.0.0.1";

    eer_comms_node_t node;
    eer_comms_init(&node);

    eer_udp_bus_t bus;
    CHECK(eer_udp_bus_open(&bus, group_ip, port, 1u, iface));

    node.tx.FRONTEND_led_1_brightness = 200u;
    node.tx.FRONTEND_led_2_brightness = 42u;
    node.tx.FRONTEND_pilot_surge = 0.5f;
    node.tx.FRONTEND_pilot_sway = -0.25f;
    node.tx.FRONTEND_pilot_heave = 1.0f;
    node.tx.FRONTEND_pilot_yaw = -1.0f;
    node.tx.FRONTEND_pilot_roll = 0.0f;

    eer_can_frame_t led_frame;
    eer_can_frame_t pilot_frame;
    CHECK(eer_comms_tx_frame(&node, EER_TX_FRONTEND_LED_CONTROL, &led_frame));
    CHECK(eer_comms_tx_frame(&node, EER_TX_FRONTEND_PILOT_INPUT, &pilot_frame));

    CHECK(eer_udp_bus_queue(&bus, &led_frame));
    CHECK(eer_udp_bus_queue(&bus, &pilot_frame));
    CHECK(eer_udp_bus_flush(&bus));

    bool got_power = false;
    bool got_status = false;
    for (int elapsed = 0; elapsed < 3000 && !(got_power && got_status); elapsed += 5) {
        eer_can_frame_t rx;
        while (eer_udp_bus_recv(&bus, &rx)) {
            if (eer_comms_rx_frame(&node, EER_BUS_TETHER, &rx, (uint64_t)(elapsed + 1))) {
                if (rx.can_id == EER_MSG_ID_ROVCORE_POWER_TELEMETRY) {
                    got_power = true;
                } else if (rx.can_id == EER_MSG_ID_ROVCORE_SYSTEM_STATUS) {
                    got_status = true;
                }
            }
        }
        if (!(got_power && got_status)) {
            sleep_ms(5);
        }
    }

    CHECK(got_power);
    CHECK(got_status);
    CHECK(fabsf(node.rx.ROVCORE_bus_voltage - 48.25f) < 1e-4f);
    CHECK(fabsf(node.rx.ROVCORE_bus_current - 12.34f) < 1e-4f);
    CHECK(fabsf(node.rx.ROVCORE_depth - 3.5f) < 1e-4f);
    CHECK(node.rx.ROVCORE_arm_state == EER_ARM_STATE_ARMED);
    CHECK(node.rx.ROVCORE_drive_mode == EER_DRIVE_MODE_DEPTH_HOLD);
    CHECK(node.rx.ROVCORE_fault_code == EER_FAULT_CODE_OVER_TEMP);
    CHECK(!node.rx_mia.ROVCORE_bus_voltage);
    CHECK(!node.rx_mia.ROVCORE_arm_state);

    eer_udp_bus_close(&bus);
    return 0;
}
