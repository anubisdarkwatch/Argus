#ifndef CARDPUTER_HAL_H
#define CARDPUTER_HAL_H

#include <ghost_nrf24.h>
#include <ghost_cc1101.h>
#include <stdint.h>
#include <stdbool.h>

#ifndef GHOST_NRF_SCK
#define GHOST_NRF_SCK  40
#endif
#ifndef GHOST_NRF_MISO
#define GHOST_NRF_MISO 39
#endif
#ifndef GHOST_NRF_MOSI
#define GHOST_NRF_MOSI 14
#endif
#ifndef GHOST_NRF_CSN
#define GHOST_NRF_CSN  5
#endif
#ifndef GHOST_NRF_CE
#define GHOST_NRF_CE   6
#endif

void cardputer_hal_init(ghost_nrf24_hal_t* out_hal);

/*
 * Auto-detects CSN (via RF_CH readback) and CE (via TX_DS trigger at -18 dBm)
 * across all Cardputer ADV 14-pin EXT GPIOs (5, 6, 4, 3, 13, 15).
 * Returns true if an nRF24L01+ was found on any EXT pin combination.
 */
bool cardputer_hal_autodetect(void);

int cardputer_hal_get_csn(void);
int cardputer_hal_get_ce(void);

/* Auto-detect an optional TI CC1101 Sub-GHz module sharing the EXT SPI bus */
bool cardputer_cc1101_autodetect(ghost_cc1101_hal_t* out_hal, bool nrf24_present);
int cardputer_cc1101_get_cs(void);

#endif /* CARDPUTER_HAL_H */
