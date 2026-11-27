"""Verified flash backups: read twice, compare, settle differences by re-reading.

Layout of a backup folder::

    pass1.bin  pass2.bin   raw reads from address 0 (resumable: a partial file is continued)
    backup.bin             the verified content
    backup.json            metadata (range, hashes, device, time)

A backup contains the dongle's pairing data. Do not publish it.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .errors import RescueError, VerifyError
from .session import Session
from .spi import BLOCK
from .ui import UI


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def read_resumable(session: Session, path: Path, length: int, ui: UI, label: str) -> bytes:
    """Read flash [0, length) into ``path``; continues a partial file after interruptions."""
    path.parent.mkdir(parents=True, exist_ok=True)

    def work():
        done = path.stat().st_size if path.exists() else 0
        done -= done % BLOCK
        if done >= length:
            return
        spi = session.spi
        spi.begin_read()
        with open(path, "r+b" if path.exists() else "wb") as f:
            f.seek(done)
            f.truncate()
            for a in range(done, length, BLOCK):
                f.write(spi.read_block(a, min(BLOCK, length - a)))
                f.flush()
                ui.progress(label, a + BLOCK, length)
        spi.end_read()

    session.run(work, label)
    data = path.read_bytes()[:length]
    if len(data) != length:
        raise RescueError(f"{path}: short read")
    return data


@dataclass
class Backup:
    folder: Path
    data: bytes
    meta: dict

    @property
    def sha256(self) -> str:
        return self.meta["sha256"]

    @classmethod
    def load(cls, folder: str | Path) -> "Backup":
        folder = Path(folder)
        meta_p, bin_p = folder / "backup.json", folder / "backup.bin"
        if not meta_p.exists() or not bin_p.exists():
            raise RescueError(f"{folder} holds no complete backup (backup.json + backup.bin)")
        meta = json.loads(meta_p.read_text())
        data = bin_p.read_bytes()
        if sha256(data) != meta.get("sha256"):
            raise VerifyError(f"{bin_p} does not match the hash in backup.json")
        if not meta.get("verified"):
            raise VerifyError(f"{folder}: backup was not verified by two identical reads")
        return cls(folder, data, meta)

    @classmethod
    def exists(cls, folder: str | Path) -> bool:
        return (Path(folder) / "backup.json").exists()


def make_backup(session: Session, folder: str | Path, length: int, ui: UI, note: dict | None = None,
                max_rereads: int = 3) -> Backup:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if Backup.exists(folder):
        b = Backup.load(folder)
        if len(b.data) >= length:
            ui.info(f"Using existing verified backup in {folder} ({len(b.data)} bytes).")
            return b
        ui.info("Existing backup is shorter than needed; extending it.")
        os.remove(folder / "backup.json")

    t0 = time.monotonic()
    p1 = read_resumable(session, folder / "pass1.bin", length, ui, "backup pass 1/2")
    p2 = read_resumable(session, folder / "pass2.bin", length, ui, "backup pass 2/2")

    final = bytearray(p1)
    bad = [a for a in range(0, length, BLOCK) if p1[a:a + BLOCK] != p2[a:a + BLOCK]]
    settled = 0
    if bad:
        ui.warn(f"{len(bad)} blocks differ between the two reads; re-reading them")

        def reread():
            nonlocal settled
            spi = session.spi
            spi.begin_read()
            for a in list(bad):
                n = min(BLOCK, length - a)
                seen = [p1[a:a + n], p2[a:a + n]]
                for _ in range(max_rereads):
                    seen.append(spi.read_block(a, n))
                    if seen.count(seen[-1]) >= 2:
                        break
                best = max(seen, key=seen.count)
                ties = {s for s in seen if seen.count(s) == seen.count(best)}
                if seen.count(best) < 2 or len(ties) > 1:
                    raise VerifyError(f"flash reads at 0x{a:05x} are unstable: "
                                      + ", ".join(s.hex() for s in seen))
                final[a:a + n] = best
                bad.remove(a)
                settled += 1
            spi.end_read()
        session.run(reread, "re-reading differing blocks")

    data = bytes(final)
    meta = {
        "tool": "avnera-dongle-rescue", "tool_version": __version__,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "start": 0, "length": length, "sha256": sha256(data),
        "pass_sha256": [sha256(p1), sha256(p2)], "settled_blocks": settled, "verified": True,
        "device": session.info.usb_id if session.info else None, "mode": session.mode,
        "header": data[:8].hex(" "), "seconds": round(time.monotonic() - t0),
        "warning": "contains device pairing data - do not publish",
    }
    if note:
        meta.update(note)
    (folder / "backup.bin").write_bytes(data)
    (folder / "backup.json").write_text(json.dumps(meta, indent=2))
    ui.info(f"Backup verified: {folder / 'backup.bin'} ({length} bytes, sha256 {meta['sha256'][:16]}...)")
    return Backup(folder, data, meta)
