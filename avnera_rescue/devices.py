"""Known devices.

Support levels
--------------
``verified``      The rescue procedure (backup, diagnose, repair, verify) worked on real hardware.
``experimental``  Same Avnera image format and flash layout logic, vendor software lists the
                  device as updatable through the Avnera bootloader, but nobody has run the
                  rescue on it yet. The tool works, asks for an extra confirmation and you
                  are asked to report the result.
``unsupported``   Known, but this tool cannot repair it (different architecture, encrypted
                  firmware, ...). Listed so that ``detect`` can say so instead of guessing.

The table only contains facts that are visible from USB IDs, from the vendor software's
own device database and from the *structure* of the image files (never their content).
"""
from __future__ import annotations

from dataclasses import dataclass, field

VERIFIED, EXPERIMENTAL, UNSUPPORTED = "verified", "experimental", "unsupported"

VENDOR_ID = 0x1038  # dongle in normal operation
AVNERA_VID = 0x170D


@dataclass(frozen=True)
class Bootloader:
    vid: int
    pid: int
    name: str
    supported: bool
    note: str = ""


BOOTLOADERS = [
    Bootloader(AVNERA_VID, 0x0100, "Avnera AV6301 ROM bootloader (transmitter/dongle)", True,
               "Shown as 'Avnera AV6301' when the flash header is invalid."),
    Bootloader(AVNERA_VID, 0x0101, "Avnera bootloader (receiver/headset side)", False,
               "Headset-side firmware is shipped encrypted (.ef); not supported."),
    Bootloader(AVNERA_VID, 0x0526, "Avnera LightX bootloader", False, "Different chip family; not supported."),
]


@dataclass(frozen=True)
class Device:
    key: str                  # vendor software device name
    name: str                 # descriptive product name (for humans)
    usb_pids: tuple           # PIDs under VENDOR_ID that the running firmware enumerates with
    gg_product_id: int        # folder name below <GG>/apps/engine/firmware/
    image_glob: str           # expected image file name pattern in that folder
    layout: str               # image family, see docs/devices.md
    support: str
    hid_interface: int = 5    # interface of the vendor HID collection in firmware mode
    notes: str = ""
    tested_versions: tuple = field(default_factory=tuple)

    @property
    def primary_pid(self) -> int:
        return self.usb_pids[0]


DEVICES = [
    Device("arctis_7_2018_tx", "Arctis 7 (2018) wireless dongle", (0x12AD, 0x12AF), 272110253,
           "firmware-arctis-7-2018-tx-*.ff", "m1", VERIFIED,
           notes="Procedure repaired a real dongle (zeroed header + damaged page in sector 0).",
           tested_versions=("V1.19,host,2018-05-30",)),
    Device("arctis7dongle", "Arctis 7 (2017) wireless dongle", (0x1260, 0x1262), 272110176,
           "firmware-arctis7dongle-*.ff", "m1", EXPERIMENTAL,
           notes="Same chip, layout and header as the verified 2018 dongle."),
    Device("arctis_1w_tx", "Arctis 1 Wireless dongle", (0x12B3,), 272110259,
           "firmware-arctis-1w-tx-*.ff", "m1", EXPERIMENTAL,
           notes="Same layout and header as the verified dongle (HDT675 build)."),
    Device("cyberpunk_arctis_1w_tx", "Arctis 1 Wireless Cyberpunk dongle", (0x12D0,), 272110288,
           "firmware-cyberpunk-arctis-1w-tx-*.ff", "m1", EXPERIMENTAL,
           notes="Same layout and header as the verified dongle (HDT675 build)."),
    Device("arctis_1x_tx", "Arctis 1 Wireless (Xbox) dongle", (0x12B6,), 272110262,
           "firmware-arctis-1x-tx-*.ff", "falconx", EXPERIMENTAL,
           notes="Smaller layout (device data at 0x3000). Bootloader USB ID not confirmed."),
    Device("cyberpunk_arctis_1x_tx", "Arctis 1 Wireless (Xbox) Cyberpunk dongle", (0x12D2,), 272110290,
           "firmware-arctis-1w-tx-*.ff", "falconx", EXPERIMENTAL,
           notes="Smaller layout (device data at 0x3000). Bootloader USB ID not confirmed."),
    Device("arctis_7p_tx", "Arctis 7P wireless dongle", (0x12D5,), 272110293,
           "firmware-arctis-7p-tx-*.ff", "falconx", EXPERIMENTAL,
           notes="Smaller layout (device data at 0x3000). Bootloader USB ID not confirmed."),
    Device("arctis_7x_tx", "Arctis 7X wireless dongle", (0x12D7,), 272110295,
           "firmware-arctis-7x-tx-*.ff", "falconx", EXPERIMENTAL,
           notes="Smaller layout (device data at 0x3000). Bootloader USB ID not confirmed."),
    Device("arctis_pro_wireless", "Arctis Pro Wireless base station", (0x1290, 0x1294), 272110224,
           "secondary_fw_avnera_*.ff", "m2", UNSUPPORTED,
           notes="The Avnera chip is a secondary chip behind the base station's main MCU; "
                 "recovery path unknown."),
]

