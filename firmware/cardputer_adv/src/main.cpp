#include <M5Cardputer.h>
#include <Arduino.h>
#include <ghost_node.h>
#include <ghost_phantom.h>
#include "cardputer_hal.h"
#include "argus_splash.h"

#include <cmath>
#include <string>
#include <vector>

static const uint8_t k_node_id = 2;
static const char* k_callsign  = "CP-ADV";
static std::string s_room      = "night-owl-42";

enum SuiteMode {
    MODE_MENU = 0,
    MODE_PAGER,
    MODE_AIRBRIDGE,
    MODE_FAX,
    MODE_GEIGER,
    MODE_SYNTH,
    MODE_PHANTOM,
    MODE_SELFTEST,
    MODE_SUBGHZ,
};

struct CarouselItem {
    SuiteMode mode;
    const char* title;
    const char* subtitle;
    uint16_t accent;
};

static const CarouselItem k_carousel[] = {
    { MODE_PAGER,     "Pager",      "FHSS Chat & Voice",  TFT_CYAN    },
    { MODE_AIRBRIDGE, "AirBridge",  "Turret & AirMouse",  TFT_ORANGE  },
    { MODE_FAX,       "Pocket Fax", "128x64 Fax & Art",   TFT_MAGENTA },
    { MODE_GEIGER,    "RF Geiger",  "2.4G Radar & Fox",   TFT_GREEN   },
    { MODE_SYNTH,     "AirSynth",   "QWERTY Jam Synth",   TFT_YELLOW  },
    { MODE_PHANTOM,   "Phantom RF", "Bulbs & Drones",     0xF81F      },
    { MODE_SELFTEST,  "HW Test",    "5V nRF24 Probe",     0x7BEF      },
    { MODE_SUBGHZ,    "Sub-GHz",    "CC1101 315-915M",    0x07FF      },
};
static const int k_carousel_count = (int)(sizeof(k_carousel) / sizeof(k_carousel[0]));

struct ChatEntry {
    std::string text;
    uint16_t color;
};

static M5Canvas s_canvas(&M5Cardputer.Display);
static ghost_nrf24_hal_t s_hal;
static ghost_node_t s_node;
static bool s_radio_ok = false;
static SuiteMode s_mode = MODE_MENU;
static int s_menu_idx = 0;

/* 1. GhostPager + PTT Voice */
static std::vector<ChatEntry> s_log;
static std::string s_input;
static ghost_adpcm_state_t s_adpcm_enc;
static int16_t s_voice_rx_buf[256];
static size_t s_voice_rx_len = 0;

/* 2. AirBridge + IMU Air-Mouse */
static uint8_t s_ab_target = 1;
static bool s_imu_airmouse = false;
static uint32_t s_last_imu_ms = 0;
static std::string s_ab_last = "(ready)";

/* 3. Pocket Fax */
static uint8_t s_fax_fb[GHOST_FAX_BYTES];
static uint8_t s_fax_id = 0;
static uint16_t s_fax_rx_chunks = 0;
static std::string s_last_sp = "(none)";

/* 4. RF Geiger & Foxhunt */
static ghost_geiger_reading_t s_geiger;
static ghost_foxhunt_tracker_t s_fox;
static bool s_geiger_audio = true;
static bool s_fox_tx = false;
static uint32_t s_last_geiger_ms = 0;
static uint32_t s_last_fox_ms = 0;

/* 5. AirSynth */
static std::string s_synth_last = "Keys z..m / q..i / 1..4";
static bool s_synth_imu_cc = false;

/* 6. Phantom Radio */
static ghost_radio_snapshot_t s_phantom_snap;
static bool s_phantom_active = false;
static uint8_t s_phantom_sub = 0; /* 0=MiLight, 1=Bayang IMU Drone, 2=Sniffer */
static uint8_t s_milight_hue = 0;
static uint8_t s_milight_seq = 0;
static ghost_bayang_ctrl_t s_bayang = {};
static uint8_t s_bayang_hop = 0;
static bool s_bayang_armed = false;
static uint8_t s_sniffer_ch = 40;
static uint8_t s_sniffer_last[12] = {};
static uint32_t s_sniffer_hits = 0;

/* 7. Self-Test */
static ghost_hw_selftest_t s_selftest;
static uint8_t s_hop_rpd[GHOST_HOP_COUNT] = {};

/* 8. Optional CC1101 Sub-GHz Add-On */
static ghost_cc1101_hal_t s_cc_hal;
static ghost_cc1101_t s_cc;
static bool s_cc_ok = false;
static ghost_subghz_band_t s_sub_band = GHOST_SUB_433;
static ghost_subghz_scan_t s_sub_scan = {};
static uint32_t s_last_sub_ms = 0;
static std::string s_sub_status = "Ready";

static uint32_t s_last_redraw_ms = 0;
static bool s_dirty = true;

static void push_log(const std::string& line, uint16_t color = TFT_WHITE) {
    s_log.push_back({line, color});
    if(s_log.size() > 24) s_log.erase(s_log.begin());
    s_dirty = true;
}

static void leave_mode() {
    if(s_mode == MODE_PHANTOM && s_phantom_active) {
        ghost_phantom_restore(&s_node.radio, &s_phantom_snap);
        s_phantom_active = false;
    }
    s_imu_airmouse = false;
    s_bayang_armed = false;
    s_fox_tx = false;
}

static void enter_mode(SuiteMode m) {
    leave_mode();
    s_mode = m;
    if(m == MODE_GEIGER) {
        ghost_foxhunt_init(&s_fox, GHOST_ADDR_BROADCAST);
    } else if(m == MODE_PHANTOM && s_radio_ok) {
        ghost_phantom_save(&s_node.radio, &s_phantom_snap);
        s_phantom_active = true;
        s_bayang = {};
        s_bayang.tx_id[0] = 0x22; s_bayang.tx_id[1] = 0x44;
        s_bayang.tx_id[2] = 0x66; s_bayang.tx_id[3] = 0x88;
        s_bayang.yaw = 512; s_bayang.pitch = 512; s_bayang.roll = 512;
        if(s_phantom_sub == 2) {
            ghost_phantom_sniffer_enter(&s_node.radio, s_sniffer_ch, GHOST_RATE_1MBPS, false);
        }
    } else if(m == MODE_SUBGHZ) {
        if(!s_cc_ok && cardputer_cc1101_autodetect(&s_cc_hal, s_radio_ok)) {
            ghost_cc1101_bind(&s_cc, &s_cc_hal);
            uint16_t sw = (uint16_t)(((uint16_t)s_node.room.rf_addr[0] << 8) | s_node.room.rf_addr[1]);
            s_cc_ok = ghost_cc1101_init(&s_cc, s_sub_band, sw);
        }
        s_last_sub_ms = 0;
    } else if(m == MODE_SELFTEST) {
        cardputer_hal_autodetect();
        bool ok = ghost_nrf24_self_test(&s_node.radio, &s_selftest);
        if(ok) {
            ghost_nrf24_scan_channels(&s_node.radio, s_node.room.hop_table, GHOST_HOP_COUNT, 8, s_hop_rpd);
            if(!s_radio_ok) {
                s_radio_ok = ghost_nrf24_init(
                    &s_node.radio, s_node.room.rf_addr, s_node.room.hop_table[0], GHOST_RATE_1MBPS, GHOST_PWR_HIGH);
            }
        } else {
            memset(s_hop_rpd, 0, sizeof(s_hop_rpd));
        }
    }
    s_dirty = true;
}

