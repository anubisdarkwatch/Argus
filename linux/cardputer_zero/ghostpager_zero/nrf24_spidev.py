"""Linux spidev + GPIO nRF24L01+ driver for M5Stack CardputerZero (Raspberry Pi CM0)."""

from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import List, Optional

from .protocol import FRAME_SIZE, ISM_MAX_CH, ISM_MIN_CH


def enable_cardputer_zero_5v(enable: bool = True) -> bool:
    """Toggle M5Stack CardputerZero 5VOUT (EXT Pin 6 / Grove) automatically.

    Tries in order:
      1. Linux sysfs LED/power control (/sys/class/leds/*5v*/brightness, *grove*/brightness)
      2. Raw Linux /dev/i2c-* M5IOE1 expander (0x4F, GPIO_M_L=0x03 / GPIO_O_L=0x05 bit 3)
    Safely no-ops on non-CardputerZero hosts.
    """
    import glob

    val_str = "1" if enable else "0"
    for pattern in ("/sys/class/leds/*5v*/brightness", "/sys/class/leds/*grove*/brightness"):
        for path in glob.glob(pattern):
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(val_str)
                time.sleep(0.05)
                return True
            except OSError:
                continue

    try:
        import fcntl
    except ImportError:
        return False

    I2C_SLAVE = 0x0703
    I2C_SLAVE_FORCE = 0x0706
    M5IOE1_ADDR = 0x4F
    REG_GPIO_M_L = 0x03
    REG_GPIO_O_L = 0x05
    BIT_5V_EN = 0x08  # bit 3 = PYG4_GROVE_EN

    for bus in (1, 0, 10, 11):
        dev = f"/dev/i2c-{bus}"
        if not os.path.exists(dev):
            continue
        fd = None
        try:
            fd = os.open(dev, os.O_RDWR)
            try:
                fcntl.ioctl(fd, I2C_SLAVE, M5IOE1_ADDR)
            except OSError:
                fcntl.ioctl(fd, I2C_SLAVE_FORCE, M5IOE1_ADDR)
            os.write(fd, bytes([REG_GPIO_M_L]))
            m_val = os.read(fd, 1)[0]
            os.write(fd, bytes([REG_GPIO_M_L, m_val | BIT_5V_EN]))
            os.write(fd, bytes([REG_GPIO_O_L]))
            o_val = os.read(fd, 1)[0]
            new_o = (o_val | BIT_5V_EN) if enable else (o_val & (~BIT_5V_EN & 0xFF))
            os.write(fd, bytes([REG_GPIO_O_L, new_o]))
            time.sleep(0.05)
            return True
        except OSError:
            continue
        finally:
            if fd is not None:
                os.close(fd)
    return False

CMD_R_REGISTER = 0x00
CMD_W_REGISTER = 0x20
CMD_R_RX_PAYLOAD = 0x61
CMD_W_TX_PAYLOAD = 0xA0
CMD_FLUSH_TX = 0xE1
CMD_FLUSH_RX = 0xE2
CMD_W_TX_PAYLOAD_NOACK = 0xB0
CMD_NOP = 0xFF

REG_CONFIG = 0x00
REG_EN_AA = 0x01
REG_EN_RXADDR = 0x02
REG_SETUP_AW = 0x03
REG_SETUP_RETR = 0x04
REG_RF_CH = 0x05
REG_RF_SETUP = 0x06
REG_STATUS = 0x07
REG_RPD = 0x09
REG_RX_ADDR_P0 = 0x0A
REG_TX_ADDR = 0x10
REG_RX_PW_P0 = 0x11
REG_FIFO_STATUS = 0x17
REG_DYNPD = 0x1C
REG_FEATURE = 0x1D

CFG_EN_CRC = 1 << 3
CFG_CRCO_2B = 1 << 2
CFG_PWR_UP = 1 << 1
CFG_PRIM_RX = 1 << 0

STATUS_RX_DR = 1 << 6
STATUS_TX_DS = 1 << 5
STATUS_MAX_RT = 1 << 4
FIFO_RX_EMPTY = 1 << 0


@dataclass
class SelfTestReport:
    spi_alive: bool
    reg_rw_ok: bool
    addr_rw_ok: bool
    pwr_up_ok: bool
    status_byte: int
    config_byte: int
    rpd_hits_ism: int
    hop_rpd: List[int]

    @property
    def passed(self) -> bool:
        return self.spi_alive and self.reg_rw_ok and self.addr_rw_ok and self.pwr_up_ok


