#!/usr/bin/env python3
"""Sync shared core/libghost into Flipper Zero and Cardputer ADV build trees,
and generate the 10x10 1-bit Flipper Zero app icon."""

import json
from pathlib import Path
import shutil
import struct
import zlib

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "core" / "libghost"


def sync_libghost() -> None:
    # 1) Flipper Zero (ufbt compiles all .c under app dir; flat dir resolves #include "ghost_*.h")
    flipper_dst = ROOT / "firmware" / "flipper_zero" / "libghost"
    if flipper_dst.exists():
        shutil.rmtree(flipper_dst)
    flipper_dst.mkdir(parents=True, exist_ok=True)
    for f in list((CORE / "include").glob("*.h")) + list((CORE / "src").glob("*.c")):
        shutil.copy2(f, flipper_dst / f.name)
    print(f"Synced libghost (flat for ufbt) -> {flipper_dst}")

    # 2) Cardputer ADV (PlatformIO library with library.json)
    pio_dst = ROOT / "firmware" / "cardputer_adv" / "lib" / "libghost"
    if pio_dst.exists():
        shutil.rmtree(pio_dst)
    (pio_dst / "include").mkdir(parents=True, exist_ok=True)
    (pio_dst / "src").mkdir(parents=True, exist_ok=True)
    for h in (CORE / "include").glob("*.h"):
        shutil.copy2(h, pio_dst / "include" / h.name)
    for c in (CORE / "src").glob("*.c"):
        shutil.copy2(c, pio_dst / "src" / c.name)
    (pio_dst / "library.json").write_text(
        json.dumps(
            {
                "name": "libghost",
                "version": "0.1.0",
                "description": "Shared GhostPager FHSS + ChaCha20/SipHash + nRF24L01+ C99 core",
                "build": {"includeDir": "include", "srcDir": "src"},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Synced libghost (PlatformIO lib) -> {pio_dst}")


def make_flipper_icon(path: Path) -> None:
    """Create a crisp 10x10 1-bit Argus All-Seeing Eye icon (stdlib only)."""
    art = [
        "..........",
        "..######..",
        ".##....##.",
        "##..##..##",
        "#..####..#",
        "#..####..#",
        "##..##..##",
        ".##....##.",
        "..######..",
        "..........",
    ]
    w, h = 10, 10
    raw = bytearray()
    for row in art:
        raw.append(0)
        for ch in row:
            raw.append(0x00 if ch == "#" else 0xFF)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)
    print(f"Generated Flipper icon -> {path}")


if __name__ == "__main__":
    sync_libghost()
    make_flipper_icon(ROOT / "firmware" / "flipper_zero" / "icon.png")
