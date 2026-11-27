"""Repair plan and its execution. The only module that writes to the flash.

Safety rules (enforced here, independent of the CLI):

* nothing is written without a verified backup (two identical reads) and a matching image
* only sectors the diagnosis found damaged are touched, and only firmware sectors;
  device-specific sectors (pairing / user data) are never erased or written
* a sector that mixes firmware and device data is only ever *programmed* (bits 1->0), never
  erased, and only if programming alone reaches the target
* the device must be the one the backup came from (spot check before the first write)
* every 8-byte block is read back after programming; a mismatch stops the repair
* progress is stored in repair-state.json; after a hang the repair continues where it was.
  Blocks are idempotent: already correct -> skip, reachable by programming -> write,
  anything else -> stop (or, after an erase, offer to erase again)
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .backup import Backup
from .diagnose import (DAMAGED, DEVICE, FIRMWARE, MIXED, REPAIRABLE, UNUSED, Diagnosis, round_up,
                       sector_kind)
from .errors import DeviceGone, DeviceHung, SafetyError, VerifyError
from .ffimage import FirmwareImage
from .session import Session
from .spi import BLOCK, SECTOR
from .transport import BOOTLOADER
from .ui import UI

PROGRAM, ERASE_PROGRAM = "program", "erase+program"
PENDING, ERASE_SENT, ERASED, BODY_DONE, DONE = "pending", "erase-sent", "erased", "body-done", "done"


def _reachable(cur: bytes, want: bytes) -> bool:
    return all((c & w) == w for c, w in zip(cur, want))


@dataclass
class SectorPlan:
    addr: int
    action: str
    target: bytes
    reason: str
    status: str = PENDING
    erases: int = 0

    @property
    def target_sha(self) -> str:
        return hashlib.sha256(self.target).hexdigest()


@dataclass
class Plan:
    image: FirmwareImage
    backup_sha: str
    sectors: list[SectorPlan] = field(default_factory=list)

    def describe(self) -> str:
        if not self.sectors:
            return "Nothing to do."
        lines = []
        for s in self.sectors:
            lines.append(f"  sector 0x{s.addr:05x}-0x{s.addr + SECTOR - 1:05x}: {s.action:<14} ({s.reason})")
        dev = ", ".join(f"0x{a:05x}-0x{b - 1:05x}" for a, b in self.image.device_specific_ranges())
        lines.append(f"  never touched: device data {dev}, and every sector not listed above")
        return "\n".join(lines)

    # -- state file -------------------------------------------------------------
    def state(self) -> dict:
        return {"image_sha256": self.image.sha256, "backup_sha256": self.backup_sha,
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "sectors": [{"addr": s.addr, "action": s.action, "status": s.status, "erases": s.erases,
                             "target_sha256": s.target_sha} for s in self.sectors]}

    def save(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state(), indent=2))
        tmp.replace(path)

    def resume_from(self, path: Path) -> bool:
        """Adopt the progress stored in ``path`` if it belongs to this very plan."""
        if not path.exists():
            return False
        st = json.loads(path.read_text())
        if st.get("image_sha256") != self.image.sha256 or st.get("backup_sha256") != self.backup_sha:
            raise SafetyError(f"{path} belongs to a different image or backup; move it away to start over")
        by_addr = {s["addr"]: s for s in st.get("sectors", [])}
        for s in self.sectors:
            old = by_addr.get(s.addr)
            if old and old["target_sha256"] == s.target_sha and old["action"] == s.action:
                s.status, s.erases = old["status"], old.get("erases", 0)
        return True


def build_plan(diag: Diagnosis, backup: Backup, only: list[int] | None = None) -> Plan:
    if diag.verdict != REPAIRABLE:
        raise SafetyError(f"diagnosis verdict is '{diag.verdict}', not repairable")
    if diag.version not in ("match", "damaged"):
        raise SafetyError("image build does not match the flash")
    img, dump = diag.image, backup.data
    dev = img.device_specific_ranges()
    plan = Plan(img, backup.sha256)
    for s in diag.sectors:
        if s.status != DAMAGED or (only is not None and s.addr not in only):
            continue
        if s.kind not in (FIRMWARE, MIXED):
            continue  # device-specific sectors are never written
        if s.addr + SECTOR > len(dump):
            raise SafetyError(f"backup does not cover sector 0x{s.addr:05x} completely")
        target = bytearray(dump[s.addr:s.addr + SECTOR])
        for a in range(s.addr, s.addr + SECTOR):
            if any(x <= a < y for x, y in dev):
                continue
            v = img.data.get(a)
            if v is not None:
                target[a - s.addr] = v
        if s.kind == MIXED:
            if not s.reachable:
                raise SafetyError(f"sector 0x{s.addr:05x} would need an erase but holds device data")
            action = PROGRAM
        else:
            action = PROGRAM if s.reachable else ERASE_PROGRAM
        rng = ", ".join(f"0x{a:05x}-0x{b - 1:05x}" for a, b in s.ranges[:3])
        plan.sectors.append(SectorPlan(s.addr, action, bytes(target), f"{len(s.diffs)} bytes wrong: {rng}"))
    if only:
        missing = set(only) - {s.addr for s in plan.sectors}
        if missing:
            raise SafetyError("not damaged or not writable: " + ", ".join(f"0x{a:05x}" for a in sorted(missing)))
    # Defence in depth: the plan may only touch firmware sectors inside the image.
    for sp in plan.sectors:
        kind = sector_kind(img, sp.addr)
        if sp.addr % SECTOR or sp.addr >= round_up(img.end) or kind in (DEVICE, UNUSED) \
                or (kind == MIXED and sp.action != PROGRAM):
            raise SafetyError(f"internal: refusing plan entry 0x{sp.addr:05x}")
    return plan


class Repairer:
    def __init__(self, session: Session, ui: UI, plan: Plan, backup: Backup, state_path: Path,
                 final_verify: bool = True):
        self.s, self.ui, self.plan, self.backup = session, ui, plan, backup
        self.state_path = state_path
        self.final_verify = final_verify
        self.written = 0

    # -- checks -------------------------------------------------------------------
    def spot_check(self) -> None:
        """Make sure the connected dongle is the one the backup was taken from."""
        img = self.plan.image
        planned = {sp.addr for sp in self.plan.sectors}
        probes = [a for a, _ in img.device_specific_ranges()][:2]
        probes += [s.start for s in img.sections if s.start // SECTOR * SECTOR not in planned
                   and not s.device_specific][:2]
        probes = [p - p % BLOCK for p in probes if p + BLOCK <= len(self.backup.data)]

        def work():
            spi = self.s.spi
            spi.begin_read()
            for p in probes:
                got = spi.read_block(p)
                if got != self.backup.data[p:p + BLOCK]:
                    raise SafetyError(f"flash at 0x{p:05x} ({got.hex(' ')}) differs from the backup "
                                      f"({self.backup.data[p:p + BLOCK].hex(' ')}). Is this the same dongle?")
            spi.end_read()
        self.s.run(work, "identity check")

    # -- execution ----------------------------------------------------------------
    def _save(self) -> None:
        self.plan.save(self.state_path)

    def _erase(self, sp: SectorPlan) -> None:
        sp.status = ERASE_SENT
        sp.erases += 1
        self._save()
        self.ui.info(f"Erasing sector 0x{sp.addr:05x} ...")
        # Exactly one erase command per confirmation. The bootloader often hangs right after an
        # erase; then we only reconnect. Whether the erase worked is checked block by block by
        # the programming pass, which offers a new erase if needed.
        while True:
            try:
                self.s.spi.erase_sector(sp.addr)
                break
            except (DeviceHung, DeviceGone) as e:
                sent = getattr(e, "after_trigger", True)
                self.s.recover(e, f"erase of sector 0x{sp.addr:05x}")
                if sent:
                    break
        sp.status = ERASED
        self._save()

    def _program(self, sp: SectorPlan, start: int = 0, end: int = SECTOR) -> None:
        label = f"sector 0x{sp.addr:05x}" if (start, end) != (0, BLOCK) else "flash header"
        pos = {"off": start}   # verified up to here; survives reconnects

        def work():
            spi = self.s.spi
            spi.ensure_program_opcode()
            for off in range(pos["off"], end, BLOCK):
                a = sp.addr + off
                want = sp.target[off:off + BLOCK]
                cur = spi.read_block(a)
                if cur != want:
                    if not _reachable(cur, want):
                        raise _NeedsErase(a, cur, want)
                    spi.program_block(a, want)
                    got = spi.read_block(a)
                    if got != want:
                        if _reachable(got, want):     # partial program: one more try
                            spi.program_block(a, want)
                            got = spi.read_block(a)
                        if got != want:
                            raise VerifyError(f"verify failed at 0x{a:05x}: got {got.hex(' ')}, "
                                              f"want {want.hex(' ')}")
                    self.written += 1
                pos["off"] = off + BLOCK
                self.ui.progress(label, off + BLOCK - start, end - start)
            spi.end_read()
        self.s.run(work, f"programming {label}")

    def run(self) -> None:
        if self.s.mode != BOOTLOADER:
            raise SafetyError("repairs are only done in bootloader mode")
        if self.backup.sha256 != self.plan.backup_sha:
            raise SafetyError("plan was made from a different backup")
        resumed = self.plan.resume_from(self.state_path)
        if resumed:
            done = sum(sp.status == DONE for sp in self.plan.sectors)
            self.ui.info(f"Resuming repair: {done}/{len(self.plan.sectors)} sectors already done.")
        self.spot_check()
        self.s.run(lambda: self.s.spi.ensure_program_opcode(), "opcode check")
        self._save()
        # The 8-byte header decides whether the chip boots the firmware. It is written last, so
        # that an interrupted repair always leaves the dongle in the bootloader, never half-booting.
        header_sp = next((sp for sp in self.plan.sectors if sp.addr == 0), None)
        for sp in self.plan.sectors:
            if sp.status in (DONE, BODY_DONE):
                continue
            if sp.action == ERASE_PROGRAM and sp.status == PENDING:
                self._erase(sp)
            self._program_with_reerase(sp, BLOCK if sp is header_sp else 0, SECTOR)
            sp.status = BODY_DONE if sp is header_sp else DONE
            self._save()
        if header_sp and header_sp.status != DONE:
            self._program_with_reerase(header_sp, 0, BLOCK)
            header_sp.status = DONE
            self._save()
        if self.final_verify:
            self.verify()
        self.ui.info(f"Repair finished: {len(self.plan.sectors)} sectors, {self.written} blocks written.")

    def _program_with_reerase(self, sp: SectorPlan, start: int, end: int) -> None:
        header_phase = sp.addr == 0 and (start, end) == (0, BLOCK)
        while True:
            try:
                self._program(sp, start, end)
                return
            except _NeedsErase as e:
                if sp.action != ERASE_PROGRAM or sp.erases >= 3:
                    raise VerifyError(f"0x{e.addr:05x} holds {e.cur.hex(' ')}, expected {e.want.hex(' ')} "
                                      "or erased flash; stopping.") from None
                self.ui.require_critical(
                    f"Sector 0x{sp.addr:05x} is not completely erased (0x{e.addr:05x} = {e.cur.hex(' ')}).\n"
                    "The erase was probably interrupted by a hang. Erase this sector again?", "ERASE")
                self._erase(sp)
                if header_phase:   # the new erase also wiped the already written rest of sector 0
                    self._program_with_reerase(sp, BLOCK, SECTOR)

    def verify(self) -> None:
        for sp in self.plan.sectors:
            label = f"final check 0x{sp.addr:05x}"

            def work(sp=sp, label=label):
                spi = self.s.spi
                spi.begin_read()
                for off in range(0, SECTOR, BLOCK):
                    got = spi.read_block(sp.addr + off)
                    if got != sp.target[off:off + BLOCK]:
                        raise VerifyError(f"final check failed at 0x{sp.addr + off:05x}")
                    self.ui.progress(label, off + BLOCK, SECTOR)
                spi.end_read()
            self.s.run(work, label)
        self.ui.info("Final check: all repaired sectors match the image.")


class _NeedsErase(Exception):
    def __init__(self, addr: int, cur: bytes, want: bytes):
        super().__init__(f"0x{addr:05x}")
        self.addr, self.cur, self.want = addr, cur, want
