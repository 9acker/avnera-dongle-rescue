# avnera-dongle-rescue

Rescue tool for wireless headset USB dongles built on the **Avnera AV6301** chip that are stuck
in the chip's ROM bootloader. Such a dongle no longer shows up as a headset. It only appears as

```
170d:0100  Avnera AV6301
```

and the vendor software does not repair it.

The tool repairs the dongle over USB, without opening it, using the firmware image from **your own**
vendor software installation. Your dongle's pairing data stays on the dongle.

> **Status: early release.** The repair procedure was carried out successfully on a real Arctis 7 (2018)
> dongle with the prototype scripts this tool grew out of. The tool itself has been tested against the
> built-in simulator (including with that dongle's real damaged flash dump, where it produced exactly the
> repaired result) and read-only on real hardware, but **not yet end-to-end on a real dongle**.
> Reports are very welcome.

> Not affiliated with, endorsed by or supported by SteelSeries, Logitech, Avnera or Skyworks.
> Product names are used only to describe compatibility. Writing to a device's flash memory is
> at your own risk. The tool always makes a verified backup first and asks before every critical step.

## What goes wrong

The dongle loads its firmware from a small external SPI flash chip. In the known failure, the
running firmware writes to a wrong flash address without erasing first, which can only turn bits
from 1 to 0. It zeroes the 8-byte header at address 0 and damages a few bytes nearby. At the next
power-up the boot ROM finds no valid header and stays in USB bootloader mode.

The tool reads the flash, compares it sector by sector with the image from the vendor software,
and rewrites only the damaged 4 KB sectors.

## Supported devices

| Device (transmitter/dongle) | USB ID in normal operation | Status |
|---|---|---|
| Arctis 7 (2018) | `1038:12ad` | **verified**: repaired on real hardware |
| Arctis 7 (2017) | `1038:1260` | experimental: same layout and header as the verified one |
| Arctis 1 Wireless | `1038:12b3` | experimental: same layout and header |
| Arctis 1 Wireless Cyberpunk | `1038:12d0` | experimental: same layout and header |
| Arctis 1 Wireless (Xbox), incl. Cyberpunk | `1038:12b6`, `1038:12d2` | experimental: smaller layout |
| Arctis 7P | `1038:12d5` | experimental: smaller layout |
| Arctis 7X | `1038:12d7` | experimental: smaller layout |
| Arctis Pro Wireless base station | `1038:1290` | not supported (the Avnera chip sits behind another MCU) |
| Logitech G933 / G933 Snow | `046d:0a5b` | use **Logitech's own updater**; it handles the Avnera bootloader itself and also runs on Linux under Proton. See [docs/logitech-g933.md](docs/logitech-g933.md) |
| SteelSeries headsets (receivers), Avnera bootloader `170d:0101` | – | not supported (their firmware ships encrypted) |

"Experimental" means the vendor software lists the device as updatable through the Avnera
bootloader, its image has the same structure, and the tool derives the layout from the image.
Nobody has run a rescue on it yet, so the tool asks for an extra confirmation. **Please report
your result** (see [docs/devices.md](docs/devices.md)); that is how a device becomes "verified".

## Requirements

* Python 3.10 or newer
* The `.ff` firmware image from the vendor software (SteelSeries GG), installed on Windows:
  `C:\Program Files\SteelSeries\GG\apps\engine\firmware\<product id>\*.ff`.
  On Linux, mount the Windows partition and point `--gg` at it. See [docs/firmware-images.md](docs/firmware-images.md).
* Linux: the udev rule (`avnera-rescue udev-rules`, see [docs/linux-setup.md](docs/linux-setup.md)).
  No other dependencies.
* Windows: `pip install hidapi` (Windows support is **untested**, see [docs/windows.md](docs/windows.md)).
* Time: the bootloader reads about 1 KB per 50 seconds. A rescue takes roughly 45 to 60 minutes,
  most of it for the two backup reads.

## Quick start: guided rescue

```sh
pip install .                      # or run in place: python -m avnera_rescue ...
avnera-rescue detect               # is the dongle in the bootloader? is the header zeroed?
avnera-rescue rescue --gg "/path/to/SteelSeries/GG"
```

`rescue` runs seven steps and explains each one:

1. **Find the dongle.** Only a dongle in bootloader mode is handled.
2. **Find the firmware images** in the GG folder.
3. **Identify the dongle.** In bootloader mode the USB ID says nothing about the product, so the
   tool reads the version record from the flash (a few bytes) and picks the matching image.
4. **Backup.** The flash is read twice, both reads are compared and differences are settled by
   re-reading. The result is stored in `rescue-data/backup-<time>/`.
5. **Diagnosis.** Sector-by-sector comparison with the image. Pairing and user data are never compared or touched.
6. **Repair.** The tool shows the plan and asks you to type `REPAIR`. Then it erases and
   reprograms only the damaged sectors, reading back every 8-byte block. The header is written
   last, so an interrupted repair never leaves a half-working firmware.