class _CEPin:
    """Best-effort GPIO CE pin wrapper supporting gpiod v2, RPi.GPIO, or sysfs fallback."""

    def __init__(self, gpio_num: int, chip: str = "/dev/gpiochip0"):
        self.gpio_num = gpio_num
        self._mode = "noop"
        self._req = None
        self._gpio = None
        try:
            import gpiod  # type: ignore
            from gpiod.line import Direction, Value  # type: ignore

            self._gpiod_val = Value
            self._req = gpiod.request_lines(
                chip,
                consumer="ghostpager",
                config={gpio_num: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE)},
            )
            self._mode = "gpiod2"
            return
        except Exception:
            pass
        try:
            import RPi.GPIO as GPIO  # type: ignore

            GPIO.setwarnings(False)
            GPIO.setmode(GPIO.BCM)
            GPIO.setup(gpio_num, GPIO.OUT, initial=GPIO.LOW)
            self._gpio = GPIO
            self._mode = "rpigpio"
        except Exception:
            self._mode = "noop"

    def set(self, high: bool) -> None:
        if self._mode == "gpiod2" and self._req is not None:
            self._req.set_value(
                self.gpio_num,
                self._gpiod_val.ACTIVE if high else self._gpiod_val.INACTIVE,
            )
        elif self._mode == "rpigpio" and self._gpio is not None:
            self._gpio.output(self.gpio_num, self._gpio.HIGH if high else self._gpio.LOW)

    def close(self) -> None:
        self.set(False)
        if self._mode == "gpiod2" and self._req is not None:
            self._req.release()


