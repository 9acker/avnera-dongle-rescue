# Devices

## How the device list was built

* The vendor software's own device database has a table of transmitters that it updates through
  the Avnera bootloader. It lists `1038:1260` (Arctis 7), `1038:12ad` (Arctis 7 2018),
  `1038:12b3` (Arctis 1 Wireless) and `1038:1290` (Arctis Pro Wireless, updated as `1038:1294`).
  The bootloader itself appears there as `170d:0100` ("avnera_tx") and `170d:0101` ("avnera_rx").
* The vendor software ships plain-text `.ff` images for these transmitters and for the later
  Arctis 1 Wireless (Xbox), 7P and 7X dongles, all in the same Avnera format. Receiver (headset)
  firmware is shipped as encrypted `.ef` files and is out of scope.
* For each image the tool reads the USB device descriptors (which product it belongs to), the
  version record and the section layout. Nothing else from the images is used.

## Layout families

| family | devices | firmware | device data | header |
|---|---|---|---|---|
| m1 / HDT675 | Arctis 7 (2017, 2018), Arctis 1 Wireless (+ Cyberpunk) | `0x0000–0x3FFF` | `0x4000–0x4FFF` macConfig, `0x5000–` userData | `7b 36 4e 65 0a bc 16 d3` |
| FalconX / HDT602 | Arctis 1 Wireless Xbox (+ Cyberpunk), 7P, 7X | `0x0000–0x2FFF` | `0x3000–` macConfig | varies per product |
| m2 | Arctis Pro Wireless base station | `0x0000–0x3Fxx` | `0x10000–` macConfig | `7b 3a 4a 46 09 bc 16 d3` |
| Logitech G933 | G933, G933 Artemis Spectrum Snow | `0x0000–0xFFFF` | `0x10000–0x10011` macConfig | `7b 3a 4a 5a 0a bc 16 d3` |

The tool never hard-codes these addresses. It reads them from the image you provide, so a
different layout is handled correctly as long as the device data sections carry their usual names.

## Support levels

* **verified**: the full rescue was done on real hardware and the dongle works again.
* **experimental**: should work for the reasons above. The tool asks for an extra confirmation.
* **unsupported**: known, but not handled.

Open questions for the experimental devices:

* Does the dongle's bootloader enumerate as `170d:0100`? (Expected for the m1 family; unknown for FalconX.)
* Is the flash a SPI NOR chip with 4 KB sectors and the same opcode table? The tool checks the
  opcode table before every erase and stops on anything unexpected.

## Other vendors: Logitech G933

The Logitech G933 dongle (`046d:0a5b`) uses the same chip, bootloader and image format, and fails
in a similar way. This tool is not needed for it: Logitech's G933 updater recognises a dongle in
the Avnera bootloader and reflashes it. It also runs on Linux under Proton. Procedure, image
source, flash layout and a manual fallback: [logitech-g933.md](logitech-g933.md).

Unlike SteelSeries, Logitech ships the headset firmware as plain `.ff` text inside the same
updater. The official updater flashes the headset through its bootloader `170d:0101`.

## Reporting a result

Open an issue with the "Device report" template and include:

* the output of `avnera-rescue detect` and `avnera-rescue info`
* `diagnosis.txt` from the work folder
* whether the dongle worked afterwards

Do **not** attach backups or dumps: they contain your pairing data.

## Adding a device

Add an entry to `DEVICES` in `avnera_rescue/devices.py` (USB IDs from the image:
`avnera-rescue images`), add the image hash to `KNOWN_IMAGES`, and regenerate
`packaging/60-avnera-dongle-rescue.rules` with `avnera-rescue udev-rules -o ...`.
