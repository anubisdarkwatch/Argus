#ifndef VIRTUAL_RADIO_H
#define VIRTUAL_RADIO_H

/*
 * In-memory nRF24L01+ register-level emulator + shared 2.4 GHz virtual ether.
 * Lets us simulate a Flipper Zero, Cardputer ADV, and Cardputer Zero talking
 * over real SPI register transactions + FHSS channels with zero hardware!
 */

#include "ghost_nrf24.h"
#include <string.h>

#define VETHER_MAX_RADIOS 4
#define VETHER_RX_FIFO    32

typedef struct vether_s vether_t;

typedef struct {
    vether_t* ether;
    uint8_t regs[0x20];
    uint8_t rx_addr_p0[5];
    uint8_t tx_addr[5];
    bool ce;
    uint8_t rx_fifo[VETHER_RX_FIFO][GHOST_FRAME_SIZE];
    uint8_t rx_head;
    uint8_t rx_tail;
    uint8_t rx_count;
} vradio_t;

struct vether_s {
    vradio_t* radios[VETHER_MAX_RADIOS];
    int count;
    uint32_t now_ms;
    uint32_t total_air_packets;
    uint8_t busy_ch_mask[128];
};

static void vradio_init(vradio_t* r, vether_t* ether) {
    memset(r, 0, sizeof(*r));
    r->ether = ether;
    r->regs[NRF24_REG_CONFIG]      = 0x08;
    r->regs[NRF24_REG_EN_AA]       = 0x3F;
    r->regs[NRF24_REG_EN_RXADDR]   = 0x03;
    r->regs[NRF24_REG_SETUP_AW]    = 0x03;
    r->regs[NRF24_REG_RF_CH]       = 0x02;
    r->regs[NRF24_REG_RF_SETUP]    = 0x0E;
    r->regs[NRF24_REG_STATUS]      = 0x0E;
    r->regs[NRF24_REG_FIFO_STATUS] = 0x11;
    if(ether->count < VETHER_MAX_RADIOS) {
        ether->radios[ether->count++] = r;
    }
}

static void vradio_update_fifo_status(vradio_t* r) {
    if(r->rx_count == 0) {
        r->regs[NRF24_REG_FIFO_STATUS] |= NRF24_FIFO_RX_EMPTY;
    } else {
        r->regs[NRF24_REG_FIFO_STATUS] &= (uint8_t)(~NRF24_FIFO_RX_EMPTY);
    }
}

static bool vradio_deliver(vradio_t* dst, const uint8_t data[GHOST_FRAME_SIZE]) {
    bool is_rx = (dst->regs[NRF24_REG_CONFIG] & (NRF24_CFG_PWR_UP | NRF24_CFG_PRIM_RX)) ==
                 (NRF24_CFG_PWR_UP | NRF24_CFG_PRIM_RX);
    if(!is_rx || !dst->ce) return false;
    if(dst->rx_count >= VETHER_RX_FIFO) return false;
    memcpy(dst->rx_fifo[dst->rx_tail], data, GHOST_FRAME_SIZE);
    dst->rx_tail = (uint8_t)((dst->rx_tail + 1u) % VETHER_RX_FIFO);
    dst->rx_count++;
    dst->regs[NRF24_REG_STATUS] |= NRF24_STATUS_RX_DR;
    vradio_update_fifo_status(dst);
    return true;
}

