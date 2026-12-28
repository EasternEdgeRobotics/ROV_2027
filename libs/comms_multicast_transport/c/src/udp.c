#if defined(__APPLE__)
#define _DARWIN_C_SOURCE
#else
#define _DEFAULT_SOURCE
#endif

#include <eer/comms_multicast_transport/udp.h>

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void write_u16_le(uint8_t* dst, uint16_t value) {
    dst[0] = (uint8_t)(value & 0xFFu);
    dst[1] = (uint8_t)((value >> 8u) & 0xFFu);
}

static void write_u32_le(uint8_t* dst, uint32_t value) {
    dst[0] = (uint8_t)(value & UINT32_C(0xFF));
    dst[1] = (uint8_t)((value >> 8u) & UINT32_C(0xFF));
    dst[2] = (uint8_t)((value >> 16u) & UINT32_C(0xFF));
    dst[3] = (uint8_t)((value >> 24u) & UINT32_C(0xFF));
}

static uint16_t read_u16_le(const uint8_t* src) {
    return (uint16_t)((uint32_t)src[0] | ((uint32_t)src[1] << 8u));
}

static uint32_t read_u32_le(const uint8_t* src) {
    return (uint32_t)src[0]
        | ((uint32_t)src[1] << 8u)
        | ((uint32_t)src[2] << 16u)
        | ((uint32_t)src[3] << 24u);
}

static void write_header(
    uint8_t* dst,
    uint8_t frame_count,
    uint16_t sender_id,
    uint32_t session_id,
    uint32_t seq) {
    dst[0] = EER_UDP_WIRE_VERSION;
    dst[1] = frame_count;
    write_u16_le(&dst[2], sender_id);
    write_u32_le(&dst[4], session_id);
    write_u32_le(&dst[8], seq);
}

static void write_frame_record(uint8_t* dst, const eer_can_frame_t* frame) {
    write_u32_le(&dst[0], frame->can_id);
    write_u16_le(&dst[4], frame->len);
    dst[6] = frame->flags;
    dst[7] = 0u;
    if (frame->len > 0u) {
        memcpy(&dst[8], frame->data, frame->len);
    }
}

static void read_frame_record(const uint8_t* src, eer_can_frame_t* out_frame) {
    memset(out_frame, 0, sizeof(*out_frame));
    out_frame->can_id = read_u32_le(&src[0]);
    out_frame->len = read_u16_le(&src[4]);
    out_frame->flags = src[6];
    out_frame->reserved = src[7];
    if (out_frame->len > 0u) {
        memcpy(out_frame->data, &src[8], out_frame->len);
    }
}

static bool validate_datagram_records(const uint8_t* buf, size_t len, eer_udp_header_t* out_header) {
    bool valid = false;

    if ((buf != NULL) && (out_header != NULL) && (len >= EER_UDP_HEADER_BYTES)) {
        out_header->version = buf[0];
        out_header->frame_count = buf[1];
        out_header->sender_id = read_u16_le(&buf[2]);
        out_header->session_id = read_u32_le(&buf[4]);
        out_header->seq = read_u32_le(&buf[8]);

        if ((out_header->version == EER_UDP_WIRE_VERSION) && (out_header->frame_count >= 1u)) {
            size_t offset = EER_UDP_HEADER_BYTES;
            bool records_ok = true;
            for (uint8_t i = 0u; i < out_header->frame_count; ++i) {
                if ((offset + EER_UDP_FRAME_HEADER_BYTES) > len) {
                    records_ok = false;
                    break;
                }
                uint16_t payload_len = read_u16_le(&buf[offset + 4u]);
                if ((payload_len > EER_COMMS_MAX_FRAME_BYTES) ||
                    ((offset + EER_UDP_FRAME_HEADER_BYTES + (size_t)payload_len) > len)) {
                    records_ok = false;
                    break;
                }
                offset += EER_UDP_FRAME_HEADER_BYTES + (size_t)payload_len;
            }
            valid = records_ok && (offset == len);
        }
    }

    return valid;
}

