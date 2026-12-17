"""GhostSuite All-in-One Linux Node & Console for M5Stack CardputerZero.

All 6 modules in one unified CLI/TUI:
  1. GhostPager (Encrypted FHSS Chat + IMA-ADPCM PTT Voice + Auto Dead-Drop Base Station)
  2. AirBridge  (Remote Flipper/ADV Hardware Turret: Alert/SysInfo/IR/GPIO/USB-HID)
  3. Pocket Fax (128x64 1-bit Camera/Image/Stamp TX & Live ASCII Preview + StreetPass)
  4. RF Geiger & 4-Power Foxhunt Radar
  5. AirSynth   (Sub-ms Wireless Jam Rig: Notes, Drums, Arpeggiator)
  6. Phantom RF (XN297 / MiLight Packet Lab & HW Self-Test)
"""

from __future__ import annotations

import argparse
from pathlib import Path
import threading
import time
from typing import Callable, Optional

from .airbridge import parse_airbridge_cli
from .deaddrop import DeadDropStore
from .nrf24_spidev import LinuxNRF24Radio
from .protocol import (
    AB_ALERT,
    AB_ERR_UNSUP,
    AB_OK,
    AB_SYS_INFO,
    ADDR_BROADCAST,
    AirBridgeCmd,
    AirBridgeResp,
    Beacon,
    DEFAULT_DWELL_MS,
    DEV_CARDPUTER_ZERO,
    FAX_BYTES,
    FAX_CHUNK_DATA,
    FAX_TOTAL_CHUNKS,
    FLAG_BROADCAST,
    FLAG_NEED_ACK,
    FLAG_NONE,
    GhostFrame,
    HOP_COUNT,
    MSG_AIRBRIDGE_CMD,
    MSG_AIRBRIDGE_RESP,
    MSG_BEACON,
    MSG_CHAT,
    MSG_DEADDROP_SYNC,
    MSG_FAX_CHUNK,
    MSG_STREETPASS,
    MSG_SYNTH,
    MSG_VOICE_ADPCM,
    PROTO_VERSION,
    Reassembler,
    ReplayCache,
    fragment_chat,
    frame_open,
    frame_seal,
    kdf_room,
)
from .suite import (
    ADPCMState,
    DD_SYNC_ACK,
    DD_SYNC_REQ,
    DeadDropPkt,
    FaxChunk,
    FoxhuntTracker,
    SYNTH_DRUM_HIT,
    SYNTH_NOTE_ON,
    StreetPass,
    SynthEvent,
    fax_from_camera,
    fax_from_image_file,
    fax_ghost_stamp,
    fax_render_ascii,
    make_test_tone_frames,
    midi_to_hz,
)
from .virtual_ether import UdpVirtualRadio