7. **Restart.** You replug the dongle, and the tool checks that it comes back with its normal USB ID.

The bootloader sometimes hangs, especially right after an erase. The tool notices this and asks
you to unplug and replug the dongle, then continues where it stopped. If you interrupt the tool
(Ctrl+C, power loss), start the same command again: it finds `rescue-data/current.json` and resumes.

Critical steps (erase/write) always need a typed word. `-y` only answers harmless questions.

## Manual analysis

Every step of the guided rescue is also available as a separate command. Everything except `repair`
and `enter-bootloader` is read-only.

| Command | What it does |
|---|---|
| `detect` | list bootloaders/dongles, read the SPI opcode table and the flash header |
| `images --gg PATH` | list the firmware images found, with device, build, layout and whether the build is known |
| `ff-info FILE.ff` | list the sections of an image, with record checksums and device-specific areas |
| `info` | read the SPI engine registers (opcode table, mode, job, configuration, pin mux) |
| `peek ADDR [LEN]` | hexdump of RAM/registers |
| `read ADDR LEN [-o FILE]` | read any flash range |
| `backup -o DIR` | verified backup (two reads) |
| `identify --gg PATH` | which image belongs to this flash (live or `--dump FILE`) |
| `diagnose --backup DIR` | sector report, offline |
| `plan --backup DIR` | what `repair` would do, offline |
| `repair --backup DIR [--sector 0x0]` | guarded manual repair from a verified backup |
| `verify` | compare the live flash with the image |
| `build-fixed --dump FILE -o OUT` | hardware path: repaired copy of a programmer dump, for flashrom |

A typical manual session is in [docs/manual-analysis.md](docs/manual-analysis.md). Add `--trace`
to any device command to see every HID packet.

## Practice first: the simulator

The built-in simulator models the bootloader, including its hangs and NOR flash behaviour.
Use it to rehearse a rescue without risk:

```sh
avnera-rescue sim-create --gg PATH -o practice.bin            # flash with the known damage
avnera-rescue --simulate practice.bin --sim-hang-erase rescue --gg PATH
```

`--damage` picks other failure patterns (`random-sector`, `erased-sector`, `foreign`, ...).

## Safety rules (enforced in code)

* No write without a verified backup and an image whose build matches the flash.
* Only sectors found damaged are written, and only firmware sectors. Pairing/user data sectors
  are never erased or written.
* Before the first write, the tool checks that the connected dongle is the one the backup came from.
* Writes go only to a short whitelist of registers. The pin mux is never touched.
* At most 8 bytes per transfer (larger transfers crash the bootloader).
* Every programmed block is verified, and a final pass re-reads every repaired sector.
* No writes in firmware mode (except the explicitly experimental `enter-bootloader`).

## If USB does not work

See [docs/hardware-fallback.md](docs/hardware-fallback.md): reading and writing the flash chip
directly with a CH341A programmer and `flashrom`, using the same backup → compare → repair approach.

## Legal

* MIT license, see [LICENSE](LICENSE).
* **No firmware is included in this project**, and none ever will be. The tool reads the image from
  your own installation of the vendor software. The repository contains only SHA-256 hashes of
  known images, so that the tool can tell a known build from an unknown one.
* Encrypted vendor files are neither needed nor decrypted.
* The protocol was worked out from USB captures and by observing the bootloader. See
  [docs/protocol.md](docs/protocol.md).
* Do not publish your backups: they contain your dongle's pairing data.

---

## Kurzanleitung (Deutsch)

Der Dongle meldet sich nur noch als `170d:0100 Avnera AV6301`? Dann:

1. SteelSeries GG unter Windows installieren, falls noch nicht geschehen. Unter Linux die
   Windows-Partition einhängen.
2. Linux: udev-Regel installieren (`avnera-rescue udev-rules -o 60-avnera-dongle-rescue.rules`, siehe
   [docs/linux-setup.md](docs/linux-setup.md)), dann den Dongle neu einstecken.
3. `avnera-rescue detect` zeigt, ob der Kopf des Flash genullt ist (das bekannte Fehlerbild).
4. `avnera-rescue rescue --gg "<Pfad zu SteelSeries/GG>"` startet die geführte Reparatur:
   Sicherung (zwei Lesedurchgänge, ca. 40 Minuten), Diagnose, Plan, dann die Bestätigung mit
   `REPAIR`. Danach werden nur die beschädigten Sektoren neu geschrieben, die Kopplungsdaten bleiben erhalten.
5. Wenn das Tool darum bittet, den Dongle ab- und wieder anstecken. Das ist normal, denn der
   Bootloader hängt gelegentlich. Danach geht es an derselben Stelle weiter.
6. Zum Schluss neu einstecken. Der Dongle sollte sich wieder mit seiner normalen USB-ID melden.

Vorher üben: `avnera-rescue sim-create --gg <Pfad> -o uebung.bin`, dann
`avnera-rescue --simulate uebung.bin rescue --gg <Pfad>`.
