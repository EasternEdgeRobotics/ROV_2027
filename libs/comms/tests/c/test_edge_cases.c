#include "eer_comms_edgealpha.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(cond)                                                              \
    do {                                                                         \
        if (!(cond)) {                                                           \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);      \
            exit(1);                                                             \
        }                                                                        \
    } while (0)

int main(void) {
    eer_comms_node_t alpha;
    eer_comms_init(&alpha);

    // Non-zero defaults initialized by eer_comms_init().
    CHECK(alpha.tx.EDGEALPHA_flag == true);
    CHECK(alpha.tx.EDGEALPHA_unaligned_u64 == UINT64_C(42));
    CHECK(alpha.tx.EDGEALPHA_signed_i64 == INT64_C(-100));
    CHECK(fabs(alpha.tx.EDGEALPHA_fine_double - 12.5) < 1e-9);
    CHECK(alpha.tx.EDGEALPHA_stepped == 10u);
    CHECK(alpha.tx.EDGEALPHA_offset_lt_min == 25u);
    CHECK(alpha.tx.EDGEALPHA_arm_state == EER_ARM_STATE_DISARMED);
    CHECK(alpha.tx.EDGEALPHA_fault_code == EER_FAULT_CODE_OVERCURRENT);
    CHECK(alpha.tx.EDGEALPHA_non_zero_mode == EER_NON_ZERO_MODE_START);
    CHECK(alpha.tx.EDGEALPHA_val == 7u);
    CHECK(alpha.rx.EDGEHUB_hi_offset_u64 == UINT64_C(9223372036854775850));
    CHECK(alpha.rx.EDGEHUB_hub_arm_state == EER_ARM_STATE_ARMED);
    CHECK(alpha.rx_mia.EDGEHUB_hi_offset_u64 == true);
    CHECK(alpha.rx_mia.EDGEHUB_hub_arm_state == true);

    // Pack CAN-FD message with bool, unaligned 64-bit, INT64_MIN, double, res>1, offset<min, enums, counter-only E2E.
    alpha.tx.EDGEALPHA_flag = true;
    alpha.tx.EDGEALPHA_unaligned_u64 = UINT64_C(18446744073709551611);
    alpha.tx.EDGEALPHA_signed_i64 = (-INT64_C(9223372036854775807) - 1);
    alpha.tx.EDGEALPHA_fine_double = -123.45678;
    alpha.tx.EDGEALPHA_stepped = 255u;       // rounds up to 256 -> fits uint16_t without wrap
    alpha.tx.EDGEALPHA_offset_lt_min = 73u;  // rounds to 75 (raw=15)
    alpha.tx.EDGEALPHA_arm_state = EER_ARM_STATE_FAULT;
    alpha.tx.EDGEALPHA_fault_code = EER_FAULT_CODE_OVERTEMP;

    eer_can_frame_t frame;
    CHECK(eer_comms_tx_frame(&alpha, EER_TX_EDGEALPHA_TYPES, &frame));
    CHECK(frame.can_id == EER_MSG_ID_EDGEALPHA_TYPES);
    CHECK((frame.flags & EER_CAN_FLAG_FD) != 0u);
    CHECK((frame.data[0] & 0x0Fu) == 0u);  // counter-only E2E at bits 0..3

    // Second TX advances counter to 1.
    eer_can_frame_t frame2;
    CHECK(eer_comms_tx_frame(&alpha, EER_TX_EDGEALPHA_TYPES, &frame2));
    CHECK((frame2.data[0] & 0x0Fu) == 1u);

    // Invalid TX enum values fall back to schema defaults on pack.
    alpha.tx.EDGEALPHA_arm_state = (eer_arm_state_t)99;
    alpha.tx.EDGEALPHA_fault_code = (eer_fault_code_t)7;
    alpha.tx.EDGEALPHA_non_zero_mode = (eer_non_zero_mode_t)0;
    eer_can_frame_t bad_tx_frame;
    CHECK(eer_comms_tx_frame(&alpha, EER_TX_EDGEALPHA_TYPES, &bad_tx_frame));
    CHECK(((bad_tx_frame.data[21] >> 6u) & 0x03u) == (uint8_t)EER_ARM_STATE_DISARMED);
    CHECK((bad_tx_frame.data[22] & 0x0Fu) == (uint8_t)EER_FAULT_CODE_OVERCURRENT);
    CHECK(((bad_tx_frame.data[22] >> 4u) & 0x03u) == (uint8_t)EER_NON_ZERO_MODE_START);

    // Explicit start_bit=16 and length_bytes=8 on Fanout.
    alpha.tx.EDGEALPHA_val = 0xABu;
    eer_can_frame_t fanout;
    CHECK(eer_comms_tx_frame(&alpha, EER_TX_EDGEALPHA_FANOUT, &fanout));
    CHECK(fanout.len == 8u);
    CHECK(fanout.data[2] == 0xABu);

    // Verify checksum-only E2E RX with high uint64 offset (> INT64_MAX) and default seed 0.
    eer_can_frame_t rx_frame;
    rx_frame.can_id = EER_MSG_ID_EDGEHUB_CHECKSUM_ONLY;
    rx_frame.len = EER_MSG_LEN_EDGEHUB_CHECKSUM_ONLY;
    rx_frame.flags = EER_CAN_FLAG_FD;
    rx_frame.reserved = 0u;
    for (uint16_t i = 0u; i < rx_frame.len; ++i) {
        rx_frame.data[i] = 0u;
    }
    rx_frame.data[1] = 50u;  // raw=50 -> offset + 50 = 9223372036854775868
    rx_frame.data[2] = (uint8_t)EER_ARM_STATE_FAULT;  // start_bit=16 (2 bits)
    rx_frame.data[0] = eer_crc8_sae_j1850(
        EER_MSG_CRC_SEED_EDGEHUB_CHECKSUM_ONLY, rx_frame.can_id, &rx_frame.data[1], (uint16_t)(rx_frame.len - 1u));

    // Corrupted CRC rejected.
    eer_can_frame_t bad_crc = rx_frame;
    bad_crc.data[0] ^= 0x01u;
    CHECK(!eer_comms_rx_frame(&alpha, EER_BUS_FD, &bad_crc, 100u));
    CHECK(alpha.rx_mia.EDGEHUB_hi_offset_u64);

    // Valid checksum-only frame accepted twice in a row (no counter check).
    CHECK(eer_comms_rx_frame(&alpha, EER_BUS_FD, &rx_frame, 100u));
    CHECK(alpha.rx.EDGEHUB_hi_offset_u64 == UINT64_C(9223372036854775868));
    CHECK(alpha.rx.EDGEHUB_hub_arm_state == EER_ARM_STATE_FAULT);
    CHECK(!alpha.rx_mia.EDGEHUB_hi_offset_u64);
    CHECK(!alpha.rx_mia.EDGEHUB_hub_arm_state);
    CHECK(eer_comms_rx_frame(&alpha, EER_BUS_FD, &rx_frame, 120u));

    // Invalid wire enum value (3 on 2-bit ArmState) falls back to signal default (ARMED).
    rx_frame.data[2] = 3u;
    rx_frame.data[0] = eer_crc8_sae_j1850(
        EER_MSG_CRC_SEED_EDGEHUB_CHECKSUM_ONLY, rx_frame.can_id, &rx_frame.data[1], (uint16_t)(rx_frame.len - 1u));
    CHECK(eer_comms_rx_frame(&alpha, EER_BUS_FD, &rx_frame, 140u));
    CHECK(alpha.rx.EDGEHUB_hub_arm_state == EER_ARM_STATE_ARMED);

    printf("eer_comms_test_edge_cases: PASS\n");
    return 0;
}
