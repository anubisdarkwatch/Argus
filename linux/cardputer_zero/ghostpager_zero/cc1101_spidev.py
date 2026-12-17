"""Linux spidev TI CC1101 Sub-GHz (300-928 MHz) add-on driver for CardputerZero.

Auto-probes CC1101 silicon (PARTNUM=0x00, VERSION=0x14 or 0x04) on any free spidev CS,
enabling calibrated dBm Sub-GHz spectrum scanning (315/433.92/868.35/915 MHz) and
long-range encrypted 32-byte Argus frames alongside your Rabbit Labs 5V nRF24!
"""

from __future__ import annotations

from dataclasses import dataclass
import glob
import time
from typing import List, Optional, Tuple

from .protocol import FRAME_SIZE

CMD_SRES = 0x30
CMD_SCAL = 0x33
CMD_SRX = 0x34
CMD_STX = 0x35
CMD_SIDLE = 0x36
CMD_SFRX = 0x3A
CMD_SFTX = 0x3B

STAT_PARTNUM = 0x30
STAT_VERSION = 0x31
STAT_RSSI = 0x34
STAT_MARCSTATE = 0x35
STAT_RXBYTES = 0x3B
REG_FIFO = 0x3F

SUBGHZ_BANDS = [
    ("315 MHz", 315_000_000),
    ("433.92M", 433_920_000),
    ("868.35M", 868_350_000),
    ("915 MHz", 915_000_000),
]


@dataclass
class SubGhzScan:
    band_name: str
    center_hz: int
    peak_hz: int
    peak_dbm: int
    bin_dbm: List[int]