/* ==================== libghost Callbacks ==================== */

static void on_chat_cb(void* user, uint8_t src_id, uint8_t dst_id, uint32_t seq, uint8_t flags, const char* text, size_t len) {
    (void)user; (void)dst_id; (void)seq; (void)flags; (void)len;
    char buf[256];
    snprintf(buf, sizeof(buf), "#%u: %s", src_id, text);
    push_log(buf, TFT_GREEN);
    M5Cardputer.Speaker.tone(1760, 40);
}

static void on_beacon_cb(void* user, uint8_t src_id, const ghost_beacon_t* b) {
    (void)user;
    ghost_foxhunt_record(&s_fox, src_id, b->tx_power, (uint32_t)millis());
    char buf[96];
    snprintf(buf, sizeof(buf), "* %s (#%u) P%u", b->callsign, src_id, b->tx_power);
    push_log(buf, TFT_MAGENTA);
}

static void on_ab_resp_cb(void* user, uint8_t src_id, const ghost_airbridge_resp_t* r) {
    (void)user;
    char detail[16] = {0};
    if(r->detail_len > 0) memcpy(detail, r->detail, r->detail_len);
    char buf[96];
    snprintf(buf, sizeof(buf), "#%u st=%u %s", src_id, r->status, detail);
    s_ab_last = buf;
    push_log(std::string("AB<") + buf, TFT_YELLOW);
    M5Cardputer.Speaker.tone(1320, 50);
    s_dirty = true;
}

static void on_ab_cmd_cb(void* user, uint8_t src_id, uint32_t seq, const ghost_airbridge_cmd_t* cmd) {
    (void)user;
    ghost_airbridge_resp_t resp = {};
    resp.cmd_seq = seq;
    if(cmd->subsys == GHOST_AB_ALERT) {
        M5Cardputer.Speaker.tone(2093, 120);
        resp.status = GHOST_AB_OK;
        memcpy(resp.detail, "ADV-BEEP", 8);
        resp.detail_len = 8;
        push_log("AB: Remote ALERT!", TFT_ORANGE);
    } else if(cmd->subsys == GHOST_AB_SYS_INFO) {
        int batt = M5.Power.getBatteryLevel();
        resp.status = GHOST_AB_OK;
        int n = snprintf((char*)resp.detail, sizeof(resp.detail), "BAT:%d%%", batt);
        resp.detail_len = (n > 0 && n <= 13) ? (uint8_t)n : 0;
    } else {
        resp.status = GHOST_AB_ERR_UNSUP;
    }
    ghost_node_send_airbridge_resp(&s_node, src_id, &resp);
}

static void on_voice_cb(void* user, uint8_t src_id, const int16_t pcm[GHOST_ADPCM_SAMPLES_PER_FRAME]) {
    (void)user; (void)src_id;
    if(s_voice_rx_len + GHOST_ADPCM_SAMPLES_PER_FRAME <= 256) {
        memcpy(s_voice_rx_buf + s_voice_rx_len, pcm, GHOST_ADPCM_SAMPLES_PER_FRAME * sizeof(int16_t));
        s_voice_rx_len += GHOST_ADPCM_SAMPLES_PER_FRAME;
    }
    if(s_voice_rx_len >= 256) {
        M5Cardputer.Speaker.playRaw(s_voice_rx_buf, s_voice_rx_len, 8000, false, 1, 0);
        s_voice_rx_len = 0;
    }
}

static void on_fax_chunk_cb(void* user, uint8_t src_id, const ghost_fax_chunk_t* c) {
    (void)user; (void)src_id;
    if(c->chunk_idx < GHOST_FAX_TOTAL_CHUNKS) {
        memcpy(s_fax_fb + (size_t)c->chunk_idx * GHOST_FAX_CHUNK_DATA, c->data, GHOST_FAX_CHUNK_DATA);
        s_fax_rx_chunks++;
        if(c->flags & 2u) {
            M5Cardputer.Speaker.tone(1568, 60);
            push_log("PocketFax RX complete!", TFT_CYAN);
        }
        s_dirty = true;
    }
}

static void on_synth_cb(void* user, uint8_t src_id, const ghost_synth_event_t* ev) {
    (void)user;
    char buf[48];
    if(ev->op == GHOST_SYNTH_NOTE_ON) {
        uint16_t hz = ghost_midi_to_hz(ev->note);
        snprintf(buf, sizeof(buf), "#%u Note %u (%uHz)", src_id, ev->note, hz);
        s_synth_last = buf;
        if(s_mode == MODE_SYNTH) M5Cardputer.Speaker.tone(hz, ev->dur_ms ? ev->dur_ms : 70);
    } else if(ev->op == GHOST_SYNTH_DRUM_HIT) {
        static const uint16_t dhz[4] = { 90, 240, 1800, 620 };
        static const char* dnm[4] = { "KICK", "SNARE", "HAT", "CLAP" };
        uint8_t d = ev->note & 3u;
        snprintf(buf, sizeof(buf), "#%u Drum %s", src_id, dnm[d]);
        s_synth_last = buf;
        if(s_mode == MODE_SYNTH) M5Cardputer.Speaker.tone(dhz[d], 35);
    }
    s_dirty = true;
}

static void on_streetpass_cb(void* user, uint8_t src_id, const ghost_streetpass_t* sp) {
    (void)user;
    char buf[48];
    snprintf(buf, sizeof(buf), "%s [%s] #%u", sp->callsign, sp->tag, src_id);
    s_last_sp = buf;
    push_log(std::string("Badge: ") + buf, TFT_MAGENTA);
}

/* ==================== Carousel Vector Icons ==================== */

