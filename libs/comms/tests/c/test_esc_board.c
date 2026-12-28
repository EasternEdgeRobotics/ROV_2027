#include "eer_comms_escboard.h"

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
    CHECK(EER_RX_MSG_COUNT == 1);
    eer_comms_node_t esc;
    eer_comms_init(&esc);

    esc.tx.ESCBOARD_rpm = -2500;
    eer_can_frame_t frame;
    CHECK(eer_comms_tx_frame(&esc, EER_TX_ESCBOARD_ESC_TELEMETRY, &frame));
    CHECK(frame.can_id == EER_MSG_ID_ESCBOARD_ESC_TELEMETRY);
    CHECK(frame.len == 2u);
    CHECK(frame.data[0] == 0x4Cu && frame.data[1] == 0x1Du);

    CHECK(!eer_comms_rx_frame(&esc, EER_BUS_INTERNALCAN, &frame, 100u));
    eer_comms_eval_mia(&esc, 200u);

    printf("eer_comms_test_esc_board: PASS\n");
    return 0;
}
