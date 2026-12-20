# Linux setup

No extra Python packages are needed. The bootloader is accessed through `hidraw`. The running
firmware (only for `info`, `verify --experimental`) goes through the system's `libusb-1.0` via
ctypes, because its vendor HID interface often has no kernel driver and therefore no hidraw node.

## udev rule

```sh
avnera-rescue udev-rules -o 60-avnera-dongle-rescue.rules
sudo cp 60-avnera-dongle-rescue.rules /etc/udev/rules.d/
sudo udevadm control --reload
# unplug and replug the dongle
```

The rule grants the logged-in user (`uaccess`) access to `170d:0100` and to the listed dongles.
The same file is in `packaging/`.

## Vendor updaters under Proton

Some vendor update tools also work on Linux under Proton/Wine. Two things are needed:
* `PROTON_ENABLE_HIDRAW=1`, so that Wine talks to the hidraw nodes
* a udev rule for every USB ID the updater switches the device to

The Logitech G933 updater, for example, switches the headset to `170d:0101`, which is not in
the generated rule:

```
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="170d", ATTRS{idProduct}=="0101", MODE="0660", TAG+="uaccess"
```

See [logitech-g933.md](logitech-g933.md).

## Checks

```sh
avnera-rescue detect --no-probe   # only lists devices
avnera-rescue detect              # also reads the opcode table and the flash header (read-only)
```

If `detect` finds nothing:

* `lsusb | grep -i -e 170d -e 1038` should show the device.
* Permission errors mean the udev rule is not active yet (replug after installing it).
* In a Flatpak/container, `/sys/class/hidraw` and `/dev/hidraw*` must be visible.

## Firmware mode via libusb

If `libusb-1.0` is not found automatically, set `AVNERA_LIBUSB=/path/to/libusb-1.0.so.0` or use
`--libusb PATH`. While the tool talks to the running dongle, it detaches the kernel driver from
interface 5 and reattaches it afterwards.
