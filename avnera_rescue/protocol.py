"""Avnera vendor HID protocol (spoken by the ROM bootloader and by the running firmware).

Every message is a 64-byte feature report with id 0xFF::

    ff <outer> 00 <dest> 04 00 00 <inner ...>      (padded with zeros)

    dest  ff = command, fd = read request
    inner [len incl. itself][op][addr lo][addr hi][data ...]

Ops used here: 00 write RAM/register, 81 read RAM (answer on GET_FEATURE, data from byte 11,
max 8 bytes), 84 SPI engine flash->RAM, 03 SPI engine RAM->flash. ``ff 05 00 05`` resets.

The bootloader is fragile: more than 8 bytes per transfer, or commands sent too quickly,
make it hang until it is replugged. All timings below are the ones proven on hardware.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, replace

from .errors import DeviceHung, SafetyError
from .transport import Transport

OP_WRITE, OP_READ, OP_SPI_TO_RAM, OP_RAM_TO_SPI = 0x00, 0x81, 0x84, 0x03
DEST_CMD, DEST_READ = 0xFF, 0xFD

# registers
REG_PINMUX = 0xF0E2      # never written by this tool
REG_SPI_OPCODES = 0xC422  # 6 bytes: WREN RDSR READ PP ERASE WRSR
REG_PP_OPCODE = 0xC425
REG_MODE = 0xC42D         # 01 = SPI
REG_JOB = 0xC42E          # addr32 LE, ram16 LE, len16 LE
REG_CFG = 0xC436          # 15 bytes memory configuration
RAM_BUF = 0xC060
RAM_LO, RAM_HI = 0xC000, 0xC3FF

# Write whitelist: address -> allowed lengths. Anything else is refused.
WRITABLE = {REG_PP_OPCODE: (1,), REG_MODE: (1,), REG_JOB: (8,), REG_CFG: (15,)}

MAX_CHUNK = 8


@dataclass(frozen=True)
class Timing:
    cmd: float = 0.06        # after register/RAM writes in the SPI loops
    read: float = 0.06       # between read request and GET_FEATURE
    xfer: float = 0.15       # after triggering a flash->RAM transfer
    program: float = 0.15    # after triggering an 8-byte program
    erase: float = 2.0       # after triggering a sector erase
    retry: float = 0.3       # before retrying an unexpected answer

    def scaled(self, f: float) -> "Timing":
        return replace(self, **{k: getattr(self, k) * f for k in self.__dataclass_fields__})


def _frame(inner: bytes, dest: int = DEST_CMD, outer: int = 0x0A) -> bytes:
    assert inner[0] == len(inner)
    return bytes([0xFF, outer, 0x00, dest, 0x04, 0x00, 0x00]) + inner


class AvneraLink:
    def __init__(self, transport: Transport, timing: Timing = Timing(), sleep=time.sleep, retries: int = 4):
        self.t = transport
        self.timing = timing
        self.sleep = sleep
        self.retries = retries
        self.log = None  # optional callable(str) for --trace

    def _send(self, pkt: bytes) -> None:
        if self.log:
            self.log(f"> {pkt.hex(' ')}")
        self.t.set_feature(pkt)

    # -- primitives ---------------------------------------------------------
    def write(self, addr: int, data: bytes, delay: float | None = None) -> None:
        data = bytes(data)
        in_ram = RAM_LO <= addr and addr + len(data) - 1 <= RAM_HI and len(data) <= MAX_CHUNK
        if not in_ram and len(data) not in WRITABLE.get(addr, ()):
            raise SafetyError(f"refusing write of {len(data)} bytes to 0x{addr:04x} (not whitelisted)")
        inner = bytes([4 + len(data), OP_WRITE, addr & 0xFF, addr >> 8]) + data
        self._send(_frame(inner, outer=0x18 if len(data) == 15 else 0x0A))
        self.sleep(self.timing.cmd if delay is None else delay)

    def read(self, addr: int, n: int = 8) -> bytes:
        if not 1 <= n <= MAX_CHUNK:
            raise ValueError("RAM reads are limited to 8 bytes")
        req = _frame(bytes([5, OP_READ, addr & 0xFF, addr >> 8, n]), dest=DEST_READ)
        last = b""
        for _ in range(self.retries):
            self._send(req)
            self.sleep(self.timing.read)
            resp = self.t.get_feature()
            if self.log:
                self.log(f"< {resp[:20].hex(' ')}")
            if len(resp) >= 11 + n and resp[0] == 0xFF and resp[8:11] == bytes([OP_READ, addr & 0xFF, addr >> 8]):
                return bytes(resp[11:11 + n])
            last = resp
            self.sleep(self.timing.retry)
        raise DeviceHung(f"no valid answer to read of 0x{addr:04x} (last: {last[:12].hex(' ')})")

    def read_range(self, addr: int, n: int) -> bytes:
        out = bytearray()
        for off in range(0, n, MAX_CHUNK):
            out += self.read(addr + off, min(MAX_CHUNK, n - off))
        return bytes(out)

    def trigger(self, op: int, delay: float) -> None:
        if op not in (OP_SPI_TO_RAM, OP_RAM_TO_SPI):
            raise SafetyError(f"op 0x{op:02x} is not used by this tool")
        self._send(_frame(bytes([2, op])))
        self.sleep(delay)

    def reset(self) -> None:
        """Soft reset (``ff 05 00 05``). Boots the firmware again if the flash is valid."""
        self._send(bytes([0xFF, 0x05, 0x00, 0x05]))