static uint32_t make_session_id(void) {
    uint32_t id = 0u;
    FILE* urandom = fopen("/dev/urandom", "rb");
    if (urandom != NULL) {
        size_t n = fread(&id, sizeof(id), 1u, urandom);
        (void)fclose(urandom);
        if (n != 1u) {
            id = 0u;
        }
    }
    if (id == 0u) {
        struct timespec ts;
        memset(&ts, 0, sizeof(ts));
        (void)clock_gettime(CLOCK_MONOTONIC, &ts);
        id = (uint32_t)ts.tv_nsec ^ ((uint32_t)ts.tv_sec << 16u) ^ (uint32_t)getpid();
        if (id == 0u) {
            id = UINT32_C(1);
        }
    }
    return id;
}

bool eer_udp_encode_datagram(
    uint16_t sender_id,
    uint32_t session_id,
    uint32_t seq,
    const eer_can_frame_t* frames,
    size_t frame_count,
    uint8_t* out_buf,
    size_t out_cap,
    size_t* out_len) {
    bool ok = false;

    if ((frames != NULL) && (out_buf != NULL) && (out_len != NULL) &&
        (frame_count >= 1u) && (frame_count <= 255u) && (out_cap >= EER_UDP_HEADER_BYTES)) {
        size_t max_bytes = (out_cap < EER_UDP_MAX_DATAGRAM_BYTES) ? out_cap : EER_UDP_MAX_DATAGRAM_BYTES;
        size_t offset = EER_UDP_HEADER_BYTES;
        bool fits = true;

        for (size_t i = 0u; i < frame_count; ++i) {
            if (frames[i].len > EER_COMMS_MAX_FRAME_BYTES) {
                fits = false;
                break;
            }
            size_t record_len = EER_UDP_FRAME_HEADER_BYTES + (size_t)frames[i].len;
            if ((offset + record_len) > max_bytes) {
                fits = false;
                break;
            }
            write_frame_record(&out_buf[offset], &frames[i]);
            offset += record_len;
        }

        if (fits) {
            write_header(out_buf, (uint8_t)frame_count, sender_id, session_id, seq);
            *out_len = offset;
            ok = true;
        }
    }

    return ok;
}

bool eer_udp_decode_datagram(
    const uint8_t* buf,
    size_t len,
    eer_udp_header_t* out_header,
    eer_can_frame_t* out_frames,
    size_t max_frames,
    size_t* out_count) {
    bool ok = false;

    if ((out_frames != NULL) && (out_count != NULL)) {
        eer_udp_header_t header;
        if (validate_datagram_records(buf, len, &header) && ((size_t)header.frame_count <= max_frames)) {
            size_t offset = EER_UDP_HEADER_BYTES;
            for (uint8_t i = 0u; i < header.frame_count; ++i) {
                read_frame_record(&buf[offset], &out_frames[i]);
                offset += EER_UDP_FRAME_HEADER_BYTES + (size_t)out_frames[i].len;
            }
            if (out_header != NULL) {
                *out_header = header;
            }
            *out_count = (size_t)header.frame_count;
            ok = true;
        }
    }

    return ok;
}

bool eer_udp_accept_datagram(
    eer_udp_peer_t* peers,
    size_t max_peers,
    uint16_t local_sender_id,
    const eer_udp_header_t* header) {
    bool accepted = false;

    if ((peers != NULL) && (header != NULL) && (header->sender_id != local_sender_id)) {
        eer_udp_peer_t* slot = NULL;
        eer_udp_peer_t* free_slot = NULL;

        for (size_t i = 0u; i < max_peers; ++i) {
            if (peers[i].active) {
                if (peers[i].sender_id == header->sender_id) {
                    slot = &peers[i];
                    break;
                }
            } else if (free_slot == NULL) {
                free_slot = &peers[i];
            }
        }

        if (slot != NULL) {
            if (header->session_id != slot->last_session_id) {
                slot->last_session_id = header->session_id;
                slot->last_seq = header->seq;
                accepted = true;
            } else {
                uint32_t delta = header->seq - slot->last_seq;
                if ((delta > UINT32_C(0)) && (delta < UINT32_C(0x80000000))) {
                    slot->last_seq = header->seq;
                    accepted = true;
                }
            }
        } else if (free_slot != NULL) {
            free_slot->active = true;
            free_slot->sender_id = header->sender_id;
            free_slot->last_session_id = header->session_id;
            free_slot->last_seq = header->seq;
            accepted = true;
        }
    }

    return accepted;
}

