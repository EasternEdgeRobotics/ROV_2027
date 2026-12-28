#include "eer_comms_rovcore.h"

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

int main(void) {
    eer_comms_node_t rov;
    eer_comms_init(&rov);

    // Golden ROVCORE_PowerTelemetry pack.
    rov.tx.ROVCORE_bus_voltage = 48.25f;
    rov.tx.ROVCORE_bus_current = 12.34f;
    rov.tx.ROVCORE_depth = 3.5f;
    eer_can_frame_t pwr;
    CHECK(eer_comms_tx_frame(&rov, EER_TX_ROVCORE_POWER_TELEMETRY, &pwr));
    CHECK(pwr.can_id == EER_MSG_ID_ROVCORE_POWER_TELEMETRY);
    CHECK(pwr.len == 8u);
    const uint8_t expected_pwr[8] = {0xD9u, 0x52u, 0x9Au, 0x90u, 0x1Au, 0x00u, 0x00u, 0x00u};
    CHECK(memcmp(pwr.data, expected_pwr, 8u) == 0);
    CHECK(EER_MSG_TX_BUS_MASK_ROVCORE_POWER_TELEMETRY == (UINT32_C(1) << EER_BUS_TETHER));

    // Gateway mask: directional INTERNALCAN -> TETHER for ESCBOARD_EscTelemetry (0x300) only.
    CHECK(eer_comms_gateway_mask(EER_BUS_INTERNALCAN, EER_MSG_ID_ESCBOARD_ESC_TELEMETRY) ==
          (UINT32_C(1) << EER_BUS_TETHER));
    CHECK(eer_comms_gateway_mask(EER_BUS_TETHER, EER_MSG_ID_ESCBOARD_ESC_TELEMETRY) == 0u);
    CHECK(eer_comms_gateway_mask(EER_BUS_INTERNALCAN, EER_MSG_ID_ESCBOARD_ESC_DEBUG) == 0u);

    // Arrival bus filtering: ESCBOARD_EscTelemetry rejected on TETHER, accepted on INTERNALCAN.
    eer_can_frame_t esc;
    memset(&esc, 0, sizeof(esc));
    esc.can_id = EER_MSG_ID_ESCBOARD_ESC_TELEMETRY;
    esc.len = 2u;
    esc.data[0] = 0x4Cu;
    esc.data[1] = 0x1Du;

    CHECK(!eer_comms_rx_frame(&rov, EER_BUS_TETHER, &esc, 100u));
    CHECK(rov.rx_mia.ESCBOARD_rpm);

    CHECK(eer_comms_rx_frame(&rov, EER_BUS_INTERNALCAN, &esc, 100u));
    CHECK(rov.rx.ESCBOARD_rpm == -2500);
    CHECK(!rov.rx_mia.ESCBOARD_rpm);

    // Golden FRONTEND_PilotInput (E2E) unpack on TETHER.
    eer_can_frame_t pilot;
    memset(&pilot, 0, sizeof(pilot));
    pilot.can_id = EER_MSG_ID_FRONTEND_PILOT_INPUT;
    pilot.len = 12u;
    const uint8_t pilot_bytes[12] = {
        0x44u, 0x80u, 0xBBu, 0xDCu, 0x05u, 0xFAu, 0x00u, 0x00u, 0x7Du, 0x00u, 0x00u, 0x00u
    };
    memcpy(pilot.data, pilot_bytes, 12u);

    // Wrong bus rejected.
    CHECK(!eer_comms_rx_frame(&rov, EER_BUS_INTERNALCAN, &pilot, 200u));

    // Corrupted CRC rejected without unpacking or clearing MIA.
    eer_can_frame_t bad_crc = pilot;
    bad_crc.data[0] ^= 0x01u;
    CHECK(!eer_comms_rx_frame(&rov, EER_BUS_TETHER, &bad_crc, 200u));
    CHECK(rov.rx_mia.FRONTEND_pilot_surge);

    // Valid E2E frame accepted (counter=0).
    CHECK(eer_comms_rx_frame(&rov, EER_BUS_TETHER, &pilot, 200u));
    CHECK(fabsf(rov.rx.FRONTEND_pilot_surge - 0.5f) < 1e-4f);
    CHECK(fabsf(rov.rx.FRONTEND_pilot_sway - (-0.25f)) < 1e-4f);
    CHECK(fabsf(rov.rx.FRONTEND_pilot_heave - 1.0f) < 1e-4f);
    CHECK(fabsf(rov.rx.FRONTEND_pilot_yaw - (-1.0f)) < 1e-4f);
    CHECK(fabsf(rov.rx.FRONTEND_pilot_roll - 0.0f) < 1e-4f);

    // Duplicate/stuck counter=0 must be rejected.
    CHECK(!eer_comms_rx_frame(&rov, EER_BUS_TETHER, &pilot, 220u));

    // Advancing counter to 1 with valid CRC is accepted, and wrap-around 15 -> 0 works.
    eer_can_frame_t next_pilot = pilot;
    for (uint8_t ctr = 1u; ctr <= 16u; ++ctr) {
        next_pilot.data[1] = (uint8_t)((next_pilot.data[1] & 0xF0u) | (ctr & 0x0Fu));
        next_pilot.data[0] = eer_crc8_sae_j1850(
            EER_MSG_CRC_SEED_FRONTEND_PILOT_INPUT, next_pilot.can_id, &next_pilot.data[1], 11u);
        CHECK(eer_comms_rx_frame(&rov, EER_BUS_TETHER, &next_pilot, 200u + ((uint64_t)ctr * 20u)));
    }
    // After wrap to 0 at t=520, repeated stuck counter=0 or bad CRC must not refresh MIA.
    CHECK(!eer_comms_rx_frame(&rov, EER_BUS_TETHER, &next_pilot, 650u));
    eer_can_frame_t late_bad = next_pilot;
    late_bad.data[1] = (uint8_t)((late_bad.data[1] & 0xF0u) | 1u);
    late_bad.data[0] ^= 0xFFu;
    CHECK(!eer_comms_rx_frame(&rov, EER_BUS_TETHER, &late_bad, 700u));
    eer_comms_eval_mia(&rov, 719u);
    CHECK(!rov.rx_mia.FRONTEND_pilot_surge);
    eer_comms_eval_mia(&rov, 720u);
    CHECK(rov.rx_mia.FRONTEND_pilot_surge);

    printf("eer_comms_test_rov_core: PASS\n");
    return 0;
}
