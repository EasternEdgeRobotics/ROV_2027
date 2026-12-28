#include "eer_comms_edgealpha.h"

#include <cstdio>

int main() {
    eer_comms_node_t node{};
    eer_comms_init(&node);

    if (node.tx.EDGEALPHA_arm_state != EER_ARM_STATE_DISARMED ||
        node.tx.EDGEALPHA_fault_code != EER_FAULT_CODE_OVERCURRENT ||
        node.tx.EDGEALPHA_non_zero_mode != EER_NON_ZERO_MODE_START ||
        node.rx.EDGEHUB_hub_arm_state != EER_ARM_STATE_ARMED) {
        std::fprintf(stderr, "enum default mismatch\n");
        return 1;
    }

    node.tx.EDGEALPHA_arm_state = EER_ARM_STATE_FAULT;
    node.tx.EDGEALPHA_fault_code = EER_FAULT_CODE_OVERTEMP;
    node.tx.EDGEALPHA_non_zero_mode = EER_NON_ZERO_MODE_STOP;

    eer_can_frame_t frame{};
    if (!eer_comms_tx_frame(&node, EER_TX_EDGEALPHA_TYPES, &frame)) {
        std::fprintf(stderr, "tx_frame failed\n");
        return 1;
    }

    std::printf("eer_comms_test_cpp_enum: PASS\n");
    return 0;
}
