"""Parser for the plain-text ``.ff`` firmware images shipped with the vendor software.

Format: one byte per line, ``XX // 0xADDR [IMAGE: name (path)]``. A line carrying an
``IMAGE:`` tag starts a new section. Sections after the first one start with a 4-byte
record header ``[id][len lo][len hi][~(id + len lo + len hi) & 0xff]``.

The image files are *not* part of this project. They are read from the user's own
installation at run time.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

LINE_RE = re.compile(r"^\s*([0-9A-Fa-f]{2})\s*//\s*0x([0-9A-Fa-f]+)(?:\s+IMAGE:\s*(.*?))?\s*$")

# Sections whose content is device specific (pairing data, user settings). Their flash
# sectors are never erased or written by this tool.
DEVICE_SPECIFIC_SECTIONS = ("macconfig", "userdataconfig")


class FFFormatError(ValueError):
    pass


@dataclass
class Section:
    name: str
    start: int
    end: int  # exclusive
    source: str = ""
    header_ok: bool | None = None  # None: first section (no record header)

    @property
    def length(self) -> int:
        return self.end - self.start

    @property
    def device_specific(self) -> bool:
        return self.name.replace(" ", "").lower() in DEVICE_SPECIFIC_SECTIONS


@dataclass
class FirmwareImage:
    path: str
    data: dict[int, int] = field(default_factory=dict)  # sparse: address -> byte
    sections: list[Section] = field(default_factory=list)

    # ---- basic geometry -------------------------------------------------
    @property
    def start(self) -> int:
        return min(self.data)

    @property
    def end(self) -> int:
        return max(self.data) + 1

    def byte(self, addr: int) -> int | None:
        return self.data.get(addr)

    def read(self, addr: int, n: int, fill: int | None = None) -> bytes:
        out = bytearray()
        for a in range(addr, addr + n):
            v = self.data.get(a, fill)
            if v is None:
                raise KeyError(f"address 0x{a:05x} not covered by image")
            out.append(v)
        return bytes(out)

    def section(self, name: str) -> Section | None:
        for s in self.sections:
            if s.name.lower() == name.lower():
                return s
        return None

    def section_at(self, addr: int) -> Section | None:
        for s in self.sections:
            if s.start <= addr < s.end:
                return s
        return None

    # ---- derived facts --------------------------------------------------
    @property
    def header(self) -> bytes:
        return self.read(0, 8)

    @property
    def firmware_end(self) -> int:
        """End (exclusive) of the last section that is not device specific."""
        return max(s.end for s in self.sections if not s.device_specific)

    def device_specific_ranges(self) -> list[tuple[int, int]]:
        return [(s.start, s.end) for s in self.sections if s.device_specific]

    @property
    def version_string(self) -> str:
        s = self.section("version")
        if not s:
            return ""
        raw = self.read(s.start + 4, s.length - 4, fill=0)
        return raw.split(b"\x00")[0].decode("ascii", "replace")

    def usb_ids(self) -> list[tuple[int, int]]:
        """VID/PID pairs from the USB device descriptors embedded in USB_Enum_Data sections."""
        ids = []
        for s in self.sections:
            if not s.name.lower().startswith("usb_enum_data"):
                continue
            blob = self.read(s.start, s.length, fill=0)
            for m in re.finditer(rb"\x12\x01", blob):  # bLength=18, bDescriptorType=DEVICE
                d = blob[m.start():m.start() + 18]
                if len(d) == 18 and d[7] in (8, 16, 32, 64):  # bMaxPacketSize0 sanity check
                    pair = (d[8] | d[9] << 8, d[10] | d[11] << 8)
                    if pair not in ids:
                        ids.append(pair)
        return ids

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.read(self.start, self.end - self.start, fill=0xFF)).hexdigest()

    def summary(self) -> dict:
        return {
            "path": self.path,
            "range": f"0x{self.start:05x}-0x{self.end - 1:05x}",
            "firmware_end": f"0x{self.firmware_end:05x}",
            "header": self.header.hex(" "),
            "version": self.version_string,
            "usb_ids": [f"{v:04x}:{p:04x}" for v, p in self.usb_ids()],
            "device_specific": [f"0x{a:05x}-0x{b - 1:05x}" for a, b in self.device_specific_ranges()],
            "sha256": self.sha256,
        }


def parse_ff(path: str | Path) -> FirmwareImage:
    path = Path(path)
    img = FirmwareImage(path=str(path))
    current: Section | None = None
    with open(path, "r", encoding="ascii", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            m = LINE_RE.match(line)
            if not m:
                raise FFFormatError(f"{path}:{lineno}: unexpected line {line.strip()[:60]!r}")
            value, addr, tag = int(m.group(1), 16), int(m.group(2), 16), m.group(3)
            if addr in img.data:
                raise FFFormatError(f"{path}:{lineno}: address 0x{addr:x} defined twice")
            if tag:
                name, _, src = tag.partition("(")
                if current:
                    current.end = max(a for a in img.data if a >= current.start) + 1
                current = Section(name=name.strip(), start=addr, end=addr + 1, source=src.rstrip(")").strip())
                img.sections.append(current)
            elif current is None:
                raise FFFormatError(f"{path}:{lineno}: data before first IMAGE tag")
            img.data[addr] = value
    if current is None:
        raise FFFormatError(f"{path}: no IMAGE sections found")
    current.end = max(img.data) + 1
    for i, s in enumerate(img.sections):
        if i == 0:
            continue
        try:
            h = img.read(s.start, 4)
        except KeyError:
            s.header_ok = False
            continue
        s.header_ok = (~(h[0] + h[1] + h[2])) & 0xFF == h[3]
    if 0 not in img.data or any(a not in img.data for a in range(8)):
        raise FFFormatError(f"{path}: image does not start at address 0")
    return img


def looks_like_ff(path: str | Path) -> bool:
    try:
        with open(path, "r", encoding="ascii", errors="replace") as f:
            first = f.readline()
        return bool(LINE_RE.match(first)) and "IMAGE:" in first
    except OSError:
        return False