static void draw_carousel_icon(M5Canvas& d, SuiteMode mode, int cx, int cy, uint16_t col) {
    switch(mode) {
        case MODE_PAGER: /* Speech bubble + RF wave */
            d.drawRoundRect(cx - 16, cy - 11, 32, 20, 4, col);
            d.fillTriangle(cx - 8, cy + 9, cx - 2, cy + 9, cx - 10, cy + 16, col);
            d.fillCircle(cx - 7, cy - 1, 2, col);
            d.fillCircle(cx,     cy - 1, 2, col);
            d.fillCircle(cx + 7, cy - 1, 2, col);
            break;
        case MODE_AIRBRIDGE: /* Crosshair turret */
            d.drawCircle(cx, cy, 13, col);
            d.drawCircle(cx, cy, 6, col);
            d.drawFastHLine(cx - 18, cy, 36, col);
            d.drawFastVLine(cx, cy - 18, 36, col);
            break;
        case MODE_FAX: /* Mini ghost badge */
            d.fillCircle(cx, cy - 4, 11, col);
            d.fillRect(cx - 11, cy - 4, 23, 14, col);
            d.fillCircle(cx - 4, cy - 5, 2, TFT_BLACK);
            d.fillCircle(cx + 4, cy - 5, 2, TFT_BLACK);
            d.fillTriangle(cx - 7, cy + 10, cx - 3, cy + 10, cx - 5, cy + 6, TFT_BLACK);
            d.fillTriangle(cx + 3, cy + 10, cx + 7, cy + 10, cx + 5, cy + 6, TFT_BLACK);
            break;
        case MODE_GEIGER: /* Radar arcs + center dot */
            d.fillCircle(cx, cy + 6, 3, col);
            d.drawArc(cx, cy + 6, 9,  8,  210, 330, col);
            d.drawArc(cx, cy + 6, 15, 14, 210, 330, col);
            d.drawArc(cx, cy + 6, 21, 20, 215, 325, col);
            break;
        case MODE_SYNTH: /* Piano keys */
            d.drawRect(cx - 16, cy - 11, 32, 22, col);
            d.drawFastVLine(cx - 6, cy - 11, 22, col);
            d.drawFastVLine(cx + 5, cy - 11, 22, col);
            d.fillRect(cx - 10, cy - 11, 6, 12, col);
            d.fillRect(cx + 1,  cy - 11, 6, 12, col);
            break;
        case MODE_PHANTOM: /* Quad-rotor drone */
            d.drawLine(cx - 12, cy - 10, cx + 12, cy + 10, col);
            d.drawLine(cx + 12, cy - 10, cx - 12, cy + 10, col);
            d.drawCircle(cx - 12, cy - 10, 5, col);
            d.drawCircle(cx + 12, cy - 10, 5, col);
            d.drawCircle(cx - 12, cy + 10, 5, col);
            d.drawCircle(cx + 12, cy + 10, 5, col);
            d.fillRect(cx - 4, cy - 4, 9, 9, col);
            break;
        case MODE_SUBGHZ: /* Radio tower + Sub-GHz waves */
            d.drawLine(cx, cy - 15, cx, cy + 15, col);
            d.drawLine(cx - 10, cy + 15, cx, cy - 2, col);
            d.drawLine(cx + 10, cy + 15, cx, cy - 2, col);
            d.fillCircle(cx, cy - 15, 3, col);
            d.drawArc(cx, cy - 15, 9,  8,  150, 210, col);
            d.drawArc(cx, cy - 15, 9,  8,  330, 390, col);
            d.drawArc(cx, cy - 15, 16, 15, 150, 210, col);
            d.drawArc(cx, cy - 15, 16, 15, 330, 390, col);
            break;
        default: /* Microchip / self-test */
            d.drawRect(cx - 11, cy - 11, 22, 22, col);
            for(int i = -6; i <= 6; i += 6) {
                d.drawFastHLine(cx - 16, cy + i, 5, col);
                d.drawFastHLine(cx + 11, cy + i, 5, col);
                d.drawFastVLine(cx + i, cy - 16, 5, col);
                d.drawFastVLine(cx + i, cy + 11, 5, col);
            }
            d.drawLine(cx - 5, cy, cx - 1, cy + 4, col);
            d.drawLine(cx - 1, cy + 4, cx + 6, cy - 4, col);
            break;
    }
}

/* ==================== UI Drawing (240x135 Double-Buffered) ==================== */

static void play_argus_splash() {
    /* Nano Banana Argus Eye RGB565 splash with vertical reveal + chime (~2.0s, skip on keypress) */
    static const uint16_t chime_hz[3] = { 523, 659, 1047 };
    auto& d = s_canvas;

    for(int f = 0; f < 30; f++) {
        M5Cardputer.update();
        if(f > 5 && M5Cardputer.Keyboard.isPressed()) break;

        if(f == 2)  M5Cardputer.Speaker.tone(chime_hz[0], 55);
        if(f == 7)  M5Cardputer.Speaker.tone(chime_hz[1], 55);
        if(f == 12) M5Cardputer.Speaker.tone(chime_hz[2], 95);

        d.fillScreen(0x0000);

        /* Smooth vertical iris-reveal clip on the first 10 frames, then full crisp image */
        int reveal_h = (f < 10) ? ((f + 1) * 14) : ARGUS_SPLASH_H;
        if(reveal_h > ARGUS_SPLASH_H) reveal_h = ARGUS_SPLASH_H;
        int cy_top = (ARGUS_SPLASH_H - reveal_h) / 2;
        d.setClipRect(0, cy_top, ARGUS_SPLASH_W, reveal_h);
        d.pushImage(0, 0, ARGUS_SPLASH_W, ARGUS_SPLASH_H, (const lgfx::rgb565_t*)k_argus_splash_240x135);
        d.clearClipRect();

        /* Subtle tactical corner reticles */
        d.drawFastHLine(6, 6, 12, TFT_CYAN);     d.drawFastVLine(6, 6, 12, TFT_CYAN);
        d.drawFastHLine(222, 6, 12, TFT_CYAN);   d.drawFastVLine(233, 6, 12, TFT_CYAN);
        d.drawFastHLine(6, 128, 12, TFT_CYAN);   d.drawFastVLine(6, 117, 12, TFT_CYAN);
        d.drawFastHLine(222, 128, 12, TFT_CYAN); d.drawFastVLine(233, 117, 12, TFT_CYAN);

        /* Crisp ARGUS typography in lower obsidian band */
        if(f >= 6) {
            d.setTextDatum(top_center);
            d.setFont(&fonts::FreeSansBold12pt7b);
            d.setTextColor(TFT_WHITE);
            d.drawString("A R G U S", 120, 96);

            d.setFont(&fonts::Font0);
            d.setTextColor(TFT_CYAN);
            d.drawString("2.4 GHz RF MULTI-TOOL", 120, 120);
            d.setTextDatum(top_left);
        }

        d.pushSprite(0, 0);
        delay(60);
    }
}