class LinuxNRF24Radio:
    """Real nRF24L01+ hardware backend via Linux /dev/spidevX.Y.

    CardputerZero Flipper-GPIO Cap defaults:
      - SPI0_CS1 (EXT Pin 13 / GPIO 7) -> /dev/spidev0.1
      - CE       (EXT Pin 5  / GPIO 22) -> ce_gpio=22
      - 5VOUT    (EXT Pin 6)            -> enabled automatically via M5IOE1 (I2C 0x4F)
    """

    def __init__(self, spi_bus: int = 0, spi_dev: int = 1, ce_gpio: int = 22, spi_hz: int = 1_000_000):
        import spidev  # type: ignore

        enable_cardputer_zero_5v(True)
        self.spi = spidev.SpiDev()
        self.spi.open(spi_bus, spi_dev)
        self.spi.max_speed_hz = spi_hz
        self.spi.mode = 0
        self.ce = _CEPin(ce_gpio)
        self.channel = ISM_MIN_CH
        self.addr = b"GHOST"
        self.tx_power = 2
        self.initialized = False

    def close(self) -> None:
        self.ce.close()
        self.spi.close()

    def _xfer(self, data: List[int]) -> List[int]:
        return self.spi.xfer2(data)

    def read_reg(self, reg: int) -> int:
        return self._xfer([CMD_R_REGISTER | (reg & 0x1F), CMD_NOP])[1]

    def write_reg(self, reg: int, val: int) -> None:
        self._xfer([CMD_W_REGISTER | (reg & 0x1F), val & 0xFF])

    def read_reg_buf(self, reg: int, length: int) -> bytes:
        res = self._xfer([CMD_R_REGISTER | (reg & 0x1F)] + [CMD_NOP] * length)
        return bytes(res[1:])

    def write_reg_buf(self, reg: int, data: bytes) -> None:
        self._xfer([CMD_W_REGISTER | (reg & 0x1F)] + list(data))

    def init(self, addr: bytes, channel: int, tx_power: int = 2) -> bool:
        self.ce.set(False)
        time.sleep(0.005)
        st = self.read_reg(REG_STATUS)
        if st in (0x00, 0xFF):
            return False

        self.addr = addr[:5]
        self.channel = channel & 0x7F
        self.tx_power = tx_power & 0x03

        self.write_reg(REG_CONFIG, CFG_EN_CRC | CFG_CRCO_2B | CFG_PWR_UP)
        time.sleep(0.002)
        self.write_reg(REG_EN_AA, 0x01)
        self.write_reg(REG_EN_RXADDR, 0x01)
        self.write_reg(REG_SETUP_AW, 0x03)
        self.write_reg(REG_SETUP_RETR, 0x02)
        self.write_reg(REG_RF_CH, self.channel)
        self.write_reg(REG_RF_SETUP, (self.tx_power << 1))  # 1 Mbps
        self.write_reg(REG_DYNPD, 0x00)
        self.write_reg(REG_FEATURE, 0x01)
        self.write_reg(REG_RX_PW_P0, FRAME_SIZE)
        self.write_reg_buf(REG_RX_ADDR_P0, self.addr)
        self.write_reg_buf(REG_TX_ADDR, self.addr)
        self.write_reg(REG_STATUS, STATUS_RX_DR | STATUS_TX_DS | STATUS_MAX_RT)
        self._xfer([CMD_FLUSH_TX])
        self._xfer([CMD_FLUSH_RX])

        if self.read_reg(REG_RF_CH) != self.channel:
            return False

        self.initialized = True
        self.start_rx()
        return True

    def set_address(self, addr: bytes) -> None:
        self.addr = addr[:5]
        self.ce.set(False)
        self.write_reg_buf(REG_RX_ADDR_P0, self.addr)
        self.write_reg_buf(REG_TX_ADDR, self.addr)

    def set_channel(self, ch: int) -> None:
        self.channel = ch & 0x7F
        self.write_reg(REG_RF_CH, self.channel)

    def set_tx_power(self, pwr: int) -> None:
        self.tx_power = pwr & 0x03
        self.write_reg(REG_RF_SETUP, self.tx_power << 1)

    def start_rx(self) -> None:
        self.write_reg(REG_CONFIG, CFG_EN_CRC | CFG_CRCO_2B | CFG_PWR_UP | CFG_PRIM_RX)
        self.ce.set(True)
        time.sleep(0.00015)

    def tx_packet(self, data: bytes, wait_ack: bool = False) -> bool:
        self.ce.set(False)
        self.write_reg(REG_CONFIG, CFG_EN_CRC | CFG_CRCO_2B | CFG_PWR_UP)
        self.write_reg(REG_STATUS, STATUS_TX_DS | STATUS_MAX_RT)
        self._xfer([CMD_FLUSH_TX])
        cmd = CMD_W_TX_PAYLOAD if wait_ack else CMD_W_TX_PAYLOAD_NOACK
        self._xfer([cmd] + list(data[:FRAME_SIZE]))

        self.ce.set(True)
        time.sleep(0.00003)
        self.ce.set(False)

        deadline = time.monotonic() + 0.006
        while time.monotonic() < deadline:
            st = self.read_reg(REG_STATUS)
            if st & STATUS_TX_DS:
                self.write_reg(REG_STATUS, STATUS_TX_DS)
                return True
            if st & STATUS_MAX_RT:
                self.write_reg(REG_STATUS, STATUS_MAX_RT)
                self._xfer([CMD_FLUSH_TX])
                return False
            time.sleep(0.0001)
        return False

    def read_rx(self) -> Optional[bytes]:
        if self.read_reg(REG_FIFO_STATUS) & FIFO_RX_EMPTY:
            return None
        res = self._xfer([CMD_R_RX_PAYLOAD] + [CMD_NOP] * FRAME_SIZE)
        self.write_reg(REG_STATUS, STATUS_RX_DR)
        return bytes(res[1:])

    def sample_rpd(self, ch: int) -> bool:
        self.ce.set(False)
        self.write_reg(REG_RF_CH, ch & 0x7F)
        self.write_reg(REG_CONFIG, CFG_PWR_UP | CFG_PRIM_RX)
        self.ce.set(True)
        time.sleep(0.00022)
        hit = bool(self.read_reg(REG_RPD) & 0x01)
        self.ce.set(False)
        return hit

    def self_test(self, hop_table: List[int]) -> SelfTestReport:
        self.ce.set(False)
        st = self.read_reg(REG_STATUS)
        spi_alive = st not in (0x00, 0xFF)
        if not spi_alive:
            return SelfTestReport(False, False, False, False, st, 0, 0, [0] * len(hop_table))

        saved_ch = self.read_reg(REG_RF_CH)
        saved_addr = self.read_reg_buf(REG_TX_ADDR, 5)

        self.write_reg(REG_RF_CH, 0x2A)
        r1 = self.read_reg(REG_RF_CH) == 0x2A
        self.write_reg(REG_RF_CH, 0x4C)
        r2 = self.read_reg(REG_RF_CH) == 0x4C

        probe = b"GHOST"
        self.write_reg_buf(REG_TX_ADDR, probe)
        addr_ok = self.read_reg_buf(REG_TX_ADDR, 5) == probe

        self.write_reg(REG_CONFIG, CFG_EN_CRC | CFG_CRCO_2B | CFG_PWR_UP)
        time.sleep(0.002)
        cfg = self.read_reg(REG_CONFIG)
        pwr_ok = bool(cfg & CFG_PWR_UP)

        ism_hits = sum(1 for ch in range(ISM_MIN_CH, ISM_MAX_CH + 1, 2) if self.sample_rpd(ch))
        hop_rpd = [sum(1 for _ in range(6) if self.sample_rpd(ch)) for ch in hop_table]

        self.write_reg_buf(REG_TX_ADDR, saved_addr)
        self.write_reg(REG_RF_CH, saved_ch)
        if self.initialized:
            self.start_rx()

        return SelfTestReport(spi_alive, r1 and r2, addr_ok, pwr_ok, st, cfg, ism_hits, hop_rpd)
