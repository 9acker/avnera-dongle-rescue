"""Find out which firmware image belongs to a dongle that only shows up as the bootloader.

In bootloader mode the USB IDs tell nothing about the product. The version record in the
flash does: each candidate image says where its version record lives, so those few bytes are
read and compared. This needs only a handful of 8-byte reads.
"""
from __future__ import annotations

from dataclasses import dataclass

from .gg import FoundImage
from .session import Session

EXACT, DAMAGED, NONE = "exact", "damaged", "none"


@dataclass
class Match:
    found: FoundImage
    quality: str
    flash_text: str


def _text(b: bytes) -> str:
    return bytes(c if 32 <= c < 127 else 46 for c in b).decode().strip(".")


def compare_version(want: bytes, got: bytes) -> str:
    if want == got:
        return EXACT
    if all((g | w) == w for g, w in zip(got, want)):
        return DAMAGED
    return NONE


def identify(session: Session, images: list[FoundImage]) -> list[Match]:
    cache: dict[tuple[int, int], bytes] = {}

    def work():
        spi = session.spi
        spi.begin_read()
        for f in images:
            v = f.image.section("version")
            if not v:
                continue
            key = (v.start, v.length)
            if key not in cache:
                buf = bytearray()
                for a in range(v.start, v.end, 8):
                    buf += spi.read_block(a, min(8, v.end - a))
                cache[key] = bytes(buf)
        spi.end_read()

    session.run(work, "identification")
    out = []
    for f in images:
        v = f.image.section("version")
        if not v:
            continue
        got = cache[(v.start, v.length)]
        q = compare_version(f.image.read(v.start, v.length), got)
        out.append(Match(f, q, _text(got[4:])))
    order = {EXACT: 0, DAMAGED: 1, NONE: 2}
    out.sort(key=lambda m: order[m.quality])
    return out


def identify_dump(dump: bytes, images: list[FoundImage]) -> list[Match]:
    out = []
    for f in images:
        v = f.image.section("version")
        if not v or v.end > len(dump):
            continue
        got = dump[v.start:v.end]
        out.append(Match(f, compare_version(f.image.read(v.start, v.length), got), _text(got[4:])))
    order = {EXACT: 0, DAMAGED: 1, NONE: 2}
    out.sort(key=lambda m: order[m.quality])
    return out
