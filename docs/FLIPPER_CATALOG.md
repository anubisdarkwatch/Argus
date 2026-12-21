# Submitting Argus 2.4G to the Official Flipper Zero App Catalog

The official Flipper Mobile App & Flipper Lab App Store is powered by **[flipperdevices/flipper-application-catalog](https://github.com/flipperdevices/flipper-application-catalog)**. Your source code stays right here in `anubisdarkwatch/Argus`; the catalog PR only adds a `manifest.yml` pointing to a tagged commit SHA.

## Step 1: Capture 3–4 Real Screenshots via qFlipper
Flipper's catalog reviewers require **unaltered screenshots captured directly with qFlipper**:
1. Flash latest Argus onto your Flipper Zero (`cd firmware/flipper_zero && ufbt launch`).
2. Open **qFlipper** → click the screenshot button while on:
   * `screenshots/01_splash.png` — Argus Eye splash screen
   * `screenshots/02_menu.png` — 7-tool Home Menu
   * `screenshots/03_geiger.png` — RF Geiger & Foxhunt spectrum
   * `screenshots/04_selftest.png` — HW Self-Test (`SPI:OK ST:0x0E`)
3. Save them into `firmware/flipper_zero/screenshots/`, commit, and push to `anubisdarkwatch/Argus`.
4. Copy the full 40-character commit hash:
   ```powershell
   git rev-parse HEAD
   ```

## Step 2: Fork & Create Your Catalog Entry
1. Fork **https://github.com/flipperdevices/flipper-application-catalog** on GitHub.
2. Clone your fork and create a branch named `anubisdarkwatch/argus_0.4`:
   ```bash
   git clone https://github.com/anubisdarkwatch/flipper-application-catalog.git
   cd flipper-application-catalog
   git checkout -b anubisdarkwatch/argus_0.4
   mkdir -p applications/GPIO/argus
   ```
3. Create `applications/GPIO/argus/manifest.yml` (replace `<FULL_40_CHAR_COMMIT_SHA>` with the hash from Step 1):
   ```yaml
   sourcecode:
     type: git
     location:
       origin: https://github.com/anubisdarkwatch/Argus.git
       commit_sha: <FULL_40_CHAR_COMMIT_SHA>
       subdir: firmware/flipper_zero
   description: "@./README.md"
   changelog: "@./CHANGELOG.md"
   screenshots:
     - screenshots/01_splash.png
     - screenshots/02_menu.png
     - screenshots/03_geiger.png
     - screenshots/04_selftest.png
   ```

## Step 3: Validate Locally & Open the Pull Request
Run Flipper's official catalog validator from your fork root:
```bash
python3 tools/bundle.py --nolint applications/GPIO/argus/manifest.yml bundle.zip
```
Once it passes cleanly, push your branch and open a Pull Request to `flipperdevices/flipper-application-catalog`:
* **Hardware requirements:** External nRF24L01+ GPIO module (tested on Rabbit Labs 5V nRF24 MiniBoard).
* **AI usage disclosure:** Be transparent in the PR template that the app was co-developed with AI assistance and hardware-tested on Flipper Zero + Rabbit Labs v2.2 5V MiniBoard.
