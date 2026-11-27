"""Synthetic .ff images with the same *structure* as real ones (no real firmware content)."""
from __future__ import annotations

import random
from pathlib import Path

HEADER = bytes.fromhex("7b 36 4e 65 0a bc 16 d3")


def record(rid: int, payload: bytes) -> bytes:
    n = len(payload) + 4
    lo, hi = n & 0xFF, n >> 8
    return bytes([rid, lo, hi, (~(rid + lo + hi)) & 0xFF]) + payload


def usb_device_descriptor(pid: int) -> bytes:
    return bytes([0x12, 0x01, 0x00, 0x02, 0, 0, 0, 0x40, 0x38, 0x10, pid & 0xFF, pid >> 8,
                  0x00, 0x01, 1, 2, 3, 1])


def layout(version: str = "V9.99,host,2030-01-01:00:00:00,test", pid: int = 0x12AD, seed: int = 7,
           mac_at: int = 0x4000, user_at: int | None = 0x5000, fw_end: int = 0x4000):
    """Returns a list of (name, addr, bytes)."""
    rng = random.Random(seed)
    app_init = HEADER + bytes(rng.randrange(256) for _ in range(0xA62))
    sections = [("appInit", 0x0000, app_init)]
    addr = len(app_init)
    app_run = record(0x01, bytes(rng.randrange(256) for _ in range(0x1AC0)))
    sections.append(("appRun", addr, app_run)); addr += len(app_run)
    ver = record(0x05, version.encode() + b"\n\x00")
    sections.append(("version", addr, ver)); addr += len(ver)
    usb = record(0x0F, usb_device_descriptor(pid) + bytes(rng.randrange(256) for _ in range(200)))
    sections.append(("USB_Enum_Data", addr, usb)); addr += len(usb)
    master = record(0x92, bytes(rng.randrange(256) for _ in range(fw_end - addr - 4)))
    sections.append(("MasterConfig File", addr, master)); addr += len(master)
    assert addr == fw_end
    sections.append(("macConfig", mac_at, record(0x86, b"\x55" * (0x1000 - 4))))
    if user_at is not None:
        sections.append(("userDataConfig", user_at, record(0x88, b"\x00\x01")))
    return sections


def write_ff(path: str | Path, sections) -> Path:
    path = Path(path)
    with open(path, "w") as f:
        for name, addr, data in sections:
            for i, b in enumerate(data):
                tag = f" IMAGE:  {name} (../../bld/test/{name}.hex)" if i == 0 else ""
                f.write(f"{b:02X} // 0x{addr + i:04x}{tag}\n")
    return path


def make_ff(path: str | Path, **kw) -> Path:
    return write_ff(path, layout(**kw))