def _raw_rssi_to_dbm(raw: int) -> int:
    s = raw - 256 if raw >= 128 else raw
    return (s // 2) - 74


class LinuxCC1101Radio:
    def __init__(self, spi_bus: int = 0, spi_dev: int = 0, spi_hz: int = 1_000_000):
        import spidev  # type: ignore

        self.spi_bus = spi_bus
        self.spi_dev = spi_dev
        self.spi = spidev.SpiDev()
        self.spi.open(spi_bus, spi_dev)
        self.spi.max_speed_hz = spi_hz
        self.spi.mode = 0
        self.present = False
        self.partnum = 0xFF
        self.version = 0xFF
        self.freq_hz = 433_920_000
        self.band_idx = 1

    def close(self) -> None:
        self.spi.close()

    def _strobe(self, cmd: int) -> int:
        return self.spi.xfer2([cmd])[0]

    def _read_reg(self, addr: int, status: bool = False) -> int:
        return self.spi.xfer2([addr | (0xC0 if status else 0x80), 0x00])[1]

    def _write_reg(self, addr: int, val: int) -> None:
        self.spi.xfer2([addr & 0x3F, val & 0xFF])

    def probe(self) -> bool:
        self._strobe(CMD_SRES)
        time.sleep(0.002)
        self.partnum = self._read_reg(STAT_PARTNUM, status=True)
        self.version = self._read_reg(STAT_VERSION, status=True)
        self.present = self.partnum == 0x00 and self.version in (0x14, 0x04)
        return self.present

    def set_freq_hz(self, freq_hz: int) -> None:
        fword = (freq_hz << 16) // 26_000_000
        self.freq_hz = freq_hz
        self._strobe(CMD_SIDLE)
        self._write_reg(0x0D, (fword >> 16) & 0xFF)
        self._write_reg(0x0E, (fword >> 8) & 0xFF)
        self._write_reg(0x0F, fword & 0xFF)
        self._strobe(CMD_SCAL)
        time.sleep(0.001)

    def init(self, band_idx: int = 1, sync_word: int = 0xD391) -> bool:
        if not self.probe():
            return False
        self.band_idx = band_idx % len(SUBGHZ_BANDS)
        self._strobe(CMD_SIDLE)
        self._write_reg(0x04, (sync_word >> 8) & 0xFF)
        self._write_reg(0x05, sync_word & 0xFF)
        self._write_reg(0x06, FRAME_SIZE)
        self._write_reg(0x07, 0x04)
        self._write_reg(0x08, 0x44)
        self._write_reg(0x0B, 0x06)
        self._write_reg(0x10, 0xCA)
        self._write_reg(0x11, 0x83)
        self._write_reg(0x12, 0x13)
        self._write_reg(0x13, 0x22)
        self._write_reg(0x15, 0x35)
        self._write_reg(0x18, 0x18)
        self._write_reg(0x19, 0x16)
        self._write_reg(0x1B, 0x43)
        self._write_reg(0x21, 0x56)
        self._write_reg(0x22, 0x10)
        self._write_reg(0x3E, 0xC0)
        self.set_freq_hz(SUBGHZ_BANDS[self.band_idx][1])
        self.start_rx()
        return True

    def start_rx(self) -> None:
        self._strobe(CMD_SIDLE)
        self._strobe(CMD_SFRX)
        self._strobe(CMD_SRX)

    def read_rssi_dbm(self) -> int:
        return _raw_rssi_to_dbm(self._read_reg(STAT_RSSI, status=True))

    def scan_band(self, band_idx: int) -> SubGhzScan:
        name, center = SUBGHZ_BANDS[band_idx % len(SUBGHZ_BANDS)]
        saved = self.freq_hz
        bins: List[int] = []
        peak_dbm = -128
        peak_hz = center
        start_hz = center - 750_000
        for i in range(16):
            f = start_hz + i * 100_000
            self.set_freq_hz(f)
            self._strobe(CMD_SRX)
            time.sleep(0.0015)
            dbm = self.read_rssi_dbm()
            bins.append(dbm)
            if dbm > peak_dbm:
                peak_dbm = dbm
                peak_hz = f
        self.set_freq_hz(saved)
        self.start_rx()
        return SubGhzScan(name, center, peak_hz, peak_dbm, bins)

    def tx_frame(self, wire: bytes) -> bool:
        if not self.present:
            return False
        self._strobe(CMD_SIDLE)
        self._strobe(CMD_SFTX)
        self.spi.xfer2([REG_FIFO | 0x40] + list(wire[:FRAME_SIZE]))
        self._strobe(CMD_STX)
        deadline = time.monotonic() + 0.04
        ok = False
        while time.monotonic() < deadline:
            if (self._read_reg(STAT_MARCSTATE, status=True) & 0x1F) == 0x01:
                ok = True
                break
            time.sleep(0.0005)
        self.start_rx()
        return ok

    def rx_frame(self) -> Optional[Tuple[bytes, int]]:
        if not self.present:
            return None
        rxb = self._read_reg(STAT_RXBYTES, status=True)
        if rxb & 0x80:
            self.start_rx()
            return None
        if (rxb & 0x7F) < FRAME_SIZE + 2:
            return None
        res = self.spi.xfer2([REG_FIFO | 0xC0] + [0x00] * (FRAME_SIZE + 2))[1:]
        crc_ok = bool(res[FRAME_SIZE + 1] & 0x80)
        rssi = _raw_rssi_to_dbm(res[FRAME_SIZE])
        self.start_rx()
        if not crc_ok:
            return None
        return bytes(res[:FRAME_SIZE]), rssi


def autodetect_cc1101(exclude_dev: Optional[Tuple[int, int]] = None) -> Optional[LinuxCC1101Radio]:
    """Scan available /dev/spidev* devices (skipping the active nRF24 CS) for a TI CC1101."""
    for path in sorted(glob.glob("/dev/spidev*")):
        try:
            b_str, d_str = path.replace("/dev/spidev", "").split(".")
            b, d = int(b_str), int(d_str)
            if exclude_dev is not None and (b, d) == exclude_dev:
                continue
            r = LinuxCC1101Radio(spi_bus=b, spi_dev=d)
            if r.probe():
                return r
            r.close()
        except Exception:
            continue
    return None
