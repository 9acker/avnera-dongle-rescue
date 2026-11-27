"""Untested operations, only reachable with --experimental.

enter_bootloader: puts a *working* dongle into the bootloader on purpose by programming the
8-byte flash header to zero (bits 1->0 only, no erase) and resetting. This reproduces the
known failure, so that the rescue path can be tested on a healthy dongle. ``rescue``
afterwards restores the header from the image.
"""
from __future__ import annotations

from .errors import SafetyError, VerifyError
from .protocol import OP_RAM_TO_SPI, RAM_BUF, REG_CFG, REG_JOB, REG_MODE
from .session import Session
from .spi import KNOWN_OPCODE_TABLES
from .transport import FIRMWARE, BOOTLOADER
from .ui import UI


def enter_bootloader(session: Session, ui: UI, expected_header: bytes) -> bool:
    if session.mode != FIRMWARE:
        raise SafetyError("the dongle must run its normal firmware for this")
    link, spi = session.link, session.spi
    tbl = spi.opcodes()
    if tbl not in KNOWN_OPCODE_TABLES or tbl[3] != 0x02:
        raise SafetyError(f"unexpected SPI opcode table {tbl.hex(' ')}")
    head = spi.read(0, 8)
    if head != expected_header:
        raise SafetyError(f"flash header {head.hex(' ')} is not the image header {expected_header.hex(' ')}")
    cfg = link.read_range(REG_CFG, 15)
    ui.info(f"firmware SPI config: {cfg.hex(' ')}")
    ui.require_critical(
        "EXPERIMENTAL: this programs the flash header to 00 so that the dongle starts in the\n"
        "bootloader. The dongle stops working until 'rescue' has repaired it.\n"
        "Make sure the matching firmware image is available.", "BREAK")
    new_cfg = bytearray(cfg)
    new_cfg[9] = 0x20
    link.write(REG_CFG, bytes(new_cfg))
    link.write(RAM_BUF, bytes(8))
    link.write(REG_MODE, b"\x01")
    link.write(REG_JOB, (0).to_bytes(4, "little") + RAM_BUF.to_bytes(2, "little") + (8).to_bytes(2, "little"))
    link.trigger(OP_RAM_TO_SPI, link.timing.program)
    link.write(REG_CFG, bytes(cfg))
    now = spi.read(0, 8)
    ui.info(f"flash header now: {now.hex(' ')}")
    if now == head:
        raise VerifyError("the header did not change; the firmware refused the write")
    ui.info("Resetting the dongle ...")
    link.reset()
    session.close()
    session.connector.replug()  # simulator only
    dev = session.connector.wait_for(BOOTLOADER, timeout=20, gone_first=False)
    ui.info(f"now: {dev.describe() if dev else 'not detected (replug it)'}")
    return dev is not None
