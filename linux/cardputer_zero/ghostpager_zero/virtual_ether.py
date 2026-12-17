"""Virtual 2.4 GHz radio backends for single-board & multi-terminal testing.

1. InProcessEther / InProcessRadio: zero-socket deterministic virtual air for unit tests.
2. UdpVirtualRadio: simulates 2.4 GHz RF channels + 5-byte pipe addresses over localhost UDP,
   letting you run 2+ GhostPager terminals on one PC or CardputerZero without a second nRF24!
"""

from __future__ import annotations

from collections import deque
import random
import socket
import struct
from typing import Deque, List, Optional

from .nrf24_spidev import SelfTestReport
from .protocol import FRAME_SIZE


class InProcessEther:
    def __init__(self) -> None:
        self.radios: List["InProcessRadio"] = []
        self.total_packets = 0

    def register(self, radio: "InProcessRadio") -> None:
        self.radios.append(radio)

    def broadcast(self, sender: "InProcessRadio", ch: int, addr: bytes, wire: bytes) -> bool:
        self.total_packets += 1
        acked = False
        for peer in self.radios:
            if peer is sender:
                continue
            if peer.channel == ch and peer.addr == addr:
                peer.rx_queue.append(wire)
                acked = True
        return acked


class InProcessRadio:
    def __init__(self, ether: InProcessEther):
        self.ether = ether
        self.channel = 2
        self.addr = b"GHOST"
        self.tx_power = 2
        self.rx_queue: Deque[bytes] = deque(maxlen=64)
        self.initialized = False
        ether.register(self)

    def init(self, addr: bytes, channel: int, tx_power: int = 2) -> bool:
        self.addr = addr[:5]
        self.channel = channel
        self.tx_power = tx_power
        self.initialized = True
        return True

    def set_address(self, addr: bytes) -> None:
        self.addr = addr[:5]

    def set_channel(self, ch: int) -> None:
        self.channel = ch & 0x7F

    def set_tx_power(self, pwr: int) -> None:
        self.tx_power = pwr & 0x03

    def start_rx(self) -> None:
        pass

    def tx_packet(self, data: bytes, wait_ack: bool = False) -> bool:
        acked = self.ether.broadcast(self, self.channel, self.addr, data[:FRAME_SIZE])
        return acked if wait_ack else True

    def read_rx(self) -> Optional[bytes]:
        return self.rx_queue.popleft() if self.rx_queue else None

    def self_test(self, hop_table: List[int]) -> SelfTestReport:
        return SelfTestReport(True, True, True, True, 0x0E, 0x0E, 3, [1 for _ in hop_table])

    def close(self) -> None:
        pass


class UdpVirtualRadio:
    """Multi-terminal virtual 2.4 GHz ether over localhost UDP (ports 42400..42407).

    Encapsulates [channel (1B) + rf_addr (5B) + wire_frame (32B)] so FHSS channel matching
    and room address filtering behave just like real nRF24L01+ hardware!
    """

    BASE_PORT = 42400
    SLOT_COUNT = 8
    has_hardware_ack = False

    def __init__(self, slot: int = 0, host: str = "127.0.0.1"):
        self.host = host
        self.slot = slot % self.SLOT_COUNT
        self.port = self.BASE_PORT + self.slot
        self.channel = 2
        self.addr = b"GHOST"
        self.tx_power = 2
        self.initialized = False
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            try:
                self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            except OSError:
                pass
        self.sock.bind((self.host, self.port))
        self.sock.setblocking(False)

    def init(self, addr: bytes, channel: int, tx_power: int = 2) -> bool:
        self.addr = addr[:5]
        self.channel = channel
        self.tx_power = tx_power
        self.initialized = True
        return True

    def set_address(self, addr: bytes) -> None:
        self.addr = addr[:5]

    def set_channel(self, ch: int) -> None:
        self.channel = ch & 0x7F

    def set_tx_power(self, pwr: int) -> None:
        self.tx_power = pwr & 0x03

    def start_rx(self) -> None:
        pass

    def tx_packet(self, data: bytes, wait_ack: bool = False) -> bool:
        pkt = struct.pack("<B", self.channel) + self.addr[:5] + data[:FRAME_SIZE]
        for s in range(self.SLOT_COUNT):
            if s == self.slot:
                continue
            try:
                self.sock.sendto(pkt, (self.host, self.BASE_PORT + s))
            except OSError:
                pass
        return True

    def read_rx(self) -> Optional[bytes]:
        while True:
            try:
                pkt, _ = self.sock.recvfrom(128)
            except BlockingIOError:
                return None
            except ConnectionResetError:
                continue
            except OSError:
                return None
            if len(pkt) != 1 + 5 + FRAME_SIZE:
                continue
            ch = pkt[0]
            addr = pkt[1:6]
            if ch == self.channel and addr == self.addr:
                return pkt[6:]

    def self_test(self, hop_table: List[int]) -> SelfTestReport:
        rng = random.Random(42)
        return SelfTestReport(
            True, True, True, True, 0x0E, 0x0E, 4, [rng.randint(0, 5) for _ in hop_table]
        )

    def close(self) -> None:
        self.sock.close()
