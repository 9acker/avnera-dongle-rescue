"""SPI NOR flash access through the Avnera SPI engine.

Read    : RAM canary -> C42D=01 -> C42E job -> op 84 -> read RAM.
Program : C425=02 (PAGE PROGRAM), cfg page size 0x20 -> data to RAM -> C42E job len 8 -> op 03.
Erase   : C425=20 (SECTOR ERASE 4K), cfg page size 0 -> C42E job len **0** -> op 03.
          On the bus: 06, 20 aa aa aa. C425 survives soft resets, so it is always put back.

Only ``repair.py`` calls the writing methods; they carry their own sanity checks as a second
line of defence.
"""
from __future__ import annotations

from .errors import DeviceHung, SafetyError, VerifyError
from .protocol import (OP_RAM_TO_SPI, OP_SPI_TO_RAM, RAM_BUF, REG_CFG, REG_JOB, REG_MODE,
                       REG_PP_OPCODE, REG_SPI_OPCODES, AvneraLink)

SECTOR = 0x1000
BLOCK = 8
PAGE = 0x20

OPCODES_BOOT = bytes.fromhex("06 05 03 02 d8 01")          # bootloader defaults
OPCODES_BOOT_ERASE = bytes.fromhex("06 05 03 20 d8 01")    # PP patched to sector erase
OPCODES_FIRMWARE = bytes.fromhex("06 05 03 02 20 01")      # running firmware
KNOWN_OPCODE_TABLES = (OPCODES_BOOT, OPCODES_BOOT_ERASE, OPCODES_FIRMWARE)

CANARIES = (bytes.fromhex("a5 5a a5 5a a5 5a a5 5a"), bytes.fromhex("5a a5 5a a5 5a a5 5a a5"))


def spi_cfg(size: int = 0x10000, page: int = 0) -> bytes:
    """15-byte memory configuration: [4 header bytes][size32][#addr bytes][page size][0...]."""
    return bytes(4) + size.to_bytes(4, "little") + bytes([3, page]) + bytes(5)


def flash_size_for(end: int) -> int:
    size = 0x10000
    while size < end:
        size *= 2
    return size


class SpiFlash:
    def __init__(self, link: AvneraLink, size: int = 0x10000, firmware_mode: bool = False):
        self.link = link
        self.size = size
        self.firmware_mode = firmware_mode
        self._cfg_page: int | None = None
        self._saved_mode: bytes | None = None

    # -- configuration -----------------------------------------------------
    def _cfg(self, page: int) -> None:
        if self.firmware_mode:
            return  # the running firmware owns C436; never touch it there
        self.link.write(REG_CFG, spi_cfg(self.size, page))
        self._cfg_page = page

    def opcodes(self) -> bytes:
        return self.link.read(REG_SPI_OPCODES, 6)

    def check_opcodes(self) -> bytes:
        tbl = self.opcodes()
        if tbl not in KNOWN_OPCODE_TABLES:
            raise SafetyError(f"unexpected SPI opcode table {tbl.hex(' ')}; refusing to continue "
                              "(different flash chip or firmware?)")
        return tbl

    def ensure_program_opcode(self) -> None:
        """Put C425 back to PAGE PROGRAM (02) if a previous erase left it at 20."""
        tbl = self.check_opcodes()
        if tbl[3] != 0x02:
            self.link.write(REG_PP_OPCODE, b"\x02")
            if self.opcodes()[3] != 0x02:
                raise VerifyError("could not restore the PAGE PROGRAM opcode")

    # -- reading -----------------------------------------------------------
    def begin_read(self) -> None:
        if self.firmware_mode and self._saved_mode is None:
            self._saved_mode = self.link.read(REG_MODE, 1)
        self._cfg(0)
        self.link.write(REG_MODE, b"\x01")

    def end_read(self) -> None:
        """Leave the SPI engine idle (bootloader) or as the firmware had it."""
        self.link.write(REG_MODE, self._saved_mode if self._saved_mode is not None else b"\x00")
        self._saved_mode = None

    def _job(self, addr: int, n: int) -> bytes:
        return addr.to_bytes(4, "little") + RAM_BUF.to_bytes(2, "little") + n.to_bytes(2, "little")

    def read_block(self, addr: int, n: int = BLOCK) -> bytes:
        if not 1 <= n <= BLOCK:
            raise ValueError("transfers are limited to 8 bytes")
        if addr < 0 or addr + n > self.size:
            raise ValueError(f"read 0x{addr:05x}+{n} outside flash")
        t = self.link.timing
        if not self.firmware_mode and self._cfg_page != 0:
            self._cfg(0)   # reads were only ever proven with page size 0
        for canary in CANARIES:
            self.link.write(RAM_BUF, canary)
            self.link.write(REG_MODE, b"\x01")
            self.link.write(REG_JOB, self._job(addr, n))
            self.link.trigger(OP_SPI_TO_RAM, t.xfer)
            data = self.link.read(RAM_BUF, n)
            if data != canary[:n]:
                return data
        # both canaries came back unchanged: no transfer happened
        raise DeviceHung(f"flash transfer at 0x{addr:05x} did not happen")

    def read(self, addr: int, n: int, progress=None) -> bytes:
        self.begin_read()
        out = bytearray()
        for a in range(addr, addr + n, BLOCK):
            out += self.read_block(a, min(BLOCK, addr + n - a))
            if progress:
                progress(len(out), n)
        self.end_read()
        return bytes(out)

    # -- writing (bootloader only) --------------------------------------------
    def _require_bootloader(self) -> None:
        if self.firmware_mode:
            raise SafetyError("flash writes are only done in bootloader mode")

    def program_block(self, addr: int, data: bytes) -> None:
        """Program 8 bytes. Flash semantics: result = old AND data. Caller verifies."""
        self._require_bootloader()
        if len(data) != BLOCK or addr % BLOCK or addr + BLOCK > self.size:
            raise SafetyError(f"bad program request 0x{addr:05x}+{len(data)}")
        if self._cfg_page != PAGE:
            self._cfg(PAGE)
        self.link.write(RAM_BUF, data)
        self.link.write(REG_MODE, b"\x01")
        self.link.write(REG_JOB, self._job(addr, BLOCK))
        self.link.trigger(OP_RAM_TO_SPI, self.link.timing.program)

    def erase_sector(self, addr: int) -> None:
        """Erase one 4 KB sector. The bootloader may hang afterwards (needs a replug)."""
        self._require_bootloader()
        if addr % SECTOR or addr + SECTOR > self.size:
            raise SafetyError(f"bad erase request 0x{addr:05x}")
        sent = False
        try:
            self.check_opcodes()
            self._cfg(0)                                   # page size 0: opcode + address only
            self.link.write(REG_PP_OPCODE, b"\x20")
            if self.opcodes() != OPCODES_BOOT_ERASE:
                self.link.write(REG_PP_OPCODE, b"\x02")
                raise VerifyError("could not switch the SPI engine to sector erase")
            self.link.write(REG_MODE, b"\x01")
            self.link.write(REG_JOB, self._job(addr, 0))   # len 0, otherwise the chip ignores it
            sent = True
            self.link.trigger(OP_RAM_TO_SPI, self.link.timing.erase)
            self.ensure_program_opcode()
        except Exception as e:
            e.after_trigger = sent   # tells the caller whether the erase command went out
            raise
        self._cfg_page = None
