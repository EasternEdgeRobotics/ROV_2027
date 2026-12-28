#include "eer_comms_edgehub.h"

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
    eer_comms_node_t hub;
    eer_comms_init(&hub);

    // 1. Multi-bus gateway fanout: FD -> BUSB | BUSC for EDGEALPHA_Fanout.
    CHECK(eer_comms_gateway_mask(EER_BUS_FD, EER_MSG_ID_EDGEALPHA_FANOUT) ==
          ((UINT32_C(1) << EER_BUS_BUSB) | (UINT32_C(1) << EER_BUS_BUSC)));
    CHECK(eer_comms_gateway_mask(EER_BUS_BUSB, EER_MSG_ID_EDGEALPHA_FANOUT) == 0u);
    CHECK(eer_comms_gateway_mask(EER_BUS_FD, EER_MSG_ID_EDGEALPHA_TYPES) == 0u);

    // 2. Non-zero defaults on EDGEHUB RX signals.
    CHECK(hub.rx.EDGEALPHA_flag == true);
    CHECK(hub.rx.EDGEALPHA_unaligned_u64 == UINT64_C(42));
    CHECK(hub.rx.EDGEALPHA_signed_i64 == INT64_C(-100));
    CHECK(hub.rx.EDGEALPHA_arm_state == EER_ARM_STATE_DISARMED);
    CHECK(hub.rx.EDGEALPHA_fault_code == EER_FAULT_CODE_OVERCURRENT);
    CHECK(hub.rx.EDGEALPHA_non_zero_mode == EER_NON_ZERO_MODE_START);

    // 3. Unpack a valid counter-only E2E EDGEALPHA_Types frame (counter=1, flag=false, enums=FAULT/OVERTEMP/STOP).
    eer_can_frame_t frame;
    memset(&frame, 0, sizeof(frame));
    frame.can_id = EER_MSG_ID_EDGEALPHA_TYPES;
    frame.len = EER_MSG_LEN_EDGEALPHA_TYPES;
    frame.flags = EER_CAN_FLAG_FD;
    frame.data[0] = 0x01u;  // counter=1, flag=0
    // arm_state (bits 174..175 -> byte 21 bits 6..7) = FAULT (2)
    frame.data[21] |= (uint8_t)(2u << 6u);
    // fault_code (bits 176..179 -> byte 22 bits 0..3) = OVERTEMP (10)
    // non_zero_mode (bits 180..181 -> byte 22 bits 4..5) = STOP (2)
    frame.data[22] = (uint8_t)(10u | (2u << 4u));

    CHECK(eer_comms_rx_frame(&hub, EER_BUS_FD, &frame, 100u));
    CHECK(hub.rx.EDGEALPHA_flag == false);
    CHECK(hub.rx.EDGEALPHA_unaligned_u64 == UINT64_C(0));
    CHECK(hub.rx.EDGEALPHA_signed_i64 == (-INT64_C(9223372036854775807) - 1));
    CHECK(fabs(hub.rx.EDGEALPHA_fine_double - (-1000.0)) < 1e-9);
    CHECK(hub.rx.EDGEALPHA_arm_state == EER_ARM_STATE_FAULT);
    CHECK(hub.rx.EDGEALPHA_fault_code == EER_FAULT_CODE_OVERTEMP);
    CHECK(hub.rx.EDGEALPHA_non_zero_mode == EER_NON_ZERO_MODE_STOP);
    CHECK(!hub.rx_mia.EDGEALPHA_arm_state);

    // 4. Duplicate counter rejected on counter-only E2E.
    CHECK(!eer_comms_rx_frame(&hub, EER_BUS_FD, &frame, 110u));

    // 5. Advancing counter with invalid enum wire values falls back to schema defaults.
    frame.data[0] = 0x02u;
    frame.data[21] = (uint8_t)(3u << 6u);  // invalid ArmState -> DISARMED
    frame.data[22] = (uint8_t)(7u | (0u << 4u));  // invalid FaultCode -> OVERCURRENT, invalid NonZeroMode -> START
    CHECK(eer_comms_rx_frame(&hub, EER_BUS_FD, &frame, 120u));
    CHECK(hub.rx.EDGEALPHA_arm_state == EER_ARM_STATE_DISARMED);
    CHECK(hub.rx.EDGEALPHA_fault_code == EER_FAULT_CODE_OVERCURRENT);
    CHECK(hub.rx.EDGEALPHA_non_zero_mode == EER_NON_ZERO_MODE_START);

    printf("eer_comms_test_edge_hub: PASS\n");
    return 0;
}