static void vradio_spi_xfer(void* ctx, const uint8_t* tx, uint8_t* rx, size_t len) {
    vradio_t* r = (vradio_t*)ctx;
    if(len == 0) return;

    uint8_t cmd = tx[0];
    rx[0] = r->regs[NRF24_REG_STATUS];

    if((cmd & 0xE0u) == NRF24_CMD_R_REGISTER) {
        uint8_t reg = cmd & 0x1Fu;
        if(reg == NRF24_REG_RX_ADDR_P0 && len >= 6) {
            memcpy(rx + 1, r->rx_addr_p0, 5);
        } else if(reg == NRF24_REG_TX_ADDR && len >= 6) {
            memcpy(rx + 1, r->tx_addr, 5);
        } else if(reg == NRF24_REG_RPD && len >= 2) {
            uint8_t ch = r->regs[NRF24_REG_RF_CH] & 0x7Fu;
            rx[1] = r->ether->busy_ch_mask[ch] ? 1u : 0u;
        } else if(len >= 2) {
            rx[1] = r->regs[reg];
        }
    } else if((cmd & 0xE0u) == NRF24_CMD_W_REGISTER) {
        uint8_t reg = cmd & 0x1Fu;
        if(reg == NRF24_REG_RX_ADDR_P0 && len >= 6) {
            memcpy(r->rx_addr_p0, tx + 1, 5);
        } else if(reg == NRF24_REG_TX_ADDR && len >= 6) {
            memcpy(r->tx_addr, tx + 1, 5);
        } else if(reg == NRF24_REG_STATUS && len >= 2) {
            r->regs[NRF24_REG_STATUS] &= (uint8_t)(~(tx[1] & 0x70u));
        } else if(len >= 2) {
            r->regs[reg] = tx[1];
        }
    } else if(cmd == NRF24_CMD_W_TX_PAYLOAD || cmd == NRF24_CMD_W_TX_PAYLOAD_NOACK) {
        bool want_ack = (cmd == NRF24_CMD_W_TX_PAYLOAD);
        bool acked = false;
        uint8_t ch = r->regs[NRF24_REG_RF_CH] & 0x7Fu;
        r->ether->total_air_packets++;
        for(int i = 0; i < r->ether->count; i++) {
            vradio_t* peer = r->ether->radios[i];
            if(peer == r) continue;
            if((peer->regs[NRF24_REG_RF_CH] & 0x7Fu) != ch) continue;
            if(memcmp(peer->rx_addr_p0, r->tx_addr, 5) != 0) continue;
            if(vradio_deliver(peer, tx + 1)) {
                acked = true;
            }
        }
        if(!want_ack || acked) {
            r->regs[NRF24_REG_STATUS] |= NRF24_STATUS_TX_DS;
        } else {
            r->regs[NRF24_REG_STATUS] |= NRF24_STATUS_MAX_RT;
        }
    } else if(cmd == NRF24_CMD_R_RX_PAYLOAD && len >= GHOST_FRAME_SIZE + 1) {
        if(r->rx_count > 0) {
            memcpy(rx + 1, r->rx_fifo[r->rx_head], GHOST_FRAME_SIZE);
            r->rx_head = (uint8_t)((r->rx_head + 1u) % VETHER_RX_FIFO);
            r->rx_count--;
            vradio_update_fifo_status(r);
        }
    } else if(cmd == NRF24_CMD_FLUSH_RX) {
        r->rx_head = r->rx_tail = r->rx_count = 0;
        vradio_update_fifo_status(r);
    } else if(cmd == NRF24_CMD_FLUSH_TX) {
        /* no-op in virtual radio */
    }
}

static void vradio_set_ce(void* ctx, bool high) {
    ((vradio_t*)ctx)->ce = high;
}

static void vradio_delay_us(void* ctx, uint32_t us) {
    vradio_t* r = (vradio_t*)ctx;
    if(us >= 1000u) r->ether->now_ms += (us / 1000u);
}

static uint32_t vradio_millis(void* ctx) {
    return ((vradio_t*)ctx)->ether->now_ms;
}

static ghost_nrf24_hal_t vradio_make_hal(vradio_t* r) {
    ghost_nrf24_hal_t h;
    h.spi_xfer = vradio_spi_xfer;
    h.set_ce   = vradio_set_ce;
    h.delay_us = vradio_delay_us;
    h.millis   = vradio_millis;
    h.ctx      = r;
    return h;
}

#endif /* VIRTUAL_RADIO_H */
