"""Command line interface.

Guided:     rescue
Analysis:   detect, images, ff-info, info, peek, read, backup, identify, diagnose, plan, verify
Writing:    repair (guarded, manual), experimental enter-bootloader
Practice:   sim-create, and --simulate FILE on every device command
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, devices
from .backup import Backup, make_backup
from .diagnose import diagnose, format_report, required_length
from .errors import RescueError, UserAbort
from .ffimage import parse_ff
from .gg import FoundImage, find_images
from .identify import EXACT, identify, identify_dump
from .protocol import REG_CFG, REG_JOB, REG_MODE, REG_PINMUX, REG_SPI_OPCODES, Timing
from .repair import Repairer, build_plan
from .session import Session
from .spi import SECTOR, flash_size_for
from .transport import BOOTLOADER, FIRMWARE, Connector
from .ui import ConsoleUI

DISCLAIMER = ("Not affiliated with SteelSeries, Avnera or Skyworks. Writing to the flash is at your own risk;\n"
              "the tool always makes a verified backup first.")


def _int(s: str) -> int:
    return int(s, 0)


def hexdump(data: bytes, base: int = 0) -> str:
    out = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        txt = "".join(chr(c) if 32 <= c < 127 else "." for c in chunk)
        out.append(f"{base + i:06x}  {chunk.hex(' '):<47}  |{txt}|")
    return "\n".join(out)


# ---------------------------------------------------------------------------- setup helpers
class Ctx:
    def __init__(self, args):
        self.args = args
        self.ui = ConsoleUI(assume_yes=getattr(args, "yes", False))
        self.sim = None
        if args.simulate:
            from .simulator import SimConnector, SimDongle
            self.sim = SimDongle.load(args.simulate, hang_on_erase=args.sim_hang_erase,
                                      hang_rate=args.sim_hang_rate, seed=args.sim_seed)
            self.connector = SimConnector(self.sim)
            self.ui.info(f"[simulator: {args.simulate}, mode {self.sim.mode}]")
        else:
            self.connector = Connector(args.backend, args.device, args.libusb)

    def session(self, flash_size: int = 0x10000) -> Session:
        if self.sim:
            timing, sleep = Timing().scaled(0), (lambda s: None)
        else:
            import time
            timing, sleep = Timing().scaled(self.args.slow), time.sleep
        trace = (lambda m: print(m, file=sys.stderr)) if self.args.trace else None
        return Session(self.connector, self.ui, timing, sleep, flash_size, trace=trace)

    def images(self) -> list[FoundImage]:
        paths = list(getattr(self.args, "gg", None) or [])
        if getattr(self.args, "image", None):
            paths.append(self.args.image)
            return find_images(paths, include_defaults=False)
        return find_images(paths, include_defaults=not self.args.no_default_paths)

    def single_image(self, dump: bytes | None = None, session: Session | None = None) -> FoundImage:
        imgs = self.images()
        if not imgs:
            raise RescueError("no firmware image found; use --image FILE.ff or --gg PATH")
        if len(imgs) == 1:
            return imgs[0]
        if dump is not None:
            m = [x for x in identify_dump(dump, imgs) if x.quality == EXACT]
        elif session is not None:
            m = [x for x in identify(session, imgs) if x.quality == EXACT]
        else:
            m = []
        if len(m) == 1:
            self.ui.info(f"Image: {m[0].found.path}")
            return m[0].found
        raise RescueError("several images found and none (or more than one) matches; use --image FILE.ff")

    def open(self, mode: str | None, flash_size: int = 0x10000) -> Session:
        s = self.session(flash_size)
        info = s.open(mode)
        if info.mode == FIRMWARE and not self.args.experimental and self.args.cmd not in ("info", "peek"):
            s.close()
            raise RescueError("flash access in firmware mode is experimental; add --experimental")
        return s


# ---------------------------------------------------------------------------- commands
def cmd_detect(ctx: Ctx) -> int:
    ui = ctx.ui
    devs = ctx.connector.scan()
    if not devs:
        ui.info("No Avnera bootloader and no known dongle found.")
        if sys.platform.startswith("linux"):
            ui.info("Linux: is the udev rule installed? See docs/linux-setup.md.")
        return 1
    for d in devs:
        ui.info(f"{d.describe()}")
        ui.info(f"    mode: {d.mode}, backend: {d.backend}, path: {d.path}"
                + (f", interface {d.interface}" if d.interface is not None else ""))
        if d.mode == BOOTLOADER:
            bl = d.bootloader
            ui.info(f"    {'supported' if bl.supported else 'NOT supported'}: {bl.note}")
        elif d.device:
            ui.info(f"    support level: {d.device.support}. {d.device.notes}")
        if d.mode == BOOTLOADER and d.bootloader.supported and not ctx.args.no_probe:
            s = ctx.session()
            try:
                s.open(BOOTLOADER)
                tbl = s.spi.check_opcodes()
                head = s.spi.read(0, 8)
                ui.info(f"    SPI opcodes {tbl.hex(' ')}, flash header {head.hex(' ')}"
                        + ("  <- zeroed: the known failure, run 'rescue'" if head == bytes(8) else ""))
            except RescueError as e:
                ui.warn(f"probe failed: {e}")
            finally:
                s.close()
    return 0


def cmd_images(ctx: Ctx) -> int:
    imgs = ctx.images()
    if not imgs:
        ctx.ui.info("No firmware images found. Use --gg PATH (see docs/firmware-images.md).")
        return 1
    for f in imgs:
        d, img = f.device, f.image
        ctx.ui.info(f"{f.path}")
        ctx.ui.info(f"    device : {d.name if d else 'unknown'} [{d.support if d else '-'}]"
                    f"  usb {', '.join(f'{v:04x}:{p:04x}' for v, p in img.usb_ids())}")
        known = devices.KNOWN_IMAGES.get(img.sha256)
        ctx.ui.info(f"    build  : {img.version_string.strip()}  ({'known build' if known else 'unknown build'})")
        ctx.ui.info(f"    layout : 0x00000-0x{img.end - 1:05x}, device data "
                    + ", ".join(f"0x{a:05x}-0x{b - 1:05x}" for a, b in img.device_specific_ranges())
                    + f", sha256 {img.sha256[:16]}...")
    return 0


def cmd_ff_info(ctx: Ctx) -> int:
    img = parse_ff(ctx.args.file)
    for k, v in img.summary().items():
        ctx.ui.info(f"{k:<16}: {v}")
    ctx.ui.info("")
    ctx.ui.info("start    end      len    hdr  device  name")
    for s in img.sections:
        hdr = "-" if s.header_ok is None else ("ok" if s.header_ok else "BAD")
        ctx.ui.info(f"0x{s.start:05x}  0x{s.end - 1:05x}  {s.length:5d}  {hdr:<4} {'yes' if s.device_specific else '':<7} {s.name}")
    return 0


def cmd_info(ctx: Ctx) -> int:
    s = ctx.open(None)
    try:
        ui, link = ctx.ui, s.link
        ui.info(f"Device: {s.info.describe()} [{s.mode}]")
        regs = [("SPI opcodes  C422", REG_SPI_OPCODES, 6), ("SPI mode     C42D", REG_MODE, 1),
                ("SPI job      C42E", REG_JOB, 8), ("SPI config   C436", REG_CFG, 15),
                ("pin mux      F0E2", REG_PINMUX, 1)]
        for name, addr, n in regs:
            v = s.run(lambda a=addr, n=n: link.read_range(a, n), "register read")
            ui.info(f"{name}: {v.hex(' ')}")
    finally:
        s.close()
    return 0


def cmd_peek(ctx: Ctx) -> int:
    if ctx.args.length > 256:
        raise RescueError("peek reads at most 256 bytes")
    s = ctx.open(None)
    try:
        data = s.run(lambda: s.link.read_range(ctx.args.addr, ctx.args.length), "RAM read")
        ctx.ui.info(hexdump(data, ctx.args.addr))
    finally:
        s.close()
    return 0


def cmd_read(ctx: Ctx) -> int:
    a = ctx.args
    s = ctx.open(None, flash_size_for(a.addr + a.length))
    try:
        buf = bytearray()

        def work():
            s.spi.begin_read()
            for off in range(len(buf), a.length, 8):
                buf.extend(s.spi.read_block(a.addr + off, min(8, a.length - off)))
                ctx.ui.progress("read", len(buf), a.length)
            s.spi.end_read()
        s.run(work, "flash read")
        if a.output:
            Path(a.output).write_bytes(bytes(buf))
            ctx.ui.info(f"wrote {len(buf)} bytes to {a.output}")
        else:
            ctx.ui.info(hexdump(bytes(buf), a.addr))
    finally:
        s.close()
    return 0


def cmd_backup(ctx: Ctx) -> int:
    a = ctx.args
    length = a.length
    if length is None:
        imgs = ctx.images()
        length = max((required_length(f.image) for f in imgs), default=0x8000) if imgs else 0x8000
    s = ctx.open(None, flash_size_for(length))
    try:
        ctx.ui.info(f"Backing up 0x00000-0x{length - 1:05x} to {a.output} (two passes).")
        make_backup(s, a.output, length, ctx.ui)
    finally:
        s.close()
    return 0


def cmd_identify(ctx: Ctx) -> int:
    imgs = ctx.images()
    if not imgs:
        raise RescueError("no firmware images found; use --gg PATH or --image FILE")
    if ctx.args.dump:
        matches = identify_dump(Path(ctx.args.dump).read_bytes(), imgs)
    else:
        s = ctx.open(None)
        try:
            matches = identify(s, imgs)
        finally:
            s.close()
    for m in matches:
        ctx.ui.info(f"{m.quality:<8} {m.found.label:<50} flash: {m.flash_text[:50]!r}")
    return 0 if matches and matches[0].quality == EXACT else 1


def _load_dump(ctx: Ctx) -> tuple[bytes, Backup | None]:
    a = ctx.args
    if getattr(a, "backup", None):
        b = Backup.load(a.backup)
        return b.data, b
    if getattr(a, "dump", None):
        return Path(a.dump).read_bytes(), None
    raise RescueError("give --backup DIR (from the 'backup' command) or --dump FILE")


def cmd_diagnose(ctx: Ctx) -> int:
    dump, _ = _load_dump(ctx)
    f = ctx.single_image(dump=dump)
    d = diagnose(dump, f.image)
    ctx.ui.info(format_report(d))
    return 0 if d.verdict in ("healthy", "repairable") else 2


def cmd_plan(ctx: Ctx) -> int:
    dump, b = _load_dump(ctx)
    if b is None:
        raise RescueError("a plan needs a verified backup folder (--backup DIR)")
    f = ctx.single_image(dump=dump)
    d = diagnose(dump, f.image)
    ctx.ui.info(format_report(d))
    if d.verdict == "repairable":
        ctx.ui.info("\nRepair plan:")
        ctx.ui.info(build_plan(d, b, ctx.args.sector or None).describe())
    return 0


def cmd_repair(ctx: Ctx) -> int:
    a = ctx.args
    b = Backup.load(a.backup)
    f = ctx.single_image(dump=b.data)
    d = diagnose(b.data, f.image)
    ctx.ui.info(format_report(d))
    plan = build_plan(d, b, a.sector or None)
    if not plan.sectors:
        ctx.ui.info("Nothing to repair.")
        return 0
    ctx.ui.info("\nRepair plan:")
    ctx.ui.info(plan.describe())
    dev = f.device
    if dev is None or dev.support != devices.VERIFIED:
        ctx.ui.warn(f"support level for this device: {dev.support if dev else 'unknown'}")
        ctx.ui.require("Continue anyway?")
    ctx.ui.require_critical(f"Erase/program {len(plan.sectors)} sector(s) as listed above?\n"
                            f"Backup: {b.folder}", "REPAIR")
    s = ctx.open(BOOTLOADER, flash_size_for(f.image.end))
    try:
        Repairer(s, ctx.ui, plan, b, b.folder / "repair-state.json", final_verify=not a.no_final_verify).run()
    finally:
        s.close()
    ctx.ui.info("Done. Unplug and replug the dongle.")
    return 0


def cmd_verify(ctx: Ctx) -> int:
    s = ctx.open(None)
    try:
        f = ctx.single_image(session=s)
        img = f.image
        s.spi.size = flash_size_for(img.end)
        end = img.firmware_end if not ctx.args.full else required_length(img)
        buf = bytearray()

        def work():
            s.spi.begin_read()
            for off in range(len(buf), end, 8):
                buf.extend(s.spi.read_block(off, min(8, end - off)))
                ctx.ui.progress("verify read", len(buf), end)
            s.spi.end_read()
        s.run(work, "verify")
        dump = bytes(buf) + b"\xff" * (required_length(img) - len(buf))
        d = diagnose(dump, img)
        bad = [x for x in d.damaged if x.addr < end]
        if not bad and d.header == "ok":
            ctx.ui.info(f"OK: flash 0x00000-0x{end - 1:05x} matches {f.path.name} (device data not compared).")
            return 0
        ctx.ui.info(format_report(d))
        return 2
    finally:
        s.close()


def cmd_rescue(ctx: Ctx) -> int:
    from .wizard import Wizard
    ui = ctx.ui
    ui.info(f"avnera-dongle-rescue {__version__}")
    ui.info(DISCLAIMER)
    paths = list(ctx.args.gg or []) + ([ctx.args.image] if ctx.args.image else [])
    w = Wizard(ctx.session(), ui, paths, Path(ctx.args.workdir),
               include_default_paths=not ctx.args.no_default_paths and not ctx.args.image)
    return 0 if w.run() else 3


def cmd_build_fixed(ctx: Ctx) -> int:
    """For the hardware path: dump in, repaired dump out (same rules as 'repair')."""
    import hashlib
    dump = Path(ctx.args.dump).read_bytes()
    f = ctx.single_image(dump=dump)
    d = diagnose(dump, f.image)
    ctx.ui.info(format_report(d))
    pseudo = Backup(Path(ctx.args.dump).parent, dump, {"sha256": hashlib.sha256(dump).hexdigest()})
    plan = build_plan(d, pseudo, ctx.args.sector or None)
    fixed = bytearray(dump)
    for sp in plan.sectors:
        fixed[sp.addr:sp.addr + SECTOR] = sp.target
    Path(ctx.args.output).write_bytes(bytes(fixed))
    ctx.ui.info(f"\n{plan.describe()}")
    ctx.ui.info(f"wrote {ctx.args.output} ({len(fixed)} bytes, same size as the dump). "
                "Write it with your programmer, e.g. flashrom -w.")
    return 0


def cmd_udev_rules(ctx: Ctx) -> int:
    rules = devices.udev_rules()
    if ctx.args.output:
        Path(ctx.args.output).write_text(rules)
        ctx.ui.info(f"wrote {ctx.args.output}")
    else:
        sys.stdout.write(rules)
    return 0


def cmd_sim_create(ctx: Ctx) -> int:
    from .simulator import build_flash
    f = ctx.single_image()
    data = build_flash(f.image, damage=ctx.args.damage, seed=ctx.args.sim_seed)
    Path(ctx.args.output).write_bytes(data)
    ctx.ui.info(f"Simulated flash ({ctx.args.damage}) written to {ctx.args.output}.")
    ctx.ui.info(f"Try:  avnera-rescue --simulate {ctx.args.output} rescue --image {f.path}")
    return 0


def cmd_enter_bootloader(ctx: Ctx) -> int:
    from .experimental import enter_bootloader
    if not ctx.args.experimental:
        raise RescueError("this command needs --experimental")
    s = ctx.open(FIRMWARE)
    try:
        dev = s.info.device
        imgs = [f for f in ctx.images() if f.device is dev]
        if not imgs:
            raise RescueError("no firmware image for this dongle found; the rescue would be impossible")
        return 0 if enter_bootloader(s, ctx.ui, imgs[0].image.header) else 1
    finally:
        s.close()


# ---------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="avnera-rescue", description=__doc__.split("\n\n")[0] if __doc__ else None,
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=DISCLAIMER)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--backend", choices=["auto", "hidraw", "hidapi", "libusb"], default="auto")
    p.add_argument("--device", help="device path (hidraw node / hidapi path) if several are connected")
    p.add_argument("--libusb", help="path to libusb-1.0 shared library (Linux firmware mode)")
    p.add_argument("--slow", type=float, default=1.0, help="multiply all protocol delays (e.g. 1.5)")
    p.add_argument("--trace", action="store_true", help="print every HID packet to stderr")
    p.add_argument("--experimental", action="store_true", help="allow untested operations")
    p.add_argument("--simulate", metavar="FLASH.bin", help="use the built-in simulator instead of hardware")
    p.add_argument("--sim-hang-erase", action="store_true", help="simulator: hang after every erase")
    p.add_argument("--sim-hang-rate", type=float, default=0.0, help="simulator: random hang probability per packet")
    p.add_argument("--sim-seed", type=int, default=1)
    p.add_argument("--no-default-paths", action="store_true", help="do not search the default GG locations")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.set_defaults(fn=fn)
        return sp

    def img_opts(sp):
        sp.add_argument("--gg", action="append", metavar="PATH", help="GG folder, its firmware folder, or a .ff file")
        sp.add_argument("--image", metavar="FILE.ff", help="use exactly this firmware image")

    sp = add("rescue", cmd_rescue, "guided rescue: backup, diagnose, repair, verify (asks before writing)")
    img_opts(sp)
    sp.add_argument("--workdir", default="rescue-data", help="folder for backups and progress (default: rescue-data)")
    sp.add_argument("-y", "--yes", action="store_true", help="answer non-critical questions with yes")

    sp = add("detect", cmd_detect, "list connected dongles/bootloaders and probe the flash header")
    sp.add_argument("--no-probe", action="store_true", help="only list, do not talk to the device")
    sp = add("images", cmd_images, "list firmware images found in the vendor software")
    img_opts(sp)
    sp = add("ff-info", cmd_ff_info, "show the sections of a .ff image file")
    sp.add_argument("file")
    add("info", cmd_info, "read the SPI engine registers (read-only)")
    sp = add("peek", cmd_peek, "read RAM/registers (read-only)")
    sp.add_argument("addr", type=_int)
    sp.add_argument("length", type=_int, nargs="?", default=8)
    sp = add("read", cmd_read, "read a flash range (read-only)")
    sp.add_argument("addr", type=_int)
    sp.add_argument("length", type=_int)
    sp.add_argument("-o", "--output")
    sp = add("backup", cmd_backup, "verified flash backup (two reads)")
    sp.add_argument("-o", "--output", required=True, help="backup folder")
    sp.add_argument("--length", type=_int, help="bytes from 0 (default: what the found images need, else 0x8000)")
    img_opts(sp)
    sp = add("identify", cmd_identify, "which image belongs to this flash")
    sp.add_argument("--dump", help="offline: use a dump file instead of the device")
    img_opts(sp)
    sp = add("diagnose", cmd_diagnose, "compare a backup/dump with the image (offline)")
    sp.add_argument("--backup", help="backup folder")
    sp.add_argument("--dump", help="raw dump file starting at address 0")
    img_opts(sp)
    sp = add("plan", cmd_plan, "show what 'repair' would do (offline)")
    sp.add_argument("--backup", required=True)
    sp.add_argument("--sector", type=_int, action="append", help="limit to this sector address (repeatable)")
    img_opts(sp)
    sp = add("repair", cmd_repair, "manual repair from a verified backup (asks before writing)")
    sp.add_argument("--backup", required=True)
    sp.add_argument("--sector", type=_int, action="append", help="limit to this sector address (repeatable)")
    sp.add_argument("--no-final-verify", action="store_true")
    sp.add_argument("-y", "--yes", action="store_true", help="answer non-critical questions with yes")
    img_opts(sp)
    sp = add("verify", cmd_verify, "compare the live flash with the image (read-only)")
    sp.add_argument("--full", action="store_true", help="also read the device data area")
    img_opts(sp)
    sp = add("build-fixed", cmd_build_fixed, "hardware path: build a repaired flash file from a programmer dump")
    sp.add_argument("--dump", required=True, help="full dump from a programmer, starting at address 0")
    sp.add_argument("-o", "--output", required=True)
    sp.add_argument("--sector", type=_int, action="append", help="limit to this sector address (repeatable)")
    img_opts(sp)
    sp = add("udev-rules", cmd_udev_rules, "print the Linux udev rules for this tool")
    sp.add_argument("-o", "--output")
    sp = add("sim-create", cmd_sim_create, "create a damaged flash file for --simulate")
    sp.add_argument("-o", "--output", required=True)
    sp.add_argument("--damage", default="known",
                    choices=["known", "header", "page", "random-sector", "erased-sector", "foreign", "none"])
    img_opts(sp)
    sp = add("enter-bootloader", cmd_enter_bootloader,
             "EXPERIMENTAL: zero the header of a working dongle to test the rescue path")
    img_opts(sp)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    ctx = None
    try:
        ctx = Ctx(args)
        return args.fn(ctx)
    except UserAbort as e:
        print(f"\nStopped: {e}", file=sys.stderr)
        return 4
    except RescueError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted. Run the same command again to continue where it stopped.", file=sys.stderr)
        return 130
    finally:
        if ctx is not None and ctx.sim is not None:
            ctx.sim.save()   # the simulated flash persists between commands


if __name__ == "__main__":
    sys.exit(main())
