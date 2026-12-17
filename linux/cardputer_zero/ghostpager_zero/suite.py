"""GhostSuite extended Python modules — byte-exact match with core/libghost/src/ghost_suite.c & ghost_phantom.c."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from .protocol import (
    ADDR_BROADCAST,
    FAX_BYTES,
    FAX_CHUNK_DATA,
    FAX_HEIGHT,
    FAX_TOTAL_CHUNKS,
    FAX_WIDTH,
    FRAG_DATA_MAX,
)

# ==================== 1. IMA-ADPCM 4-bit Voice ====================

ADPCM_SAMPLES_PER_FRAME = 32

_IMA_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)
_IMA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)


class ADPCMState:
    def __init__(self, predictor: int = 0, step_index: int = 0):
        self.predictor = predictor
        self.step_index = step_index

    def _encode_sample(self, sample: int) -> int:
        step = _IMA_STEP_TABLE[self.step_index]
        diff = sample - self.predictor
        nibble = 0
        if diff < 0:
            nibble = 8
            diff = -diff
        vpdiff = step >> 3
        if diff >= step:
            nibble |= 4
            diff -= step
            vpdiff += step
        if diff >= (step >> 1):
            nibble |= 2
            diff -= step >> 1
            vpdiff += step >> 1
        if diff >= (step >> 2):
            nibble |= 1
            vpdiff += step >> 2
        pred = self.predictor + (-vpdiff if (nibble & 8) else vpdiff)
        self.predictor = max(-32768, min(32767, pred))
        self.step_index = max(0, min(88, self.step_index + _IMA_INDEX_TABLE[nibble]))
        return nibble

    def _decode_sample(self, nibble: int) -> int:
        step = _IMA_STEP_TABLE[self.step_index]
        vpdiff = step >> 3
        if nibble & 4:
            vpdiff += step
        if nibble & 2:
            vpdiff += step >> 1
        if nibble & 1:
            vpdiff += step >> 2
        pred = self.predictor + (-vpdiff if (nibble & 8) else vpdiff)
        self.predictor = max(-32768, min(32767, pred))
        self.step_index = max(0, min(88, self.step_index + _IMA_INDEX_TABLE[nibble & 0x0F]))
        return self.predictor

    def encode_frame(self, pcm: List[int]) -> bytes:
        out = bytearray(FRAG_DATA_MAX)
        struct.pack_into("<hB", out, 0, self.predictor, self.step_index)
        for i in range(0, ADPCM_SAMPLES_PER_FRAME, 2):
            lo = self._encode_sample(pcm[i])
            hi = self._encode_sample(pcm[i + 1])
            out[3 + (i >> 1)] = (lo & 0x0F) | ((hi & 0x0F) << 4)
        return bytes(out)

    @staticmethod
    def decode_frame(payload: bytes) -> Optional[List[int]]:
        if len(payload) < FRAG_DATA_MAX:
            return None
        pred, idx = struct.unpack_from("<hB", payload, 0)
        st = ADPCMState(pred, max(0, min(88, idx)))
        pcm: List[int] = []
        for i in range(ADPCM_SAMPLES_PER_FRAME // 2):
            b = payload[3 + i]
            pcm.append(st._decode_sample(b & 0x0F))
            pcm.append(st._decode_sample((b >> 4) & 0x0F))
        return pcm


def make_test_tone_frames(freq_hz: float = 880.0, num_frames: int = 8) -> List[bytes]:
    enc = ADPCMState()
    frames = []
    for f in range(num_frames):
        pcm = [
            int(12000.0 * math.sin(2.0 * math.pi * freq_hz * ((f * 32 + i) / 8000.0)))
            for i in range(ADPCM_SAMPLES_PER_FRAME)
        ]
        frames.append(enc.encode_frame(pcm))
    return frames


# ==================== 2. Pocket Fax & StreetPass ====================

@dataclass
class FaxChunk:
    fax_id: int
    chunk_idx: int
    flags: int
    data: bytes

    def encode(self) -> bytes:
        return struct.pack("<BBB", self.fax_id, self.chunk_idx, self.flags) + self.data[:FAX_CHUNK_DATA].ljust(FAX_CHUNK_DATA, b"\x00")

    @classmethod
    def decode(cls, data: bytes) -> Optional["FaxChunk"]:
        if len(data) < FRAG_DATA_MAX or data[1] >= FAX_TOTAL_CHUNKS:
            return None
        return cls(data[0], data[1], data[2], data[3 : 3 + FAX_CHUNK_DATA])


def fax_set_pixel(fb: bytearray, x: int, y: int, on: bool) -> None:
    if 0 <= x < FAX_WIDTH and 0 <= y < FAX_HEIGHT:
        idx = y * (FAX_WIDTH // 8) + (x >> 3)
        mask = 0x80 >> (x & 7)
        if on:
            fb[idx] |= mask
        else:
            fb[idx] &= (~mask & 0xFF)


def fax_get_pixel(fb: bytes | bytearray, x: int, y: int) -> bool:
    if 0 <= x < FAX_WIDTH and 0 <= y < FAX_HEIGHT:
        idx = y * (FAX_WIDTH // 8) + (x >> 3)
        return bool(fb[idx] & (0x80 >> (x & 7)))
    return False


def fax_dither_gray(gray: bytearray) -> bytearray:
    """Floyd-Steinberg dithering of a 128x64 8-bit grayscale array -> 1024B 1-bit framebuffer."""
    fb = bytearray(FAX_BYTES)
    g = list(gray[: FAX_WIDTH * FAX_HEIGHT])
    for y in range(FAX_HEIGHT):
        for x in range(FAX_WIDTH):
            pos = y * FAX_WIDTH + x
            old_v = g[pos]
            new_v = 255 if old_v >= 128 else 0
            fax_set_pixel(fb, x, y, new_v == 0)
            err = old_v - new_v
            if x + 1 < FAX_WIDTH:
                g[pos + 1] = max(0, min(255, g[pos + 1] + (err * 7) // 16))
            if y + 1 < FAX_HEIGHT:
                if x > 0:
                    g[pos + FAX_WIDTH - 1] = max(0, min(255, g[pos + FAX_WIDTH - 1] + (err * 3) // 16))
                g[pos + FAX_WIDTH] = max(0, min(255, g[pos + FAX_WIDTH] + (err * 5) // 16))
                if x + 1 < FAX_WIDTH:
                    g[pos + FAX_WIDTH + 1] = max(0, min(255, g[pos + FAX_WIDTH + 1] + err // 16))
    return fb


def fax_ghost_stamp() -> bytearray:
    art = [
        "....######....",
        "..##########..",
        ".############.",
        ".###..##..###.",
        ".###..##..###.",
        ".############.",
        ".############.",
        ".############.",
        ".############.",
        ".###..##..###.",
        ".##...##...##.",
        ".#..........#.",
    ]
    fb = bytearray(FAX_BYTES)
    for x in range(2, 126):
        fax_set_pixel(fb, x, 2, True)
        fax_set_pixel(fb, x, 61, True)
    for y in range(2, 62):
        fax_set_pixel(fb, 2, y, True)
        fax_set_pixel(fb, 125, y, True)
    for r, row in enumerate(art):
        for c, ch in enumerate(row):
            if ch == "#":
                for dy in range(3):
                    for dx in range(3):
                        fax_set_pixel(fb, 43 + c * 3 + dx, 14 + r * 3 + dy, True)
    return fb


def fax_from_image_file(path: Path) -> Optional[bytearray]:
    """Convert any PNG/JPG image (or CardputerZero IMX219 capture) to a dithered 128x64 1-bit Fax."""
    try:
        from PIL import Image  # type: ignore

        img = Image.open(path).convert("L").resize((FAX_WIDTH, FAX_HEIGHT))
        return fax_dither_gray(bytearray(img.tobytes()))
    except Exception:
        return None


def fax_from_camera() -> Optional[bytearray]:
    """Capture a photo from CardputerZero's Sony IMX219 CSI camera via rpicam-still."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "snap.jpg"
        try:
            subprocess.run(
                ["rpicam-still", "-n", "-t", "300", "--width", "320", "--height", "160", "-o", str(out)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return fax_from_image_file(out)
        except Exception:
            return None


def fax_render_ascii(fb: bytes | bytearray, step_x: int = 2, step_y: int = 4) -> str:
    """Compact half-block preview that fits cleanly even on CardputerZero's 320x170 terminal."""
    lines = []
    for y in range(0, FAX_HEIGHT, step_y):
        row = []
        for x in range(0, FAX_WIDTH, step_x):
            top = fax_get_pixel(fb, x, y)
            bot = fax_get_pixel(fb, x, min(FAX_HEIGHT - 1, y + step_y // 2))
            if top and bot:
                row.append("#")
            elif top:
                row.append("^")
            elif bot:
                row.append(".")
            else:
                row.append(" ")
        lines.append("".join(row))
    return "\n".join(lines)


@dataclass
class StreetPass:
    badge_id: int
    icon_id: int
    callsign: str
    tag: str

    def encode(self) -> bytes:
        cs = self.callsign.encode("utf-8")[:11].ljust(12, b"\x00")
        tg = self.tag.encode("utf-8")[:4].ljust(4, b"\x00")
        return struct.pack("<HB", self.badge_id & 0xFFFF, self.icon_id & 0xFF) + cs + tg

    @classmethod
    def decode(cls, data: bytes) -> Optional["StreetPass"]:
        if len(data) < 15:
            return None
        bid, iid = struct.unpack_from("<HB", data, 0)
        cs = data[3:15].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        tg = data[15:19].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        return cls(bid, iid, cs, tg)


# ==================== 3. 4-Power Foxhunt Tracker ====================

class FoxhuntTracker:
    def __init__(self, target_id: int = ADDR_BROADCAST):
        self.target_id = target_id
        self.last_seen: Dict[int, float] = {}

    def record(self, src_id: int, tx_power: int) -> None:
        if self.target_id not in (0, ADDR_BROADCAST, src_id):
            return
        self.last_seen[max(0, min(3, tx_power))] = time.monotonic()

    def score(self) -> int:
        weights = (40, 28, 18, 14)
        now = time.monotonic()
        total = 0.0
        for p, w in enumerate(weights):
            ts = self.last_seen.get(p)
            if ts is not None and (now - ts) < 6.0:
                total += w * (6.0 - (now - ts)) / 6.0
        return min(100, int(total))


# ==================== 4. AirSynth Wireless Jam ====================

SYNTH_NOTE_ON = 0
SYNTH_NOTE_OFF = 1
SYNTH_DRUM_HIT = 2
SYNTH_CLOCK = 3
SYNTH_CC_TILT = 4

_MIDI_HZ = (
    65, 69, 73, 78, 82, 87, 92, 98, 104, 110, 117, 123,
    131, 139, 147, 156, 165, 175, 185, 196, 208, 220, 233, 247,
    262, 277, 294, 311, 330, 349, 370, 392, 415, 440, 466, 494,
    523, 554, 587, 622, 659, 698, 740, 784, 831, 880, 932, 988,
    1047, 1109, 1175, 1245, 1319, 1397, 1480, 1568, 1661, 1760, 1865, 1976,
    2093,
)


def midi_to_hz(note: int) -> int:
    return _MIDI_HZ[max(36, min(96, note)) - 36]


@dataclass
class SynthEvent:
    op: int
    channel: int = 0
    note: int = 60
    velocity: int = 100
    dur_ms: int = 80

    def encode(self) -> bytes:
        return struct.pack("<BBBBH", self.op, self.channel, self.note, self.velocity, self.dur_ms)

    @classmethod
    def decode(cls, data: bytes) -> Optional["SynthEvent"]:
        if len(data) < 6:
            return None
        return cls(*struct.unpack_from("<BBBBH", data, 0))


# ==================== 5. Dead-Drop Sync ====================

DD_SYNC_REQ = 0
DD_SYNC_ACK = 1


@dataclass
class DeadDropPkt:
    op: int
    last_seen_id: int = 0
    pending_count: int = 0

    def encode(self) -> bytes:
        return struct.pack("<BIH", self.op, self.last_seen_id, self.pending_count)

    @classmethod
    def decode(cls, data: bytes) -> Optional["DeadDropPkt"]:
        if len(data) < 7:
            return None
        return cls(*struct.unpack_from("<BIH", data, 0))


# ==================== 6. Phantom Radio (XN297 CRC & Whitening) ====================

_XN297_SCRAMBLE = (
    0xE3, 0xB1, 0x4B, 0xEA, 0x85, 0xBC, 0xE5, 0x66,
    0x0D, 0xAE, 0x8C, 0x88, 0x12, 0x69, 0xEE, 0x1F,
    0xC7, 0x62, 0x97, 0xD5, 0x0B, 0x79, 0xCA, 0xCC,
    0x1B, 0x5D, 0x19, 0x10, 0x24, 0xD3, 0xDC, 0x3F,
)


def _bitrev8(b: int) -> int:
    b = ((b & 0xF0) >> 4) | ((b & 0x0F) << 4)
    b = ((b & 0xCC) >> 2) | ((b & 0x33) << 2)
    b = ((b & 0xAA) >> 1) | ((b & 0x55) << 1)
    return b & 0xFF


def xn297_crc16(data: bytes) -> int:
    crc = 0xB5D2
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc


def xn297_build_packet(addr: bytes, payload: bytes) -> bytes:
    payload = payload[:22]
    out = bytearray(5 + len(payload) + 2)
    for i in range(5):
        out[i] = addr[4 - i] ^ _XN297_SCRAMBLE[i]
    for i, b in enumerate(payload):
        out[5 + i] = _bitrev8(b) ^ _XN297_SCRAMBLE[5 + i]
    crc = xn297_crc16(bytes(out[: 5 + len(payload)]))
    out[5 + len(payload)] = (crc >> 8) & 0xFF
    out[6 + len(payload)] = crc & 0xFF
    return bytes(out)
