#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// Capped at 64 bytes for CAN-FD compatibility and bounded MCU stack usage.
#define EER_COMMS_MAX_FRAME_BYTES 64u

#define EER_CAN_FLAG_EXTENDED (1u << 0)
#define EER_CAN_FLAG_FD       (1u << 1)

typedef struct {
    uint32_t can_id;
    uint16_t len;
    uint8_t  flags;
    uint8_t  reserved;
    uint8_t  data[EER_COMMS_MAX_FRAME_BYTES];
} eer_can_frame_t;

typedef struct {
    bool     received;
    uint8_t  last_counter;
    uint64_t last_rx_ms;
} eer_rx_meta_t;

// SAE-J1850 CRC-8 (poly 0x1D) over can_id (2 bytes LE) and payload[0..len-1], initialized with seed.
static inline uint8_t eer_crc8_sae_j1850(
    uint8_t seed, uint32_t can_id, const uint8_t* payload, uint16_t len) {
    uint8_t crc = seed;
    uint8_t id_bytes[2];
    id_bytes[0] = (uint8_t)(can_id & UINT32_C(0xFF));
    id_bytes[1] = (uint8_t)((can_id >> 8u) & UINT32_C(0xFF));

    for (uint16_t i = 0u; i < 2u; ++i) {
        crc ^= id_bytes[i];
        for (uint8_t bit = 0u; bit < 8u; ++bit) {
            if ((crc & 0x80u) != 0u) {
                crc = (uint8_t)(((uint32_t)crc << 1u) ^ 0x1Du);
            } else {
                crc = (uint8_t)((uint32_t)crc << 1u);
            }
        }
    }

    for (uint16_t i = 0u; i < len; ++i) {
        crc ^= payload[i];
        for (uint8_t bit = 0u; bit < 8u; ++bit) {
            if ((crc & 0x80u) != 0u) {
                crc = (uint8_t)(((uint32_t)crc << 1u) ^ 0x1Du);
            } else {
                crc = (uint8_t)((uint32_t)crc << 1u);
            }
        }
    }

    return crc;
}

#ifdef __cplusplus
}
#endif
