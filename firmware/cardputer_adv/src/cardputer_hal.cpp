#include "cardputer_hal.h"
#include <Arduino.h>
#include <SPI.h>

static SPIClass s_nrf_spi(HSPI);
static SPISettings s_nrf_settings(4000000, MSBFIRST, SPI_MODE0);

static int s_pin_csn = GHOST_NRF_CSN;
static int s_pin_ce  = GHOST_NRF_CE;
static int s_pin_cc_cs = -1;

/* Candidate free GPIOs on Cardputer ADV 14-pin EXT header (CS=5, BUSY=6, INT=4, RST=3, TX=13, RX=15) */
static const int k_ext_gpios[] = { 5, 6, 4, 3, 13, 15 };
static const int k_ext_count   = (int)(sizeof(k_ext_gpios) / sizeof(k_ext_gpios[0]));

int cardputer_hal_get_csn(void) { return s_pin_csn; }
int cardputer_hal_get_ce(void)  { return s_pin_ce; }
int cardputer_cc1101_get_cs(void) { return s_pin_cc_cs; }

static void cp_spi_xfer_pin(int csn_pin, const uint8_t* tx, uint8_t* rx, size_t len) {
    s_nrf_spi.beginTransaction(s_nrf_settings);
    digitalWrite(csn_pin, LOW);
    for(size_t i = 0; i < len; i++) {
        uint8_t b = s_nrf_spi.transfer(tx ? tx[i] : 0xFF);
        if(rx) rx[i] = b;
    }
    digitalWrite(csn_pin, HIGH);
    s_nrf_spi.endTransaction();
}

static void cp_spi_xfer(void* ctx, const uint8_t* tx, uint8_t* rx, size_t len) {
    (void)ctx;
    cp_spi_xfer_pin(s_pin_csn, tx, rx, len);
}

static void cp_set_ce(void* ctx, bool high) {
    (void)ctx;
    digitalWrite(s_pin_ce, high ? HIGH : LOW);
}

static void cp_delay_us(void* ctx, uint32_t us) {
    (void)ctx;
    delayMicroseconds(us);
}

static uint32_t cp_millis(void* ctx) {
    (void)ctx;
    return (uint32_t)millis();
}

static uint8_t probe_read_reg(int csn, uint8_t reg) {
    uint8_t tx[2] = { (uint8_t)(NRF24_CMD_R_REGISTER | (reg & 0x1Fu)), NRF24_CMD_NOP };
    uint8_t rx[2] = { 0, 0 };
    cp_spi_xfer_pin(csn, tx, rx, 2);
    return rx[1];
}

static void probe_write_reg(int csn, uint8_t reg, uint8_t val) {
    uint8_t tx[2] = { (uint8_t)(NRF24_CMD_W_REGISTER | (reg & 0x1Fu)), val };
    uint8_t rx[2] = { 0, 0 };
    cp_spi_xfer_pin(csn, tx, rx, 2);
}

static bool probe_csn(int csn) {
    uint8_t st = probe_read_reg(csn, NRF24_REG_STATUS);
    if(st == 0x00 || st == 0xFF) return false;

    uint8_t saved = probe_read_reg(csn, NRF24_REG_RF_CH);
    probe_write_reg(csn, NRF24_REG_RF_CH, 0x2A);
    bool r1 = (probe_read_reg(csn, NRF24_REG_RF_CH) == 0x2A);
    probe_write_reg(csn, NRF24_REG_RF_CH, 0x4C);
    bool r2 = (probe_read_reg(csn, NRF24_REG_RF_CH) == 0x4C);
    probe_write_reg(csn, NRF24_REG_RF_CH, saved);
    return r1 && r2;
}