static void draw_topbar(M5Canvas& d, const char* mode_label, const char* right_hint) {
    d.fillRect(0, 0, 240, 20, 0x4010);
    d.setFont(&fonts::Font2);
    d.setTextSize(1);
    d.setTextColor(TFT_WHITE, 0x4010);
    d.setCursor(5, 2);
    d.printf("%s CH:%02u %s", mode_label, ghost_node_current_channel(&s_node), s_radio_ok ? "RF" : "NO-RF");
    d.setTextColor(TFT_CYAN, 0x4010);
    d.setTextDatum(top_right);
    d.drawString(right_hint, 236, 2);
    d.setTextDatum(top_left);
}

static void draw_ui() {
    auto& d = s_canvas;
    d.fillScreen(TFT_BLACK);
    d.setTextWrap(false);

    switch(s_mode) {
        case MODE_MENU: {
            const auto& item = k_carousel[s_menu_idx];
            char idx_str[12];
            snprintf(idx_str, sizeof(idx_str), "%d/%d", s_menu_idx + 1, k_carousel_count);
            draw_topbar(d, "ARGUS", idx_str);

            /* Left & Right peek arrows */
            d.fillTriangle(4, 67, 14, 58, 14, 76, item.accent);
            d.fillTriangle(236, 67, 226, 58, 226, 76, item.accent);

            /* Center Hero Card (x=20..220, w=200, h=86) */
            d.fillRoundRect(20, 25, 200, 86, 10, 0x1082);
            d.drawRoundRect(20, 25, 200, 86, 10, item.accent);
            d.drawRoundRect(21, 26, 198, 84, 9,  item.accent);

            /* Icon on left of card (cx=46, cy=58) */
            draw_carousel_icon(d, item.mode, 46, 58, item.accent);

            /* Strictly clipped right text column (x=72..214 -> 142px wide, zero overflow!) */
            d.setClipRect(72, 28, 142, 62);
            d.setFont(&fonts::FreeSansBold12pt7b);
            if(d.textWidth(item.title) > 138) {
                d.setFont(&fonts::FreeSansBold9pt7b);
            }
            d.setTextColor(TFT_WHITE, 0x1082);
            d.setCursor(74, 37);
            d.print(item.title);

            d.setFont(&fonts::Font2);
            if(d.textWidth(item.subtitle) > 138) {
                d.setFont(&fonts::Font0);
            }
            d.setTextColor(item.accent, 0x1082);
            d.setCursor(74, 66);
            d.print(item.subtitle);
            d.clearClipRect();

            /* Clean centered card footer inside card bounds */
            d.drawFastHLine(30, 88, 180, 0x3186);
            d.setFont(&fonts::Font0);
            d.setTextColor(TFT_LIGHTGREY, 0x1082);
            d.setTextDatum(top_center);
            char foot[40];
            snprintf(foot, sizeof(foot), "%.12s | [Enter] Open", s_room.c_str());
            d.drawString(foot, 120, 95);
            d.setTextDatum(top_left);

            /* Bottom pagination dots */
            int dots_w = (k_carousel_count - 1) * 16;
            int start_x = 120 - dots_w / 2;
            for(int i = 0; i < k_carousel_count; i++) {
                int x = start_x + i * 16;
                if(i == s_menu_idx) {
                    d.fillCircle(x, 123, 4, item.accent);
                } else {
                    d.drawCircle(x, 123, 3, 0x5AEB);
                }
            }
            break;
        }

        case MODE_PAGER: {
            draw_topbar(d, "PAGER", "[`]Menu");
            d.setFont(&fonts::Font2);
            int max_lines = 5;
            int start = (int)s_log.size() > max_lines ? ((int)s_log.size() - max_lines) : 0;
            int y = 23;
            for(int i = start; i < (int)s_log.size(); i++) {
                d.setCursor(4, y);
                d.setTextColor(s_log[i].color, TFT_BLACK);
                d.printf("%.27s", s_log[i].text.c_str());
                y += 17;
            }
            d.drawFastHLine(0, 111, 240, 0x4010);
            d.setCursor(4, 115);
            d.setTextColor(TFT_CYAN, TFT_BLACK); d.print("> ");
            d.setTextColor(TFT_WHITE, TFT_BLACK);
            const char* disp = s_input.c_str();
            if(s_input.size() > 23) disp += (s_input.size() - 23);
            d.printf("%s_", disp);
            break;
        }

        case MODE_AIRBRIDGE:
            draw_topbar(d, "AIRBR", "[`]Menu");
            d.setFont(&fonts::Font2);
            d.setTextColor(TFT_WHITE, TFT_BLACK);
            d.setCursor(6, 24); d.printf("Target: Flipper #%u", s_ab_target);
            d.setTextColor(TFT_CYAN, TFT_BLACK);
            d.setCursor(6, 44); d.print("[a]Alert  [s]Sys  [i]IR");
            d.setCursor(6, 62); d.print("[g]GPIO   [t]HID Type");
            d.setTextColor(s_imu_airmouse ? TFT_GREEN : TFT_YELLOW, TFT_BLACK);
            d.setCursor(6, 82); d.printf("[m]IMU Mouse: %s", s_imu_airmouse ? "LIVE!" : "OFF");
            d.setTextColor(TFT_YELLOW, TFT_BLACK);
            d.setCursor(6, 108); d.printf("Resp: %.20s", s_ab_last.c_str());
            break;

        case MODE_FAX:
            draw_topbar(d, "FAX", "[`]Menu");
            d.drawRect(55, 22, 130, 66, TFT_MAGENTA);
            for(uint8_t y = 0; y < GHOST_FAX_HEIGHT; y++) {
                for(uint8_t x = 0; x < GHOST_FAX_WIDTH; x++) {
                    if(ghost_fax_get_pixel(s_fax_fb, x, y)) {
                        d.drawPixel(56 + x, 23 + y, TFT_CYAN);
                    }
                }
            }
            d.setFont(&fonts::Font2);
            d.setTextColor(TFT_YELLOW, TFT_BLACK);
            d.setCursor(6, 94); d.printf("RX:%u  %.16s", s_fax_rx_chunks, s_last_sp.c_str());
            d.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
            d.setCursor(6, 114); d.print("[s]Send  [g]Stamp  [c]Clr");
            break;

        case MODE_GEIGER: {
            draw_topbar(d, s_fox_tx ? "FOX-TX" : "GEIGER", "[`]Menu");
            uint8_t fox_pct = ghost_foxhunt_score(&s_fox, (uint32_t)millis());
            d.setFont(&fonts::Font2);
            d.setTextColor(TFT_WHITE, TFT_BLACK);
            d.setCursor(6, 23);
            d.printf("RF:%u%% Pk:%02uM Fox:%u%%", s_geiger.energy_pct, s_geiger.peak_channel, fox_pct);
            for(int i = 0; i < 16; i++) {
                int x = 8 + i * 14;
                int h = (int)s_geiger.band_bins[i] * 10 + 3;
                if(h > 50) h = 50;
                uint16_t col = (s_geiger.band_bins[i] >= 4) ? TFT_RED : ((s_geiger.band_bins[i] >= 2) ? TFT_YELLOW : TFT_GREEN);
                d.fillRect(x, 94 - h, 10, h, col);
            }
            d.drawRect(8, 100, 224, 10, TFT_WHITE);
            d.fillRect(9, 101, (int)((222u * fox_pct) / 100u), 8, TFT_MAGENTA);
            d.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
            d.setCursor(6, 115); d.printf("[m]Snd:%s  [f]Fox:%s", s_geiger_audio ? "ON" : "OFF", s_fox_tx ? "TX" : "RX");
            break;
        }

        case MODE_SYNTH:
            draw_topbar(d, "SYNTH", "[`]Menu");
            d.setFont(&fonts::Font2);
            d.setTextColor(TFT_CYAN, TFT_BLACK);
            d.setCursor(6, 26); d.print("z..m: C4-C5 | q..i: C5-C6");
            d.setCursor(6, 46); d.print("Drums: [1]K [2]S [3]H [4]C");
            d.setTextColor(s_synth_imu_cc ? TFT_GREEN : TFT_YELLOW, TFT_BLACK);
            d.setCursor(6, 68); d.printf("[t] IMU Tilt CC: %s", s_synth_imu_cc ? "ON" : "OFF");
            d.setTextColor(TFT_WHITE, TFT_BLACK);
            d.setCursor(6, 98); d.printf("%.26s", s_synth_last.c_str());
            break;

        case MODE_PHANTOM:
            draw_topbar(d, "PHANTOM", "[`]Menu");
            d.setFont(&fonts::Font2);
            d.setTextColor(TFT_YELLOW, TFT_BLACK);
            d.setCursor(6, 24); d.print("[1]Bulb [2]Drone [3]Sniff");
            d.setTextColor(TFT_WHITE, TFT_BLACK);
            if(s_phantom_sub == 0) {
                d.setCursor(6, 50); d.printf("MiLight Hue: %u", s_milight_hue);
                d.setCursor(6, 76); d.print("[o]ON [f]OFF [h]Hue [d]Dsc");
            } else if(s_phantom_sub == 1) {
                d.setCursor(6, 48); d.printf("Bayang IMU (%s)", s_bayang_armed ? "ARMED" : "SAFE");
                d.setCursor(6, 68); d.printf("T:%u P:%u R:%u", s_bayang.throttle, s_bayang.pitch, s_bayang.roll);
                d.setCursor(6, 94); d.print("[b]Bind [w/s]Thr [Spc]Arm");
            } else {
                d.setCursor(6, 48); d.printf("Sniff CH:%02u Hits:%lu", s_sniffer_ch, (unsigned long)s_sniffer_hits);
                d.setFont(&fonts::Font0);
                d.setCursor(6, 76);
                d.printf("%02X %02X %02X %02X %02X %02X %02X %02X",
                    s_sniffer_last[0], s_sniffer_last[1], s_sniffer_last[2], s_sniffer_last[3],
                    s_sniffer_last[4], s_sniffer_last[5], s_sniffer_last[6], s_sniffer_last[7]);
                d.setFont(&fonts::Font2);
                d.setCursor(6, 102); d.print("[- / +] Tune Channel");
            }
            break;

        case MODE_SUBGHZ:
            draw_topbar(d, "SUB-GHZ", "[`]Menu");
            d.setFont(&fonts::Font2);
            if(!s_cc_ok) {
                d.setTextColor(TFT_YELLOW, TFT_BLACK);
                d.setCursor(6, 28); d.print("CC1101: Not Detected");
                d.setTextColor(TFT_WHITE, TFT_BLACK);
                d.setCursor(6, 52); d.print("Add CC1101 on EXT SPI");
                d.setCursor(6, 72); d.print("+ any free CS GPIO.");
                d.setTextColor(TFT_CYAN, TFT_BLACK);
                d.setCursor(6, 106); d.print("[Enter] Re-probe Bus");
            } else {
                d.setTextColor(TFT_GREEN, TFT_BLACK);
                d.setCursor(6, 23);
                d.printf("%s CS:G%d Pk:%ddBm",
                    ghost_cc1101_band_name(s_sub_band),
                    cardputer_cc1101_get_cs(),
                    (int)s_sub_scan.peak_dbm);
                for(int i = 0; i < 16; i++) {
                    int x = 8 + i * 14;
                    int norm = (int)s_sub_scan.bin_dbm[i] + 115;
                    if(norm < 2) norm = 2;
                    int h = (norm * 54) / 90;
                    if(h > 54) h = 54;
                    uint16_t col = (s_sub_scan.bin_dbm[i] > -55) ? TFT_RED : ((s_sub_scan.bin_dbm[i] > -80) ? TFT_YELLOW : TFT_CYAN);
                    d.fillRect(x, 102 - h, 10, h, col);
                }
                d.setFont(&fonts::Font0);
                d.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
                d.setCursor(6, 108); d.printf("Peak:%.2fMHz  %.14s", (double)s_sub_scan.peak_hz / 1e6, s_sub_status.c_str());
                d.setCursor(6, 121); d.print("[b]Band  [p]Beacon TX  [`]Menu");
            }
            break;

        case MODE_SELFTEST:
            draw_topbar(d, "HW-TEST", "[`]Menu");
            d.setFont(&fonts::Font2);
            d.setTextColor(s_selftest.spi_alive ? TFT_GREEN : TFT_RED, TFT_BLACK);
            d.setCursor(6, 24);
            d.printf("SPI:%s ST:0x%02X REG:%s",
                s_selftest.spi_alive ? "OK" : "NO", s_selftest.status_byte,
                (s_selftest.reg_rw_ok && s_selftest.addr_rw_ok) ? "OK" : "ERR");
            d.setTextColor(TFT_WHITE, TFT_BLACK);
            d.setCursor(6, 44);
            d.printf("PWR:%s CSN:G%d CE:G%d",
                s_selftest.pwr_up_ok ? "OK" : "ERR",
                cardputer_hal_get_csn(), cardputer_hal_get_ce());
            for(int i = 0; i < GHOST_HOP_COUNT; i++) {
                int x = 8 + i * 14;
                int h = (int)s_hop_rpd[i] * 5 + 3;
                if(h > 42) h = 42;
                uint16_t col = (s_hop_rpd[i] >= 5) ? TFT_RED : ((s_hop_rpd[i] >= 2) ? TFT_YELLOW : TFT_GREEN);
                d.fillRect(x, 112 - h, 10, h, col);
            }
            d.setFont(&fonts::Font0);
            d.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
            d.setCursor(6, 120); d.print("[Enter] Re-scan     [`] Home Carousel");
            break;
    }

    d.pushSprite(0, 0);
}

