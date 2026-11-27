"""The guided rescue: detect -> image -> identify -> backup -> diagnose -> plan -> repair -> restart.

Nothing is written before the user typed the confirmation word at the plan step. All state
lives in the work folder, so an interrupted rescue can simply be started again.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import devices
from .backup import Backup, make_backup
from .diagnose import (HEALTHY, NOT_REPAIRABLE, REPAIRABLE, WRONG_IMAGE, diagnose, format_report,
                       required_length)
from .errors import RescueError, UserAbort
from .gg import FoundImage, find_images
from .identify import DAMAGED, EXACT, identify, identify_dump
from .repair import Repairer, build_plan
from .session import Session
from .transport import BOOTLOADER, FIRMWARE
from .ui import UI

SECONDS_PER_KB_READ = 50  # measured on real hardware


def _minutes(nbytes: int, passes: int = 1) -> float:
    return nbytes / 1024 * SECONDS_PER_KB_READ * passes / 60


class Wizard:
    def __init__(self, session: Session, ui: UI, image_paths: list[str], workdir: Path,
                 include_default_paths: bool = True):
        self.s, self.ui = session, ui
        self.image_paths = image_paths
        self.workdir = Path(workdir)
        self.include_defaults = include_default_paths
        self.current_file = self.workdir / "current.json"

    # ------------------------------------------------------------------ steps
    def find_device(self) -> None:
        ui, conn = self.ui, self.s.connector
        ui.step("1/7 Find the dongle")
        devs = conn.scan()
        if not devs:
            ui.info("No dongle found. Plug it in now (directly, not through a hub if possible).")
            dev = conn.wait_for(None, timeout=120)
            if not dev:
                raise RescueError("no dongle found. On Linux check the udev rule (docs/linux-setup.md).")
            devs = [dev]
        for d in devs:
            ui.info(f"Found: {d.describe()}  [{d.mode}]")
        boot = [d for d in devs if d.mode == BOOTLOADER]
        if not boot:
            d = devs[0]
            dev = d.device
            ui.info("")
            ui.info("The dongle runs its normal firmware, so the flash header is fine and it is not")
            ui.info("stuck in the bootloader. This tool has nothing to repair here.")
            if dev:
                ui.info(f"Device: {dev.name} (support level: {dev.support}).")
            raise UserAbort("no dongle in bootloader mode")
        bl = boot[0].bootloader
        if bl and not bl.supported:
            raise RescueError(f"{bl.name}: not supported. {bl.note}")

    def find_image(self) -> list[FoundImage]:
        ui = self.ui
        ui.step("2/7 Find firmware images in your vendor software installation")
        imgs = find_images(self.image_paths, include_defaults=self.include_defaults)
        imgs = [f for f in imgs if f.device is None or f.device.support != devices.UNSUPPORTED]
        if not imgs:
            raise RescueError(
                "No firmware images (.ff) found. Install SteelSeries GG (on Windows), then pass its folder,\n"
                "e.g. --gg 'C:\\Program Files\\SteelSeries\\GG' or, on Linux with the Windows partition mounted,\n"
                "--gg '/run/media/<user>/<disk>/Program Files/SteelSeries/GG'. See docs/firmware-images.md.")
        for f in imgs:
            ui.info(f"  {f.label:<55} {f.path.name}")
        return imgs

    def identify(self, imgs: list[FoundImage]) -> FoundImage:
        ui = self.ui
        ui.step("3/7 Identify the dongle (reads a few bytes)")
        self.s.open(BOOTLOADER)
        tbl = self.s.run(lambda: self.s.spi.check_opcodes(), "opcode check")
        ui.info(f"Bootloader answers, SPI opcode table {tbl.hex(' ')}")
        matches = identify(self.s, imgs)
        exact = [m for m in matches if m.quality == EXACT]
        damaged = [m for m in matches if m.quality == DAMAGED]
        if len(exact) == 1:
            m = exact[0]
        elif exact:
            i = ui.choose("Several images match the version record. Which device is this?",
                          [f"{m.found.label} ({m.found.path.name})" for m in exact])
            m = exact[i]
        elif damaged:
            m = damaged[0]
            ui.warn(f"The version record in the flash is damaged, best guess: {m.found.label}")
            ui.require("Continue with this image? (the diagnosis will check every sector)")
        else:
            seen = sorted({m.flash_text for m in matches})
            raise RescueError("None of the images matches the firmware on this dongle.\n"
                              "Version records read from the flash: " + " | ".join(t[:60] for t in seen) +
                              "\nYour vendor software may ship a newer/older build; see docs/firmware-images.md.")
        dev = m.found.device
        ui.info(f"This is: {dev.name if dev else 'unknown device'}")
        ui.info(f"Image  : {m.found.path}")
        ui.info(f"Build  : {m.found.image.version_string.strip()}"
                + ("" if m.found.image.sha256 in devices.KNOWN_IMAGES else "  (unknown build, not in the hash list)"))
        if dev is None or dev.support == devices.EXPERIMENTAL:
            ui.warn("Support for this device is EXPERIMENTAL: the image format and layout are understood, "
                    "but nobody has reported a rescue with it yet. Please report your result.")
            ui.require("Continue anyway?")
        return m.found

    def backup(self, found: FoundImage) -> Backup:
        ui = self.ui
        ui.step("4/7 Backup (two full reads, compared)")
        length = required_length(found.image)
        ui.info(f"Reading 0x{length:05x} bytes twice. This takes about {_minutes(length, 2):.0f} minutes;")
        ui.info("the bootloader is slow. If it hangs you will be asked to replug; reading then continues.")
        folder = self.workdir / f"backup-{time.strftime('%Y%m%d-%H%M%S')}"
        cur = self._current()
        if cur and cur.get("backup") and (self.workdir / cur["backup"]).exists():
            folder = self.workdir / cur["backup"]
        self._set_current(backup=folder.name, image=str(found.path), image_sha256=found.image.sha256)
        return make_backup(self.s, folder, length, ui, note={"image": found.path.name,
                                                               "image_version": found.image.version_string.strip()})

    def diagnose(self, found: FoundImage, backup: Backup, imgs: list[FoundImage]):
        ui = self.ui
        ui.step("5/7 Diagnosis")
        d = diagnose(backup.data, found.image)
        report = format_report(d)
        ui.info(report)
        (backup.folder / "diagnosis.txt").write_text(report + "\n")
        if d.verdict == WRONG_IMAGE:
            better = [m for m in identify_dump(backup.data, imgs) if m.quality == EXACT and m.found is not found]
            if better:
                ui.warn(f"Another image fits better: {better[0].found.label}")
            raise RescueError("The image does not belong to this flash; nothing was written.")
        if d.verdict == HEALTHY:
            ui.info("The firmware in the flash is intact. Nothing to repair; nothing was written.")
            ui.info("If the dongle still only shows up as the bootloader, the cause is not the flash content.")
            raise UserAbort("nothing to repair")
        if d.verdict == NOT_REPAIRABLE:
            raise RescueError("Damage that this tool will not repair over USB; see docs/hardware-fallback.md.")
        if d.verdict != REPAIRABLE:
            raise RescueError(f"unexpected diagnosis: {d.verdict}")
        return d

    def repair(self, d, backup: Backup) -> None:
        ui = self.ui
        ui.step("6/7 Repair")
        plan = build_plan(d, backup)
        ui.info("Plan:")
        ui.info(plan.describe())
        (backup.folder / "plan.txt").write_text(plan.describe() + "\n")
        n = len(plan.sectors)
        ui.require_critical(
            f"The tool will now ERASE and REWRITE {n} flash sector(s) as listed above.\n"
            f"Verified backup: {backup.folder}\n"
            "Pairing/user data is not touched. Every written block is read back.\n"
            "If the dongle hangs, you will be asked to replug it; the repair then continues.\n"
            "Do not unplug the dongle unless the tool asks you to.", "REPAIR")
        Repairer(self.s, ui, plan, backup, backup.folder / "repair-state.json").run()
        self._set_current(finished=time.strftime("%Y-%m-%d %H:%M:%S"))

    def restart(self, found: FoundImage) -> bool:
        ui, conn = self.ui, self.s.connector
        ui.step("7/7 Restart")
        self.s.close()
        ui.replug("Repair complete. Restart the dongle so that it boots the repaired firmware.")
        conn.replug()
        dev = conn.wait_for(FIRMWARE, timeout=60)
        if dev:
            ui.info(f"SUCCESS: the dongle enumerates as {dev.describe()}.")
            ui.info("If the headset does not connect: hold the dongle's pairing button until its LED blinks")
            ui.info("fast, then hold the headset's power button for about 6 seconds while it is off.")
            return True
        if conn.wait_for(BOOTLOADER, timeout=5):
            ui.warn("The dongle still starts in the bootloader. Run 'diagnose' again and please open an issue.")
        else:
            ui.warn("No dongle detected after the restart. Check the connection.")
        return False

    # ------------------------------------------------------------------ state
    def _current(self) -> dict | None:
        try:
            return json.loads(self.current_file.read_text())
        except (OSError, ValueError):
            return None

    def _set_current(self, **kw) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        cur = self._current() or {}
        cur.update(kw)
        self.current_file.write_text(json.dumps(cur, indent=2))

    def run(self) -> bool:
        cur = self._current()
        if cur and not cur.get("finished"):
            if not self.ui.confirm(f"An unfinished rescue was found in {self.workdir} ({cur.get('backup')}). "
                                   "Continue it?", default=True):
                self.current_file.rename(self.current_file.with_suffix(f".abandoned-{int(time.time())}.json"))
        elif cur and cur.get("finished"):
            self.current_file.rename(self.current_file.with_suffix(f".done-{int(time.time())}.json"))
        self.find_device()
        imgs = self.find_image()
        found = self.identify(imgs)
        backup = self.backup(found)
        d = self.diagnose(found, backup, imgs)
        self.repair(d, backup)
        return self.restart(found)
