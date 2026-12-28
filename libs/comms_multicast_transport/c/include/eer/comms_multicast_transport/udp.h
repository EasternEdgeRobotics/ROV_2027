#pragma once

#include <eer/comms/frame.h>

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EER_UDP_WIRE_VERSION       1u
#define EER_UDP_HEADER_BYTES       12u
#define EER_UDP_FRAME_HEADER_BYTES 8u
#define EER_UDP_MAX_DATAGRAM_BYTES 1400u
#define EER_UDP_MAX_PEERS          32u

typedef struct {
    uint8_t  version;
    uint8_t  frame_count;
    uint16_t sender_id;
    uint32_t session_id;
    uint32_t seq;
} eer_udp_header_t;

typedef struct {
    bool     active;
    uint16_t sender_id;
    uint32_t last_session_id;
    uint32_t last_seq;
} eer_udp_peer_t;

typedef struct {
    int            fd;
    uint32_t       group_addr_be;
    uint16_t       port_be;
    uint16_t       sender_id;
    uint32_t       session_id;
    uint32_t       tx_seq;
    uint8_t        tx_buf[EER_UDP_MAX_DATAGRAM_BYTES];
    size_t         tx_len;
    uint8_t        tx_frame_count;
    uint8_t        rx_buf[EER_UDP_MAX_DATAGRAM_BYTES + 1u];
    size_t         rx_len;
    size_t         rx_offset;
    uint8_t        rx_remaining;
    eer_udp_peer_t peers[EER_UDP_MAX_PEERS];
} eer_udp_bus_t;

// Pure wire codec (zero sockets, deterministic).
bool eer_udp_encode_datagram(
    uint16_t sender_id,
    uint32_t session_id,
    uint32_t seq,
    const eer_can_frame_t* frames,
    size_t frame_count,
    uint8_t* out_buf,
    size_t out_cap,
    size_t* out_len);

bool eer_udp_decode_datagram(
    const uint8_t* buf,
    size_t len,
    eer_udp_header_t* out_header,
    eer_can_frame_t* out_frames,
    size_t max_frames,
    size_t* out_count);

// Checks self-echo, sender reboot (session_id), and sequence freshness, updating peers[] if accepted.
// Tracks at most max_peers distinct sender_ids (additional peers are dropped once full).
bool eer_udp_accept_datagram(
    eer_udp_peer_t* peers,
    size_t max_peers,
    uint16_t local_sender_id,
    const eer_udp_header_t* header);

// Non-blocking UDP multicast socket bus (iface_ip may be NULL or "0.0.0.0" for default interface).
bool eer_udp_bus_open(
    eer_udp_bus_t* bus,
    const char* group_ip,
    uint16_t port,
    uint16_t sender_id,
    const char* iface_ip);

void eer_udp_bus_close(eer_udp_bus_t* bus);

// Appends a frame to the TX batch buffer; auto-flushes if the datagram would exceed 1400 bytes.
bool eer_udp_bus_queue(eer_udp_bus_t* bus, const eer_can_frame_t* frame);

// Sends any queued TX frames in a single UDP datagram (no-op if queue is empty).
bool eer_udp_bus_flush(eer_udp_bus_t* bus);

// Queues and immediately flushes a single frame.
bool eer_udp_bus_send(eer_udp_bus_t* bus, const eer_can_frame_t* frame);

// Non-blocking: yields the next frame from buffered or newly received valid datagrams.
bool eer_udp_bus_recv(eer_udp_bus_t* bus, eer_can_frame_t* out_frame);

#ifdef __cplusplus
}
#endif