/* ==================== Pager Slash Commands ==================== */

static void handle_pager_line(const std::string& line) {
    if(line.empty()) return;
    if(line == "/help") {
        push_log("/ping /sync /ptt /room <p>", TFT_YELLOW);
        push_log("/ab alert|sys|ir|gpio", TFT_YELLOW);
        return;
    }
    if(line == "/ping" && s_radio_ok) {
        ghost_node_send_beacon(&s_node, GHOST_PWR_HIGH);
        push_log("> Beacon TX", TFT_CYAN);
        return;
    }
    if(line == "/sync" && s_radio_ok) {
        ghost_deaddrop_pkt_t dd = { GHOST_DD_SYNC_REQ, 0, 0 };
        ghost_node_send_deaddrop(&s_node, GHOST_ADDR_BROADCAST, &dd);
        push_log("> DeadDrop SyncReq", TFT_CYAN);
        return;
    }
    if(line == "/ptt" && s_radio_ok) {
        int16_t pcm[GHOST_ADPCM_SAMPLES_PER_FRAME];
        for(int f = 0; f < 8; f++) {
            for(size_t i = 0; i < GHOST_ADPCM_SAMPLES_PER_FRAME; i++) {
                float t = (float)(f * 32 + i) / 8000.0f;
                pcm[i] = (int16_t)(12000.0f * sinf(2.0f * 3.14159f * 880.0f * t));
            }
            ghost_node_send_voice_frame(&s_node, GHOST_ADDR_BROADCAST, &s_adpcm_enc, pcm);
        }
        push_log("> PTT Voice ADPCM TX", TFT_CYAN);
        return;
    }
    if(line.rfind("/room ", 0) == 0 && line.size() > 6) {
        s_room = line.substr(6);
        ghost_node_set_room(&s_node, s_room.c_str());
        push_log("Room -> " + s_room, TFT_YELLOW);
        return;
    }
    if(line.rfind("/ab ", 0) == 0 && s_radio_ok) {
        ghost_airbridge_cmd_t cmd = {};
        if(line.rfind("/ab alert", 0) == 0) { cmd.subsys = GHOST_AB_ALERT; cmd.action_id = 1; }
        else if(line.rfind("/ab sys", 0) == 0) { cmd.subsys = GHOST_AB_SYS_INFO; }
        else if(line.rfind("/ab ir", 0) == 0) { cmd.subsys = GHOST_AB_IR_TX; cmd.arg_len = 4; cmd.args[0] = 0x04; cmd.args[2] = 0x08; }
        else if(line.rfind("/ab gpio", 0) == 0) { cmd.subsys = GHOST_AB_GPIO_SET; cmd.arg_len = 1; cmd.args[0] = 1; }
        else { push_log("Unknown /ab", TFT_RED); return; }
        bool ok = ghost_node_send_airbridge_cmd(&s_node, s_ab_target, &cmd);
        push_log(ok ? "> AB TX ACK" : "> AB TX (NO-ACK)", ok ? TFT_CYAN : TFT_ORANGE);
        return;
    }
    if(!s_radio_ok) { push_log("No nRF24 -> [`] HW Test", TFT_RED); return; }
    ghost_node_send_chat(&s_node, GHOST_ADDR_BROADCAST, line.c_str(), GHOST_FLAG_NONE);
    push_log("> " + line, TFT_CYAN);
}

