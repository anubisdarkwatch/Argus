#!/usr/bin/env bash
# One-command installer for Argus 2.4G on M5Stack CardputerZero (Raspberry Pi CM0 Linux)
# Installs Python venv, global /usr/local/bin/argus command, and APPLaunch / Desktop icon!
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ZERO_DIR="$REPO_DIR/linux/cardputer_zero"
VENV_DIR="$ZERO_DIR/.venv"
ICON_SRC="$ZERO_DIR/assets/argus.png"

echo "=== Installing Argus 2.4G for CardputerZero ==="

if [ ! -e /dev/spidev0.1 ] && [ ! -e /dev/spidev0.0 ]; then
    echo "[!] SPI (/dev/spidev0.1) not enabled yet."
    echo "    Enable SPI via: sudo raspi-config -> Interface Options -> SPI -> Enable, then reboot."
fi

# Ensure current user can access SPI, I2C (M5IOE1 5VOUT), and GPIO without sudo
for grp in spi gpio i2c; do
    if getent group "$grp" >/dev/null 2>&1; then
        sudo usermod -aG "$grp" "$USER" || true
    fi
done

cd "$ZERO_DIR"
python3 -m venv "$VENV_DIR"
source "$VENV_DIR/bin/activate"
pip install --upgrade pip
# Install core Argus package first (pure Python, zero build failures)
pip install -e .
# Best-effort hardware & camera extras (don't abort launcher registration if a wheel needs headers)
pip install spidev gpiod pillow || echo "[!] Some optional wheels skipped; core Argus installed cleanly."

# 1) Install global /usr/local/bin/argus & /usr/local/bin/argus-launch wrappers
sudo ln -sf "$VENV_DIR/bin/argus" /usr/local/bin/argus
TMP_LAUNCH="$(mktemp)"
sed "s|@VENV_BIN@|$VENV_DIR/bin|g" "$REPO_DIR/scripts/argus-launch.sh.in" > "$TMP_LAUNCH"
sudo install -m 0755 "$TMP_LAUNCH" /usr/local/bin/argus-launch
rm -f "$TMP_LAUNCH"

# 2) Install Argus Eye launcher icon
sudo mkdir -p /usr/share/pixmaps
sudo install -m 0644 "$ICON_SRC" /usr/share/pixmaps/argus.png
if [ -d /usr/share/APPLaunch ]; then
    sudo mkdir -p /usr/share/APPLaunch/icons
    sudo install -m 0644 "$ICON_SRC" /usr/share/APPLaunch/icons/argus.png
fi

# 3) Write standard .desktop entry for APPLaunch + standard Linux app menus
TMP_DESKTOP="$(mktemp)"
cat > "$TMP_DESKTOP" <<'EOF'
[Desktop Entry]
Type=Application
Version=1.0
Name=Argus 2.4G
Comment=2.4 GHz RF Multi-Tool (Pager, AirBridge, PocketFax, Geiger, AirSynth)
Exec=/usr/local/bin/argus-launch
Icon=/usr/share/pixmaps/argus.png
Terminal=true
Categories=Utility;Network;
StartupNotify=false
EOF

INSTALLED_DESKTOPS=()
sudo mkdir -p /usr/share/applications
sudo install -m 0644 "$TMP_DESKTOP" /usr/share/applications/argus.desktop
INSTALLED_DESKTOPS+=("/usr/share/applications/argus.desktop")

if [ -d /usr/share/APPLaunch/applications ]; then
    sudo install -m 0644 "$TMP_DESKTOP" /usr/share/APPLaunch/applications/argus.desktop
    INSTALLED_DESKTOPS+=("/usr/share/APPLaunch/applications/argus.desktop")
fi

mkdir -p "$HOME/.local/share/applications"
install -m 0644 "$TMP_DESKTOP" "$HOME/.local/share/applications/argus.desktop"
INSTALLED_DESKTOPS+=("$HOME/.local/share/applications/argus.desktop")
rm -f "$TMP_DESKTOP"

if command -v update-desktop-database >/dev/null 2>&1; then
    sudo update-desktop-database /usr/share/applications || true
fi

echo ""
echo "=== Argus 2.4G installed! ==="
echo "Desktop entries installed:"
for d in "${INSTALLED_DESKTOPS[@]}"; do
    echo "  - $d"
done
echo ""
echo "Launch 'Argus 2.4G' from your CardputerZero launcher, OR run from any terminal:"
echo "  argus --selftest"
echo "  argus --room night-owl-42 --id 3 --callsign CP-ZERO"
