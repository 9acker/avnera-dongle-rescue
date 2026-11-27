"""A connection to one dongle that survives bootloader hangs.

``Session.run(fn)`` calls ``fn()`` and, when the bootloader hangs or re-enumerates, asks the
user to replug, reopens the device and calls ``fn()`` again. Therefore every ``fn`` passed in
must be idempotent / resumable (all callers in this package are).
"""
from __future__ import annotations

import time

from .errors import DeviceGone, DeviceHung, DeviceNotFound, RescueError
from .protocol import AvneraLink, Timing
from .spi import SpiFlash
from .transport import BOOTLOADER, FIRMWARE, Connector, DeviceInfo
from .ui import UI


class Session:
    def __init__(self, connector: Connector, ui: UI, timing: Timing = Timing(), sleep=time.sleep,
                 flash_size: int = 0x10000, max_recoveries: int = 60, trace=None):
        self.connector, self.ui, self.timing, self.sleep = connector, ui, timing, sleep
        self.flash_size = flash_size
        self.max_recoveries = max_recoveries
        self.recoveries = 0
        self.trace = trace
        self.mode: str | None = None
        self.info: DeviceInfo | None = None
        self.link: AvneraLink | None = None
        self.spi: SpiFlash | None = None

    def open(self, mode: str | None = None) -> DeviceInfo:
        t = self.connector.open(mode)
        self.info = t.info
        self.mode = t.info.mode
        self.link = AvneraLink(t, self.timing, self.sleep)
        self.link.log = self.trace
        self.spi = SpiFlash(self.link, self.flash_size, firmware_mode=self.mode == FIRMWARE)
        return self.info

    def close(self) -> None:
        self.connector.close()

    def _count(self, err: Exception) -> None:
        self.recoveries += 1
        if self.recoveries > self.max_recoveries:
            raise RescueError(f"giving up after {self.max_recoveries} recoveries ({err})")

    def recover(self, err: Exception, what: str) -> None:
        self._count(err)
        mode = self.mode or BOOTLOADER
        self.connector.close()
        if isinstance(err, DeviceGone):
            # re-enumerated by itself? give it a moment before bothering the user
            dev = self.connector.wait_for(mode, timeout=10, poll=0.5)
            if dev:
                self.sleep(1.0)
                self.open(mode)
                return
        while True:
            self.ui.replug(f"The dongle stopped responding during {what} ({err}). This is expected now and then.")
            self.connector.replug()   # no-op on real hardware, replug in the simulator
            interactive = getattr(self.ui, "interactive", True)
            dev = self.connector.wait_for(mode, timeout=300, gone_first=not interactive)
            if dev:
                self.sleep(1.0)
                try:
                    self.open(mode)
                    return
                except (DeviceNotFound, DeviceGone, DeviceHung) as e:
                    err = e
                    self._count(err)
                    continue
            self.ui.warn(f"no device in {mode} mode found")
            self._count(err)

    def run(self, fn, what: str):
        while True:
            try:
                return fn()
            except (DeviceHung, DeviceGone) as e:
                self.recover(e, what)
