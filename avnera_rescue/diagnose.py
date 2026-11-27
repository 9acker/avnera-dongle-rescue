"""Compare a flash dump with a firmware image, sector by sector."""
from __future__ import annotations

from dataclasses import dataclass, field

from .ffimage import FirmwareImage
from .spi import SECTOR

FIRMWARE, DEVICE, MIXED, UNUSED = "firmware", "device-specific", "mixed", "unused"
OK, DAMAGED, NOT_COMPARED, NOT_COVERED = "ok", "damaged", "not compared", "not in dump"

HEALTHY, REPAIRABLE, WRONG_IMAGE, INCOMPLETE, NOT_REPAIRABLE = (
    "healthy", "repairable", "wrong-image", "incomplete-dump", "not-repairable")


def round_up(n: int, to: int = SECTOR) -> int:
    return (n + to - 1) // to * to


def _ranges(addrs: list[int]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for a in addrs:
        if out and a == out[-1][1]:
            out[-1][1] = a + 1
        else:
            out.append([a, a + 1])
    return [(a, b) for a, b in out]


@dataclass
class SectorReport:
    addr: int
    kind: str
    status: str
    diffs: list[int] = field(default_factory=list)
    cleared_only: bool = True     # every difference is a 1->0 bit flip (program without erase)
    reachable: bool = True        # target reachable by programming alone (no erase needed)
    erased: bool = False          # dump is all FF in this sector
    note: str = ""

    @property
    def ranges(self) -> list[tuple[int, int]]:
        return _ranges(self.diffs)


@dataclass
class Diagnosis:
    image: FirmwareImage
    dump_len: int
    header: str
    version: str
    sectors: list[SectorReport]
    verdict: str
    messages: list[str]

    @property
    def damaged(self) -> list[SectorReport]:
        return [s for s in self.sectors if s.status == DAMAGED]


def sector_kind(image: FirmwareImage, addr: int) -> str:
    end = addr + SECTOR
    dev = any(a < end and addr < b for a, b in image.device_specific_ranges())
    fw = any(s.start < end and addr < s.end for s in image.sections if not s.device_specific)
    if dev and fw:
        return MIXED
    if dev:
        return DEVICE
    return FIRMWARE if fw else UNUSED


def required_length(image: FirmwareImage) -> int:
    """How much of the flash a backup must cover: everything the image touches."""
    return round_up(image.end)


def diagnose(dump: bytes, image: FirmwareImage) -> Diagnosis:
    msgs: list[str] = []
    dev_ranges = image.device_specific_ranges()

    def is_dev(a: int) -> bool:
        return any(x <= a < y for x, y in dev_ranges)

    # header
    h = dump[:8]
    if len(h) < 8:
        header = "missing"
    elif h == image.header:
        header = "ok"
    elif h == bytes(8):
        header = "zeroed"
        msgs.append("Flash header is zeroed: this is the known failure that leaves the dongle in the bootloader.")
    elif h == b"\xff" * 8:
        header = "erased"
    else:
        header = "damaged"

    # version section
    v = image.section("version")
    version = "unknown"
    if v and v.end <= len(dump):
        want, got = image.read(v.start, v.length), dump[v.start:v.end]
        if want == got:
            version = "match"
        elif all((g | w) == w for g, w in zip(got, want)):
            version = "damaged"   # only cleared bits: same build, damaged by the same bug
            msgs.append("The version record itself is damaged (only cleared bits); treating it as the same build.")
        else:
            version = "mismatch"
            text = bytes(c if 32 <= c < 127 else 46 for c in got[4:]).decode().split("\x00")[0]
            msgs.append(f"Flash holds a different firmware build: {text.strip('.')[:60]!r}")

    sectors: list[SectorReport] = []
    for addr in range(0, required_length(image), SECTOR):
        kind = sector_kind(image, addr)
        if len(dump) < min(addr + SECTOR, image.end):
            sectors.append(SectorReport(addr, kind, NOT_COVERED))
            continue
        chunk = dump[addr:addr + SECTOR]
        rep = SectorReport(addr, kind, OK, erased=chunk == b"\xff" * SECTOR)
        if kind == DEVICE:
            rep.status = NOT_COMPARED
            rep.note = "device data missing (erased)" if rep.erased else "pairing/user data, kept as is"
            sectors.append(rep)
            continue
        for a in range(addr, addr + SECTOR):
            if is_dev(a):
                continue
            w = image.data.get(a)
            if w is None:
                continue
            g = dump[a]
            if g != w:
                rep.diffs.append(a)
                if (g | w) != w:
                    rep.cleared_only = False
                if (g & w) != w:
                    rep.reachable = False
        if rep.diffs:
            rep.status = DAMAGED
            rep.note = ("only cleared bits (write without erase)" if rep.cleared_only
                        else "bits set that should be 0")
            if rep.erased:
                rep.note = "sector is erased (all FF)"
        sectors.append(rep)

    # verdict
    if any(s.status == NOT_COVERED for s in sectors):
        verdict = INCOMPLETE
        msgs.append(f"The dump covers 0x{len(dump):05x} bytes but the image reaches 0x{image.end:05x}.")
    elif version == "mismatch":
        verdict = WRONG_IMAGE
    else:
        damaged = [s for s in sectors if s.status == DAMAGED]
        fw = [s for s in sectors if s.kind in (FIRMWARE, MIXED)]
        foreign = [s for s in damaged if not s.cleared_only and not s.erased]
        if not damaged:
            verdict = HEALTHY
        elif len(foreign) > max(1, len(fw) // 2):
            verdict = WRONG_IMAGE
            msgs.append("Most firmware sectors differ in both bit directions: this image does not belong to this flash.")
        elif any(s.kind == MIXED and not s.reachable for s in damaged):
            verdict = NOT_REPAIRABLE
            msgs.append("A sector that holds both firmware and device data would need an erase. "
                        "The tool will not erase device data; see docs/hardware-fallback.md.")
        else:
            verdict = REPAIRABLE
    return Diagnosis(image, len(dump), header, version, sectors, verdict, msgs)


def format_report(d: Diagnosis) -> str:
    img = d.image
    lines = [
        f"Image   : {img.path}",
        f"Version : {img.version_string.strip()}",
        f"Dump    : 0x{d.dump_len:05x} bytes",
        f"Header  : {d.header}" + (f"  (image: {img.header.hex(' ')})" if d.header != "ok" else ""),
        f"Build   : {d.version}",
        "",
        "Sector    Kind             Status        Detail",
    ]
    for s in d.sectors:
        if s.status == DAMAGED:
            rng = ", ".join(f"0x{a:05x}-0x{b - 1:05x}" for a, b in s.ranges[:4])
            more = f" (+{len(s.ranges) - 4} more)" if len(s.ranges) > 4 else ""
            detail = f"{len(s.diffs)} bytes differ: {rng}{more}; {s.note}"
        else:
            detail = s.note
        lines.append(f"0x{s.addr:05x}   {s.kind:<16} {s.status:<13} {detail}")
    lines.append("")
    lines += [f"! {m}" for m in d.messages]
    lines.append(f"Verdict : {d.verdict.upper()}")
    return "\n".join(lines)