bool eer_udp_bus_open(
    eer_udp_bus_t* bus,
    const char* group_ip,
    uint16_t port,
    uint16_t sender_id,
    const char* iface_ip) {
    if ((bus == NULL) || (group_ip == NULL) || (port == 0u)) {
        return false;
    }

    memset(bus, 0, sizeof(*bus));
    bus->fd = -1;

    struct in_addr group_addr;
    if (inet_pton(AF_INET, group_ip, &group_addr) != 1) {
        return false;
    }
    // Verify IPv4 multicast range 224.0.0.0/4.
    if ((ntohl(group_addr.s_addr) & UINT32_C(0xF0000000)) != UINT32_C(0xE0000000)) {
        return false;
    }

    struct in_addr iface_addr;
    iface_addr.s_addr = htonl(INADDR_ANY);
    if ((iface_ip != NULL) && (iface_ip[0] != '\0')) {
        if (inet_pton(AF_INET, iface_ip, &iface_addr) != 1) {
            return false;
        }
    }

    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) {
        return false;
    }

    int yes = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes)) != 0) {
        (void)close(fd);
        return false;
    }
#ifdef SO_REUSEPORT
    (void)setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &yes, sizeof(yes));
#endif

    struct sockaddr_in bind_addr;
    memset(&bind_addr, 0, sizeof(bind_addr));
    bind_addr.sin_family = AF_INET;
    bind_addr.sin_addr.s_addr = htonl(INADDR_ANY);
    bind_addr.sin_port = htons(port);
    if (bind(fd, (const struct sockaddr*)&bind_addr, sizeof(bind_addr)) != 0) {
        (void)close(fd);
        return false;
    }

    struct ip_mreq mreq;
    memset(&mreq, 0, sizeof(mreq));
    mreq.imr_multiaddr = group_addr;
    mreq.imr_interface = iface_addr;
    if (setsockopt(fd, IPPROTO_IP, IP_ADD_MEMBERSHIP, &mreq, sizeof(mreq)) != 0) {
        (void)close(fd);
        return false;
    }

#ifdef IP_MULTICAST_ALL
    // Prevent Linux from delivering datagrams joined by other sockets on the same port.
    int mc_all = 0;
    (void)setsockopt(fd, IPPROTO_IP, IP_MULTICAST_ALL, &mc_all, sizeof(mc_all));
#endif

    unsigned char ttl = 1u;
    unsigned char loop = 1u;
    if ((setsockopt(fd, IPPROTO_IP, IP_MULTICAST_TTL, &ttl, sizeof(ttl)) != 0) ||
        (setsockopt(fd, IPPROTO_IP, IP_MULTICAST_LOOP, &loop, sizeof(loop)) != 0)) {
        (void)close(fd);
        return false;
    }
    if (iface_addr.s_addr != htonl(INADDR_ANY)) {
        if (setsockopt(fd, IPPROTO_IP, IP_MULTICAST_IF, &iface_addr, sizeof(iface_addr)) != 0) {
            (void)close(fd);
            return false;
        }
    }

    int flags = fcntl(fd, F_GETFL, 0);
    if ((flags < 0) || (fcntl(fd, F_SETFL, flags | O_NONBLOCK) != 0)) {
        (void)close(fd);
        return false;
    }

    bus->fd = fd;
    bus->group_addr_be = group_addr.s_addr;
    bus->port_be = htons(port);
    bus->sender_id = sender_id;
    bus->session_id = make_session_id();
    bus->tx_seq = 0u;
    bus->tx_len = EER_UDP_HEADER_BYTES;
    bus->tx_frame_count = 0u;
    return true;
}

void eer_udp_bus_close(eer_udp_bus_t* bus) {
    if ((bus != NULL) && (bus->fd >= 0)) {
        (void)close(bus->fd);
        bus->fd = -1;
    }
}

