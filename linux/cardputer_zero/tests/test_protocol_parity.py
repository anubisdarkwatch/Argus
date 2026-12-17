"""End-to-end test suite covering all 6 GhostSuite modules over virtual 2.4 GHz radio."""

import math
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ghostpager_zero.deaddrop import DeadDropStore
from ghostpager_zero.protocol import (
    AB_SYS_INFO,
    ADDR_BROADCAST,
    AirBridgeCmd,
    FLAG_NONE,
    GhostFrame,
    HOP_COUNT,
    ISM_MAX_CH,
    ISM_MIN_CH,
    MSG_CHAT,
    PROTO_VERSION,
    chacha20_xor,
    frame_open,
    frame_seal,
    kdf_room,
    siphash24,
)
from ghostpager_zero.suite import (
    ADPCMState,
    SYNTH_DRUM_HIT,
    SYNTH_NOTE_ON,
    SynthEvent,
    fax_dither_gray,
    fax_ghost_stamp,
    fax_render_ascii,
    midi_to_hz,
    xn297_build_packet,
)
from ghostpager_zero.tui import GhostZeroNode
from ghostpager_zero.virtual_ether import InProcessEther, InProcessRadio, UdpVirtualRadio


class TestGhostSuiteAllModules(unittest.TestCase):
    def test_rfc8439_chacha20_vector(self):
        key = bytes(range(32))
        nonce = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x4A, 0x00, 0x00, 0x00, 0x00])
        pt = (
            b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip "
            b"for the future, sunscreen would be it."
        )
        expected_ct = bytes.fromhex(
            "6e2e359a2568f98041ba0728dd0d6981"
            "e97e7aec1d4360c20a27afccfd9fae0b"
            "f91b65c5524733ab8f593dabcd62b357"
            "1639d624e65152ab8f530c359f0861d8"
            "07ca0dbf500d6a6156a38e088a22b65e"
            "52bc514d16ccf806818ce91ab7793736"
            "5af90bbf74a35be6b40b8eedf2785e42"
            "874d"
        )
        self.assertEqual(chacha20_xor(key, nonce, 1, pt), expected_ct)

    def test_siphash24_official_vector(self):
        self.assertEqual(siphash24(bytes(range(16)), bytes(range(15))), 0xA129CA6149BE45E5)

    def test_room_kdf_and_frame_auth(self):
        p1 = kdf_room("night-owl-42")
        p2 = kdf_room("night-owl-42")
        p3 = kdf_room("wrong-room")
        self.assertEqual(p1, p2)
        self.assertNotEqual(p1, p3)
        self.assertEqual(len(p1.hop_table), HOP_COUNT)
        self.assertEqual(len(set(p1.hop_table)), HOP_COUNT)
        for ch in p1.hop_table:
            self.assertGreaterEqual(ch, ISM_MIN_CH)
            self.assertLessEqual(ch, ISM_MAX_CH)
        for b in p1.rf_addr:
            self.assertNotIn(b, (0x00, 0xFF, 0x55, 0xAA))

        f = GhostFrame(PROTO_VERSION, FLAG_NONE, MSG_CHAT, 0, 1, 2, 77, b"HELLO")
        wire = frame_seal(p1, f)
        self.assertEqual(len(wire), 32)
        self.assertEqual(frame_open(p1, wire).payload, b"HELLO")
        self.assertIsNone(frame_open(p3, wire))
        bad = bytearray(wire)
        bad[14] ^= 0x01
        self.assertIsNone(frame_open(p1, bytes(bad)))

    def test_adpcm_voice_codec_fidelity(self):
        enc = ADPCMState()
        pcm_in = [int(14000.0 * math.sin(2.0 * math.pi * 440.0 * i / 8000.0)) for i in range(32)]
        packed = enc.encode_frame(pcm_in)
        self.assertEqual(len(packed), 19)
        pcm_out = ADPCMState.decode_frame(packed)
        self.assertIsNotNone(pcm_out)
        self.assertEqual(len(pcm_out), 32)
        # Verify decoded waveform preserves strong energy & sign tracking
        self.assertGreater(max(abs(s) for s in pcm_out), 8000)

    def test_pocket_fax_dither_and_xn297_phantom(self):
        # Gradient grayscale 128x64 -> Floyd-Steinberg 1-bit framebuffer
        gray = bytearray((x * 2) & 0xFF for _ in range(64) for x in range(128))
        fb = fax_dither_gray(gray)
        self.assertEqual(len(fb), 1024)
        self.assertGreater(sum(bin(b).count("1") for b in fb), 1000)

        stamp = fax_ghost_stamp()
        art = fax_render_ascii(stamp)
        self.assertIn("#", art)

        # AirSynth MIDI->Hz accuracy (A4 = 440 Hz, C4 = 262 Hz)
        self.assertEqual(midi_to_hz(69), 440)
        self.assertEqual(midi_to_hz(60), 262)

        # Phantom Radio XN297 packet framing (5B addr + 15B Bayang + 2B CRC = 22B)
        pkt = xn297_build_packet(b"\x00\x00\x00\x00\x00", bytes(15))
        self.assertEqual(len(pkt), 22)

    def test_all_6_modules_over_virtual_mesh(self):
        ether = InProcessEther()
        logs_flipper: list[str] = []
        logs_zero: list[str] = []

        with tempfile.TemporaryDirectory() as tmp:
            store = DeadDropStore(Path(tmp) / "dd.db")
            try:
                n_flip = GhostZeroNode(
                    InProcessRadio(ether), "night-owl-42", node_id=1, callsign="FLIP-1", on_log=logs_flipper.append
                )
                n_zero = GhostZeroNode(
                    InProcessRadio(ether), "night-owl-42", node_id=3, callsign="CP-ZERO", store=store, on_log=logs_zero.append
                )

                # Out-of-phase FHSS channels
                n_flip.hop_idx = 4
                n_flip.radio.set_channel(n_flip.profile.hop_table[4])
                n_zero.hop_idx = 11
                n_zero.radio.set_channel(n_zero.profile.hop_table[11])

                # 1) GhostPager Chat + Dead-Drop Sync
                msg = "Meet at the rooftop repeater node - bringing Rabbit Labs 5V board!"
                self.assertTrue(n_zero.send_chat(msg, ADDR_BROADCAST))
                for _ in range(5):
                    n_flip.poll()
                self.assertTrue(any(msg in line for line in logs_flipper))

                # Flipper asks CardputerZero Dead-Drop for missed messages
                self.assertTrue(n_flip.send_deaddrop_req(0))
                n_zero.poll()
                for _ in range(6):
                    n_flip.poll()
                self.assertTrue(any("[DD#3]" in line for line in logs_flipper))

                # 2) PTT IMA-ADPCM Voice burst
                self.assertTrue(n_zero.send_voice_burst(freq_hz=880.0, num_frames=4))
                n_flip.poll()
                self.assertEqual(n_flip.voice_rx_frames, 4)

                # 3) AirBridge remote command + response
                self.assertTrue(n_zero.send_airbridge_cmd(1, AirBridgeCmd(AB_SYS_INFO, 0)))
                n_flip.poll()
                n_zero.poll()
                self.assertTrue(any("LINUX-CM0" in line for line in logs_zero))

                # 4) Pocket Fax (64 chunks = full 128x64 Ghost stamp!) + StreetPass
                stamp = fax_ghost_stamp()
                self.assertTrue(n_zero.send_fax_image(stamp, ADDR_BROADCAST))
                for _ in range(8):
                    n_flip.poll()
                self.assertEqual(n_flip.fax_rx_count, 64)
                self.assertEqual(bytes(n_flip.fax_fb), bytes(stamp))

                self.assertTrue(n_zero.send_streetpass(tag="DC34", badge_id=0xCAFE))
                n_flip.poll()
                self.assertEqual(len(n_flip.streetpass_badges), 1)
                self.assertEqual(n_flip.streetpass_badges[0].tag, "DC34")

                # 5) 4-Power Foxhunt burst
                self.assertTrue(n_flip.send_foxhunt_burst())
                n_zero.poll()
                self.assertGreaterEqual(n_zero.fox.score(), 85)

                # 6) AirSynth note + drum jam
                self.assertTrue(n_zero.send_synth(SynthEvent(SYNTH_NOTE_ON, 0, 69, 110, 80)))
                self.assertTrue(n_zero.send_synth(SynthEvent(SYNTH_DRUM_HIT, 0, 0, 120, 40)))
                n_flip.poll()
                self.assertEqual(n_flip.synth_rx_count, 2)
            finally:
                store.close()

    def test_udp_virtual_radio_airbridge_roundtrip(self):
        logs1: list[str] = []
        logs2: list[str] = []
        r1 = UdpVirtualRadio(slot=4)
        r2 = UdpVirtualRadio(slot=5)
        try:
            n1 = GhostZeroNode(r1, "night-owl-42", 1, "FLIP-1", on_log=logs1.append)
            n2 = GhostZeroNode(r2, "night-owl-42", 3, "CP-ZERO", on_log=logs2.append)
            n1.hop_idx = 2
            n1.radio.set_channel(n1.profile.hop_table[2])
            n2.hop_idx = 9
            n2.radio.set_channel(n2.profile.hop_table[9])
            n2.send_airbridge_cmd(1, AirBridgeCmd(AB_SYS_INFO, 0))
            time.sleep(0.03)
            n1.poll()
            time.sleep(0.03)
            n2.poll()
            self.assertTrue(any("LINUX-CM0" in m for m in logs2))
        finally:
            r1.close()
            r2.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
