"""USB HID transports: 64-byte feature report 0xFF in both directions.

Backends
--------
* ``hidraw``  Linux, no dependencies. Used for the bootloader (170d:0100).
* ``hidapi``  Windows/macOS/Linux via the optional Python package ``hid`` or ``hidapi``.
* ``libusb``  Linux fallback for the running firmware, whose vendor HID interface often has
              no kernel driver (and therefore no hidraw node). Uses the system libusb-1.0
              through ctypes; nothing is bundled.
* ``sim``     The built-in simulator (see ``simulator.py``).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import glob
import os
import sys
import time
from dataclasses import dataclass

from . import devices
from .errors import DeviceGone, DeviceHung, DeviceNotFound, RescueError

REPORT_ID = 0xFF
REPORT_LEN = 64

BOOTLOADER, FIRMWARE = "bootloader", "firmware"


@dataclass
class DeviceInfo:
    vid: int
    pid: int
    mode: str                 # BOOTLOADER or FIRMWARE
    backend: str              # hidraw / hidapi / libusb / usb-sysfs / sim
    path: str = ""            # backend specific (hidraw node, hidapi path, sysfs dir)
    interface: int | None = None
    bus_location: str = ""    # stable-ish location, to recognise "the same port"

    @property
    def usb_id(self) -> str:
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def device(self):
        return devices.by_pid(self.pid) if self.vid == devices.VENDOR_ID else None

    @property
    def bootloader(self):
        return devices.bootloader(self.vid, self.pid)

    def describe(self) -> str:
        if self.mode == BOOTLOADER:
            bl = self.bootloader
            return f"{self.usb_id}  {bl.name if bl else 'Avnera bootloader'}"
        d = self.device
        return f"{self.usb_id}  {d.name if d else 'unknown device'}"


def classify(vid: int, pid: int) -> str | None:
    if devices.bootloader(vid, pid):
        return BOOTLOADER
    if vid == devices.VENDOR_ID and devices.by_pid(pid):
        return FIRMWARE
    return None


class Transport:
    info: DeviceInfo

    def set_feature(self, data: bytes) -> None:
        raise NotImplementedError

    def get_feature(self) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _pad(data: bytes) -> bytes:
    if len(data) > REPORT_LEN:
        raise ValueError("report too long")
    return bytes(data) + bytes(REPORT_LEN - len(data))


def _os_error(e: OSError, what: str) -> RescueError:
    if e.errno in (errno.ENODEV, errno.ENOENT, errno.ENXIO, errno.ESHUTDOWN):
        return DeviceGone(f"{what}: device disappeared ({e.strerror})")
    return DeviceHung(f"{what}: {e.strerror or e}")


# --------------------------------------------------------------------------- hidraw (Linux)
HIDRAW_SYS = "/sys/class/hidraw"


def _hidraw_list() -> list[DeviceInfo]:
    out = []
    for node in sorted(glob.glob(os.path.join(HIDRAW_SYS, "hidraw*"))):
        try:
            with open(os.path.join(node, "device", "uevent")) as f:
                ue = dict(line.strip().split("=", 1) for line in f if "=" in line)
        except OSError:
            continue
        hid_id = ue.get("HID_ID", "")
        try:
            _bus, vid, pid = (int(x, 16) for x in hid_id.split(":"))
        except ValueError:
            continue
        mode = classify(vid, pid)
        if not mode:
            continue
        phys = ue.get("HID_PHYS", "")
        iface = None
        if "/input" in phys:
            try:
                iface = int(phys.rsplit("/input", 1)[1])
            except ValueError:
                pass
        out.append(DeviceInfo(vid, pid, mode, "hidraw", "/dev/" + os.path.basename(node), iface,
                              phys.rsplit("/input", 1)[0]))
    return out


class HidrawTransport(Transport):
    def __init__(self, info: DeviceInfo):
        import fcntl  # Linux only
        self._fcntl = fcntl
        self.info = info
        try:
            self.fd = os.open(info.path, os.O_RDWR)
        except PermissionError as e:
            raise RescueError(f"no permission to open {info.path}. Install the udev rule "
                              f"(see docs/linux-setup.md) and replug the device.") from e
        except OSError as e:
            raise _os_error(e, f"open {info.path}") from e

    @staticmethod
    def _ioc(nr: int, length: int) -> int:
        return (3 << 30) | (length << 16) | (ord("H") << 8) | nr

    def set_feature(self, data: bytes) -> None:
        buf = bytearray(_pad(data))
        try:
            self._fcntl.ioctl(self.fd, self._ioc(0x06, len(buf)), buf, True)
        except OSError as e:
            raise _os_error(e, "SET_FEATURE") from e

    def get_feature(self) -> bytes:
        buf = bytearray(REPORT_LEN)
        buf[0] = REPORT_ID
        try:
            n = self._fcntl.ioctl(self.fd, self._ioc(0x07, len(buf)), buf, True)
        except OSError as e:
            raise _os_error(e, "GET_FEATURE") from e
        return bytes(buf[:n]) if n > 0 else bytes(buf)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass


# --------------------------------------------------------------------------- hidapi (optional)
def _hid_module():
    try:
        import hid  # either "hid" (ctypes binding) or "hidapi" (cython binding)
        return hid
    except Exception:  # ImportError, or OSError when the native library is missing
        return None


def _hidapi_list() -> list[DeviceInfo]:
    hid = _hid_module()
    if not hid:
        return []
    out = []
    try:
        entries = hid.enumerate()
    except Exception:
        return []
    for e in entries:
        vid, pid = e.get("vendor_id", 0), e.get("product_id", 0)
        mode = classify(vid, pid)
        if not mode:
            continue
        path = e.get("path", b"")
        out.append(DeviceInfo(vid, pid, mode, "hidapi",
                              path.decode(errors="replace") if isinstance(path, bytes) else str(path),
                              e.get("interface_number"), str(e.get("usage_page", ""))))
    return out


class HidapiTransport(Transport):
    def __init__(self, info: DeviceInfo):
        hid = _hid_module()
        if not hid:
            raise RescueError("hidapi backend needs the Python package 'hid' or 'hidapi'")
        self.info = info
        path = info.path.encode()
        try:
            if hasattr(hid, "Device"):        # package "hid"
                self.dev = hid.Device(path=path)
                self._cython = False
            else:                             # package "hidapi"
                self.dev = hid.device()
                self.dev.open_path(path)
                self._cython = True
        except Exception as e:
            raise RescueError(f"cannot open {info.describe()} via hidapi: {e}") from e

    def set_feature(self, data: bytes) -> None:
        try:
            n = self.dev.send_feature_report(_pad(data) if not self._cython else list(_pad(data)))
        except Exception as e:
            raise DeviceHung(f"SET_FEATURE failed: {e}") from e
        if n is not None and n < 0:
            raise DeviceHung("SET_FEATURE failed")

    def get_feature(self) -> bytes:
        try:
            r = self.dev.get_feature_report(REPORT_ID, REPORT_LEN)
        except Exception as e:
            raise DeviceHung(f"GET_FEATURE failed: {e}") from e
        r = bytes(r)
        if not r:
            raise DeviceHung("GET_FEATURE returned nothing")
        return r if r[0] == REPORT_ID else bytes([REPORT_ID]) + r

    def close(self) -> None:
        try:
            self.dev.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- libusb (Linux)
USB_SYS = "/sys/bus/usb/devices"


def _sysfs_usb_list() -> list[DeviceInfo]:
    """All matching USB devices, with or without a kernel driver (Linux only)."""
    out = []
    for d in sorted(glob.glob(os.path.join(USB_SYS, "*"))):
        try:
            vid = int(open(os.path.join(d, "idVendor")).read(), 16)
            pid = int(open(os.path.join(d, "idProduct")).read(), 16)
        except (OSError, ValueError):
            continue
        mode = classify(vid, pid)
        if mode:
            out.append(DeviceInfo(vid, pid, mode, "usb-sysfs", d, None, os.path.basename(d)))
    return out


def _load_libusb(path: str | None = None):
    path = path or os.environ.get("AVNERA_LIBUSB") or ctypes.util.find_library("usb-1.0")
    candidates = [path] if path else []
    candidates += ["libusb-1.0.so.0", "/usr/lib64/libusb-1.0.so.0", "/usr/lib/libusb-1.0.so.0",
                   "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0", "libusb-1.0.dylib"]
    for c in candidates:
        try:
            return ctypes.CDLL(c)
        except OSError:
            continue
    raise RescueError("libusb-1.0 not found (set AVNERA_LIBUSB=/path/to/libusb-1.0.so)")


class LibusbTransport(Transport):
    """Control transfers SET_REPORT/GET_REPORT (feature, id 0xFF) to one interface."""

    def __init__(self, info: DeviceInfo, libusb_path: str | None = None):
        self.info = info
        lib = self.lib = _load_libusb(libusb_path)
        P = ctypes.c_void_p
        lib.libusb_init.argtypes = [ctypes.POINTER(P)]
        lib.libusb_open_device_with_vid_pid.restype = P
        lib.libusb_open_device_with_vid_pid.argtypes = [P, ctypes.c_uint16, ctypes.c_uint16]
        lib.libusb_control_transfer.argtypes = [P, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint16,
                                                ctypes.c_uint16, ctypes.c_char_p, ctypes.c_uint16,
                                                ctypes.c_uint]
        for f in ("libusb_kernel_driver_active", "libusb_detach_kernel_driver",
                  "libusb_attach_kernel_driver", "libusb_claim_interface", "libusb_release_interface"):
            getattr(lib, f).argtypes = [P, ctypes.c_int]
        lib.libusb_close.argtypes = [P]
        lib.libusb_exit.argtypes = [P]
        self.ctx = P()
        if lib.libusb_init(ctypes.byref(self.ctx)) != 0:
            raise RescueError("libusb_init failed")
        self.h = lib.libusb_open_device_with_vid_pid(self.ctx, info.vid, info.pid)
        if not self.h:
            lib.libusb_exit(self.ctx)
            raise RescueError(f"cannot open {info.usb_id} via libusb (missing udev rule? see docs/linux-setup.md)")
        if info.interface is None:
            d = info.device
            # bootloader: HID interface 1 (seen as .../input1 on Linux)
            info.interface = d.hid_interface if d else (1 if info.mode == BOOTLOADER else 0)
        self.iface = info.interface
        self.detached = False
        if lib.libusb_kernel_driver_active(self.h, self.iface) == 1:
            if lib.libusb_detach_kernel_driver(self.h, self.iface) != 0:
                self.close()
                raise RescueError("cannot detach kernel driver")
            self.detached = True
        if lib.libusb_claim_interface(self.h, self.iface) != 0:
            self.close()
            raise RescueError(f"cannot claim interface {self.iface}")

    def set_feature(self, data: bytes) -> None:
        buf = _pad(data)
        r = self.lib.libusb_control_transfer(self.h, 0x21, 0x09, 0x0300 | REPORT_ID, self.iface, buf,
                                             REPORT_LEN, 1000)
        if r < 0:
            raise (DeviceGone if r == -4 else DeviceHung)(f"SET_REPORT failed ({r})")

    def get_feature(self) -> bytes:
        buf = ctypes.create_string_buffer(REPORT_LEN)
        r = self.lib.libusb_control_transfer(self.h, 0xA1, 0x01, 0x0300 | REPORT_ID, self.iface, buf,
                                             REPORT_LEN, 1000)
        if r < 0:
            raise (DeviceGone if r == -4 else DeviceHung)(f"GET_REPORT failed ({r})")
        return bytes(buf.raw[:r])

    def close(self) -> None:
        if getattr(self, "h", None):
            try:
                self.lib.libusb_release_interface(self.h, self.iface)
                if self.detached:
                    self.lib.libusb_attach_kernel_driver(self.h, self.iface)
            except Exception:
                pass
            self.lib.libusb_close(self.h)
            self.h = None
        if getattr(self, "ctx", None):
            self.lib.libusb_exit(self.ctx)
            self.ctx = None


# --------------------------------------------------------------------------- discovery
def list_devices(backend: str = "auto") -> list[DeviceInfo]:
    """All bootloaders and known dongles, one entry per physical device where possible."""
    found: list[DeviceInfo] = []
    if backend in ("auto", "hidraw") and sys.platform.startswith("linux"):
        found += _hidraw_list()
    if backend in ("auto", "hidapi"):
        have = {(d.vid, d.pid, d.interface) for d in found}
        found += [d for d in _hidapi_list() if (d.vid, d.pid, d.interface) not in have]
    if backend in ("auto", "libusb") and sys.platform.startswith("linux"):
        have = {(d.vid, d.pid) for d in found}
        found += [d for d in _sysfs_usb_list() if (d.vid, d.pid) not in have]
    return _pick_interfaces(found)


def _pick_interfaces(found: list[DeviceInfo]) -> list[DeviceInfo]:
    """A firmware-mode dongle exposes several HID interfaces; keep the vendor one."""
    out, seen = [], {}
    for d in found:
        key = (d.vid, d.pid, d.bus_location if d.backend == "hidraw" else d.backend)
        if d.mode == FIRMWARE and d.interface is not None and d.device and d.interface != d.device.hid_interface:
            continue
        if key in seen:
            continue
        seen[key] = d
        out.append(d)
    return out


def open_transport(info: DeviceInfo, libusb_path: str | None = None) -> Transport:
    if info.backend == "hidraw":
        return HidrawTransport(info)
    if info.backend == "hidapi":
        return HidapiTransport(info)
    if info.backend in ("libusb", "usb-sysfs"):
        return LibusbTransport(info, libusb_path)
    raise RescueError(f"cannot open backend {info.backend}")


class Connector:
    """Finds and (re)opens the device. The repair code only talks to this object, so that a
    hung bootloader can be replaced by a fresh handle after the user replugs the dongle."""

    def __init__(self, backend: str = "auto", path: str | None = None, libusb_path: str | None = None):
        self.backend, self.path, self.libusb_path = backend, path, libusb_path
        self.transport: Transport | None = None

    def scan(self) -> list[DeviceInfo]:
        devs = list_devices(self.backend)
        if self.path:
            devs = [d for d in devs if d.path == self.path] or devs
        return devs

    def find(self, mode: str | None = None) -> DeviceInfo:
        devs = [d for d in self.scan() if mode is None or d.mode == mode]
        if not devs:
            raise DeviceNotFound("no matching device found" + (f" in {mode} mode" if mode else ""))
        if len(devs) > 1 and mode == BOOTLOADER and len({d.bus_location for d in devs}) > 1:
            raise RescueError("more than one Avnera bootloader connected; plug in only one dongle")
        return devs[0]

    def open(self, mode: str | None = None) -> Transport:
        self.close()
        self.transport = open_transport(self.find(mode), self.libusb_path)
        return self.transport

    def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None

    def wait_for(self, mode: str | None, timeout: float = 60.0, gone_first: bool = False,
                 poll: float = 0.5) -> DeviceInfo | None:
        """Wait until a device in ``mode`` is present (optionally after it was gone once)."""
        t_end = time.monotonic() + timeout
        seen_gone = not gone_first
        while time.monotonic() < t_end:
            devs = [d for d in self.scan() if mode is None or d.mode == mode]
            if not devs:
                seen_gone = True
            elif seen_gone:
                return devs[0]
            time.sleep(poll)
        return None

    def replug(self) -> None:
        """Hook for the simulator; real hardware needs the user's hands."""