static bool probe_ce(int csn, int ce) {
    /* Put nRF24 in Standby-I, min power (-18 dBm), no-ACK TX; only the true CE pin triggers TX_DS */
    digitalWrite(ce, LOW);
    probe_write_reg(csn, NRF24_REG_CONFIG, NRF24_CFG_EN_CRC | NRF24_CFG_PWR_UP);
    delayMicroseconds(2000);
    probe_write_reg(csn, NRF24_REG_EN_AA, 0x00);
    probe_write_reg(csn, NRF24_REG_RF_SETUP, 0x00); /* 1 Mbps, -18 dBm */
    probe_write_reg(csn, NRF24_REG_FEATURE, 0x01);
    probe_write_reg(csn, NRF24_REG_STATUS, NRF24_STATUS_TX_DS | NRF24_STATUS_MAX_RT);

    uint8_t flush = NRF24_CMD_FLUSH_TX;
    uint8_t dummy = 0;
    cp_spi_xfer_pin(csn, &flush, &dummy, 1);

    uint8_t tx[2] = { NRF24_CMD_W_TX_PAYLOAD_NOACK, 0x00 };
    uint8_t rx[2] = { 0, 0 };
    cp_spi_xfer_pin(csn, tx, rx, 2);

    digitalWrite(ce, HIGH);
    delayMicroseconds(25);
    digitalWrite(ce, LOW);

    delayMicroseconds(700);
    uint8_t st = probe_read_reg(csn, NRF24_REG_STATUS);
    bool fired = (st & NRF24_STATUS_TX_DS) != 0;
    probe_write_reg(csn, NRF24_REG_STATUS, NRF24_STATUS_TX_DS | NRF24_STATUS_MAX_RT);
    cp_spi_xfer_pin(csn, &flush, &dummy, 1);
    return fired;
}

bool cardputer_hal_autodetect(void) {
    /* Deselect all candidate CS pins + SD CS (GPIO 12) */
    pinMode(12, OUTPUT);
    digitalWrite(12, HIGH);
    for(int i = 0; i < k_ext_count; i++) {
        pinMode(k_ext_gpios[i], OUTPUT);
        digitalWrite(k_ext_gpios[i], HIGH);
    }

    int found_csn = -1;
    for(int i = 0; i < k_ext_count; i++) {
        if(probe_csn(k_ext_gpios[i])) {
            found_csn = k_ext_gpios[i];
            break;
        }
    }
    if(found_csn < 0) return false;
    s_pin_csn = found_csn;

    /* Set non-CSN EXT pins LOW and probe which one is wired to CE */
    for(int i = 0; i < k_ext_count; i++) {
        if(k_ext_gpios[i] != found_csn) {
            digitalWrite(k_ext_gpios[i], LOW);
        }
    }
    for(int i = 0; i < k_ext_count; i++) {
        int cand = k_ext_gpios[i];
        if(cand == found_csn) continue;
        if(probe_ce(found_csn, cand)) {
            s_pin_ce = cand;
            break;
        }
    }
    return true;
}

static void cc_spi_xfer(void* ctx, const uint8_t* tx, uint8_t* rx, size_t len) {
    (void)ctx;
    if(s_pin_cc_cs < 0) return;
    cp_spi_xfer_pin(s_pin_cc_cs, tx, rx, len);
}

bool cardputer_cc1101_autodetect(ghost_cc1101_hal_t* out_hal, bool nrf24_present) {
    s_pin_cc_cs = -1;
    out_hal->spi_xfer = cc_spi_xfer;
    out_hal->delay_us = cp_delay_us;
    out_hal->millis   = cp_millis;
    out_hal->ctx      = nullptr;

    /* Ensure SD CS (12) and active nRF24 CSN stay deselected */
    pinMode(12, OUTPUT);
    digitalWrite(12, HIGH);
    if(nrf24_present) {
        digitalWrite(s_pin_csn, HIGH);
    }

    for(int i = 0; i < k_ext_count; i++) {
        int cand = k_ext_gpios[i];
        if(nrf24_present && (cand == s_pin_csn || cand == s_pin_ce)) continue;
        pinMode(cand, OUTPUT);
        digitalWrite(cand, HIGH);
        s_pin_cc_cs = cand;

        ghost_cc1101_t probe_dev;
        ghost_cc1101_bind(&probe_dev, out_hal);
        if(ghost_cc1101_probe(&probe_dev)) {
            return true;
        }
    }
    s_pin_cc_cs = -1;
    return false;
}

void cardputer_hal_init(ghost_nrf24_hal_t* out_hal) {
    pinMode(12, OUTPUT);
    digitalWrite(12, HIGH);

    s_nrf_spi.begin(GHOST_NRF_SCK, GHOST_NRF_MISO, GHOST_NRF_MOSI, -1);
    cardputer_hal_autodetect();

    pinMode(s_pin_csn, OUTPUT);
    digitalWrite(s_pin_csn, HIGH);
    pinMode(s_pin_ce, OUTPUT);
    digitalWrite(s_pin_ce, LOW);

    out_hal->spi_xfer = cp_spi_xfer;
    out_hal->set_ce   = cp_set_ce;
    out_hal->delay_us = cp_delay_us;
    out_hal->millis   = cp_millis;
    out_hal->ctx      = nullptr;
}
