# Hardware fallback: SPI programmer

If the bootloader cannot be reached over USB, the flash chip can be read and written directly.
This needs a soldering iron, or at least fine probes, and a 3.3 V SPI programmer (e.g. CH341A with
3.3 V data lines) with `flashrom`.

## Verified dongle (Arctis 7 2018): pinout

The flash is an 8-pin SPI NOR chip (marking `L10L / 012AG`, 128 KB, 4 KB sectors).
Pin 1 is marked by a dot.

| chip pin | signal | test point |
|---|---|---|
| 1 | CS# | TP23 |
| 2 | SO / MISO | TP32 |
| 3 | WP# | TP5 (probably) |
| 4 | GND | – |
| 5 | SI / MOSI | TP31 |
| 6 | SCK | pad next to TP32 |
| 7 | HOLD# | not found |
| 8 | VCC 3.3 V | pad below TP23 |

Other dongles have other boards. Find the 8-pin chip next to the Avnera chip.

## Procedure

Do not connect the dongle to USB while the programmer is attached.

```sh
flashrom -p ch341a_spi                         # detect the chip, note type and size
flashrom -p ch341a_spi -r read1.bin
flashrom -p ch341a_spi -r read2.bin
cmp read1.bin read2.bin                        # must be identical

# diagnosis and plan work on any dump that starts at address 0
avnera-rescue diagnose --dump read1.bin --image firmware.ff
```

`build-fixed` writes a repaired copy of the dump. Only the damaged firmware sectors get the
image bytes; everything else, including the device data, stays as read:

```sh
avnera-rescue build-fixed --dump read1.bin --image firmware.ff -o fixed.bin
flashrom -p ch341a_spi -w fixed.bin            # flashrom erases only what is needed and verifies
flashrom -p ch341a_spi -v fixed.bin
```

If the programmer cannot read the chip in-circuit (the Avnera chip is powered through VCC and may
interfere), desolder the chip and program it in a socket adapter.

## Re-pairing

If the headset no longer connects afterwards: hold the pairing button on the dongle until its LED
blinks fast, then hold the power button of the switched-off headset for about 6 seconds.
