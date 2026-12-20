# Logitech G933 / G933 Artemis Spectrum Snow

The G933 dongle uses the same Avnera AV6301 chip and fails the same way as the SteelSeries
dongles: in Windows Device Manager or `lsusb` it shows up only as **`170d:0100 Avnera AV6301`**
(Windows: `VID_170D&PID_0100`), and the headset no longer connects.

> **Use Logitech's own updater, not this tool.** The G933 updater handles a dongle stuck in the
> Avnera bootloader by itself, and it also updates the headset. On Windows you only have to run it.

## Windows (recommended)

1. **If you opened the headset, check that the battery connector is plugged in.** In the
   recovered case a disconnected battery was the last remaining problem. Without it the headset
   only made a pulsing hum and the dongle LED kept blinking, even with correct firmware on both
   sides.
2. Get `G933Update_v27.exe`. Either install Logitech Gaming Software 9.04.49 and open
   `C:\Program Files\Logitech Gaming Software\FWUpdate\G933\`, or extract the installer with
   7-Zip (see [Firmware source](#firmware-source)). G HUB does not contain it.
3. Plug in the dongle and connect the headset to the PC with its USB cable.
4. Run `G933Update_v27.exe`. Choose the colour when asked (white = Artemis Spectrum Snow) and
   start the update. Keep both connected until it reports success.
5. Unplug the cable, switch the headset off and on. The dongle LED should stop blinking.

### Why this should work, and what is not confirmed

The updater's code explicitly handles a dongle in the bootloader. It contains the messages
`Avnera dongle bootloader attached` and `Updating Avnera Dongle`, and the functions
`enterAvneraDongleBootloaderMode` and `buildAvneraDongleFirmwareUpdate`. It also switches the
headset into its own bootloader `170d:0101` to flash it.

In the one recovered case, the dongle had already been flashed by hand before the updater was run.
The updater then updated **both** dongle and headset and reported success. So the full path from
a dongle stuck at `170d:0100` straight through the updater has **not been confirmed on hardware
yet**. Please report your result. If the updater does not find the dongle, see
[Manual dongle recovery](#manual-dongle-recovery).

## Linux

The same updater ran on Linux under Proton, without Windows:

1. Give your user access to both bootloaders, then replug:
   ```
   SUBSYSTEM=="hidraw", ATTRS{idVendor}=="170d", ATTRS{idProduct}=="0100", MODE="0660", TAG+="uaccess"
   SUBSYSTEM=="hidraw", ATTRS{idVendor}=="170d", ATTRS{idProduct}=="0101", MODE="0660", TAG+="uaccess"
   ```
   Without the second rule the updater stalls at "Resetting USB headset". The headset has switched
   to its bootloader `170d:0101`, but by default only root may open that node. Adding the rule
   while the updater waits, plus `setfacl -m u:$USER:rw /dev/hidrawN` for the node that already
   exists, let it continue.
2. Run it with Proton Experimental through `umu-run` (from the
   [umu-launcher](https://github.com/Open-Wine-Components/umu-launcher) project), with
   **`PROTON_ENABLE_HIDRAW=1`**:
   ```sh
   WINEPREFIX=$HOME/g933-prefix \
   PROTONPATH="$HOME/.local/share/Steam/steamapps/common/Proton - Experimental" \
   GAMEID=umu-g933 PROTON_ENABLE_HIDRAW=1 \
   umu-run G933Update_v27.exe
   ```
   The rest is the same as on Windows. After the update, no separate pairing step was needed.

## USB IDs

| part | running firmware | bootloader |
|---|---|---|
| dongle (FCC ID JNZA00066, model A00066, P/N 881-000271) | `046d:0a5b` "G933 Artemis Spectrum (Snow)" | `170d:0100` Avnera AV6301 |
| headset on its USB cable | `046d:0a5d` "… Battery Charger" | `170d:0101` Avnera AV6302 |

## Firmware source

Logitech G HUB does **not** help. Its `g933` package contains only pictures and settings. Its
firmware packages are encrypted, and this project does not decrypt vendor files.

The firmware ships with the **Logitech Gaming Software (LGS) 9.04.49** installer, inside
`FWUpdate\G933\G933Update_v27.exe` (firmware 98.3.27). Logitech announced that LGS downloads
would be removed on 31 October 2026. In December 2026 this file was still available:

```
https://download01.logi.com/web/ftp/pub/techsupport/gaming/LGS_9.04.49_x64_Logitech.exe
SHA-256 6db9f6442d46fbde0953f8bfbc36bd714e5e31a62f927563594cafd60724d3e0
```

To get the updater without installing LGS, extract the installer with 7-Zip (it is an NSIS
installer). Inside, extract `$_32_/1-LGS-x64/Setup.exe` again. The updater is at
`$_5_/FWUpdate/G933/G933Update_v27.exe`:

```
SHA-256 fd682ef28bb8f34dae9005027f3ad3e9e10ec3b8c39f52a9111deb15505ea58d
```

The updater contains eight images as plain `.ff` text, the same format the SteelSeries images use
(see [protocol.md](protocol.md#image-format-ff)). They appear in this order:

| # | side | variant | USB strings |
|---|---|---|---|
| 0 | dongle ("host", build "ripley") | G933, black | Logitech |
| 1 | headset ("client") | G933, black | Logitech |
| 2 | dongle | G933, black | Logicool (Japan) |
| 3 | headset | G933, black | Logicool |
| 4 | dongle (build "snow") | G933 Artemis Spectrum Snow, white | Logitech |
| 5 | headset | Snow | Logitech |
| 6 | dongle | Snow | Logicool |
| 7 | headset | Snow | Logicool |

All dongle images enumerate as `046d:0a5b`. Pick the one that matches your colour and region.
To cut them out of the updater:

```python
import re
data = open("G933Update_v27.exe", "rb").read()
blocks = re.finditer(rb"(?:[0-9A-Fa-f]{2} // 0x[0-9a-fA-F]{4}[^\r\n]*\r?\n){64,}", data)
for i, m in enumerate(blocks):
    open(f"g933_image_{i}.ff", "wb").write(m.group(0))
