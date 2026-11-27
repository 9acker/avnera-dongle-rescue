"""A software model of an Avnera dongle, for tests and for rehearsing a rescue.

It models what was observed on real hardware:

* bootloader (170d:0100) when the flash header is invalid, firmware mode otherwise
* NOR flash semantics: program = AND, 4 KB sector erase to FF
* the SPI engine: C42D mode, C42E job, C436 configuration, C422.. opcode table
* erase only with C425=20 and job length 0; job length > 0 is ignored by the chip
* PAGE PROGRAM with page size 0 loops forever (hang)
* transfers > 8 bytes hang the bootloader, > 32 bytes reset it
* the opcode patch in C425 survives soft resets, but not a power cycle
* a hung bootloader never recovers by itself (only a replug helps)
"""
from __future__ import annotations

import random
from pathlib import Path

from . import devices
from .errors import DeviceGone, DeviceNotFound
from .ffimage import FirmwareImage
from .spi import OPCODES_BOOT, OPCODES_FIRMWARE, SECTOR
from .transport import BOOTLOADER, FIRMWARE, Connector, DeviceInfo, Transport, _pad

IDLE = bytes([0xFF, 0x01]) + bytes(62)


def find_usb_pid(flash: bytes) -> int | None:
    i = 0
    while True:
        i = flash.find(b"\x12\x01", i, 0x10000)
        if i < 0:
            return None
        d = flash[i:i + 18]
        if len(d) == 18 and d[8:10] == b"\x38\x10" and d[7] in (8, 16, 32, 64):
            return d[10] | d[11] << 8
        i += 1


class SimDongle:
    def __init__(self, flash: bytes | bytearray, hang_on_erase: bool = False, hang_rate: float = 0.0,
                 seed: int = 1, path: str = "sim"):
        self.flash = bytearray(flash)
        self.size = len(self.flash)
        self.hang_on_erase = hang_on_erase
        self.hang_rate = hang_rate
        self.rng = random.Random(seed)
        self.path = path
        self.generation = 0
        self.plugged = True
        self.stats = {"erase": 0, "program": 0, "hangs": 0, "replugs": 0}
        self.mem = bytearray(0x10000)
        self.power_on()

    # -- lifecycle -----------------------------------------------------------
    def header_valid(self) -> bool:
        h = bytes(self.flash[:8])
        return h[0] == 0x7B and h not in (bytes(8), b"\xff" * 8)

    def _boot(self, keep_opcodes: bytes | None) -> None:
        self.mem = bytearray(0x10000)
        self.mode = FIRMWARE if self.header_valid() else BOOTLOADER
        if self.mode == FIRMWARE:
            h = self.flash[:8]
            self.mem[0xC436:0xC436 + 15] = bytes([h[0], h[1], h[3], h[4]]) + (0x20000).to_bytes(4, "little") + \
                bytes([3, 0x20]) + bytes(5)
            self.mem[0xC422:0xC428] = OPCODES_FIRMWARE
            self.pid = find_usb_pid(self.flash) or 0x12AD
        else:
            self.mem[0xC422:0xC428] = keep_opcodes or OPCODES_BOOT
            self.mem[0xC42E:0xC436] = bytes.fromhex("08 00 00 00 01 d1 00 00")
        self.mem[0xF0E2] = 0x05
        self.hung = False
        self.hang_next = False
        self.response = IDLE
        self.generation += 1

    def power_on(self) -> None:
        self._boot(None)

    def soft_reset(self) -> None:
        self._boot(bytes(self.mem[0xC422:0xC428]) if self.mode == BOOTLOADER else None)

    def replug(self) -> None:
        self.stats["replugs"] += 1
        self.plugged = True
        self.power_on()

    @property
    def info(self) -> DeviceInfo:
        if self.mode == BOOTLOADER:
            return DeviceInfo(devices.AVNERA_VID, 0x0100, BOOTLOADER, "sim", self.path, 1, "sim")
        return DeviceInfo(devices.VENDOR_ID, self.pid, FIRMWARE, "sim", self.path, 5, "sim")

    # -- protocol ------------------------------------------------------------
    def _hang(self) -> None:
        self.hung = True
        self.stats["hangs"] += 1

    def handle(self, pkt: bytes) -> None:
        if self.hung:
            return
        if self.hang_next:
            self._hang()
            return
        if self.hang_rate and self.rng.random() < self.hang_rate:
            self._hang()
            return
        if pkt[:4] == b"\xff\x05\x00\x05":
            self.soft_reset()
            return
        if pkt[0] != 0xFF or pkt[4:7] != b"\x04\x00\x00":
            return
        ln, op = pkt[7], pkt[8]
        if ln == 2:
            self._trigger(op)
            return
        addr = pkt[9] | pkt[10] << 8
        if op == 0x00:
            data = pkt[11:7 + ln]
            self.mem[addr:addr + len(data)] = data
        elif op == 0x81:
            n = pkt[11]
            if n > 8:
                self.hang_next = True
            data = bytes(self.mem[addr:addr + n])
            self.response = bytes([0xFF, 0x13, 0x05, 0xFE, 0x00, 0x04, 0x00, 4 + n, 0x81, addr & 0xFF, addr >> 8]) + data

    def _job(self):
        j = self.mem[0xC42E:0xC436]
        return int.from_bytes(j[0:4], "little"), int.from_bytes(j[4:6], "little"), int.from_bytes(j[6:8], "little")

    def _trigger(self, op: int) -> None:
        cfg = self.mem[0xC436:0xC436 + 15]
        if self.mem[0xC42D] != 0x01 or cfg[8] != 3:
            return  # engine not in SPI mode / not configured: nothing happens on the bus
        faddr, ram, ln = self._job()
        if ln > 32:
            self.soft_reset()
            self.generation += 1
            return
        if op == 0x84:
            for i in range(ln):
                self.mem[ram + i] = self.flash[(faddr + i) % self.size]
            if ln > 8:
                self.hang_next = True
        elif op == 0x03:
            pp = self.mem[0xC425]
            if pp == 0x02:
                if ln == 0:
                    return
                if cfg[9] == 0:
                    self._hang()  # WREN + PP without data, forever
                    return
                for i in range(ln):
                    self.flash[(faddr + i) % self.size] &= self.mem[ram + i]
                self.stats["program"] += 1
                if ln > 8:
                    self.hang_next = True
            elif pp == 0x20 and ln == 0:
                base = (faddr % self.size) & ~(SECTOR - 1)
                self.flash[base:base + SECTOR] = b"\xff" * SECTOR
                self.stats["erase"] += 1
                if self.hang_on_erase:
                    self._hang()

    def get_feature(self) -> bytes:
        if self.hung:
            return IDLE
        return _pad(self.response)

    # -- persistence -----------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path, **kw) -> "SimDongle":
        return cls(Path(path).read_bytes(), path=str(path), **kw)

    def save(self, path: str | Path | None = None) -> None:
        Path(path or self.path).write_bytes(bytes(self.flash))


