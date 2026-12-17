#include "ghost_node.h"
#include "virtual_radio.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ASSERT_TRUE(cond) do { \
    if(!(cond)) { \
        fprintf(stderr, "FAIL at %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        return 1; \
    } \
} while(0)

typedef struct {
    int chat_count;
    char last_chat[GHOST_MAX_MSG_LEN + 1];
    uint8_t last_src;
    int beacon_count;
    ghost_beacon_t last_beacon;
    int ab_cmd_count;
    ghost_airbridge_cmd_t last_ab_cmd;
    int ab_resp_count;
    ghost_airbridge_resp_t last_ab_resp;
    ghost_node_t* self_node;
} inbox_t;

static void cb_chat(void* user, uint8_t src_id, uint8_t dst_id, uint32_t seq, uint8_t flags, const char* text, size_t len) {
    (void)dst_id; (void)seq; (void)flags;
    inbox_t* box = (inbox_t*)user;
    box->chat_count++;
    box->last_src = src_id;
    if(len > GHOST_MAX_MSG_LEN) len = GHOST_MAX_MSG_LEN;
    memcpy(box->last_chat, text, len);
    box->last_chat[len] = '\0';
}

static void cb_beacon(void* user, uint8_t src_id, const ghost_beacon_t* b) {
    inbox_t* box = (inbox_t*)user;
    box->beacon_count++;
    box->last_src = src_id;
    box->last_beacon = *b;
}

static void cb_ab_cmd(void* user, uint8_t src_id, uint32_t seq, const ghost_airbridge_cmd_t* cmd) {
    inbox_t* box = (inbox_t*)user;
    box->ab_cmd_count++;
    box->last_src = src_id;
    box->last_ab_cmd = *cmd;

    /* Simulate Flipper executing AirBridge alert & sending response back */
    if(box->self_node) {
        ghost_airbridge_resp_t resp;
        memset(&resp, 0, sizeof(resp));
        resp.cmd_seq    = seq;
        resp.status     = GHOST_AB_OK;
        resp.detail_len = 5;
        memcpy(resp.detail, "VIBRO", 5);
        ghost_node_send_airbridge_resp(box->self_node, src_id, &resp);
    }
}

static void cb_ab_resp(void* user, uint8_t src_id, const ghost_airbridge_resp_t* resp) {
    inbox_t* box = (inbox_t*)user;
    box->ab_resp_count++;
    box->last_src = src_id;
    box->last_ab_resp = *resp;
}

static int test_crypto_and_kdf(void) {
    /* RFC 8439 ChaCha20 sanity: encrypt -> decrypt roundtrip */
    uint8_t key[32];
    uint8_t nonce[12];
    for(int i = 0; i < 32; i++) key[i] = (uint8_t)i;
    for(int i = 0; i < 12; i++) nonce[i] = (uint8_t)(0xA0 + i);
    const char* msg = "Rabbit Labs 5V nRF24 GhostPager!";
    uint8_t ct[64], pt[64];
    size_t len = strlen(msg);
    ghost_chacha20_xor(key, nonce, 1u, (const uint8_t*)msg, ct, len);
    ASSERT_TRUE(memcmp(msg, ct, len) != 0);
    ghost_chacha20_xor(key, nonce, 1u, ct, pt, len);
    ASSERT_TRUE(memcmp(msg, pt, len) == 0);

    /* Room KDF determinism, ISM bounds, and spacing */
    ghost_room_profile_t p1, p2, p3;
    ghost_kdf_room("night-owl-42", &p1);
    ghost_kdf_room("night-owl-42", &p2);
    ghost_kdf_room("other-room",   &p3);

    ASSERT_TRUE(memcmp(&p1, &p2, sizeof(p1)) == 0);
    ASSERT_TRUE(memcmp(&p1, &p3, sizeof(p1)) != 0);

    for(int i = 0; i < 5; i++) {
        uint8_t b = p1.rf_addr[i];
        ASSERT_TRUE(b != 0x00 && b != 0xFF && b != 0x55 && b != 0xAA);
    }
    for(int i = 0; i < GHOST_HOP_COUNT; i++) {
        ASSERT_TRUE(p1.hop_table[i] >= GHOST_ISM_MIN_CH && p1.hop_table[i] <= GHOST_ISM_MAX_CH);
        for(int j = i + 1; j < GHOST_HOP_COUNT; j++) {
            ASSERT_TRUE(p1.hop_table[i] != p1.hop_table[j]);
        }
    }

    /* Tampered wire frame must be rejected by MAC */
    ghost_frame_t f = {0}, out = {0};
    f.version = GHOST_PROTO_VERSION;
    f.msg_type = GHOST_MSG_CHAT;
    f.src_id = 1;
    f.dst_id = 2;
    f.seq_nonce = 77;
    f.payload_len = 5;
    memcpy(f.payload, "HELLO", 5);

    uint8_t wire[GHOST_FRAME_SIZE];
    ASSERT_TRUE(ghost_frame_seal(&p1, &f, wire));
    ASSERT_TRUE(ghost_frame_open(&p1, wire, &out));
    ASSERT_TRUE(out.payload_len == 5 && memcmp(out.payload, "HELLO", 5) == 0);

    /* Wrong room must fail */
    ASSERT_TRUE(!ghost_frame_open(&p3, wire, &out));
    /* Bit-flip in ciphertext must fail */
    wire[12] ^= 0x01;
    ASSERT_TRUE(!ghost_frame_open(&p1, wire, &out));
    /* Bit-flip in cleartext header must fail */
    wire[12] ^= 0x01;
    wire[2]  ^= 0x01;
    ASSERT_TRUE(!ghost_frame_open(&p1, wire, &out));

    /* Print golden parity vector for Python verification */
    printf("VECTOR_ROOM=night-owl-42\n");
    printf("VECTOR_RF_ADDR=%02x%02x%02x%02x%02x\n",
        p1.rf_addr[0], p1.rf_addr[1], p1.rf_addr[2], p1.rf_addr[3], p1.rf_addr[4]);
    printf("VECTOR_HOPS=");
    for(int i = 0; i < GHOST_HOP_COUNT; i++) {
        printf("%u%s", p1.hop_table[i], (i + 1 < GHOST_HOP_COUNT) ? "," : "\n");
    }
    return 0;
}

static int test_virtual_mesh_and_airbridge(void) {
    vether_t ether;
    memset(&ether, 0, sizeof(ether));
    ether.busy_ch_mask[10] = 1;
    ether.busy_ch_mask[36] = 1;

    vradio_t r_flipper, r_adv, r_zero;
    vradio_init(&r_flipper, &ether);
    vradio_init(&r_adv, &ether);
    vradio_init(&r_zero, &ether);

    ghost_nrf24_hal_t h_flipper = vradio_make_hal(&r_flipper);
    ghost_nrf24_hal_t h_adv     = vradio_make_hal(&r_adv);
    ghost_nrf24_hal_t h_zero    = vradio_make_hal(&r_zero);

    inbox_t in_flipper = {0}, in_adv = {0}, in_zero = {0};
    ghost_node_t n_flipper, n_adv, n_zero;
    in_flipper.self_node = &n_flipper;

    ghost_node_callbacks_t cb_f = { cb_chat, cb_beacon, NULL, cb_ab_cmd, cb_ab_resp, NULL, NULL, NULL, NULL, NULL, &in_flipper };
    ghost_node_callbacks_t cb_a = { cb_chat, cb_beacon, NULL, cb_ab_cmd, cb_ab_resp, NULL, NULL, NULL, NULL, NULL, &in_adv };
    ghost_node_callbacks_t cb_z = { cb_chat, cb_beacon, NULL, cb_ab_cmd, cb_ab_resp, NULL, NULL, NULL, NULL, NULL, &in_zero };

    ASSERT_TRUE(ghost_node_init(&n_flipper, &h_flipper, "night-owl-42", 1, GHOST_DEV_FLIPPER,
        GHOST_CAP_TEXT_CHAT | GHOST_CAP_AIRBRIDGE | GHOST_CAP_IR_TX, "FLIP-1", &cb_f));
    ASSERT_TRUE(ghost_node_init(&n_adv, &h_adv, "night-owl-42", 2, GHOST_DEV_CARDPUTER_ADV,
        GHOST_CAP_TEXT_CHAT | GHOST_CAP_AIRBRIDGE, "CP-ADV", &cb_a));
    ASSERT_TRUE(ghost_node_init(&n_zero, &h_zero, "night-owl-42", 3, GHOST_DEV_CARDPUTER_ZERO,
        GHOST_CAP_TEXT_CHAT | GHOST_CAP_AIRBRIDGE | GHOST_CAP_DEADDROP, "CP-ZERO", &cb_z));

    /* Put nodes on DIFFERENT hop slots to verify clockless FHSS rendezvous! */
    n_flipper.hop_idx = 3;
    ghost_nrf24_set_channel(&n_flipper.radio, n_flipper.room.hop_table[3]);
    n_adv.hop_idx = 9;
    ghost_nrf24_set_channel(&n_adv.radio, n_adv.room.hop_table[9]);
    n_zero.hop_idx = 14;
    ghost_nrf24_set_channel(&n_zero.radio, n_zero.room.hop_table[14]);

    /* 1) Single-radio hardware self-test */
    ghost_hw_selftest_t st;
    ASSERT_TRUE(ghost_nrf24_self_test(&n_flipper.radio, &st));
    ASSERT_TRUE(st.spi_alive && st.reg_rw_ok && st.addr_rw_ok && st.pwr_up_ok);
    ASSERT_TRUE(st.rpd_hits_ism == 2);

    /* 2) Broadcast multi-fragment chat from Cardputer ADV -> Flipper + Cardputer Zero */
    const char* long_msg = "Meet at the rooftop repeater node in 15 mins - bringing Rabbit Labs 5V board!";
    ASSERT_TRUE(ghost_node_send_chat(&n_adv, GHOST_ADDR_BROADCAST, long_msg, GHOST_FLAG_URGENT));
    for(int i = 0; i < 6; i++) {
        ghost_node_poll(&n_flipper);
        ghost_node_poll(&n_zero);
    }
    ASSERT_TRUE(in_flipper.chat_count == 1);
    ASSERT_TRUE(strcmp(in_flipper.last_chat, long_msg) == 0);
    ASSERT_TRUE(in_zero.chat_count == 1);
    ASSERT_TRUE(strcmp(in_zero.last_chat, long_msg) == 0);
    /* Verify replay cache dropped duplicate sweep packets cleanly */
    ASSERT_TRUE(n_flipper.stats.rx_replays > 0);

    /* 3) Beacon from Flipper -> Cardputer Zero */
    ASSERT_TRUE(ghost_node_send_beacon(&n_flipper, GHOST_PWR_LOW));
    ghost_node_poll(&n_zero);
    ASSERT_TRUE(in_zero.beacon_count == 1);
    ASSERT_TRUE(strcmp(in_zero.last_beacon.callsign, "FLIP-1") == 0);
    ASSERT_TRUE(in_zero.last_beacon.tx_power == GHOST_PWR_LOW);

    /* 4) AirBridge remote command: Cardputer Zero triggers Flipper vibro/alert -> gets response */
    ghost_airbridge_cmd_t cmd = {0};
    cmd.subsys    = GHOST_AB_ALERT;
    cmd.action_id = 1; /* Double vibro + LED flash */
    cmd.arg_len   = 2;
    cmd.args[0]   = 200; /* ms */
    cmd.args[1]   = 2;   /* pulses */
    ASSERT_TRUE(ghost_node_send_airbridge_cmd(&n_zero, 1, &cmd));
    ghost_node_poll(&n_flipper); /* Flipper executes and sends resp back */
    ghost_node_poll(&n_zero);    /* Cardputer Zero receives resp */

    ASSERT_TRUE(in_flipper.ab_cmd_count == 1);
    ASSERT_TRUE(in_flipper.last_ab_cmd.subsys == GHOST_AB_ALERT);
    ASSERT_TRUE(in_zero.ab_resp_count == 1);
    ASSERT_TRUE(in_zero.last_ab_resp.status == GHOST_AB_OK);
    ASSERT_TRUE(memcmp(in_zero.last_ab_resp.detail, "VIBRO", 5) == 0);

    printf("Virtual mesh test PASSED! Air packets simulated: %u\n", ether.total_air_packets);
    return 0;
}

int main(void) {
    if(test_crypto_and_kdf() != 0) return 1;
    if(test_virtual_mesh_and_airbridge() != 0) return 1;
    printf("ALL LIBGHOST TESTS PASSED!\n");
    return 0;
}