class GhostZeroNode:
    def __init__(
        self,
        radio,
        room: str,
        node_id: int = 3,
        callsign: str = "CP-ZERO",
        store: Optional[DeadDropStore] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ):
        self.radio = radio
        self.room_name = room
        self.profile = kdf_room(room)
        self.node_id = node_id
        self.callsign = callsign
        self.store = store
        self.on_log = on_log or print

        self.replay = ReplayCache()
        self.reasm = Reassembler()
        self.fox = FoxhuntTracker()
        self.fax_fb = bytearray(FAX_BYTES)
        self.fax_rx_count = 0
        self.fax_id_seq = 0
        self.voice_rx_frames = 0
        self.synth_rx_count = 0
        self.streetpass_badges: list[StreetPass] = []

        self.next_seq = 1
        self.hop_idx = 0
        self.dwell_s = DEFAULT_DWELL_MS / 1000.0
        self.last_hop = time.monotonic()
        self.boot_t = self.last_hop
        self.fhss_enabled = True
        self._lock = threading.Lock()
        self.radio_ok = self.radio.init(self.profile.rf_addr, self.profile.hop_table[0], tx_power=2)

    @property
    def current_channel(self) -> int:
        return self.profile.hop_table[self.hop_idx % HOP_COUNT]

    def set_room(self, room: str) -> None:
        with self._lock:
            self.room_name = room
            self.profile = kdf_room(room)
            self.replay = ReplayCache()
            self.reasm = Reassembler()
            self.hop_idx = 0
            if self.radio_ok:
                self.radio.set_address(self.profile.rf_addr)
                self.radio.set_channel(self.profile.hop_table[0])
                self.radio.start_rx()

    def _tx_frame(self, frame: GhostFrame, bcast_passes: int = 2) -> bool:
        wire = frame_seal(self.profile, frame)
        is_bcast = (frame.dst_id == ADDR_BROADCAST) or bool(frame.flags & FLAG_BROADCAST)
        delivered = False

        if not self.fhss_enabled:
            delivered = self.radio.tx_packet(wire, wait_ack=not is_bcast)
            self.radio.start_rx()
            return delivered

        use_hw_ack = (not is_bcast) and getattr(self.radio, "has_hardware_ack", True)
        if use_hw_ack:
            for _ in range(2):
                for step in range(HOP_COUNT):
                    idx = (self.hop_idx + step) % HOP_COUNT
                    self.hop_idx = idx
                    self.radio.set_channel(self.profile.hop_table[idx])
                    if self.radio.tx_packet(wire, wait_ack=True):
                        delivered = True
                        break
                if delivered:
                    break
        else:
            for _ in range(max(1, bcast_passes)):
                for step in range(HOP_COUNT):
                    idx = (self.hop_idx + step) % HOP_COUNT
                    self.hop_idx = idx
                    self.radio.set_channel(self.profile.hop_table[idx])
                    self.radio.tx_packet(wire, wait_ack=False)
            delivered = True

        self.radio.start_rx()
        return delivered

    def send_chat(self, text: str, dst_id: int = ADDR_BROADCAST) -> bool:
        with self._lock:
            seq = self.next_seq
            self.next_seq += 1
            frames = fragment_chat(text, self.node_id, dst_id, seq)
            ok = all(self._tx_frame(f) for f in frames)
            if self.store:
                self.store.record(self.room_name, "TX", self.node_id, dst_id, "CHAT", text)
            return ok

    def send_beacon(self, tx_power: int = 2) -> bool:
        with self._lock:
            seq = self.next_seq
            self.next_seq += 1
            b = Beacon(DEV_CARDPUTER_ZERO, tx_power, 0x3FF, self.callsign, int(time.monotonic() - self.boot_t))
            frame = GhostFrame(
                PROTO_VERSION, FLAG_BROADCAST, MSG_BEACON, 0, self.node_id, ADDR_BROADCAST, seq, b.encode()
            )
            self.radio.set_tx_power(tx_power)
            return self._tx_frame(frame, bcast_passes=1)

    def send_foxhunt_burst(self) -> bool:
        return all(self.send_beacon(tx_power=p) for p in range(4))

    def send_airbridge_cmd(self, dst_id: int, cmd: AirBridgeCmd) -> bool:
        with self._lock:
            seq = self.next_seq
            self.next_seq += 1
            flags = FLAG_NEED_ACK | (FLAG_BROADCAST if dst_id == ADDR_BROADCAST else FLAG_NONE)
            frame = GhostFrame(PROTO_VERSION, flags, MSG_AIRBRIDGE_CMD, 0, self.node_id, dst_id, seq, cmd.encode())
            return self._tx_frame(frame)

    def _send_airbridge_resp(self, dst_id: int, resp: AirBridgeResp) -> None:
        seq = self.next_seq
        self.next_seq += 1
        frame = GhostFrame(PROTO_VERSION, FLAG_NONE, MSG_AIRBRIDGE_RESP, 0, self.node_id, dst_id, seq, resp.encode())
        self._tx_frame(frame)

    def send_voice_burst(self, freq_hz: float = 880.0, num_frames: int = 6) -> bool:
        with self._lock:
            ok = True
            for payload in make_test_tone_frames(freq_hz=freq_hz, num_frames=num_frames):
                seq = self.next_seq
                self.next_seq += 1
                frame = GhostFrame(PROTO_VERSION, FLAG_BROADCAST, MSG_VOICE_ADPCM, 0, self.node_id, ADDR_BROADCAST, seq, payload)
                if not self._tx_frame(frame, bcast_passes=1):
                    ok = False
            return ok

    def send_fax_image(self, fb: bytes | bytearray, dst_id: int = ADDR_BROADCAST) -> bool:
        with self._lock:
            self.fax_id_seq = (self.fax_id_seq + 1) & 0xFF
            fid = self.fax_id_seq
            ok = True
            for idx in range(FAX_TOTAL_CHUNKS):
                flags = (1 if idx == 0 else 0) | (2 if idx + 1 == FAX_TOTAL_CHUNKS else 0)
                chunk = FaxChunk(fid, idx, flags, bytes(fb[idx * FAX_CHUNK_DATA : (idx + 1) * FAX_CHUNK_DATA]))
                seq = self.next_seq
                self.next_seq += 1
                frame = GhostFrame(
                    PROTO_VERSION,
                    FLAG_BROADCAST if dst_id == ADDR_BROADCAST else FLAG_NONE,
                    MSG_FAX_CHUNK,
                    0,
                    self.node_id,
                    dst_id,
                    seq,
                    chunk.encode(),
                )
                if not self._tx_frame(frame, bcast_passes=1):
                    ok = False
            return ok

    def send_streetpass(self, tag: str = "GHOST", badge_id: int = 0xC003) -> bool:
        with self._lock:
            seq = self.next_seq
            self.next_seq += 1
            sp = StreetPass(badge_id, 3, self.callsign, tag)
            frame = GhostFrame(PROTO_VERSION, FLAG_BROADCAST, MSG_STREETPASS, 0, self.node_id, ADDR_BROADCAST, seq, sp.encode())
            return self._tx_frame(frame, bcast_passes=1)

    def send_synth(self, ev: SynthEvent) -> bool:
        with self._lock:
            seq = self.next_seq
            self.next_seq += 1
            frame = GhostFrame(PROTO_VERSION, FLAG_BROADCAST, MSG_SYNTH, 0, self.node_id, ADDR_BROADCAST, seq, ev.encode())
            return self._tx_frame(frame, bcast_passes=1)

    def send_deaddrop_req(self, last_seen_id: int = 0) -> bool:
        with self._lock:
            seq = self.next_seq
            self.next_seq += 1
            pkt = DeadDropPkt(DD_SYNC_REQ, last_seen_id, 0)
            frame = GhostFrame(PROTO_VERSION, FLAG_BROADCAST, MSG_DEADDROP_SYNC, 0, self.node_id, ADDR_BROADCAST, seq, pkt.encode())
            return self._tx_frame(frame)

    def poll(self) -> None:
        with self._lock:
            if not self.radio_ok:
                return
            for _ in range(16):
                wire = self.radio.read_rx()
                if wire is None:
                    break
                frame = frame_open(self.profile, wire)
                if frame is None or frame.src_id == self.node_id:
                    continue
                if frame.dst_id not in (ADDR_BROADCAST, self.node_id):
                    continue
                if not self.replay.check_and_add(frame.src_id, frame.seq_nonce, frame.frag_idx):
                    continue

                if frame.msg_type == MSG_CHAT:
                    msg = self.reasm.push(frame)
                    if msg is not None:
                        text = msg.decode("utf-8", errors="replace")
                        if self.store:
                            self.store.record(self.room_name, "RX", frame.src_id, frame.dst_id, "CHAT", text)
                        self.on_log(f"[#{frame.src_id}] {text}")
                elif frame.msg_type == MSG_BEACON:
                    b = Beacon.decode(frame.payload)
                    if b:
                        self.fox.record(frame.src_id, b.tx_power)
                        self.on_log(
                            f"* BEACON {b.callsign} (#{frame.src_id}) pwr={b.tx_power} fox={self.fox.score()}%"
                        )
                elif frame.msg_type == MSG_AIRBRIDGE_CMD:
                    cmd = AirBridgeCmd.decode(frame.payload)
                    if cmd:
                        self.on_log(f"[AB CMD from #{frame.src_id}] subsys={cmd.subsys} action={cmd.action_id}")
                        if cmd.subsys == AB_ALERT:
                            print("\a", end="", flush=True)
                            resp = AirBridgeResp(frame.seq_nonce, AB_OK, b"ZERO-BELL")
                        elif cmd.subsys == AB_SYS_INFO:
                            resp = AirBridgeResp(frame.seq_nonce, AB_OK, b"LINUX-CM0")
                        else:
                            resp = AirBridgeResp(frame.seq_nonce, AB_ERR_UNSUP, b"UNSUP")
                        self._send_airbridge_resp(frame.src_id, resp)
                elif frame.msg_type == MSG_AIRBRIDGE_RESP:
                    r = AirBridgeResp.decode(frame.payload)
                    if r:
                        detail = r.detail.decode("utf-8", errors="replace")
                        self.on_log(f"[AB RESP from #{frame.src_id}] status={r.status} {detail}")
                elif frame.msg_type == MSG_VOICE_ADPCM:
                    pcm = ADPCMState.decode_frame(frame.payload)
                    if pcm is not None:
                        self.voice_rx_frames += 1
                        if self.voice_rx_frames % 6 == 1:
                            peak = max(abs(x) for x in pcm)
                            self.on_log(f"[PTT VOICE from #{frame.src_id}] ADPCM frame (peak={peak})")
                elif frame.msg_type == MSG_FAX_CHUNK:
                    c = FaxChunk.decode(frame.payload)
                    if c:
                        off = c.chunk_idx * FAX_CHUNK_DATA
                        self.fax_fb[off : off + FAX_CHUNK_DATA] = c.data
                        self.fax_rx_count += 1
                        if c.flags & 2:
                            self.on_log(f"[POCKET FAX from #{frame.src_id} complete!]\n{fax_render_ascii(self.fax_fb)}")
                elif frame.msg_type == MSG_SYNTH:
                    ev = SynthEvent.decode(frame.payload)
                    if ev:
                        self.synth_rx_count += 1
                        if ev.op == SYNTH_NOTE_ON:
                            self.on_log(f"[AIRSYNTH #{frame.src_id}] NOTE {ev.note} ({midi_to_hz(ev.note)}Hz)")
                        elif ev.op == SYNTH_DRUM_HIT:
                            drums = ("KICK", "SNARE", "HAT", "CLAP")
                            self.on_log(f"[AIRSYNTH #{frame.src_id}] DRUM {drums[ev.note & 3]}")
                elif frame.msg_type == MSG_STREETPASS:
                    sp = StreetPass.decode(frame.payload)
                    if sp:
                        self.streetpass_badges.append(sp)
                        self.on_log(f"[STREETPASS] Collected badge {sp.callsign} [{sp.tag}] (0x{sp.badge_id:04X})")
                elif frame.msg_type == MSG_DEADDROP_SYNC:
                    dd = DeadDropPkt.decode(frame.payload)
                    if dd and dd.op == DD_SYNC_REQ and self.store:
                        missed = self.store.recent(self.room_name, 5)
                        ack = DeadDropPkt(DD_SYNC_ACK, dd.last_seen_id, len(missed))
                        seq = self.next_seq
                        self.next_seq += 1
                        af = GhostFrame(PROTO_VERSION, FLAG_NONE, MSG_DEADDROP_SYNC, 0, self.node_id, frame.src_id, seq, ack.encode())
                        self._tx_frame(af)
                        for _, _, src, _, _, body in missed:
                            s2 = self.next_seq
                            self.next_seq += 1
                            for f in fragment_chat(f"[DD#{src}] {body}", self.node_id, frame.src_id, s2):
                                self._tx_frame(f)
                        self.on_log(f"[DEADDROP] Synced {len(missed)} messages to #{frame.src_id}")

            now = time.monotonic()
            if self.fhss_enabled and (now - self.last_hop) >= self.dwell_s:
                self.last_hop = now
                self.hop_idx = (self.hop_idx + 1) % HOP_COUNT
                self.radio.set_channel(self.profile.hop_table[self.hop_idx])
                self.radio.start_rx()


