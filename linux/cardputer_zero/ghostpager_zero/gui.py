"""Argus 2.4G Graphical UI (320x170) for M5Stack CardputerZero (Pygame/SDL2).

Matches the Cardputer ADV experience:
  - Animated Nano Banana Argus All-Seeing Eye splash screen + 3-note chime
  - Big-Card 7-Tool Carousel Launcher (Left/Right or a/d, Enter to open, 1-7 jump, Esc/backtick Home)
  - Full graphical views for all 7 tools:
      1. Pager (FHSS Chat + PTT Voice + Auto Dead-Drop)
      2. AirBridge (Flipper/ADV Turret Commander)
      3. Pocket Fax (Live 128x64 canvas + 8MP CSI Camera `/fax cam` + StreetPass)
      4. RF Geiger & 4-Power Foxhunt Waterfall
      5. AirSynth (QWERTY synth + drums with real speaker audio!)
      6. Phantom RF (XN297 / MiLight / Sniffer)
      7. HW Self-Test (Rabbit Labs 5V SPI probe + 16-Hop RPD bars)
"""

from __future__ import annotations

import argparse
from array import array
import math
import os
from pathlib import Path
import threading
import time
from typing import List, Optional, Tuple

from .cc1101_spidev import LinuxCC1101Radio, SUBGHZ_BANDS, autodetect_cc1101
from .deaddrop import DeadDropStore
from .nrf24_spidev import LinuxNRF24Radio
from .protocol import (
    AB_ALERT,
    AB_GPIO_SET,
    AB_HID_KEY,
    AB_IR_TX,
    AB_SYS_INFO,
    ADDR_BROADCAST,
    AirBridgeCmd,
    FAX_HEIGHT,
    FAX_WIDTH,
    HOP_COUNT,
    ISM_MAX_CH,
    ISM_MIN_CH,
)
from .suite import (
    SYNTH_DRUM_HIT,
    SYNTH_NOTE_ON,
    SynthEvent,
    fax_from_camera,
    fax_get_pixel,
    fax_ghost_stamp,
    midi_to_hz,
)
from .tui import GhostZeroNode
from .virtual_ether import UdpVirtualRadio

W, H = 320, 170
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

C_BG = (6, 4, 12)
C_BAR = (64, 16, 128)
C_CARD = (18, 16, 30)
C_WHITE = (245, 248, 255)
C_GREY = (150, 160, 180)
C_CYAN = (0, 235, 255)
C_PURPLE = (180, 70, 255)
C_MAGENTA = (245, 60, 220)
C_GREEN = (40, 240, 120)
C_YELLOW = (255, 220, 60)
C_ORANGE = (255, 145, 40)
C_RED = (255, 70, 80)

CAROUSEL = [
    ("pager", "Pager", "FHSS Chat & Voice", C_CYAN),
    ("airbridge", "AirBridge", "Turret Commander", C_ORANGE),
    ("fax", "Pocket Fax", "Camera & 1-Bit Art", C_MAGENTA),
    ("geiger", "RF Geiger", "2.4G Radar & Fox", C_GREEN),
    ("synth", "AirSynth", "QWERTY Jam Synth", C_YELLOW),
    ("phantom", "Phantom RF", "2.4G Gadget Lab", C_PURPLE),
    ("selftest", "HW Test", "5V nRF24 Probe", (180, 200, 220)),
    ("subghz", "Sub-GHz", "CC1101 315-915M", (0, 210, 255)),
]


class TonePlayer:
    """Lightweight stdlib sine/square tone synthesizer via pygame.mixer (safe no-op if audio unavailable)."""

    def __init__(self) -> None:
        self.ok = False
        try:
            import pygame

            pygame.mixer.init(frequency=22050, size=-16, channels=1, buffer=512)
            self.ok = True
        except Exception:
            self.ok = False

    def play(self, hz: float, ms: int = 60, volume: float = 0.25) -> None:
        if not self.ok or hz <= 0:
            return
        try:
            import pygame

            sr = 22050
            n = max(64, int(sr * ms / 1000.0))
            amp = int(32767 * volume)
            buf = array("h", [0] * n)
            w = 2.0 * math.pi * hz / sr
            for i in range(n):
                # Quick envelope to avoid clicks
                env = min(1.0, i / 40.0, (n - i) / 60.0)
                buf[i] = int(amp * env * math.sin(w * i))
            snd = pygame.mixer.Sound(buffer=buf.tobytes())
            snd.play()
        except Exception:
            pass


