# Hardware Wiring Guide — Rabbit Labs 5V nRF24 MiniBoard

The **Rabbit Labs 5V nRF24 MiniBoard** includes an **onboard 5V → 3.3V regulator** (with a purple 5V power LED) and uses **3.3V SPI logic**. That makes it ideal not only for Flipper Zero, but also for **Cardputer ADV** and **Cardputer Zero** (avoiding the 3.3V brownout reboots common with bare high-power nRF24 PA+LNA modules!).

> **Important:** All three devices use **3.3V GPIO logic** and provide a **5V power pin** on their expansion header. Feed **5V** *only* to the Rabbit Labs board's **Pin 1 (5V)**—never feed 5V to a bare 3.3V nRF24 module that lacks an onboard regulator!

---

## 1. Rabbit Labs 5V MiniBoard — 8-Pin Header Pinout

Looking at the Flipper Zero top 8-pin header (Pins 1–8 left to right):

| Header Pin | Flipper Pin | nRF24 Signal | Notes |
| :---: | :---: | :--- | :--- |
| **1** | **5V** | **VIN (5V)** | Powers onboard 3.3V LDO; lights purple LED |
| **2** | **A7** | **MOSI** | SPI Master Out, Slave In (3.3V logic) |
| **3** | **A6** | **MISO** | SPI Master In, Slave Out (3.3V logic) |
| **4** | **A4** | **CSN** | SPI Chip Select (active low) |
| **5** | **B3** | **SCK** | SPI Clock |
| **6** | **B2** | **CE** | Chip Enable (RX/TX control) |
| **7** | **C3** | **IRQ** | Optional interrupt (unused by GhostPager) |
| **8** | **GND** | **GND** | Common ground |

---

## 2. Flipper Zero (Direct Plug-In)
* Plug the Rabbit Labs 5V MiniBoard directly into the **8-pin top header (Pins 1–8)**.
* You do **not** need to manually toggle 5V in Flipper Settings before launching: `GhostPager` automatically calls `furi_hal_power_enable_otg()` on startup and disables it cleanly on exit.
* Verify the **purple LED** turns on when the app opens, then press **Left** to open the **Self-Test** view and confirm `SPI:OK ST:0x0E`.

---

## 3. M5Stack Cardputer ADV (EXT Header Adapter)
To use your Rabbit Labs 5V board (or a second nRF24 module with a 5V→3.3V adapter) on the **Cardputer ADV** EXT header, wire with female-to-female dupont jumpers or a small 8-pin-to-14-pin breakout using the community-standard **Bruce-compatible** SPI mapping:

| Rabbit Labs Pin | nRF24 Signal | Cardputer ADV EXT Pin | Notes |
| :---: | :--- | :--- | :--- |
| **1** | **5V** | **5V** | Feeds onboard 3.3V LDO (no 3.3V brownouts!) |
| **8** | **GND** | **GND** | Common ground |
| **5** | **SCK** | **GPIO 40** | Shared SPI Clock |
| **2** | **MOSI** | **GPIO 14** | Shared SPI MOSI |
| **3** | **MISO** | **GPIO 39** | Shared SPI MISO |
| **4** | **CSN** | **GPIO 5** | Native EXT CS (auto-detected across GPIOs 5/6/4/3/13/15!) |
| **6** | **CE** | **GPIO 6** | Native EXT BUSY (auto-detected on startup via TX_DS!) |
| **7** | **IRQ** | *(Leave unconnected)* | Polled mode |

After flashing, type `/test` on the Cardputer ADV keyboard to verify SPI communication and watch the live 16-channel FHSS RPD bar graph.

---

## 4. M5Stack Cardputer Zero (Raspberry Pi CM0 — EXT 14-Pin Header)
On the **Cardputer Zero**, enable SPI0 in Linux (`sudo raspi-config` → Interface Options → SPI → Enable, reboot so `/dev/spidev0.0` appears) and connect the 14-pin EXT bus SPI0 + 5V pins:

| Rabbit Labs Pin | nRF24 Signal | Cardputer Zero / RPi CM0 SPI0 | Notes |
| :---: | :--- | :--- | :--- |
| **1** | **5V** | **5V** | Feeds onboard 3.3V LDO |
| **8** | **GND** | **GND** | Common ground |
| **5** | **SCK** | **SPI0_SCLK (GPIO 11)** | `/dev/spidev0.0` clock |
| **2** | **MOSI** | **SPI0_MOSI (GPIO 10)** | `/dev/spidev0.0` MOSI |
| **3** | **MISO** | **SPI0_MISO (GPIO 9)** | `/dev/spidev0.0` MISO |
| **4** | **CSN** | **SPI0_CE0 (GPIO 8)** | Managed automatically by `spidev0.0` |
| **6** | **CE** | **Any free EXT GPIO (default `--ce-gpio 25`)** | Pass `--ce-gpio <BCM_PIN>` matching your wire |
| **7** | **IRQ** | *(Leave unconnected)* | Polled mode |

Run `ghostpager --selftest --ce-gpio <BCM_PIN>` to verify SPI registers, power-up, and live ISM channel RPD activity.

---

## Buying a Second Radio for Real Over-the-Air Testing
When you're ready for device-to-device RF tests alongside your Rabbit Labs 5V board:
* **Easiest match:** Another Rabbit Labs 5V MiniBoard or any **nRF24L01+ module with an AMS1117 5V→3.3V breakout adapter** (often sold as "nRF24L01+ Socket Adapter Board" for ~\$2–\$3).
* Avoid connecting a bare high-power PA+LNA module directly to the Cardputer ADV's 3.3V pin without a 10–47 µF decoupling capacitor across VCC/GND.