ARGUS_BANNER = r"""
       .---------.
    .-'   .---.   '-.       A R G U S   2 . 4 G
  .'    .' (O) '.    '.     RF Multi-Tool & Dead-Drop
    '-._  '---'  _.-'
         '-----'
"""


def run_selftest_view(node: GhostZeroNode, spi_label: str = "") -> None:
    rep = node.radio.self_test(node.profile.hop_table)
    hdr = f"=== Argus Self-Test {spi_label} ===".strip()
    print(hdr)
    print(f"SPI:{'OK' if rep.spi_alive else 'FAIL'} ST=0x{rep.status_byte:02X} REG:{'OK' if (rep.reg_rw_ok and rep.addr_rw_ok) else 'FAIL'} PWR:{'OK' if rep.pwr_up_ok else 'FAIL'}")
    print(f"Room:{node.room_name} ADDR={node.profile.rf_addr.hex().upper()} Busy:{rep.rpd_hits_ism}/40")
    bars = "".join(f"{'#' if h else '.'}" for h in rep.hop_rpd)
    print(f"16-Hop RPD: [{bars}]  OVERALL: {'PASS' if rep.passed else 'FAIL'}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Argus 2.4GHz RF Multi-Tool for CardputerZero")
    ap.add_argument("--room", default="night-owl-42", help="Shared FHSS room passphrase")
    ap.add_argument("--id", type=int, default=3, help="Node ID (1..254)")
    ap.add_argument("--callsign", default="CP-ZERO", help="Callsign (up to 11 chars)")
    ap.add_argument("--virtual", action="store_true", help="Use UDP virtual 2.4GHz ether (no nRF24 hardware required)")
    ap.add_argument("--slot", type=int, default=0, help="Virtual radio slot (0..7) when using --virtual")
    ap.add_argument("--spi-bus", type=int, default=0)
    ap.add_argument("--spi-dev", type=int, default=1, help="SPI chip-select (1 = EXT Pin 13 SPI0_CS1 on CardputerZero)")
    ap.add_argument("--ce-gpio", type=int, default=22, help="BCM GPIO pin for nRF24 CE (22 = EXT Pin 5 on CardputerZero)")
    ap.add_argument("--selftest", action="store_true", help="Run hardware self-test and exit")
    ap.add_argument("--db", default=str(Path.home() / ".ghostpager" / "deaddrop.db"))
    args = ap.parse_args()

    if args.virtual:
        radio = UdpVirtualRadio(slot=args.slot)
    else:
        try:
            radio = LinuxNRF24Radio(spi_bus=args.spi_bus, spi_dev=args.spi_dev, ce_gpio=args.ce_gpio)
        except Exception as exc:
            # Try alternate CS (spidev0.0) before falling back to virtual radio
            try:
                alt_dev = 0 if args.spi_dev == 1 else 1
                radio = LinuxNRF24Radio(spi_bus=args.spi_bus, spi_dev=alt_dev, ce_gpio=args.ce_gpio)
                args.spi_dev = alt_dev
            except Exception:
                print(f"[!] Hardware SPI ({args.spi_bus}.{args.spi_dev}) unavailable ({exc}); falling back to VIRTUAL radio mode.")
                args.virtual = True
                radio = UdpVirtualRadio(slot=args.slot)
    store = None if args.selftest else DeadDropStore(Path(args.db))
    node = GhostZeroNode(radio, room=args.room, node_id=args.id, callsign=args.callsign, store=store)

    if args.selftest:
        run_selftest_view(node, f"spidev{args.spi_bus}.{args.spi_dev}" if not args.virtual else "VIRTUAL")
        if not args.virtual and not node.radio.self_test(node.profile.hop_table).passed:
            import glob
            devs = sorted(glob.glob("/dev/spidev*"))
            print(f"Found SPI devs: {devs}")
            for dev_path in devs:
                try:
                    b_str, d_str = dev_path.replace("/dev/spidev", "").split(".")
                    b, d = int(b_str), int(d_str)
                    if b == args.spi_bus and d == args.spi_dev:
                        continue
                    probe_r = LinuxNRF24Radio(spi_bus=b, spi_dev=d, ce_gpio=args.ce_gpio)
                    pr = probe_r.self_test(node.profile.hop_table)
                    print(f"  Probe spidev{b}.{d}: ST=0x{pr.status_byte:02X} {'PASS!' if pr.passed else 'fail'}")
                    probe_r.close()
                except Exception as exc:
                    print(f"  Probe {dev_path}: err={exc}")
        radio.close()
        return

    stop_ev = threading.Event()

    def rx_worker() -> None:
        while not stop_ev.is_set():
            node.poll()
            time.sleep(0.01)

    t = threading.Thread(target=rx_worker, daemon=True)
    t.start()

    mode_str = f"VIRTUAL(slot={args.slot})" if args.virtual else f"SPIDEV({args.spi_bus}.{args.spi_dev}, CE=GPIO{args.ce_gpio})"
    print(ARGUS_BANNER)
    print(f"Argus Zero v0.3 | {args.callsign} (#{args.id}) | Room='{args.room}' | {mode_str}")
    print(f"RF_ADDR={node.profile.rf_addr.hex().upper()} | Hops={node.profile.hop_table}")
    print("Commands: /help /test /ping /fox /fax /badge /ptt /synth /ab /sync /history /room <p> /quit")

    try:
        while True:
            line = input("> ").strip()
            if not line:
                continue
            if line in ("/quit", "/exit"):
                break
            if line == "/help":
                print(
                    "  Plain text          -> Encrypted FHSS chat\n"
                    "  /test               -> 5V nRF24 SPI self-test & 16-hop RPD\n"
                    "  /ping               -> Broadcast presence beacon\n"
                    "  /fox tx | /fox      -> 4-power Foxhunt burst or proximity score\n"
                    "  /fax stamp|cam|<f>  -> Beam 128x64 1-bit Pocket Fax over 2.4GHz\n"
                    "  /badge [TAG]        -> Broadcast StreetPass calling card\n"
                    "  /ptt [hz]           -> Transmit IMA-ADPCM voice burst\n"
                    "  /synth note <n>|drum <0-3>|arp -> AirSynth jam events\n"
                    "  /ab alert|sys|ir|gpio|hid      -> AirBridge remote turret\n"
                    "  /sync | /history    -> Dead-Drop sync / view SQLite archive\n"
                    "  /room <pass>        -> Switch FHSS room keys & channels"
                )
            elif line == "/test":
                run_selftest_view(node)
            elif line == "/ping":
                node.send_beacon()
                print("[TX] Beacon broadcast")
            elif line == "/fox tx":
                node.send_foxhunt_burst()
                print("[TX] 4-power Foxhunt burst (-18/-12/-6/0 dBm)")
            elif line == "/fox":
                print(f"[FOX] Current proximity score: {node.fox.score()}%")
            elif line.startswith("/fax"):
                arg = line[4:].strip()
                if arg == "cam":
                    fb = fax_from_camera()
                    if fb is None:
                        print("[ERR] rpicam-still / Pillow not available; use '/fax stamp'")
                        continue
                elif arg in ("", "stamp"):
                    fb = fax_ghost_stamp()
                else:
                    fb = fax_from_image_file(Path(arg))
                    if fb is None:
                        print(f"[ERR] Could not load/dither '{arg}' (needs Pillow)")
                        continue
                print("[TX] Beaming 64-chunk 128x64 Pocket Fax...")
                node.send_fax_image(fb)
                print("[TX] Pocket Fax sent!")
            elif line.startswith("/badge"):
                tag = line[6:].strip() or "GHOST"
                node.send_streetpass(tag=tag)
                print(f"[TX] StreetPass badge [{tag[:4]}] sent")
            elif line.startswith("/ptt"):
                hz = float(line[4:].strip()) if line[4:].strip() else 880.0
                node.send_voice_burst(freq_hz=hz)
                print(f"[TX] ADPCM PTT voice burst ({hz:.0f}Hz) sent")
            elif line.startswith("/synth"):
                toks = line[6:].strip().split()
                if not toks or toks[0] == "arp":
                    for n in (60, 64, 67, 72):
                        node.send_synth(SynthEvent(SYNTH_NOTE_ON, 0, n, 110, 80))
                        time.sleep(0.08)
                    print("[TX] AirSynth C-major arpeggio sent")
                elif toks[0] == "note" and len(toks) > 1:
                    node.send_synth(SynthEvent(SYNTH_NOTE_ON, 0, int(toks[1]), 110, 90))
                elif toks[0] == "drum" and len(toks) > 1:
                    node.send_synth(SynthEvent(SYNTH_DRUM_HIT, 0, int(toks[1]) & 3, 120, 40))
            elif line == "/sync":
                node.send_deaddrop_req(0)
                print("[TX] Dead-Drop sync request sent")
            elif line == "/history" and store:
                for ts, direction, src, dst, kind, body in store.recent(node.room_name, 15):
                    tstr = time.strftime("%H:%M:%S", time.localtime(ts))
                    print(f"  {tstr} {direction} #{src}->#{dst} [{kind}] {body}")
            elif line.startswith("/room ") and len(line) > 6:
                node.set_room(line[6:].strip())
                print(f"[ROOM] Switched to '{node.room_name}' | RF_ADDR={node.profile.rf_addr.hex().upper()} | Hops={node.profile.hop_table}")
            elif line.startswith("/ab "):
                dst, cmd, err = parse_airbridge_cli(line[4:].split())
                if err or cmd is None or dst is None:
                    print(f"[ERR] {err}")
                else:
                    ok = node.send_airbridge_cmd(dst, cmd)
                    print(f"[TX] AirBridge subsys={cmd.subsys} -> #{dst} ({'ACK' if ok else 'SENT'})")
            else:
                node.send_chat(line)
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        stop_ev.set()
        t.join(timeout=0.5)
        radio.close()
        if store:
            store.close()


if __name__ == "__main__":
    main()
