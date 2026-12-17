#!/usr/bin/env bash
# One-command installer for Argus on M5Stack CardputerZero (Raspberry Pi CM0 Linux)
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "=== Installing Argus 2.4G for CardputerZero ==="

if [ ! -e /dev/spidev0.0 ]; then
    echo "[!] /dev/spidev0.0 not found yet."
    echo "    Enable SPI via: sudo raspi-config -> Interface Options -> SPI -> Enable, then reboot."
fi

# Ensure current user can access SPI and GPIO without sudo
if getent group spi >/dev/null 2>&1; then
    sudo usermod -aG spi "$USER" || true
fi
if getent group gpio >/dev/null 2>&1; then
    sudo usermod -aG gpio "$USER" || true
fi

cd "$REPO_DIR/linux/cardputer_zero"
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[hardware]"

echo ""
echo "=== Argus installed! ==="
echo "Activate venv : source $REPO_DIR/linux/cardputer_zero/.venv/bin/activate"
echo "HW Self-Test  : argus --selftest --ce-gpio 25"
echo "Launch Argus  : argus --room night-owl-42 --id 3 --callsign CP-ZERO --ce-gpio 25"
echo "Virtual Mode  : argus --virtual --slot 0 --id 3 --callsign CP-ZERO"