# Headsets (receivers): firmware ships encrypted, never handled.
RECEIVER_PIDS = {0x1261, 0x12AE, 0x12B4, 0x12B7, 0x12D1, 0x12D3, 0x12D6, 0x12D8, 0x1292}


def by_pid(pid: int) -> Device | None:
    for d in DEVICES:
        if pid in d.usb_pids:
            return d
    return None


def by_usb_ids(ids) -> Device | None:
    """Match the VID/PID list embedded in an image to a device entry."""
    for vid, pid in ids:
        if vid == VENDOR_ID:
            d = by_pid(pid)
            if d:
                return d
    return None


def by_gg_product_id(pid: int) -> Device | None:
    for d in DEVICES:
        if d.gg_product_id == pid:
            return d
    return None


def bootloader(vid: int, pid: int) -> Bootloader | None:
    for b in BOOTLOADERS:
        if (b.vid, b.pid) == (vid, pid):
            return b
    return None


# SHA-256 of the image content (as parsed by ffimage, gaps filled with FF) of builds seen in
# the vendor software. Only hashes - the images themselves are never part of this project.
# An image that is not listed here still works; the tool then says "unknown build".
KNOWN_IMAGES = {
    "9399231c2d6fd0e18dd98b0cd3e2dbc1e6c1f973292be0e872465663ebb57e43": ("arctis_7_2018_tx", "V1.19"),
    "8fe02c7cfd7bbb223b89a34464f6aebf6325304ba44289880049c036b5016e91": ("arctis7dongle", "V1.19"),
    "b390e62a09db74fc0039fe654435f4efa1af8347bb83545e6406fabdebbb61a6": ("arctis_1w_tx", "V1.06.00"),
    "80cbc0351b1229ae253e911a18de478dc7bec608c492389edd08c88f8f3e8d29": ("cyberpunk_arctis_1w_tx", "V1.06.00"),
    "5b2f6f8e6c3468304357a72cbaf831b747df5d741339dc7fa91e3253bd1dd7ec": ("arctis_1x_tx", "V1.06.00"),
    "89aff989360156e13b9a6667d5a08a8e024d345f8d60f3c4333f16250e2f65b0": ("cyberpunk_arctis_1x_tx", "V1.06.00"),
    "31e8242f0122783a109dd766fb3981f72da8cdbfd06bb53fa7a34e5d5e5be8a1": ("arctis_7p_tx", "V1.01.00"),
    "39199fb879e98e8784ee6d6a682061eae850a83daafffcc22b7e3a918a4948e0": ("arctis_7x_tx", "V1.02.00"),
    "e11f2394bb186ff3acbb9a37e4a12e66dc699413e98e2237c64c88f7f204917d": ("arctis_pro_wireless", "V1.13"),
}


def udev_rules() -> str:
    """udev rules giving the logged-in user access to the bootloader and the dongles."""
    lines = ["# avnera-dongle-rescue: access for the logged-in user (uaccess)",
             "# install: sudo cp 60-avnera-dongle-rescue.rules /etc/udev/rules.d/ && "
             "sudo udevadm control --reload && replug the dongle"]
    ids = [(AVNERA_VID, b.pid, b.name) for b in BOOTLOADERS if b.supported]
    ids += [(VENDOR_ID, pid, d.name) for d in DEVICES if d.support != UNSUPPORTED for pid in d.usb_pids]
    for vid, pid, name in ids:
        lines.append(f"# {name}")
        for sub, attr in (("hidraw", "ATTRS"), ("usb", "ATTR")):
            lines.append(f'SUBSYSTEM=="{sub}", {attr}{{idVendor}}=="{vid:04x}", {attr}{{idProduct}}=="{pid:04x}", '
                         'TAG+="uaccess"')
    return "\n".join(lines) + "\n"
