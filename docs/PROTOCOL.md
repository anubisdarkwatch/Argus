# GhostPager v1 Protocol Specification (`libghost`)

## Design Goals
1. **Fits inside nRF24L01+ 32-byte fixed Enhanced ShockBurst frames** (zero dynamic-length fragility).
2. **Invisible to Wi-Fi and BLE scanners:** Custom 5-byte RF pipe address + 16-channel FHSS hopping strictly within worldwide ISM channels **2–80 (2402–2480 MHz)**.
3. **Zero clock sync required:** Works seamlessly across Flipper Zero (STM32), Cardputer ADV (ESP32-S3), and Cardputer Zero (Raspberry Pi CM0 Linux) without GPS or synchronized RTCs.
4. **Encrypt-then-MAC:** Every frame is encrypted with **RFC 8439 ChaCha20** and authenticated with **SipHash-2-4** (32-bit truncated tag), plus hardware 2-byte nRF24 CRC.

---

## 1. Room Key & FHSS Derivation (`ghost_kdf_room`)
Given a shared `passphrase` string:
1. Initialize a 32-byte seed to `"GHOSTPAGER-V1-ROOM-KDF-SEED-2026"`.
2. Absorb `passphrase` in 12-byte zero-padded chunks (`nonce[11] ^= len(passphrase) & 0xFF`), running `ChaCha20_block(seed, nonce, ctr++)` and XORing the first 32 bytes into `seed`.
3. Run 64 stretching rounds with `nonce = "GHOST-DERIVE"` and `counter = 0x1000 .. 0x103F`.
4. Squeeze (`counter = 1`):
   * Bytes `0..31` → `enc_key[32]`
   * Bytes `32..47` → `mac_key[16]`
   * Bytes `48..52` → `rf_addr[5]` (each byte matching `0x00`, `0xFF`, `0x55`, or `0xAA` is XORed with `0x3C` per Nordic datasheet recommendations)
5. Squeeze (`counter = 2..31`) to pick **16 unique channels** in `[2..80]` with **≥ 3 MHz spacing** between adjacent hops.

---

## 2. 32-Byte Wire Frame Format

| Byte Offset | Size | Field | Auth | Encrypted |
| :--- | :---: | :--- | :---: | :---: |
| `0` | 1 B | `[version:4 \| flags:4]` (`version = 1`) | Yes | No |
| `1` | 1 B | `[msg_type:4 \| frag_idx:4]` | Yes | No |
| `2` | 1 B | `src_id` (`1..254`) | Yes | No |
| `3` | 1 B | `dst_id` (`1..254`, `0xFF` = broadcast) | Yes | No |
| `4..7` | 4 B | `seq_nonce` (uint32 LE, monotonic per sender) | Yes | No |
| `8..27` | 20 B | Ciphertext: `[payload_len (1B), payload (0..19B), zero-pad]` | Yes | **ChaCha20** |
| `28..31` | 4 B | Authentication tag (lower 32 bits of `SipHash-2-4(mac_key, wire[0..27])`) | Tag | — |

* **ChaCha20 Nonce (12 bytes):** `wire[0..7] || "GP1!"`, block counter `1`.
* **Fragmentation:** Messages up to **228 bytes** (`12 × 19` bytes) carry the same `seq_nonce`, incrementing `frag_idx` (`0..11`), with `FLAG_MORE_FRAGS (0x01)` set on all fragments except the last.
* **Anti-Replay / Deduplication:** Receivers track the most recent 32 `(src_id, seq_nonce, frag_idx)` tuples and silently drop duplicates from FHSS sweeps or replays.

> **Security Note:** A 32-bit MAC tag is a deliberate tradeoff for 32-byte micro-radio frames. It blocks random RF noise and casual packet forging/replay ($1 - 2^{-32}$ per packet) while leaving 19 usable payload bytes per frame; it is not intended as a substitute for full 128-bit AEAD on high-threat links.

---

## 3. Clockless FHSS Rendezvous (Slow-Hop RX / Fast-Sweep TX)
* **RX nodes** slowly rotate through `hop_table[0..15]` every **80 ms** (`GHOST_DEFAULT_DWELL_MS`).
* **TX unicast:** Sweeps `hop_table[0..15]` with hardware Auto-ACK (`EN_AA`). Because nRF24 PLL settle + 32-byte 1 Mbps TX takes ~0.6 ms, one full 16-channel sweep takes **~10 ms**—far shorter than the 80 ms RX dwell. Up to 2 sweeps guarantee hitting the peer even across a hop boundary. On ACK, subsequent fragments hop in lockstep (`(locked_idx + 1) % 16`).
* **TX broadcast:** Sweeps all 16 channels twice using `W_TX_PAYLOAD_NOACK` (~20 ms total); receivers deduplicate via the replay cache.

---

## 4. Message Types & AirBridge Subsystems

| `msg_type` | Name | Payload Layout |
| :---: | :--- | :--- |
| `0x0` | `CHAT` | UTF-8 text chunk (1–19 bytes) |
| `0x1` | `ACK` | `acked_seq (4B) + frag_mask (2B) + rx_hint (1B) + status (1B)` |
| `0x2` | `BEACON` | `device_kind (1B) + tx_power (1B) + caps (2B) + uptime_s (4B) + callsign (≤11B)` |
| `0x3` | `AIRBRIDGE_CMD` | `subsys (1B) + action_id (1B) + arg_len (1B) + args[0..16]` |
| `0x4` | `AIRBRIDGE_RESP` | `cmd_seq (4B) + status (1B) + detail_len (1B) + detail[0..13]` |
| `0x5` | `VOICE_ADPCM` | Self-syncing 4-bit IMA-ADPCM: `predictor (2B) + step_idx (1B) + 32 samples (16B)` |
| `0x6` | `DEADDROP_SYNC` | `op (1B: 0=REQ, 1=ACK) + last_seen_id (4B) + pending_count (2B)` |
| `0x7` | `FAX_CHUNK` | `fax_id (1B) + chunk_idx (0..63) + flags (1B: b0=start, b1=end) + 16B bitmap` |
| `0x8` | `SYNTH` | `op (1B: NoteOn/Off/Drum/Clock/TiltCC) + ch (1B) + note (1B) + vel (1B) + dur_ms (2B)` |
| `0x9` | `STREETPASS` | `badge_id (2B) + icon_id (1B) + callsign (12B) + tag (4B)` |

### AirBridge Subsystems (`AIRBRIDGE_CMD.subsys`)
* `0x00` `AB_ALERT` — Vibro / LED / Buzzer ping (`action_id=0` silent vibro, `1` vibro+LED+beep)
* `0x01` `AB_IR_TX` — Transmit NEC IR signal (`args=[addr_lo, addr_hi, cmd_lo, cmd_hi]`)
* `0x02` `AB_SUBGHZ_TX` — Region-checked ISM Sub-GHz check/trigger (`action_id=0: 433.92 MHz, 1: 315 MHz`)
* `0x03` `AB_GPIO_SET` — Set spare GPIO (`action_id=0` PC0, `1` PC1; `args[0]=0|1`)
* `0x04` `AB_HID_KEY` — USB HID bridge (`action_id=0`: mouse `[dx, dy, click]` from Cardputer IMU; `action_id=1`: ASCII typing)
* `0x05` `AB_SYS_INFO` — Battery / device telemetry query
