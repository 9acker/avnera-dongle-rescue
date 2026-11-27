"""Locate firmware images in the user's own vendor-software installation.

The images are never shipped with this tool. Accepted inputs for ``--gg``: the GG install
folder, its ``apps/engine/firmware`` folder, one product folder below it, or a ``.ff`` file.
"""
from __future__ import annotations

import glob
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from . import devices
from .ffimage import FFFormatError, FirmwareImage, looks_like_ff, parse_ff

FIRMWARE_SUBDIR = Path("apps") / "engine" / "firmware"


def default_roots() -> list[Path]:
    roots: list[Path] = []
    if sys.platform == "win32":
        for env in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(env):
                roots.append(Path(os.environ[env]) / "SteelSeries" / "GG")
        roots.append(Path(r"C:\Program Files\SteelSeries\GG"))
    else:
        # A Windows partition mounted on Linux, e.g. /run/media/<user>/<label>/Program Files/...
        pats = ["/run/media/*/*/Program Files/SteelSeries/GG", "/media/*/*/Program Files/SteelSeries/GG",
                "/mnt/*/Program Files/SteelSeries/GG", "/var/mnt/*/Program Files/SteelSeries/GG"]
        for p in pats:
            roots += [Path(x) for x in glob.glob(p)]
    seen, out = set(), []
    for r in roots:
        if str(r).lower() not in seen:
            seen.add(str(r).lower())
            out.append(r)
    return out


@dataclass
class FoundImage:
    path: Path
    image: FirmwareImage
    gg_product_id: int | None
    device: devices.Device | None

    @property
    def label(self) -> str:
        d = self.device
        return f"{d.name if d else 'unknown device'} - {self.image.version_string.split(',')[0] or '?'}"


def _scan_dir(base: Path, max_depth: int = 4) -> list[Path]:
    out = []
    base = base.resolve()
    for root, dirs, files in os.walk(base):
        depth = len(Path(root).relative_to(base).parts)
        if depth >= max_depth:
            dirs[:] = []
        for f in files:
            if f.lower().endswith(".ff"):
                out.append(Path(root) / f)
    return sorted(out)


def find_images(paths: list[str | Path] | None = None, include_defaults: bool = True) -> list[FoundImage]:
    candidates: list[Path] = []
    for p in paths or []:
        p = Path(p)
        if p.is_file():
            candidates.append(p)
        elif (p / FIRMWARE_SUBDIR).is_dir():
            candidates += _scan_dir(p / FIRMWARE_SUBDIR, 2)
        elif p.is_dir():
            candidates += _scan_dir(p)
    if include_defaults:
        for r in default_roots():
            if (r / FIRMWARE_SUBDIR).is_dir():
                candidates += _scan_dir(r / FIRMWARE_SUBDIR, 2)
    found, hashes = [], set()
    for c in candidates:
        if not looks_like_ff(c):
            continue
        try:
            img = parse_ff(c)
        except (FFFormatError, OSError):
            continue
        if img.sha256 in hashes:   # GG keeps copies of the same image in several folders
            continue
        hashes.add(img.sha256)
        try:
            gg_pid = int(c.parent.name)
        except ValueError:
            gg_pid = None
        dev = devices.by_usb_ids(img.usb_ids()) or (devices.by_gg_product_id(gg_pid) if gg_pid else None)
        found.append(FoundImage(c, img, gg_pid, dev))
    return found