bool eer_udp_bus_flush(eer_udp_bus_t* bus) {
    bool ok = false;

    if ((bus != NULL) && (bus->fd >= 0)) {
        if (bus->tx_frame_count == 0u) {
            ok = true;
        } else {
            bus->tx_seq += UINT32_C(1);
            write_header(bus->tx_buf, bus->tx_frame_count, bus->sender_id, bus->session_id, bus->tx_seq);

            struct sockaddr_in dst;
            memset(&dst, 0, sizeof(dst));
            dst.sin_family = AF_INET;
            dst.sin_addr.s_addr = bus->group_addr_be;
            dst.sin_port = bus->port_be;

            ssize_t sent;
            do {
                sent = sendto(
                    bus->fd,
                    bus->tx_buf,
                    bus->tx_len,
                    0,
                    (const struct sockaddr*)&dst,
                    sizeof(dst));
            } while ((sent < 0) && (errno == EINTR));
            ok = (sent == (ssize_t)bus->tx_len);
            bus->tx_len = EER_UDP_HEADER_BYTES;
            bus->tx_frame_count = 0u;
        }
    }

    return ok;
}

bool eer_udp_bus_queue(eer_udp_bus_t* bus, const eer_can_frame_t* frame) {
    bool ok = false;

    if ((bus != NULL) && (bus->fd >= 0) && (frame != NULL) && (frame->len <= EER_COMMS_MAX_FRAME_BYTES)) {
        size_t record_len = EER_UDP_FRAME_HEADER_BYTES + (size_t)frame->len;
        bool flushed = true;
        if ((bus->tx_frame_count == 255u) || ((bus->tx_len + record_len) > EER_UDP_MAX_DATAGRAM_BYTES)) {
            flushed = eer_udp_bus_flush(bus);
        }
        if (flushed && ((bus->tx_len + record_len) <= EER_UDP_MAX_DATAGRAM_BYTES)) {
            write_frame_record(&bus->tx_buf[bus->tx_len], frame);
            bus->tx_len += record_len;
            bus->tx_frame_count = (uint8_t)(bus->tx_frame_count + 1u);
            ok = true;
        }
    }

    return ok;
}

bool eer_udp_bus_send(eer_udp_bus_t* bus, const eer_can_frame_t* frame) {
    return eer_udp_bus_queue(bus, frame) && eer_udp_bus_flush(bus);
}

bool eer_udp_bus_recv(eer_udp_bus_t* bus, eer_can_frame_t* out_frame) {
    if ((bus == NULL) || (bus->fd < 0) || (out_frame == NULL)) {
        return false;
    }

    if (bus->rx_remaining > 0u) {
        read_frame_record(&bus->rx_buf[bus->rx_offset], out_frame);
        bus->rx_offset += EER_UDP_FRAME_HEADER_BYTES + (size_t)out_frame->len;
        bus->rx_remaining = (uint8_t)(bus->rx_remaining - 1u);
        return true;
    }

    for (;;) {
        ssize_t n;
        do {
            n = recvfrom(bus->fd, bus->rx_buf, sizeof(bus->rx_buf), 0, NULL, NULL);
        } while ((n < 0) && (errno == EINTR));
        if (n < 0) {
            return false;
        }
        if ((size_t)n > EER_UDP_MAX_DATAGRAM_BYTES) {
            continue;
        }
        eer_udp_header_t header;
        if (!validate_datagram_records(bus->rx_buf, (size_t)n, &header)) {
            continue;
        }
        if (!eer_udp_accept_datagram(bus->peers, EER_UDP_MAX_PEERS, bus->sender_id, &header)) {
            continue;
        }
        bus->rx_len = (size_t)n;
        bus->rx_offset = EER_UDP_HEADER_BYTES;
        bus->rx_remaining = header.frame_count;

        read_frame_record(&bus->rx_buf[bus->rx_offset], out_frame);
        bus->rx_offset += EER_UDP_FRAME_HEADER_BYTES + (size_t)out_frame->len;
        bus->rx_remaining = (uint8_t)(bus->rx_remaining - 1u);
        return true;
    }
}
