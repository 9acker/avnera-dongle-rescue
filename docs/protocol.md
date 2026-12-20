# Avnera vendor HID protocol (as used by this tool)

These notes describe what was observed on an AV6301-based dongle. They come from USB captures,
from a logic analyser on the SPI bus and from experiments with the bootloader. The ROM bootloader
(`170d:0100`) and the running firmware (vendor HID interface, number 5 on the verified dongle)
speak the same protocol.

## Transport

* HID **feature report, id `0xFF`, always 64 bytes**, in both directions (SET_REPORT / GET_REPORT).
* Message layout, padded with zeros:

  ```
  ff <outer> 00 <dest> 04 00 00 <inner ...>
  dest  = ff  command
          fd  read request (the answer is fetched with GET_FEATURE)
  inner = [length incl. this byte] [op] [addr lo] [addr hi] [data ...]
  outer = 0a for short messages, 18 for the 15-byte configuration write
  ```

* `ff 05 00 05` (outside this layout) resets the device. With a valid flash header it boots the firmware again.

## Operations

| op | meaning |
|----|---------|
| `00` | write bytes to RAM or a register |
| `81` | read up to 8 bytes; answer `ff 13 05 fe 00 04 00 0c 81 <addr lo> <addr hi> <data…>`, data from byte 11 |
| `84` | SPI engine: flash → RAM (inner is only `02 84`) |
| `03` | SPI engine: RAM → flash, using the opcode in `C425` (inner `02 03`) |
| `01`, `83` | reset the bootloader's command state (harmless, not used) |

## Registers

| address | size | meaning |
|---------|------|---------|
| `C422` | 6 | SPI opcode table: WREN, RDSR, READ, PP, ERASE, WRSR. Bootloader `06 05 03 02 d8 01`, firmware `06 05 03 02 20 01` |
| `C425` | 1 | the opcode that op `03` sends (normally `02` PAGE PROGRAM) |
| `C42D` | 1 | engine mode: `01` SPI, `02` I²C |
| `C42E` | 8 | job: flash address (32 bit LE), RAM address (16 bit LE), length (16 bit LE) |
| `C436` | 15 | memory configuration: `[4 header bytes][size 32 bit LE][address bytes][page size][0…]` |
| `C060` | – | RAM buffer used for transfers |
| `F0E2` | 1 | pin mux (factory value `05`). **Never written by this tool.** |

SPI configuration used by the tool in bootloader mode: `00 00 00 00 | 00 00 01 00 | 03 | pp | 00…`
(64 KB, 3 address bytes, page size `pp`).

## Recipes

**Read 8 bytes:** write a canary pattern to `C060`, `C42D = 01`, `C42E = addr, C060, 8`, op `84`,
wait about 0.15 s, then read `C060` with op `81`. If the canary comes back unchanged, no transfer happened.

**Program 8 bytes:** `C425 = 02`, configuration page size `0x20`, data to `C060`, `C42D = 01`,
`C42E = addr, C060, 8`, op `03`, then read back. With page size 0 the engine sends WREN + PP without
data, endlessly, and the bootloader hangs.

**Erase a 4 KB sector:** `C425 = 20` (SECTOR ERASE), configuration page size 0,
`C42E = addr, C060, **0**`, op `03`. On the bus this gives `06`, `20 aa aa aa`, then status polling.
With a length > 0 the engine appends data bytes and the flash ignores the command. Afterwards set
`C425 = 02` again: **the value survives soft resets.**

## Pitfalls

* Transfers or RAM reads of **more than 8 bytes** make later commands hang; more than 32 bytes
  reset the bootloader immediately.
* Commands sent too quickly also hang it. The tool uses the delays in `protocol.Timing`
  (`--slow 1.5` multiplies them).
* A hung bootloader never recovers by itself: the dongle has to be replugged. Every write
  operation in the tool is therefore idempotent and resumable.
* After an erase the bootloader often hangs.

## Timing and transfer size

Measured on a Logitech G933 dongle (AV6301, MX25L1006E) in December 2026. Other dongles may
behave differently, which is why the tool's defaults stay conservative.

* The delays are what matter. With **no** pause between packets, about a third of the reads came
  back wrong. With **1 ms** between packets and 5–10 ms after the `84` trigger, every read was
  correct. That is roughly 10–30 times faster than `protocol.Timing`. Reading every block twice
  and comparing catches the rare bad transfer.
* On that dongle, 16-byte transfers (fetched with two 8-byte `81` reads) and **32-byte page
  programs** (four 8-byte RAM writes, page size `0x20`, length 32) worked reliably. That
  contradicts the 8-byte limit in *Pitfalls*, which was observed on the Arctis 7 (2018) dongle.
* Measured: 64 KB read in about 1.2 minutes, and 64 KB programmed and verified page by page in
  about 10 minutes (5 ms between packets, 30 ms after the trigger).

## Reading the flash ID

The engine always sends the READ opcode from `C424`, followed by three address bytes. To identify
the chip, set `C424` to `90` (manufacturer/device ID, which takes three dummy address bytes) or to
`9F` (JEDEC ID), run a normal 8-byte read, then **set `C424` back to `03`**. Like `C425`, this
value survives soft resets. On the G933 dongle the result was `c2 10 …` / `c2 20 11`, which is a
Macronix MX25L1006E. For a chip larger than 64 KB, use the size `00 00 02 00` (128 KB) in the
configuration, otherwise addresses at or above `0x10000` fail.

## Boot sequence (observed on the SPI bus)

At power-up the ROM briefly probes I²C on the same pins, then sends RDSR (`05`) and
READ `03 000000` and reads the 8-byte header. It derives the memory configuration from the header
(bytes 0, 1, 3, 4 end up in `C436`). An all-zero header leaves the chip in the USB bootloader.

## Image format (`.ff`)

A text file with one byte per line: `XX // 0xADDR [IMAGE: name (source)]`. A line with `IMAGE:`
starts a section. Every section except the first starts with a record header
`[id][len lo][len hi][~(id + len lo + len hi)]`. Sections named `macConfig` and `userDataConfig`
hold device-specific data (pairing, settings). Their default content in the image is placeholder
data and must never overwrite the dongle's own data.
