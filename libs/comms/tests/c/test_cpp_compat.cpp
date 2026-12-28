#include "eer_comms_frontend.h"

#include <cstdio>

int main() {
    eer_comms_node_t node{};
    eer_comms_init(&node);
    node.tx.FRONTEND_led_1_brightness = 180;
    node.tx.FRONTEND_led_2_brightness = 90;

    eer_can_frame_t frame{};
    if (!eer_comms_tx_frame(&node, EER_TX_FRONTEND_LED_CONTROL, &frame)) {
        std::fprintf(stderr, "tx_frame failed\n");
        return 1;
    }
    if (frame.can_id != EER_MSG_ID_FRONTEND_LED_CONTROL || frame.len != 2 ||
        frame.data[0] != 180 || frame.data[1] != 90) {
        std::fprintf(stderr, "payload mismatch\n");
        return 1;
    }

    std::printf("eer_comms_test_cpp: PASS\n");
    return 0;
}
