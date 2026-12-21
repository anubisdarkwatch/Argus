<p align="center">
  <img src="docs/argus_banner.png" width="820" alt="Argus 2.4G RF Multi-Tool" />
</p>

<p align="center">
  <strong>Flipper Zero · M5Stack Cardputer ADV · M5Stack Cardputer Zero</strong><br/>
  Built for the Rabbit Labs 5V nRF24 MiniBoard (+ optional CC1101 Sub-GHz) — powered by one shared C99 core (<code>core/libghost</code>) and a byte-exact Python port.<br/><br/>
  <a href="https://anubisdarkwatch.github.io/Argus/"><strong>⚡ Open Argus Web Flasher &amp; Download Hub</strong></a>
</p>

---

## All 6 Modules (+ Single-Board HW Self-Test)

| Module | What It Does | Flipper Zero | Cardputer ADV | Cardputer Zero |
| :--- | :--- | :--- | :--- | :--- |
| **1. Pager** | Encrypted FHSS chat (ChaCha20 + SipHash), 32 kbps IMA-ADPCM PTT voice, Dead-Drop sync | Haptic/LED inbox + quick replies + sync req | QWERTY chat + `/ptt` voice TX/RX | Full CLI + **SQLite auto Dead-Drop base** |
| **2. AirBridge** | Wireless hardware turret over nRF24 (no Wi-Fi/BLE) | **Executor**: Vibro/LED, Battery, PC0/PC1 GPIO, **NEC IR TX**, **USB HID mouse/keyboard**, Sub-GHz | **Commander** + **BMI270 IMU Air-Mouse** (tilt moves Flipper USB cursor!) | Scriptable `/ab` CLI commander |
| **3. Pocket Fax & StreetPass** | 128×64 1-bit monochrome images (64 chunks) + Con badges | Mode-scoped 1 KB canvas: live RX + D-pad doodle + stamp | Live cyan 128×64 display + stamp TX | **8MP Camera (`/fax cam`)** Floyd–Steinberg ditherer + ASCII preview |
| **4. RF Geiger & Foxhunt** | Live 2.4 GHz RPD audio/visual sonifier + 4-power (`-18/-12/-6/0 dBm`) proximity radar | 16-bin spectrum + piezo clicks + Foxhunt TX/RX | Color 16-bin waterfall + speaker clicks + proximity bar | `/fox tx`, `/fox` proximity score |
| **5. AirSynth** | Sub-millisecond wireless 2.4 GHz pocket jam rig | D-pad drum pad (Kick/Snare/Hat/Clap) + piezo synth | 2-octave QWERTY synth + drums + **BMI270 IMU tilt CC** | `/synth note\|drum\|arp` jam console |
| **6. Phantom RF** | Native 2.4 GHz gadget deck (cleanly saves/restores FHSS) | MiLight RGBW bulbs, Bayang micro-drone, raw 2.4 GHz sniffer | MiLight RGBW, **BMI270 IMU tilt Bayang drone**, raw sniffer | XN297 whitening/CRC lab |
| **7. HW Self-Test** | Single-board Rabbit Labs 5V SPI & RPD verifier | Auto-enables 5V OTG + `SPI/REG/PWR` + 16-hop RPD | **Auto-detects `CSN` & `CE`** across EXT GPIOs + color 16-hop RPD | `argus --selftest` report |

---

## Hardware Verified (3/3 Handhelds!)
* **Flipper Zero + Rabbit Labs v2.2 5V MiniBoard** — Plug-and-play on top 8-pin header, auto 5V OTG enable, inverted Nano Banana Argus Eye splash (`SPI:OK ST:0x0E REG:OK PWR:OK`).
* **M5Stack Cardputer ADV + Flipper-GPIO Cap + Rabbit Labs v2.2 5V MiniBoard** — Flicker-free `M5Canvas` Nano Banana Argus Eye splash + Big-Card Carousel Launcher + automatic `CSN` / `CE` detection (`CSN:G5 CE:G6`, `SPI:OK ST=0x0E`).
* **M5Stack Cardputer Zero (RPi CM0 Linux) + Flipper-GPIO Cap + Rabbit Labs v2.2 5V MiniBoard** — Automatic 5VOUT enable via onboard `M5IOE1` (`0x4F`) / sysfs, `/dev/spidev0.1` (`CE=GPIO22`), `APPLaunch` Argus tile (`SPI:OK ST=0x0E REG:OK PWR:OK OVERALL: PASS`).

---

## Build & Install

### 1. Flipper Zero (`ufbt`)
```bash
pip install ufbt
cd firmware/flipper_zero
ufbt launch
```

### 2. M5Stack Cardputer ADV (`PlatformIO` / M5Launcher)
```bash
cd firmware/cardputer_adv
pio run -t upload
```
*(Or copy `.pio/build/cardputer-adv/firmware.bin` onto your microSD card for **M5Launcher**.)*

### 3. M5Stack Cardputer Zero (Raspberry Pi CM0 Linux)
Clone directly on the Cardputer Zero and run the installer:
```bash
git clone https://github.com/anubisdarkwatch/Argus.git
cd Argus
bash scripts/install_zero.sh
source linux/cardputer_zero/.venv/bin/activate
argus --selftest --ce-gpio 25
argus --room night-owl-42 --id 3 --callsign CP-ZERO --ce-gpio 25
```

### 4. Virtual 2.4 GHz Demo (No Hardware Required)
Open two terminals inside `linux/cardputer_zero`:
```bash
# Terminal 1
PYTHONPATH=. python -m ghostpager_zero.tui --virtual --slot 0 --id 1 --callsign FLIP-1
# Terminal 2
PYTHONPATH=. python -m ghostpager_zero.tui --virtual --slot 1 --id 3 --callsign CP-ZERO
```

---

## Documentation
* [docs/PROTOCOL.md](docs/PROTOCOL.md) — 32-byte wire spec, ChaCha20/SipHash crypto, clockless FHSS rendezvous, and all 10 packet types
* [docs/WIRING.md](docs/WIRING.md) — Rabbit Labs 5V MiniBoard wiring for Flipper Zero, Cardputer ADV, and Cardputer Zero
