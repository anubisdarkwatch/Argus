"""Byte-exact Python port of core/libghost (ChaCha20, SipHash-2-4, Room KDF, FHSS, framing, AirBridge).

Zero third-party dependencies so it runs out-of-the-box on CardputerZero (Raspberry Pi CM0 Linux)
and Windows/macOS/Linux desktops for virtual-radio simulation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hmac
import struct
import time
from typing import Dict, List, Optional, Tuple

PROTO_VERSION = 1
FRAME_SIZE = 32
HEADER_SIZE = 8
CIPHER_SIZE = 20
TAG_SIZE = 4
FRAG_DATA_MAX = 19
MAX_FRAGS = 12
MAX_MSG_LEN = MAX_FRAGS * FRAG_DATA_MAX

HOP_COUNT = 16
ISM_MIN_CH = 2
ISM_MAX_CH = 80
DEFAULT_DWELL_MS = 80

ADDR_BROADCAST = 0xFF

# Device kinds
DEV_UNKNOWN = 0
DEV_FLIPPER = 1
DEV_CARDPUTER_ADV = 2
DEV_CARDPUTER_ZERO = 3
DEV_HOST_SIM = 4

# Message types
MSG_CHAT = 0x0
MSG_ACK = 0x1
MSG_BEACON = 0x2
MSG_AIRBRIDGE_CMD = 0x3
MSG_AIRBRIDGE_RESP = 0x4
MSG_VOICE_ADPCM = 0x5
MSG_DEADDROP_SYNC = 0x6
MSG_FAX_CHUNK = 0x7
MSG_SYNTH = 0x8
MSG_STREETPASS = 0x9

FAX_WIDTH = 128
FAX_HEIGHT = 64
FAX_BYTES = 1024
FAX_CHUNK_DATA = 16
FAX_TOTAL_CHUNKS = 64

# Flags
FLAG_NONE = 0x0
FLAG_MORE_FRAGS = 0x1
FLAG_NEED_ACK = 0x2
FLAG_BROADCAST = 0x4
FLAG_URGENT = 0x8

# AirBridge subsystems
AB_ALERT = 0x00
AB_IR_TX = 0x01
AB_SUBGHZ_TX = 0x02
AB_GPIO_SET = 0x03
AB_HID_KEY = 0x04
AB_SYS_INFO = 0x05

AB_OK = 0x00
AB_ERR_UNSUP = 0x01
AB_ERR_ARGS = 0x02
AB_ERR_DISABLED = 0x03
AB_ERR_BUSY = 0x04


def _rotl32(v: int, n: int) -> int:
    v &= 0xFFFFFFFF
    return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF


def _rotl64(v: int, n: int) -> int:
    v &= 0xFFFFFFFFFFFFFFFF
    return ((v << n) | (v >> (64 - n))) & 0xFFFFFFFFFFFFFFFF


def _chacha_qr(s: List[int], a: int, b: int, c: int, d: int) -> None:
    s[a] = (s[a] + s[b]) & 0xFFFFFFFF
    s[d] = _rotl32(s[d] ^ s[a], 16)
    s[c] = (s[c] + s[d]) & 0xFFFFFFFF
    s[b] = _rotl32(s[b] ^ s[c], 12)
    s[a] = (s[a] + s[b]) & 0xFFFFFFFF
    s[d] = _rotl32(s[d] ^ s[a], 8)
    s[c] = (s[c] + s[d]) & 0xFFFFFFFF
    s[b] = _rotl32(s[b] ^ s[c], 7)


def chacha20_block(key: bytes, nonce: bytes, counter: int) -> bytes:
    if len(key) != 32 or len(nonce) != 12:
        raise ValueError("ChaCha20 requires 32-byte key and 12-byte nonce")
    state = [
        0x61707865,
        0x3320646E,
        0x79622D32,
        0x6B206574,
        *struct.unpack("<8I", key),
        counter & 0xFFFFFFFF,
        *struct.unpack("<3I", nonce),
    ]
    w = list(state)
    for _ in range(10):
        _chacha_qr(w, 0, 4, 8, 12)
        _chacha_qr(w, 1, 5, 9, 13)
        _chacha_qr(w, 2, 6, 10, 14)
        _chacha_qr(w, 3, 7, 11, 15)
        _chacha_qr(w, 0, 5, 10, 15)
        _chacha_qr(w, 1, 6, 11, 12)
        _chacha_qr(w, 2, 7, 8, 13)
        _chacha_qr(w, 3, 4, 9, 14)
    return struct.pack("<16I", *(((w[i] + state[i]) & 0xFFFFFFFF) for i in range(16)))


def chacha20_xor(key: bytes, nonce: bytes, counter: int, data: bytes) -> bytes:
    out = bytearray(len(data))
    off = 0
    ctr = counter
    while off < len(data):
        blk = chacha20_block(key, nonce, ctr)
        ctr = (ctr + 1) & 0xFFFFFFFF
        chunk = min(64, len(data) - off)
        for i in range(chunk):
            out[off + i] = data[off + i] ^ blk[i]
        off += chunk
    return bytes(out)


def siphash24(key: bytes, data: bytes) -> int:
    if len(key) != 16:
        raise ValueError("SipHash-2-4 requires 16-byte key")
    k0, k1 = struct.unpack("<2Q", key)
    v0 = 0x736F6D6570736575 ^ k0
    v1 = 0x646F72616E646F6D ^ k1
    v2 = 0x6C7967656E657261 ^ k0
    v3 = 0x7465646279746573 ^ k1

    def sipround() -> None:
        nonlocal v0, v1, v2, v3
        v0 = (v0 + v1) & 0xFFFFFFFFFFFFFFFF
        v1 = _rotl64(v1, 13) ^ v0
        v0 = _rotl64(v0, 32)
        v2 = (v2 + v3) & 0xFFFFFFFFFFFFFFFF
        v3 = _rotl64(v3, 16) ^ v2
        v0 = (v0 + v3) & 0xFFFFFFFFFFFFFFFF
        v3 = _rotl64(v3, 21) ^ v0
        v2 = (v2 + v1) & 0xFFFFFFFFFFFFFFFF
        v1 = _rotl64(v1, 17) ^ v2
        v2 = _rotl64(v2, 32)

    nblocks = len(data) // 8
    for i in range(nblocks):
        m = struct.unpack_from("<Q", data, i * 8)[0]
        v3 ^= m
        sipround()
        sipround()
        v0 ^= m

    b = (len(data) & 0xFF) << 56
    rem = data[nblocks * 8 :]
    for idx, val in enumerate(rem):
        b |= val << (idx * 8)

    v3 ^= b
    sipround()
    sipround()
    v0 ^= b

    v2 ^= 0xFF
    for _ in range(4):
        sipround()

    return (v0 ^ v1 ^ v2 ^ v3) & 0xFFFFFFFFFFFFFFFF


@dataclass
class RoomProfile:
    enc_key: bytes
    mac_key: bytes
    rf_addr: bytes
    hop_table: List[int]


def _sanitize_rf_addr_byte(b: int) -> int:
    if b in (0x00, 0xFF, 0x55, 0xAA):
        b ^= 0x3C
    return b


def kdf_room(passphrase: str) -> RoomProfile:
    seed = bytearray(b"GHOSTPAGER-V1-ROOM-KDF-SEED-2026")
    derive_nonce = b"GHOST-DERIVE"
    raw = passphrase.encode("utf-8") if passphrase else b""
    pass_len = len(raw)

    ctr = 1
    off = 0
    while True:
        nonce = bytearray(12)
        chunk = raw[off : off + 12]
        nonce[: len(chunk)] = chunk
        nonce[11] ^= pass_len & 0xFF
        blk = chacha20_block(bytes(seed), bytes(nonce), ctr)
        ctr += 1
        for i in range(32):
            seed[i] ^= blk[i]
        off += 12
        if off >= pass_len:
            break

    for r in range(64):
        blk = chacha20_block(bytes(seed), derive_nonce, 0x1000 + r)
        for i in range(32):
            seed[i] ^= blk[i]

    blk = chacha20_block(bytes(seed), derive_nonce, 1)
    enc_key = blk[:32]
    mac_key = blk[32:48]
    rf_addr = bytes(_sanitize_rf_addr_byte(b) for b in blk[48:53])

    ch_span = ISM_MAX_CH - ISM_MIN_CH + 1
    used = set()
    hop_table: List[int] = []
    hop_ctr = 2
    prev_ch = 0

    while len(hop_table) < HOP_COUNT and hop_ctr < 32:
        blk = chacha20_block(bytes(seed), derive_nonce, hop_ctr)
        hop_ctr += 1
        for b in blk:
            if len(hop_table) >= HOP_COUNT:
                break
            cand = ISM_MIN_CH + (b % ch_span)
            if cand in used:
                continue
            if hop_table and abs(cand - prev_ch) < 3:
                continue
            used.add(cand)
            hop_table.append(cand)
            prev_ch = cand

    for ch in range(ISM_MIN_CH, ISM_MAX_CH + 1):
        if len(hop_table) >= HOP_COUNT:
            break
        if ch not in used:
            used.add(ch)
            hop_table.append(ch)

    return RoomProfile(enc_key=enc_key, mac_key=mac_key, rf_addr=rf_addr, hop_table=hop_table)


@dataclass
class GhostFrame:
    version: int = PROTO_VERSION
    flags: int = FLAG_NONE
    msg_type: int = MSG_CHAT
    frag_idx: int = 0
    src_id: int = 1
    dst_id: int = ADDR_BROADCAST
    seq_nonce: int = 1
    payload: bytes = b""


def frame_seal(profile: RoomProfile, frame: GhostFrame) -> bytes:
    if len(frame.payload) > FRAG_DATA_MAX:
        raise ValueError("Payload exceeds 19-byte fragment limit")
    header = struct.pack(
        "<BBBBI",
        ((frame.version & 0x0F) << 4) | (frame.flags & 0x0F),
        ((frame.msg_type & 0x0F) << 4) | (frame.frag_idx & 0x0F),
        frame.src_id & 0xFF,
        frame.dst_id & 0xFF,
        frame.seq_nonce & 0xFFFFFFFF,
    )
    pt = bytearray(CIPHER_SIZE)
    pt[0] = len(frame.payload)
    pt[1 : 1 + len(frame.payload)] = frame.payload
    ct = chacha20_xor(profile.enc_key, header + b"GP1!", 1, bytes(pt))
    mac = siphash24(profile.mac_key, header + ct) & 0xFFFFFFFF
    return header + ct + struct.pack("<I", mac)


def frame_open(profile: RoomProfile, wire: bytes) -> Optional[GhostFrame]:
    if len(wire) != FRAME_SIZE:
        return None
    expected_mac = struct.pack("<I", siphash24(profile.mac_key, wire[:28]) & 0xFFFFFFFF)
    if not hmac.compare_digest(expected_mac, wire[28:32]):
        return None
    version = (wire[0] >> 4) & 0x0F
    if version != PROTO_VERSION:
        return None
    pt = chacha20_xor(profile.enc_key, wire[:8] + b"GP1!", 1, wire[8:28])
    plen = pt[0]
    if plen > FRAG_DATA_MAX:
        return None
    return GhostFrame(
        version=version,
        flags=wire[0] & 0x0F,
        msg_type=(wire[1] >> 4) & 0x0F,
        frag_idx=wire[1] & 0x0F,
        src_id=wire[2],
        dst_id=wire[3],
        seq_nonce=struct.unpack_from("<I", wire, 4)[0],
        payload=pt[1 : 1 + plen],
    )


@dataclass
class Beacon:
    device_kind: int
    tx_power: int
    caps_mask: int
    callsign: str
    uptime_s: int

    def encode(self) -> bytes:
        cs = self.callsign.encode("utf-8")[:11]
        return struct.pack("<BBHI", self.device_kind, self.tx_power, self.caps_mask, self.uptime_s) + cs

    @classmethod
    def decode(cls, data: bytes) -> Optional["Beacon"]:
        if len(data) < 8 or len(data) > FRAG_DATA_MAX:
            return None
        dk, pwr, caps, up = struct.unpack_from("<BBHI", data, 0)
        cs = data[8:].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        return cls(dk, pwr, caps, cs, up)


@dataclass
class AirBridgeCmd:
    subsys: int
    action_id: int = 0
    args: bytes = b""

    def encode(self) -> bytes:
        a = self.args[:16]
        return struct.pack("<BBB", self.subsys, self.action_id, len(a)) + a

    @classmethod
    def decode(cls, data: bytes) -> Optional["AirBridgeCmd"]:
        if len(data) < 3:
            return None
        subsys, action_id, alen = struct.unpack_from("<BBB", data, 0)
        if alen > 16 or 3 + alen > len(data):
            return None
        return cls(subsys, action_id, data[3 : 3 + alen])


@dataclass
class AirBridgeResp:
    cmd_seq: int
    status: int
    detail: bytes = b""

    def encode(self) -> bytes:
        d = self.detail[:13]
        return struct.pack("<IBB", self.cmd_seq, self.status, len(d)) + d

    @classmethod
    def decode(cls, data: bytes) -> Optional["AirBridgeResp"]:
        if len(data) < 6:
            return None
        cseq, st, dlen = struct.unpack_from("<IBB", data, 0)
        if dlen > 13 or 6 + dlen > len(data):
            return None
        return cls(cseq, st, data[6 : 6 + dlen])


class ReplayCache:
    def __init__(self, capacity: int = 32):
        self._cap = capacity
        self._ring: List[Tuple[int, int, int]] = []

    def check_and_add(self, src_id: int, seq_nonce: int, frag_idx: int) -> bool:
        key = (src_id, seq_nonce, frag_idx)
        if key in self._ring:
            return False
        self._ring.append(key)
        if len(self._ring) > self._cap:
            self._ring.pop(0)
        return True


@dataclass
class _ReasmSlot:
    frags: Dict[int, bytes] = field(default_factory=dict)
    total_frags: Optional[int] = None
    last_rx: float = 0.0


class Reassembler:
    def __init__(self, timeout_s: float = 3.0):
        self._timeout = timeout_s
        self._slots: Dict[Tuple[int, int, int], _ReasmSlot] = {}

    def push(self, frame: GhostFrame) -> Optional[bytes]:
        if frame.frag_idx == 0 and not (frame.flags & FLAG_MORE_FRAGS):
            return frame.payload
        now = time.monotonic()
        expired = [k for k, v in self._slots.items() if now - v.last_rx > self._timeout]
        for k in expired:
            del self._slots[k]
        key = (frame.src_id, frame.seq_nonce, frame.msg_type)
        slot = self._slots.setdefault(key, _ReasmSlot())
        slot.last_rx = now
        slot.frags[frame.frag_idx] = frame.payload
        if not (frame.flags & FLAG_MORE_FRAGS):
            slot.total_frags = frame.frag_idx + 1
        if slot.total_frags is not None and len(slot.frags) >= slot.total_frags:
            if all(i in slot.frags for i in range(slot.total_frags)):
                out = b"".join(slot.frags[i] for i in range(slot.total_frags))
                del self._slots[key]
                return out
        return None


def fragment_chat(text: str, src_id: int, dst_id: int, seq_nonce: int, extra_flags: int = 0) -> List[GhostFrame]:
    raw = text.encode("utf-8")[:MAX_MSG_LEN]
    if not raw:
        return []
    chunks = [raw[i : i + FRAG_DATA_MAX] for i in range(0, len(raw), FRAG_DATA_MAX)]
    frames: List[GhostFrame] = []
    for idx, chunk in enumerate(chunks):
        flags = extra_flags & 0x0F
        if idx + 1 < len(chunks):
            flags |= FLAG_MORE_FRAGS
        if dst_id == ADDR_BROADCAST:
            flags |= FLAG_BROADCAST
        frames.append(
            GhostFrame(
                version=PROTO_VERSION,
                flags=flags,
                msg_type=MSG_CHAT,
                frag_idx=idx,
                src_id=src_id,
                dst_id=dst_id,
                seq_nonce=seq_nonce,
                payload=chunk,
            )
        )
    return frames