def draw_icon(surf, mode: str, cx: int, cy: int, col: Tuple[int, int, int]) -> None:
    import pygame

    if mode == "pager":
        pygame.draw.rect(surf, col, (cx - 18, cy - 12, 36, 22), 2, border_radius=5)
        pygame.draw.polygon(surf, col, [(cx - 9, cy + 10), (cx - 2, cy + 10), (cx - 11, cy + 18)])
        for dx in (-8, 0, 8):
            pygame.draw.circle(surf, col, (cx + dx, cy - 1), 2)
    elif mode == "airbridge":
        pygame.draw.circle(surf, col, (cx, cy), 15, 2)
        pygame.draw.circle(surf, col, (cx, cy), 7, 2)
        pygame.draw.line(surf, col, (cx - 21, cy), (cx + 21, cy), 2)
        pygame.draw.line(surf, col, (cx, cy - 21), (cx, cy + 21), 2)
    elif mode == "fax":
        pygame.draw.circle(surf, col, (cx, cy - 4), 13)
        pygame.draw.rect(surf, col, (cx - 13, cy - 4, 26, 16))
        pygame.draw.circle(surf, C_CARD, (cx - 5, cy - 5), 3)
        pygame.draw.circle(surf, C_CARD, (cx + 5, cy - 5), 3)
        pygame.draw.polygon(surf, C_CARD, [(cx - 8, cy + 12), (cx - 3, cy + 12), (cx - 5, cy + 7)])
        pygame.draw.polygon(surf, C_CARD, [(cx + 3, cy + 12), (cx + 8, cy + 12), (cx + 5, cy + 7)])
    elif mode == "geiger":
        pygame.draw.circle(surf, col, (cx, cy + 8), 4)
        for r in (11, 18, 25):
            rect = pygame.Rect(cx - r, cy + 8 - r, r * 2, r * 2)
            pygame.draw.arc(surf, col, rect, math.radians(30), math.radians(150), 2)
    elif mode == "synth":
        pygame.draw.rect(surf, col, (cx - 19, cy - 13, 38, 26), 2)
        pygame.draw.line(surf, col, (cx - 6, cy - 13), (cx - 6, cy + 13), 2)
        pygame.draw.line(surf, col, (cx + 6, cy - 13), (cx + 6, cy + 13), 2)
        pygame.draw.rect(surf, col, (cx - 11, cy - 13, 7, 15))
        pygame.draw.rect(surf, col, (cx + 2, cy - 13, 7, 15))
    elif mode == "phantom":
        pygame.draw.line(surf, col, (cx - 14, cy - 12), (cx + 14, cy + 12), 2)
        pygame.draw.line(surf, col, (cx + 14, cy - 12), (cx - 14, cy + 12), 2)
        for dx, dy in ((-14, -12), (14, -12), (-14, 12), (14, 12)):
            pygame.draw.circle(surf, col, (cx + dx, cy + dy), 6, 2)
        pygame.draw.rect(surf, col, (cx - 5, cy - 5, 10, 10))
    elif mode == "subghz":
        pygame.draw.line(surf, col, (cx, cy - 17), (cx, cy + 17), 2)
        pygame.draw.line(surf, col, (cx - 12, cy + 17), (cx, cy - 2), 2)
        pygame.draw.line(surf, col, (cx + 12, cy + 17), (cx, cy - 2), 2)
        pygame.draw.circle(surf, col, (cx, cy - 17), 3)
        for r in (10, 18):
            rect = pygame.Rect(cx - r, cy - 17 - r, r * 2, r * 2)
            pygame.draw.arc(surf, col, rect, math.radians(-30), math.radians(30), 2)
            pygame.draw.arc(surf, col, rect, math.radians(150), math.radians(210), 2)
    else:
        pygame.draw.rect(surf, col, (cx - 13, cy - 13, 26, 26), 2)
        for off in (-7, 0, 7):
            pygame.draw.line(surf, col, (cx - 19, cy + off), (cx - 13, cy + off), 2)
            pygame.draw.line(surf, col, (cx + 13, cy + off), (cx + 19, cy + off), 2)
            pygame.draw.line(surf, col, (cx + off, cy - 19), (cx + off, cy - 13), 2)
            pygame.draw.line(surf, col, (cx + off, cy + 13), (cx + off, cy + 19), 2)
        pygame.draw.lines(surf, col, False, [(cx - 6, cy), (cx - 1, cy + 5), (cx + 7, cy - 5)], 2)