```

## Flash layout (dongle)

* SPI NOR flash **Macronix MX25L1006E**, 128 KB, 4 KB sectors, JEDEC ID `c2 20 11`.
* `0x00000–0x0FFFF`: firmware, header `7b 3a 4a 5a 0a bc 16 d3`. The whole 64 KB are used.
* `0x10000–0x10011`: **macConfig**, one 18-byte record that holds the pairing data. The image
  contains `86 0e 00 6b 06 d2 d8 01 0c 03 05 d3 c0 00 00 00 00 01` as a placeholder. On the
  recovered dongle it read `06 0e 00 eb … c0 xx xx xx xx 01`: bit 7 of the id was cleared, the
  checksum was adjusted, and four device-specific bytes were present. **Never overwrite it.**

## What was found on the broken dongle

`0x00000–0x0FFFF` read as all `FF`. The macConfig record at `0x10000` was intact. That pattern
fits an update that was interrupted after a 64 KB block erase (the bootloader's opcode table
contains `d8` BLOCK ERASE) and before programming. This is different from the SteelSeries failure,
where only a few bits in sector 0 are cleared. Here the complete firmware has to be written.

## Manual dongle recovery

This is a fallback for when the official updater fails. Everything goes through the bootloader
protocol in [protocol.md](protocol.md). This tool has no command for it.

1. **Back up first**: read the whole 128 KB (configuration size `00 00 02 00`, see below) and
   keep a copy of the record at `0x10000`.
2. Check that `0x00000–0x0FFFF` is erased (all `FF`). If it is not, erase those 4 KB sectors
   first. **Do not erase sector `0x10000`.**
3. Program `0x00000–0x0FFFF` from the chosen dongle image in 32-byte pages: configuration page
   size `0x20`, four 8-byte RAM writes to `C060`, `C42E = addr, C060, 32`, then op `03`. Read
   every page back.
4. Read the whole range once more and compare it with the image.
5. Replug. The dongle should enumerate as `046d:0a5b`. Then run the official updater (step 4
   above) to bring the headset to the same version.

On the recovered dongle, writing 64 KB took about 10 minutes and the final verify about 4
minutes. The timings are in [protocol.md](protocol.md#timing-and-transfer-size).