static void handle_synth_key(char c) {
    static const char* low_row  = "zxcvbnm,";
    static const char* high_row = "qwertyui";
    static const uint8_t scale[8] = { 0, 2, 4, 5, 7, 9, 11, 12 };
    ghost_synth_event_t ev = {};

    if(c >= '1' && c <= '4') {
        ev.op = GHOST_SYNTH_DRUM_HIT;
        ev.note = (uint8_t)(c - '1');
        static const uint16_t dhz[4] = { 90, 240, 1800, 620 };
        M5Cardputer.Speaker.tone(dhz[ev.note], 35);
    } else if(c == 't') {
        s_synth_imu_cc = !s_synth_imu_cc;
        s_dirty = true;
        return;
    } else {
        const char* p = strchr(low_row, c);
        if(p) {
            ev.op = GHOST_SYNTH_NOTE_ON;
            ev.note = (uint8_t)(60 + scale[p - low_row]);
        } else if((p = strchr(high_row, c)) != nullptr) {
            ev.op = GHOST_SYNTH_NOTE_ON;
            ev.note = (uint8_t)(72 + scale[p - high_row]);
        } else {
            return;
        }
        ev.velocity = 110;
        ev.dur_ms = 90;
        M5Cardputer.Speaker.tone(ghost_midi_to_hz(ev.note), 70);
    }
    if(s_radio_ok) ghost_node_send_synth(&s_node, &ev);
    s_dirty = true;
}

void setup() {
    auto cfg = M5.config();
    M5Cardputer.begin(cfg, true);
    M5Cardputer.Display.setRotation(0); /* M5GFX 0.3.1 Cardputer-ADV native landscape (240x135) */
    M5Cardputer.Display.setTextWrap(false);
    M5Cardputer.Speaker.setVolume(96);

    s_canvas.setColorDepth(16);
    s_canvas.createSprite(240, 135);
    play_argus_splash();

    ghost_adpcm_init(&s_adpcm_enc);
    ghost_fax_draw_ghost_stamp(s_fax_fb);
    cardputer_hal_init(&s_hal);

    ghost_node_callbacks_t cbs = {
        on_chat_cb, on_beacon_cb, nullptr, on_ab_cmd_cb, on_ab_resp_cb,
        on_voice_cb, on_fax_chunk_cb, on_synth_cb, on_streetpass_cb, nullptr, nullptr,
    };
    s_radio_ok = ghost_node_init(
        &s_node, &s_hal, s_room.c_str(), k_node_id, GHOST_DEV_CARDPUTER_ADV,
        GHOST_CAP_TEXT_CHAT | GHOST_CAP_AIRBRIDGE | GHOST_CAP_PTT_VOICE |
            GHOST_CAP_AIRSYNTH | GHOST_CAP_PHANTOM_RF,
        k_callsign, &cbs);

    push_log("Ready (/help)", TFT_YELLOW);
    if(!s_radio_ok) push_log("nRF24 not found -> HW Test", TFT_RED);

    /* Auto-detect optional CC1101 Sub-GHz add-on sharing EXT SPI */
    if(cardputer_cc1101_autodetect(&s_cc_hal, s_radio_ok)) {
        ghost_cc1101_bind(&s_cc, &s_cc_hal);
        uint16_t sw = (uint16_t)(((uint16_t)s_node.room.rf_addr[0] << 8) | s_node.room.rf_addr[1]);
        s_cc_ok = ghost_cc1101_init(&s_cc, s_sub_band, sw);
        if(s_cc_ok) push_log("CC1101 Sub-GHz ready!", TFT_CYAN);
    }
    s_dirty = true;
}

