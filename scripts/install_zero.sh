#!/usr/bin/env bash
# One-command installer for Argus 2.4G on M5Stack CardputerZero (Raspberry Pi CM0 Linux)
# Installs 320x170 Pygame Splash+Carousel GUI, global `argus` & `argus-gui`, and APPLaunch Eye icon!
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ZERO_DIR="$REPO_DIR/linux/cardputer_zero"
VENV_DIR="$ZERO_DIR/.venv"
ICON_128="$ZERO_DIR/assets/argus.png"
ICON_64="$ZERO_DIR/assets/argus_64.png"

echo "=== Installing Argus 2.4G (GUI + CLI) for CardputerZero ==="

# 1) Install prebuilt Debian arm64 python3-pygame & python3-pil (fast, zero compile!)
if command -v apt-get >/dev/null 2>&1; then
    echo "Installing python3-pygame & python3-pil via apt..."
    sudo apt-get update -qq || true
    sudo apt-get install -y -qq python3-pygame python3-pil python3-spidev || true
fi

# Ensure current user can access SPI, I2C (M5IOE1 5VOUT), GPIO, Video, and Audio
for grp in spi gpio i2c video render audio input; do
    if getent group "$grp" >/dev/null 2>&1; then
        sudo usermod -aG "$grp" "$USER" || true
    fi
done

cd "$ZERO_DIR"
# Use --system-site-packages so the venv inherits prebuilt Debian pygame / PIL / spidev!
python3 -m venv --system-site-packages "$VENV_DIR"
source "$VENV_DIR/bin/activate"
pip install -e .
pip install spidev gpiod || true

# 2) Install global /usr/local/bin/argus, argus-gui, and argus-launch
sudo ln -sf "$VENV_DIR/bin/argus" /usr/local/bin/argus
sudo ln -sf "$VENV_DIR/bin/argus-gui" /usr/local/bin/argus-gui
TMP_LAUNCH="$(mktemp)"
sed "s|@VENV_BIN@|$VENV_DIR/bin|g" "$REPO_DIR/scripts/argus-launch.sh.in" > "$TMP_LAUNCH"
sudo install -m 0755 "$TMP_LAUNCH" /usr/local/bin/argus-launch
rm -f "$TMP_LAUNCH"

# 3) Install Argus Eye icon into APPLaunch's exact image dir (/usr/share/APPLaunch/share/images/argus.png) + standard icon paths
sudo mkdir -p /usr/share/pixmaps /usr/share/icons/hicolor/128x128/apps /usr/share/icons/hicolor/64x64/apps
sudo install -m 0644 "$ICON_128" /usr/share/pixmaps/argus.png
sudo install -m 0644 "$ICON_128" /usr/share/icons/hicolor/128x128/apps/argus.png
sudo install -m 0644 "$ICON_64"  /usr/share/icons/hicolor/64x64/apps/argus.png

ICON_DESKTOP="/usr/share/pixmaps/argus.png"
if [ -d /usr/share/APPLaunch ]; then
    sudo mkdir -p /usr/share/APPLaunch/share/images /usr/share/APPLaunch/icons
    sudo install -m 0644 "$ICON_64" /usr/share/APPLaunch/share/images/argus.png
    sudo install -m 0644 "$ICON_64" /usr/share/APPLaunch/icons/argus.png
    ICON_DESKTOP="/usr/share/APPLaunch/share/images/argus.png"
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    sudo gtk-update-icon-cache -f /usr/share/icons/hicolor || true
fi

# 4) Register .desktop entry (Terminal=false -> launches 320x170 Splash + Carousel GUI directly!)
TMP_DESKTOP="$(mktemp)"
cat > "$TMP_DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Argus 2.4G
Comment=Dual-Band 2.4GHz + Sub-GHz RF Multi-Tool
Exec=/usr/local/bin/argus-launch
Icon=$ICON_DESKTOP
Terminal=false
Categories=Utility;Network;
StartupNotify=false
EOF

sudo mkdir -p /usr/share/applications
sudo install -m 0644 "$TMP_DESKTOP" /usr/share/applications/argus.desktop

if [ -d /usr/share/APPLaunch/applications ]; then
    sudo install -m 0644 "$TMP_DESKTOP" /usr/share/APPLaunch/applications/argus.desktop
fi

mkdir -p "$HOME/.local/share/applications"
install -m 0644 "$TMP_DESKTOP" "$HOME/.local/share/applications/argus.desktop"
rm -f "$TMP_DESKTOP"

if command -v update-desktop-database >/dev/null 2>&1; then
    sudo update-desktop-database /usr/share/applications || true
fi

echo ""
echo "=== Argus 2.4G GUI + CLI installed! ==="
echo "  - Launch 'Argus 2.4G' from your launcher (320x170 Eye Splash + Carousel!)"
echo "  - Or run 'argus-gui' (graphical) / 'argus' (CLI) / 'argus --selftest'"
