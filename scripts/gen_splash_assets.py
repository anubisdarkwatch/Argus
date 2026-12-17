#!/usr/bin/env python3
"""Convert the Nano Banana Argus Eye image into:
  1. firmware/cardputer_adv/src/argus_splash.h (240x135 RGB565 C array)
  2. firmware/flipper_zero/argus_splash.h      (128x46 1-bit Floyd-Steinberg bitmap)
  3. docs/argus_banner.png                     (960x540 GitHub README hero banner)
"""

from pathlib import Path
import sys
from PIL import Image, ImageEnhance, ImageOps

ROOT = Path(__file__).resolve().parent.parent


def rgb888_to_rgb565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def generate_cardputer_header(img: Image.Image, out_path: Path) -> None:
    # Crop slightly tighter so the glowing eye fills the upper 70% cleanly above ARGUS text
    w, h = img.size
    crop = img.crop((int(w * 0.14), int(h * 0.14), int(w * 0.86), int(h * 0.90)))
    im = ImageOps.fit(crop.convert("RGB"), (240, 135), method=Image.Resampling.LANCZOS)
    im = ImageEnhance.Contrast(im).enhance(1.18)
    im = ImageEnhance.Color(im).enhance(1.15)
    im = ImageEnhance.Sharpness(im).enhance(1.35)
    pixels = list(im.get_flattened_data()) if hasattr(im, "get_flattened_data") else list(im.getdata())

    lines = [
        "#ifndef ARGUS_SPLASH_HEADER_H",
        "#define ARGUS_SPLASH_HEADER_H",
        "#include <stdint.h>",
        "#include <pgmspace.h>",
        "",
        "#define ARGUS_SPLASH_W 240",
        "#define ARGUS_SPLASH_H 135",
        "",
        "static const uint16_t k_argus_splash_240x135[ARGUS_SPLASH_W * ARGUS_SPLASH_H] PROGMEM = {",
    ]
    for i in range(0, len(pixels), 16):
        row = ", ".join(f"0x{rgb888_to_rgb565(r, g, b):04X}" for r, g, b in pixels[i : i + 16])
        lines.append(f"    {row},")
    lines.append("};")
    lines.append("#endif /* ARGUS_SPLASH_H */")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote Cardputer ADV 240x135 RGB565 splash -> {out_path} ({len(pixels)*2} bytes)")


def generate_flipper_header(img: Image.Image, out_path: Path) -> None:
    # Tight crop around the eye for razor-sharp 128x46 1-bit rendering on Flipper Zero
    w, h = img.size
    crop = img.crop((int(w * 0.24), int(h * 0.18), int(w * 0.76), int(h * 0.69)))
    im = ImageOps.fit(crop.convert("L"), (128, 46), method=Image.Resampling.LANCZOS)
    im = ImageEnhance.Contrast(im).enhance(1.8)
    bw = im.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    raw = bytearray(128 * 46 // 8)
    for y in range(46):
        for x in range(128):
            if bw.getpixel((x, y)) > 0:
                raw[y * 16 + (x >> 3)] |= (0x80 >> (x & 7))

    lines = [
        "#ifndef ARGUS_FLIPPER_SPLASH_H",
        "#define ARGUS_FLIPPER_SPLASH_H",
        "#include <stdint.h>",
        "",
        "#define ARGUS_EYE_W 128u",
        "#define ARGUS_EYE_H 46u",
        "",
        "static const uint8_t k_argus_eye_128x46[736] = {",
    ]
    for i in range(0, len(raw), 16):
        row = ", ".join(f"0x{b:02X}" for b in raw[i : i + 16])
        lines.append(f"    {row},")
    lines.append("};")
    lines.append("#endif /* ARGUS_FLIPPER_SPLASH_H */")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote Flipper Zero 128x46 1-bit splash -> {out_path} ({len(raw)} bytes)")


def generate_readme_banner(img: Image.Image, out_path: Path) -> None:
    im = ImageOps.fit(img.convert("RGB"), (960, 540), method=Image.Resampling.LANCZOS)
    im.save(out_path, optimize=True)
    print(f"Wrote GitHub README banner -> {out_path}")


if __name__ == "__main__":
    src = Path(sys.argv[1])
    img = Image.open(src)
    generate_cardputer_header(img, ROOT / "firmware" / "cardputer_adv" / "src" / "argus_splash.h")
    generate_flipper_header(img, ROOT / "firmware" / "flipper_zero" / "argus_splash.h")
    generate_readme_banner(img, ROOT / "docs" / "argus_banner.png")