void loop() {
    M5Cardputer.update();
    uint32_t now = (uint32_t)millis();

    if(s_mode == MODE_SUBGHZ && s_cc_ok && (now - s_last_sub_ms) >= 260u) {
        s_last_sub_ms = now;
        ghost_cc1101_scan_band(&s_cc, s_sub_band, &s_sub_scan);
        s_dirty = true;
    }

    if(s_radio_ok) {
        if(s_mode == MODE_PHANTOM && s_phantom_sub == 2) {
            uint8_t raw[32];
            if(ghost_phantom_sniffer_poll(&s_node.radio, raw)) {
                memcpy(s_sniffer_last, raw, sizeof(s_sniffer_last));
                s_sniffer_hits++;
                s_dirty = true;
            }
        } else if(s_mode == MODE_PHANTOM && s_phantom_sub == 1 && s_bayang_armed && (now - s_last_imu_ms) >= 35u) {
            s_last_imu_ms = now;
            float ax = 0, ay = 0, az = 0;
            if(M5.Imu.getAccelData(&ax, &ay, &az)) {
                int pitch = 512 + (int)(ax * 420.0f);
                int roll  = 512 + (int)(ay * 420.0f);
                if(pitch < 0) pitch = 0; if(pitch > 1023) pitch = 1023;
                if(roll < 0) roll = 0; if(roll > 1023) roll = 1023;
                s_bayang.pitch = (uint16_t)pitch;
                s_bayang.roll  = (uint16_t)roll;
                s_bayang.bind  = false;
                ghost_phantom_send_bayang(&s_node.radio, &s_bayang, s_bayang_hop++);
                s_dirty = true;
            }
        } else if(s_mode == MODE_GEIGER) {
            ghost_node_poll(&s_node);
            if(s_fox_tx && (now - s_last_fox_ms) >= 1200u) {
                s_last_fox_ms = now;
                ghost_node_send_foxhunt_burst(&s_node);
            }
            if((now - s_last_geiger_ms) >= 180u) {
                s_last_geiger_ms = now;
                ghost_geiger_sweep(&s_node.radio, &s_geiger);
                if(s_geiger_audio && s_geiger.energy_pct > 15u) {
                    M5Cardputer.Speaker.tone(s_geiger.tone_hz, 15);
                }
                s_dirty = true;
            }
        } else if(s_mode != MODE_SELFTEST && s_mode != MODE_PHANTOM) {
            ghost_node_poll(&s_node);
            if(s_mode == MODE_AIRBRIDGE && s_imu_airmouse && (now - s_last_imu_ms) >= 60u) {
                s_last_imu_ms = now;
                float ax = 0, ay = 0, az = 0;
                if(M5.Imu.getAccelData(&ax, &ay, &az)) {
                    int dx = (int)(-ay * 22.0f);
                    int dy = (int)(ax * 22.0f);
                    if(abs(dx) > 2 || abs(dy) > 2) {
                        if(dx > 40) dx = 40; if(dx < -40) dx = -40;
                        if(dy > 40) dy = 40; if(dy < -40) dy = -40;
                        ghost_airbridge_cmd_t cmd = {};
                        cmd.subsys = GHOST_AB_HID_KEY;
                        cmd.action_id = 0;
                        cmd.arg_len = 2;
                        cmd.args[0] = (uint8_t)(int8_t)dx;
                        cmd.args[1] = (uint8_t)(int8_t)dy;
                        ghost_node_send_airbridge_cmd(&s_node, s_ab_target, &cmd);
                    }
                }
            } else if(s_mode == MODE_SYNTH && s_synth_imu_cc && (now - s_last_imu_ms) >= 100u) {
                s_last_imu_ms = now;
                float ax = 0, ay = 0, az = 0;
                if(M5.Imu.getAccelData(&ax, &ay, &az)) {
                    int val = 64 + (int)(ay * 60.0f);
                    if(val < 0) val = 0; if(val > 127) val = 127;
                    ghost_synth_event_t ev = { GHOST_SYNTH_CC_TILT, 0, 1, (uint8_t)val, 0 };
                    ghost_node_send_synth(&s_node, &ev);
                }
            }
        }
    }

    if(M5Cardputer.Keyboard.isChange() && M5Cardputer.Keyboard.isPressed()) {
        auto st = M5Cardputer.Keyboard.keysState();
        bool backtick = (!st.word.empty() && st.word[0] == '`');
        if(backtick && s_mode != MODE_MENU) {
            enter_mode(MODE_MENU);
        } else if(s_mode == MODE_MENU) {
            if(st.enter) {
                enter_mode(k_carousel[s_menu_idx].mode);
            } else if(!st.word.empty()) {
                char k = st.word[0];
                if(k == ',' || k == 'a' || k == ';') {
                    s_menu_idx = (s_menu_idx + k_carousel_count - 1) % k_carousel_count;
                    M5Cardputer.Speaker.tone(900, 12);
                    s_dirty = true;
                } else if(k == '/' || k == 'd' || k == '.') {
                    s_menu_idx = (s_menu_idx + 1) % k_carousel_count;
                    M5Cardputer.Speaker.tone(1100, 12);
                    s_dirty = true;
                } else if(k == ' ') {
                    enter_mode(k_carousel[s_menu_idx].mode);
                } else if(k >= '1' && k <= '8') {
                    s_menu_idx = (k - '1');
                    enter_mode(k_carousel[s_menu_idx].mode);
                }
            }
        } else if(s_mode == MODE_PAGER) {
            for(auto ch : st.word) {
                if(ch >= 32 && ch < 127 && s_input.size() < 200) { s_input.push_back(ch); s_dirty = true; }
            }
            if(st.del && !s_input.empty()) { s_input.pop_back(); s_dirty = true; }
            if(st.enter) { std::string cmd = s_input; s_input.clear(); handle_pager_line(cmd); s_dirty = true; }
        } else if(s_mode == MODE_AIRBRIDGE && !st.word.empty() && s_radio_ok) {
            char k = st.word[0];
            ghost_airbridge_cmd_t cmd = {};
            bool send = true;
            if(k == 'a')      { cmd.subsys = GHOST_AB_ALERT; cmd.action_id = 1; }
            else if(k == 's') { cmd.subsys = GHOST_AB_SYS_INFO; }
            else if(k == 'i') { cmd.subsys = GHOST_AB_IR_TX; cmd.arg_len = 4; cmd.args[0] = 0x04; cmd.args[2] = 0x08; }
            else if(k == 'g') { static uint8_t gv = 0; gv ^= 1; cmd.subsys = GHOST_AB_GPIO_SET; cmd.arg_len = 1; cmd.args[0] = gv; }
            else if(k == 't') { cmd.subsys = GHOST_AB_HID_KEY; cmd.action_id = 1; cmd.arg_len = 3; memcpy(cmd.args, "OK\n", 3); }
            else if(k == ' ') { cmd.subsys = GHOST_AB_HID_KEY; cmd.action_id = 0; cmd.arg_len = 3; cmd.args[2] = 1; }
            else if(k == 'm') { s_imu_airmouse = !s_imu_airmouse; send = false; s_dirty = true; }
            else send = false;
            if(send) ghost_node_send_airbridge_cmd(&s_node, s_ab_target, &cmd);
        } else if(s_mode == MODE_FAX && !st.word.empty()) {
            char k = st.word[0];
            if(k == 'g') { ghost_fax_draw_ghost_stamp(s_fax_fb); s_dirty = true; }
            else if(k == 'c') { ghost_fax_clear(s_fax_fb); s_dirty = true; }
            else if(k == 's' && s_radio_ok) {
                ghost_node_send_fax_image(&s_node, GHOST_ADDR_BROADCAST, ++s_fax_id, s_fax_fb);
                ghost_streetpass_t sp = { 0xAD02, 2, "CP-ADV", "GHST" };
                ghost_node_send_streetpass(&s_node, &sp);
                M5Cardputer.Speaker.tone(1200, 50);
            }
        } else if(s_mode == MODE_GEIGER && !st.word.empty()) {
            char k = st.word[0];
            if(k == 'm') { s_geiger_audio = !s_geiger_audio; s_dirty = true; }
            else if(k == 'f') { s_fox_tx = !s_fox_tx; s_dirty = true; }
        } else if(s_mode == MODE_SYNTH && !st.word.empty()) {
            handle_synth_key(st.word[0]);
        } else if(s_mode == MODE_PHANTOM && !st.word.empty() && s_radio_ok) {
            char k = st.word[0];
            if(k == '1') { s_phantom_sub = 0; s_dirty = true; }
            else if(k == '2') { s_phantom_sub = 1; s_dirty = true; }
            else if(k == '3') { s_phantom_sub = 2; ghost_phantom_sniffer_enter(&s_node.radio, s_sniffer_ch, GHOST_RATE_1MBPS, false); s_dirty = true; }
            else if(s_phantom_sub == 0) {
                if(k == 'o') ghost_phantom_send_milight(&s_node.radio, 0x1234, s_milight_hue, 20, GHOST_MILIGHT_ALL_ON, ++s_milight_seq);
                else if(k == 'f') ghost_phantom_send_milight(&s_node.radio, 0x1234, s_milight_hue, 20, GHOST_MILIGHT_ALL_OFF, ++s_milight_seq);
                else if(k == 'h') { s_milight_hue += 20; ghost_phantom_send_milight(&s_node.radio, 0x1234, s_milight_hue, 20, GHOST_MILIGHT_COLOR, ++s_milight_seq); s_dirty = true; }
                else if(k == 'd') ghost_phantom_send_milight(&s_node.radio, 0x1234, s_milight_hue, 20, GHOST_MILIGHT_DISCO, ++s_milight_seq);
            } else if(s_phantom_sub == 1) {
                if(k == ' ') { s_bayang_armed = !s_bayang_armed; s_dirty = true; }
                else if(k == 'b') { s_bayang.bind = true; ghost_phantom_send_bayang(&s_node.radio, &s_bayang, 0); }
                else if(k == 'w' && s_bayang.throttle <= 960) { s_bayang.throttle += 64; s_dirty = true; }
                else if(k == 's' && s_bayang.throttle >= 64) { s_bayang.throttle -= 64; s_dirty = true; }
            } else if(s_phantom_sub == 2) {
                if(k == '+' || k == '=') { if(s_sniffer_ch < GHOST_ISM_MAX_CH) s_sniffer_ch++; ghost_phantom_sniffer_enter(&s_node.radio, s_sniffer_ch, GHOST_RATE_1MBPS, false); s_dirty = true; }
                else if(k == '-') { if(s_sniffer_ch > GHOST_ISM_MIN_CH) s_sniffer_ch--; ghost_phantom_sniffer_enter(&s_node.radio, s_sniffer_ch, GHOST_RATE_1MBPS, false); s_dirty = true; }
            }
        } else if(s_mode == MODE_SUBGHZ) {
            if(st.enter) {
                s_cc_ok = false;
                enter_mode(MODE_SUBGHZ);
            } else if(!st.word.empty() && s_cc_ok) {
                char k = st.word[0];
                if(k == 'b') {
                    s_sub_band = (ghost_subghz_band_t)((s_sub_band + 1) % GHOST_SUB_BAND_COUNT);
                    ghost_cc1101_set_freq_hz(&s_cc, ghost_cc1101_band_center_hz(s_sub_band));
                    s_last_sub_ms = 0;
                    s_dirty = true;
                } else if(k == 'p') {
                    ghost_frame_t f = {};
                    f.version = GHOST_PROTO_VERSION;
                    f.flags = GHOST_FLAG_BROADCAST;
                    f.msg_type = GHOST_MSG_CHAT;
                    f.src_id = k_node_id;
                    f.dst_id = GHOST_ADDR_BROADCAST;
                    f.seq_nonce = s_node.next_seq++;
                    f.payload_len = 10;
                    memcpy(f.payload, "ARGUS-SUBG", 10);
                    uint8_t wire[GHOST_FRAME_SIZE];
                    ghost_frame_seal(&s_node.room, &f, wire);
                    bool ok = ghost_cc1101_tx_frame(&s_cc, wire);
                    s_sub_status = ok ? "SubG TX OK!" : "SubG TX ERR";
                    M5Cardputer.Speaker.tone(ok ? 1480 : 320, 45);
                    s_dirty = true;
                }
            }
        } else if(s_mode == MODE_SELFTEST && st.enter) {
            enter_mode(MODE_SELFTEST);
        }
    }

    if(s_dirty || (now - s_last_redraw_ms > 500u)) {
        draw_ui();
        s_dirty = false;
        s_last_redraw_ms = now;
    }
    delay(5);
}