class SimTransport(Transport):
    def __init__(self, sim: SimDongle):
        self.sim = sim
        self.info = sim.info
        self.gen = sim.generation

    def _check(self) -> None:
        if not self.sim.plugged or self.sim.generation != self.gen:
            raise DeviceGone("simulated device re-enumerated")

    def set_feature(self, data: bytes) -> None:
        self._check()
        self.sim.handle(_pad(data))

    def get_feature(self) -> bytes:
        self._check()
        return self.sim.get_feature()


class SimConnector(Connector):
    def __init__(self, sim: SimDongle):
        super().__init__(backend="sim")
        self.sim = sim

    def scan(self) -> list[DeviceInfo]:
        return [self.sim.info] if self.sim.plugged else []

    def open(self, mode: str | None = None) -> Transport:
        self.close()
        if not self.sim.plugged or (mode and self.sim.mode != mode):
            raise DeviceNotFound(f"simulated device is in {self.sim.mode} mode")
        self.transport = SimTransport(self.sim)
        return self.transport

    def wait_for(self, mode, timeout=60.0, gone_first=False, poll=0.5):
        devs = [d for d in self.scan() if mode is None or d.mode == mode]
        return devs[0] if devs else None

    def replug(self) -> None:
        self.sim.replug()


# ---------------------------------------------------------------------- practice images
DAMAGE_MODES = ("known", "header", "page", "random-sector", "erased-sector", "foreign", "none")


def build_flash(image: FirmwareImage, size: int = 0x20000, damage: str = "known", seed: int = 1) -> bytes:
    """Flash content as a used dongle would have it, plus the chosen kind of damage."""
    rng = random.Random(seed)
    flash = bytearray(b"\xff" * size)
    for a, v in image.data.items():
        if a < size:
            flash[a] = v
    for start, end in image.device_specific_ranges():   # fake pairing data
        if image.section_at(start).name.lower() == "macconfig":
            for a in range(start + 4, min(end, start + 0x13)):
                flash[a] = rng.randrange(256)
    fw_sectors = [s for s in range(0, image.firmware_end, SECTOR)
                  if not any(a < s + SECTOR and s < b for a, b in image.device_specific_ranges())]

    def and_damage(addr: int, n: int) -> None:
        for a in range(addr, addr + n):
            flash[a] &= rng.randrange(256)

    if damage in ("known", "header"):
        flash[0:8] = bytes(8)
    if damage in ("known", "page"):
        and_damage(0xA0, 0x20)
    if damage == "random-sector":
        s = rng.choice(fw_sectors[1:] or fw_sectors)
        and_damage(s + rng.randrange(0, SECTOR - 64, 8), 64)
        flash[0:8] = bytes(8)
    if damage == "erased-sector":
        s = rng.choice(fw_sectors[1:] or fw_sectors)
        flash[s:s + SECTOR] = b"\xff" * SECTOR
        flash[0:8] = bytes(8)
    if damage == "foreign":   # a different firmware build: bits flip in both directions
        v = image.section("version")
        for a in range(v.start + 6, v.start + 20):
            flash[a] ^= 0x11
        flash[0:8] = bytes(8)
    return bytes(flash)