def run_gui(args: argparse.Namespace) -> None:
    import pygame

    pygame.init()
    # Fullscreen on CardputerZero (320x170 native), windowed on desktop
    is_linux = os.name == "posix"
    flags = pygame.FULLSCREEN if (is_linux and not args.windowed) else 0
    screen = pygame.display.set_mode((W, H), flags)
    pygame.display.set_caption("Argus 2.4G")
    pygame.mouse.set_visible(False)
    clock = pygame.time.Clock()
    tone = TonePlayer()

    f_title = pygame.font.SysFont("dejavusans", 22, bold=True)
    f_med = pygame.font.SysFont("dejavusans", 14, bold=True)
    f_sm = pygame.font.SysFont("dejavusansmono", 11)
    f_xs = pygame.font.SysFont("dejavusansmono", 10)

    # ---- 1. Nano Banana Argus Eye Splash Screen ----
    splash_path = ASSETS_DIR / "argus_splash_320x170.png"
    splash_img = None
    if splash_path.exists():
        try:
            splash_img = pygame.image.load(str(splash_path)).convert()
            if splash_img.get_size() != (W, H):
                splash_img = pygame.transform.smoothscale(splash_img, (W, H))
        except Exception:
            splash_img = None

    chime = {2: 523, 7: 659, 12: 1047}
    for frame in range(30):
        skip = False
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                pygame.quit()
                return
            if ev.type == pygame.KEYDOWN and frame > 4:
                skip = True
        if skip:
            break
        if frame in chime:
            tone.play(chime[frame], 70)

        screen.fill((4, 2, 10))
        if splash_img is not None:
            reveal_h = min(H, (frame + 1) * 18) if frame < 10 else H
            top = (H - reveal_h) // 2
            screen.set_clip(pygame.Rect(0, top, W, reveal_h))
            screen.blit(splash_img, (0, 0))
            screen.set_clip(None)

        # Corner tactical reticles
        for rx, ry, dx, dy in ((6, 6, 14, 14), (W - 7, 6, -14, 14), (6, H - 7, 14, -14), (W - 7, H - 7, -14, -14)):
            pygame.draw.line(screen, C_CYAN, (rx, ry), (rx + dx, ry), 2)
            pygame.draw.line(screen, C_CYAN, (rx, ry), (rx, ry + dy), 2)

        if frame >= 5:
            t1 = f_title.render("A R G U S", True, C_WHITE)
            t2 = f_xs.render("2.4 GHz RF MULTI-TOOL", True, C_CYAN)
            screen.blit(t1, (W // 2 - t1.get_width() // 2, 118))
            screen.blit(t2, (W // 2 - t2.get_width() // 2, 145))

        pygame.display.flip()
        clock.tick(18)

    # ---- 2. Initialize Radio + Dead-Drop Node ----
    if args.virtual:
        radio = UdpVirtualRadio(slot=args.slot)
    else:
        try:
            radio = LinuxNRF24Radio(spi_bus=args.spi_bus, spi_dev=args.spi_dev, ce_gpio=args.ce_gpio)
        except Exception:
            try:
                alt = 0 if args.spi_dev == 1 else 1
                radio = LinuxNRF24Radio(spi_bus=args.spi_bus, spi_dev=alt, ce_gpio=args.ce_gpio)
                args.spi_dev = alt
            except Exception:
                args.virtual = True
                radio = UdpVirtualRadio(slot=args.slot)

    store = DeadDropStore(Path(args.db))
    chat_log: List[Tuple[str, Tuple[int, int, int]]] = [("Argus Zero ready!", C_YELLOW)]
    ab_last = "(ready)"
    synth_last = "Keys z..m / q..i / 1..4"

    def on_log(msg: str) -> None:
        nonlocal ab_last, synth_last
        col = C_GREEN
        if msg.startswith("[AB RESP"):
            ab_last = msg.replace("[AB RESP ", "")[:30]
            col = C_YELLOW
            tone.play(1320, 45)
        elif msg.startswith("[AIRSYNTH"):
            synth_last = msg[:32]
            col = C_YELLOW
        elif msg.startswith("* BEACON"):
            col = C_MAGENTA
        elif msg.startswith("[POCKET FAX"):
            msg = "PocketFax RX complete!"
            col = C_CYAN
            tone.play(1568, 60)
        elif msg.startswith("[STREETPASS"):
            col = C_MAGENTA
        else:
            tone.play(1760, 35)
        chat_log.append((msg.splitlines()[0][:38], col))
        if len(chat_log) > 20:
            chat_log.pop(0)

    node = GhostZeroNode(radio, room=args.room, node_id=args.id, callsign=args.callsign, store=store, on_log=on_log)
    node.fax_fb = fax_ghost_stamp()

    # Auto-detect optional CC1101 Sub-GHz board sharing the SPI bus
    cc_radio: Optional[LinuxCC1101Radio] = None
    if not args.virtual:
        cc_radio = autodetect_cc1101(exclude_dev=(args.spi_bus, args.spi_dev))
        if cc_radio is not None:
            sw = (node.profile.rf_addr[0] << 8) | node.profile.rf_addr[1]
            cc_radio.init(band_idx=1, sync_word=sw)
    sub_band_idx = 1
    sub_scan = None
    last_sub_t = 0.0
    sub_status = "Ready"

    stop_ev = threading.Event()

    def rx_worker() -> None:
        while not stop_ev.is_set():
            if active_mode not in ("geiger", "selftest"):
                node.poll()
            time.sleep(0.015)

    active_mode = "menu"
    menu_idx = 0
    input_buf = ""
    selftest_rep = None
    geiger_bins = [0] * 16
    geiger_peak = 31
    geiger_energy = 0
    fox_tx = False
    last_geiger_t = 0.0
    last_fox_t = 0.0
    ab_gpio_state = 0

    worker = threading.Thread(target=rx_worker, daemon=True)
    worker.start()

    def draw_topbar(label: str, right: str) -> None:
        pygame.draw.rect(screen, C_BAR, (0, 0, W, 24))
        rf_str = "VIRT" if args.virtual else ("RF" if node.radio_ok else "NO-RF")
        left_s = f_med.render(f"{label} CH:{node.current_channel:02d} {rf_str}", True, C_WHITE)
        right_s = f_med.render(right, True, C_CYAN)
        screen.blit(left_s, (8, 4))
        screen.blit(right_s, (W - right_s.get_width() - 8, 4))

    def enter_tool(mode_name: str) -> None:
        nonlocal active_mode, selftest_rep, fox_tx
        fox_tx = False
        active_mode = mode_name
        if mode_name == "selftest":
            selftest_rep = node.radio.self_test(node.profile.hop_table)

    running = True
    try:
        while running:
            now = time.monotonic()

            if active_mode == "subghz" and cc_radio is not None and (now - last_sub_t) >= 0.30:
                last_sub_t = now
                sub_scan = cc_radio.scan_band(sub_band_idx)

            if active_mode == "geiger":
                node.poll()
                if fox_tx and (now - last_fox_t) >= 1.2:
                    last_fox_t = now
                    node.send_foxhunt_burst()
                if (now - last_geiger_t) >= 0.22:
                    last_geiger_t = now
                    if hasattr(node.radio, "sample_rpd") and not args.virtual:
                        bins = []
                        peak_c, peak_v, total = ISM_MIN_CH, 0, 0
                        for b in range(16):
                            hits = 0
                            base = ISM_MIN_CH + b * 5
                            for off in range(5):
                                ch = base + off
                                if ch <= ISM_MAX_CH and node.radio.sample_rpd(ch):
                                    hits += 1
                                    total += 1
                                    if hits >= peak_v:
                                        peak_v, peak_c = hits, ch
                            bins.append(hits)
                        geiger_bins = bins
                        geiger_peak = peak_c
                        geiger_energy = min(100, int(total * 100 / 30))
                        node.radio.set_channel(node.current_channel)
                        node.radio.start_rx()
                    else:
                        geiger_bins = [int((math.sin(now * 3 + i) + 1) * 2) for i in range(16)]
                        geiger_energy = sum(geiger_bins) * 2
                    if geiger_energy > 18:
                        tone.play(350 + geiger_peak * 18 + geiger_energy * 5, 18, 0.15)

            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running = False
                    break
                if ev.type != pygame.KEYDOWN:
                    continue

                k = ev.key
                ch = ev.unicode

                if k in (pygame.K_ESCAPE, pygame.K_BACKQUOTE):
                    if active_mode == "menu":
                        running = False
                    else:
                        active_mode = "menu"
                        tone.play(700, 15)
                    continue

                if active_mode == "menu":
                    if k in (pygame.K_LEFT, pygame.K_a, pygame.K_COMMA):
                        menu_idx = (menu_idx - 1) % len(CAROUSEL)
                        tone.play(900, 12, 0.15)
                    elif k in (pygame.K_RIGHT, pygame.K_d, pygame.K_SLASH):
                        menu_idx = (menu_idx + 1) % len(CAROUSEL)
                        tone.play(1100, 12, 0.15)
                    elif k in (pygame.K_RETURN, pygame.K_SPACE):
                        enter_tool(CAROUSEL[menu_idx][0])
                        tone.play(1320, 20, 0.18)
                    elif ch in "12345678":
                        menu_idx = int(ch) - 1
                        enter_tool(CAROUSEL[menu_idx][0])
                elif active_mode == "pager":
                    if k == pygame.K_BACKSPACE:
                        input_buf = input_buf[:-1]
                    elif k == pygame.K_RETURN:
                        txt = input_buf.strip()
                        input_buf = ""
                        if txt == "/ping":
                            node.send_beacon()
                            chat_log.append(("> Beacon TX", C_CYAN))
                        elif txt == "/sync":
                            node.send_deaddrop_req(0)
                            chat_log.append(("> DeadDrop SyncReq", C_CYAN))
                        elif txt == "/ptt":
                            node.send_voice_burst(880.0, 6)
                            chat_log.append(("> PTT Voice TX", C_CYAN))
                        elif txt.startswith("/room ") and len(txt) > 6:
                            node.set_room(txt[6:].strip())
                            chat_log.append((f"Room -> {node.room_name}", C_YELLOW))
                        elif txt:
                            node.send_chat(txt)
                            chat_log.append((f"> {txt}", C_CYAN))
                    elif ch and 32 <= ord(ch) < 127 and len(input_buf) < 120:
                        input_buf += ch
                elif active_mode == "airbridge":
                    if ch == "a":
                        node.send_airbridge_cmd(1, AirBridgeCmd(AB_ALERT, 1))
                        ab_last = "TX ALERT -> #1"
                    elif ch == "s":
                        node.send_airbridge_cmd(1, AirBridgeCmd(AB_SYS_INFO, 0))
                        ab_last = "TX SYSINFO -> #1"
                    elif ch == "i":
                        node.send_airbridge_cmd(1, AirBridgeCmd(AB_IR_TX, 0, bytes([0x04, 0x00, 0x08, 0x00])))
                        ab_last = "TX NEC-IR -> #1"
                    elif ch == "g":
                        ab_gpio_state ^= 1
                        node.send_airbridge_cmd(1, AirBridgeCmd(AB_GPIO_SET, 0, bytes([ab_gpio_state])))
                        ab_last = f"TX PC0={ab_gpio_state} -> #1"
                    elif ch == "t":
                        node.send_airbridge_cmd(1, AirBridgeCmd(AB_HID_KEY, 1, b"OK\n"))
                        ab_last = "TX HID TYPE -> #1"
                elif active_mode == "fax":
                    if ch == "g":
                        node.fax_fb = fax_ghost_stamp()
                    elif ch == "c":
                        node.fax_fb = bytearray(len(node.fax_fb))
                    elif ch == "p":
                        snap = fax_from_camera()
                        if snap is not None:
                            node.fax_fb = snap
                            tone.play(1400, 40)
                    elif ch == "s":
                        node.send_fax_image(node.fax_fb)
                        node.send_streetpass(tag="ZERO")
                        tone.play(1200, 50)
                elif active_mode == "geiger":
                    if ch == "f":
                        fox_tx = not fox_tx
                elif active_mode == "synth":
                    low = "zxcvbnm,"
                    high = "qwertyui"
                    scale = (0, 2, 4, 5, 7, 9, 11, 12)
                    if ch in "1234":
                        d = int(ch) - 1
                        dhz = (95, 240, 1800, 620)[d]
                        tone.play(dhz, 35, 0.3)
                        node.send_synth(SynthEvent(SYNTH_DRUM_HIT, 0, d, 120, 40))
                        synth_last = f"TX Drum {('KICK','SNARE','HAT','CLAP')[d]}"
                    elif ch and ch in low:
                        n = 60 + scale[low.index(ch)]
                        tone.play(midi_to_hz(n), 80, 0.25)
                        node.send_synth(SynthEvent(SYNTH_NOTE_ON, 0, n, 110, 80))
                        synth_last = f"TX Note {n} ({midi_to_hz(n)}Hz)"
                    elif ch and ch in high:
                        n = 72 + scale[high.index(ch)]
                        tone.play(midi_to_hz(n), 80, 0.25)
                        node.send_synth(SynthEvent(SYNTH_NOTE_ON, 0, n, 110, 80))
                        synth_last = f"TX Note {n} ({midi_to_hz(n)}Hz)"
                elif active_mode == "subghz":
                    if k == pygame.K_RETURN:
                        if cc_radio is not None:
                            cc_radio.close()
                        cc_radio = autodetect_cc1101(exclude_dev=(args.spi_bus, args.spi_dev))
                        if cc_radio is not None:
                            sw = (node.profile.rf_addr[0] << 8) | node.profile.rf_addr[1]
                            cc_radio.init(band_idx=sub_band_idx, sync_word=sw)
                    elif ch == "b" and cc_radio is not None:
                        sub_band_idx = (sub_band_idx + 1) % len(SUBGHZ_BANDS)
                        cc_radio.set_freq_hz(SUBGHZ_BANDS[sub_band_idx][1])
                        last_sub_t = 0.0
                    elif ch == "p" and cc_radio is not None:
                        from .protocol import FLAG_BROADCAST, GhostFrame, MSG_CHAT, PROTO_VERSION, frame_seal
                        f = GhostFrame(PROTO_VERSION, FLAG_BROADCAST, MSG_CHAT, 0, node.node_id, ADDR_BROADCAST, node.next_seq, b"ARGUS-SUBG")
                        node.next_seq += 1
                        ok = cc_radio.tx_frame(frame_seal(node.profile, f))
                        sub_status = "SubG TX OK!" if ok else "SubG TX ERR"
                        tone.play(1480 if ok else 320, 45)
                elif active_mode == "selftest":
                    if k == pygame.K_RETURN:
                        selftest_rep = node.radio.self_test(node.profile.hop_table)

            # ---- Render Current Screen (320x170) ----
            screen.fill(C_BG)

            if active_mode == "menu":
                m_key, m_title, m_sub, accent = CAROUSEL[menu_idx]
                draw_topbar("ARGUS", f"{menu_idx + 1}/{len(CAROUSEL)}")

                # Left/Right Carousel arrows
                pygame.draw.polygon(screen, accent, [(8, 86), (22, 74), (22, 98)])
                pygame.draw.polygon(screen, accent, [(W - 8, 86), (W - 22, 74), (W - 22, 98)])

                # Center Hero Card (x=30..290, w=260, h=110)
                card = pygame.Rect(30, 32, 260, 110)
                pygame.draw.rect(screen, C_CARD, card, border_radius=12)
                pygame.draw.rect(screen, accent, card, 2, border_radius=12)

                draw_icon(screen, m_key, 70, 74, accent)

                # Clipped right text column
                screen.set_clip(pygame.Rect(104, 38, 180, 72))
                ts = f_title.render(m_title, True, C_WHITE)
                ss = f_med.render(m_sub, True, accent)
                screen.blit(ts, (108, 48))
                screen.blit(ss, (108, 80))
                screen.set_clip(None)

                pygame.draw.line(screen, (55, 50, 85), (42, 114), (278, 114), 1)
                ft = f_xs.render(f"Room: {node.room_name[:14]}  |  [Enter] Open", True, C_GREY)
                screen.blit(ft, (W // 2 - ft.get_width() // 2, 121))

                # Pagination dots
                dots_w = (len(CAROUSEL) - 1) * 18
                sx = W // 2 - dots_w // 2
                for i in range(len(CAROUSEL)):
                    if i == menu_idx:
                        pygame.draw.circle(screen, accent, (sx + i * 18, 156), 5)
                    else:
                        pygame.draw.circle(screen, (90, 95, 115), (sx + i * 18, 156), 3, 1)

            elif active_mode == "pager":
                draw_topbar("PAGER", "Esc:Menu")
                y = 28
                for text, col in chat_log[-7:]:
                    screen.blit(f_sm.render(text[:40], True, col), (6, y))
                    y += 16
                pygame.draw.line(screen, C_BAR, (0, 144), (W, 144), 2)
                inp = f_med.render(f"> {input_buf[-28:]}_", True, C_CYAN)
                screen.blit(inp, (6, 148))

            elif active_mode == "airbridge":
                draw_topbar("AIRBRIDGE", "Esc:Menu")
                lines = [
                    ("Target: Flipper Zero (#1)", C_WHITE),
                    ("[a] Alert (Vibro+LED)   [s] SysInfo", C_CYAN),
                    ("[i] NEC IR Blast        [g] GPIO PC0", C_CYAN),
                    ("[t] USB-HID Type 'OK'", C_CYAN),
                    (f"Resp: {ab_last}", C_YELLOW),
                ]
                for idx, (t, col) in enumerate(lines):
                    screen.blit(f_med.render(t, True, col), (10, 32 + idx * 25))

            elif active_mode == "fax":
                draw_topbar("POCKET FAX", "Esc:Menu")
                # Centered 128x64 canvas with cyan ink
                ox, oy = 96, 30
                pygame.draw.rect(screen, C_MAGENTA, (ox - 2, oy - 2, FAX_WIDTH + 4, FAX_HEIGHT + 4), 1)
                for y in range(FAX_HEIGHT):
                    for x in range(FAX_WIDTH):
                        if fax_get_pixel(node.fax_fb, x, y):
                            screen.set_at((ox + x, oy + y), C_CYAN)
                screen.blit(f_sm.render(f"RX chunks:{node.fax_rx_count}  Badges:{len(node.streetpass_badges)}", True, C_YELLOW), (10, 108))
                screen.blit(f_sm.render("[p]8MP Cam  [s]Send Fax  [g]Stamp  [c]Clr", True, C_GREY), (10, 134))

            elif active_mode == "geiger":
                draw_topbar("FOX-TX" if fox_tx else "RF GEIGER", "Esc:Menu")
                fox_pct = node.fox.score()
                screen.blit(f_med.render(f"RF:{geiger_energy:3d}%  Peak:{geiger_peak:02d}MHz  Fox:{fox_pct:3d}%", True, C_WHITE), (8, 28))
                for i in range(16):
                    bh = min(68, geiger_bins[i] * 13 + 4)
                    col = C_RED if geiger_bins[i] >= 4 else (C_YELLOW if geiger_bins[i] >= 2 else C_GREEN)
                    pygame.draw.rect(screen, col, (12 + i * 19, 120 - bh, 14, bh))
                pygame.draw.rect(screen, C_WHITE, (12, 128, 296, 12), 1)
                pygame.draw.rect(screen, C_MAGENTA, (14, 130, int(292 * fox_pct / 100), 8))
                screen.blit(f_sm.render(f"[f] Foxhunt 4-Power TX: {'ON' if fox_tx else 'OFF'}", True, C_GREY), (12, 147))

            elif active_mode == "synth":
                draw_topbar("AIRSYNTH", "Esc:Menu")
                screen.blit(f_med.render("Low C4-C5:  z x c v b n m ,", True, C_CYAN), (12, 34))
                screen.blit(f_med.render("High C5-C6: q w e r t y u i", True, C_CYAN), (12, 58))
                screen.blit(f_med.render("Drums: [1]K [2]S [3]H [4]C", True, C_YELLOW), (12, 82))
                screen.blit(f_med.render(synth_last, True, C_WHITE), (12, 122))

            elif active_mode == "phantom":
                draw_topbar("PHANTOM RF", "Esc:Menu")
                screen.blit(f_med.render("2.4 GHz Protocol Lab (XN297 / MiLight)", True, C_PURPLE), (10, 36))
                screen.blit(f_sm.render("CLI mode ('argus') exposes full raw packet", True, C_WHITE), (10, 68))
                screen.blit(f_sm.render("scripting & Dead-Drop SQLite inspection.", True, C_WHITE), (10, 86))
                screen.blit(f_sm.render(f"Active RF_ADDR: {node.profile.rf_addr.hex().upper()}", True, C_CYAN), (10, 120))

            elif active_mode == "subghz":
                draw_topbar("SUB-GHZ", "Esc:Menu")
                if cc_radio is None:
                    screen.blit(f_med.render("CC1101: Not Detected", True, C_YELLOW), (12, 36))
                    screen.blit(f_sm.render("Plug CC1101 on SPI + free CS pin,", True, C_WHITE), (12, 66))
                    screen.blit(f_sm.render("then press [Enter] to auto-probe.", True, C_WHITE), (12, 86))
                    screen.blit(f_sm.render("[Enter] Re-probe        [Esc] Carousel", True, C_CYAN), (12, 138))
                else:
                    bname = SUBGHZ_BANDS[sub_band_idx][0]
                    pk_dbm = sub_scan.peak_dbm if sub_scan else -110
                    pk_mhz = (sub_scan.peak_hz / 1e6) if sub_scan else (SUBGHZ_BANDS[sub_band_idx][1] / 1e6)
                    screen.blit(f_med.render(f"{bname} spidev{cc_radio.spi_bus}.{cc_radio.spi_dev} Pk:{pk_dbm}dBm", True, C_GREEN), (10, 28))
                    if sub_scan:
                        for i, dbm in enumerate(sub_scan.bin_dbm[:16]):
                            bh = max(4, min(68, int((dbm + 115) * 68 / 90)))
                            col = C_RED if dbm > -55 else (C_YELLOW if dbm > -80 else C_CYAN)
                            pygame.draw.rect(screen, col, (12 + i * 19, 124 - bh, 14, bh))
                    screen.blit(f_sm.render(f"Peak:{pk_mhz:.2f}MHz  {sub_status}", True, C_WHITE), (12, 130))
                    screen.blit(f_sm.render("[b]Band  [p]Beacon TX  [Esc] Carousel", True, C_GREY), (12, 148))

            elif active_mode == "selftest":
                draw_topbar("HW SELF-TEST", "Esc:Menu")
                if selftest_rep is not None:
                    ok_col = C_GREEN if selftest_rep.passed else C_RED
                    screen.blit(
                        f_med.render(
                            f"SPI:{'OK' if selftest_rep.spi_alive else 'FAIL'} ST=0x{selftest_rep.status_byte:02X} REG:{'OK' if selftest_rep.reg_rw_ok else 'ERR'} PWR:{'OK' if selftest_rep.pwr_up_ok else 'ERR'}",
                            True,
                            ok_col,
                        ),
                        (10, 30),
                    )
                    screen.blit(
                        f_sm.render(f"Dev: spidev{args.spi_bus}.{args.spi_dev}  CE: GPIO{args.ce_gpio}  OVERALL: {'PASS' if selftest_rep.passed else 'FAIL'}", True, C_WHITE),
                        (10, 54),
                    )
                    for i, hits in enumerate(selftest_rep.hop_rpd[:16]):
                        bh = min(56, hits * 9 + 4)
                        col = C_RED if hits >= 5 else (C_YELLOW if hits >= 2 else C_GREEN)
                        pygame.draw.rect(screen, col, (12 + i * 19, 138 - bh, 14, bh))
                screen.blit(f_sm.render("[Enter] Re-scan        [Esc] Carousel", True, C_GREY), (12, 148))

            pygame.display.flip()
            clock.tick(30)
    finally:
        stop_ev.set()
        worker.join(timeout=0.5)
        if cc_radio is not None:
            cc_radio.close()
        radio.close()
        store.close()
        pygame.quit()


def main() -> None:
    ap = argparse.ArgumentParser(description="Argus 2.4G Graphical Carousel UI for CardputerZero")
    ap.add_argument("--room", default="night-owl-42")
    ap.add_argument("--id", type=int, default=3)
    ap.add_argument("--callsign", default="CP-ZERO")
    ap.add_argument("--virtual", action="store_true")
    ap.add_argument("--slot", type=int, default=0)
    ap.add_argument("--spi-bus", type=int, default=0)
    ap.add_argument("--spi-dev", type=int, default=1)
    ap.add_argument("--ce-gpio", type=int, default=22)
    ap.add_argument("--windowed", action="store_true", help="Run in 320x170 window (for desktop testing)")
    ap.add_argument("--db", default=str(Path.home() / ".ghostpager" / "deaddrop.db"))
    args = ap.parse_args()
    run_gui(args)


if __name__ == "__main__":
    main()
