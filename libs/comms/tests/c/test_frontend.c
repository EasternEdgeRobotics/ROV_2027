#include "eer_comms_frontend.h"

#include <math.h>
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

static void test_golden_pack_frontend(void) {
    eer_comms_node_t node;
    eer_comms_init(&node);

    CHECK(node.rx_mia.ROVCORE_bus_voltage);
    CHECK(node.rx_mia.ROVCORE_bus_current);
    CHECK(node.rx_mia.ROVCORE_depth);
    CHECK(node.rx_mia.ESCBOARD_rpm);

    // Golden FRONTEND_LedControl: 200 (0xC8), 42 (0x2A).
    node.tx.FRONTEND_led_1_brightness = 200u;
    node.tx.FRONTEND_led_2_brightness = 42u;
    eer_can_frame_t led_frame;
    CHECK(eer_comms_tx_frame(&node, EER_TX_FRONTEND_LED_CONTROL, &led_frame));
    CHECK(led_frame.can_id == EER_MSG_ID_FRONTEND_LED_CONTROL);
    CHECK(led_frame.len == 2u);
    CHECK(led_frame.data[0] == 0xC8u && led_frame.data[1] == 0x2Au);

    // Golden FRONTEND_PilotInput (E2E enabled, counter=0, seed=0xA5):
    // surge=0.5, sway=-0.25, heave=1.0, yaw=-1.0, roll=0.0.
    node.tx.FRONTEND_pilot_surge = 0.5f;
    node.tx.FRONTEND_pilot_sway = -0.25f;
    node.tx.FRONTEND_pilot_heave = 1.0f;
    node.tx.FRONTEND_pilot_yaw = -1.0f;
    node.tx.FRONTEND_pilot_roll = 0.0f;
    eer_can_frame_t pilot_frame;
    CHECK(eer_comms_tx_frame(&node, EER_TX_FRONTEND_PILOT_INPUT, &pilot_frame));
    CHECK(pilot_frame.can_id == EER_MSG_ID_FRONTEND_PILOT_INPUT);
    CHECK(pilot_frame.len == 12u);
    const uint8_t expected_pilot[12] = {
        0x44u, 0x80u, 0xBBu, 0xDCu, 0x05u, 0xFAu, 0x00u, 0x00u, 0x7Du, 0x00u, 0x00u, 0x00u
    };
    CHECK(memcmp(pilot_frame.data, expected_pilot, 12u) == 0);

    // NaN and out-of-range clamping must not trigger UB, and E2E counter advances to 1.
    node.tx.FRONTEND_pilot_surge = (float)NAN;
    node.tx.FRONTEND_pilot_sway = -5.0f;
    node.tx.FRONTEND_pilot_heave = 5.0f;
    CHECK(eer_comms_tx_frame(&node, EER_TX_FRONTEND_PILOT_INPUT, &pilot_frame));
    CHECK((pilot_frame.data[1] & 0x0Fu) == 1u);
    CHECK((pilot_frame.data[1] & 0xF0u) == 0x00u && pilot_frame.data[2] == 0x00u);
    CHECK(pilot_frame.data[3] == 0x00u && (pilot_frame.data[4] & 0x0Fu) == 0x00u);
    CHECK((pilot_frame.data[4] & 0xF0u) == 0x00u && pilot_frame.data[5] == 0xFAu);
}

static void test_golden_unpack_and_mia(void) {
    eer_comms_node_t node;
    eer_comms_init(&node);

    eer_can_frame_t pwr;
    memset(&pwr, 0, sizeof(pwr));
    pwr.can_id = EER_MSG_ID_ROVCORE_POWER_TELEMETRY;
    pwr.len = 8u;
    const uint8_t pwr_bytes[8] = {0xD9u, 0x52u, 0x9Au, 0x90u, 0x1Au, 0x00u, 0x00u, 0x00u};
    memcpy(pwr.data, pwr_bytes, 8u);

    // Short and oversized frames must be rejected without clearing MIA.
    eer_can_frame_t short_pwr = pwr;
    short_pwr.len = 7u;
    CHECK(!eer_comms_rx_frame(&node, EER_BUS_TETHER, &short_pwr, 100u));
    eer_can_frame_t long_pwr = pwr;
    long_pwr.len = 9u;
    CHECK(!eer_comms_rx_frame(&node, EER_BUS_TETHER, &long_pwr, 100u));
    CHECK(node.rx_mia.ROVCORE_bus_voltage);

    // Valid frame unpacks and clears MIA.
    CHECK(eer_comms_rx_frame(&node, EER_BUS_TETHER, &pwr, 100u));
    CHECK(fabsf(node.rx.ROVCORE_bus_voltage - 48.25f) < 1e-4f);
    CHECK(fabsf(node.rx.ROVCORE_bus_current - 12.34f) < 1e-4f);
    CHECK(fabsf(node.rx.ROVCORE_depth - 3.5f) < 1e-4f);
    CHECK(!node.rx_mia.ROVCORE_bus_voltage);

    // Before MIA threshold (500ms): still fresh.
    eer_comms_eval_mia(&node, 599u);
    CHECK(!node.rx_mia.ROVCORE_bus_voltage);
    CHECK(node.rx_mia.ESCBOARD_rpm);

    // At MIA threshold: MIA flips true, rx value preserved.
    eer_comms_eval_mia(&node, 600u);
    CHECK(node.rx_mia.ROVCORE_bus_voltage);
    CHECK(fabsf(node.rx.ROVCORE_bus_voltage - 48.25f) < 1e-4f);

    // Gatewayed ESCBOARD_EscTelemetry (-2500 rpm -> 4c 1d) received on TETHER.
    eer_can_frame_t esc;
    memset(&esc, 0, sizeof(esc));
    esc.can_id = EER_MSG_ID_ESCBOARD_ESC_TELEMETRY;
    esc.len = 2u;
    esc.data[0] = 0x4Cu;
    esc.data[1] = 0x1Du;

    // Extended 29-bit frames must be rejected even if ID matches 11-bit standard ID.
    eer_can_frame_t ext_esc = esc;
    ext_esc.flags = EER_CAN_FLAG_EXTENDED;
    CHECK(!eer_comms_rx_frame(&node, EER_BUS_TETHER, &ext_esc, 700u));
    CHECK(node.rx_mia.ESCBOARD_rpm);

    CHECK(eer_comms_rx_frame(&node, EER_BUS_TETHER, &esc, 700u));
    CHECK(node.rx.ESCBOARD_rpm == -2500);
    CHECK(!node.rx_mia.ESCBOARD_rpm);

    // Out-of-order now_ms < last_rx_ms must not underflow and falsely trip MIA.
    eer_comms_eval_mia(&node, 650u);
    CHECK(!node.rx_mia.ESCBOARD_rpm);

    // Defensive NULL and out-of-range checks.
    CHECK(!eer_comms_tx_frame(NULL, EER_TX_FRONTEND_LED_CONTROL, &esc));
    CHECK(!eer_comms_tx_frame(&node, EER_TX_MSG_COUNT, &esc));
    CHECK(!eer_comms_rx_frame(NULL, EER_BUS_TETHER, &esc, 700u));
    eer_comms_eval_mia(NULL, 700u);
}

int main(void) {
    test_golden_pack_frontend();
    test_golden_unpack_and_mia();
    printf("eer_comms_test_frontend: PASS\n");
    return 0;
}
