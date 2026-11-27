# Manual analysis and repair

The guided `rescue` command chains the steps below. Running them yourself shows what happens
at each step and lets you stop anywhere. Everything up to `repair` is read-only.

```sh
# 1. Which devices are connected, and is the header zeroed?
avnera-rescue detect

# 2. Registers of the SPI engine (opcode table, configuration, pin mux)
avnera-rescue info

# 3. Which images are available, and which one belongs to this flash?
avnera-rescue images   --gg "/path/to/SteelSeries/GG"
avnera-rescue identify --gg "/path/to/SteelSeries/GG"
avnera-rescue ff-info  ".../firmware-arctis-7-2018-tx-v1.19.0.ff"

# 4. Look at a few bytes of the flash
avnera-rescue read 0x0 64            # header and start of the boot code
avnera-rescue read 0x28a0 0x60       # version record (address depends on the image)

# 5. Verified backup (two reads; resumable: just run it again after an interruption)
avnera-rescue backup -o my-backup --image ".../firmware-...ff"

# 6. Offline: diagnosis and plan
avnera-rescue diagnose --backup my-backup --image ".../firmware-...ff"
avnera-rescue plan     --backup my-backup --image ".../firmware-...ff"

# 7. Repair, optionally limited to single sectors (asks for REPAIR)
avnera-rescue repair --backup my-backup --image ".../firmware-...ff" [--sector 0x0]

# 8. Replug, then compare the live flash with the image
avnera-rescue verify --image ".../firmware-...ff"                  # in bootloader mode
avnera-rescue --experimental verify --image ".../firmware-...ff"   # in firmware mode (untested)
```

`repair` keeps its progress in `my-backup/repair-state.json`. Running it again continues
where it stopped. It refuses to run if the state file belongs to a different backup or image.

## Reading the diagnosis

```
Sector    Kind             Status        Detail
0x00000   firmware         damaged       35 bytes differ: 0x00000-0x00007, 0x000a0-...; only cleared bits (write without erase)
0x01000   firmware         ok
0x04000   device-specific  not compared  pairing/user data, kept as is
```

* **only cleared bits**: every difference is a 1 → 0 flip. This is the signature of the known
  failure (programming without erase). Repair: erase the sector and program it.
* **bits set that should be 0**: unusual. The plan still erases and programs the sector, but
  if this shows up in many sectors, the image is probably not the right build (verdict `WRONG-IMAGE`).
* **sector is erased (all FF)**: programming alone is enough, no erase.
* **device-specific**: never compared, never written.

## Useful options

* `--trace` prints every HID packet.
* `--slow 1.5` stretches all protocol delays if your bootloader hangs often.
* `--simulate FILE` runs any command against the simulator instead of hardware.

## Experimental: test the rescue on a working dongle

`avnera-rescue --experimental enter-bootloader --gg PATH` zeroes the header of a **working**
dongle (bits 1→0 only) and resets it, reproducing the known failure. `rescue` then repairs it.
This is untested and meant for developers who want to verify the rescue path. Make sure the
matching image is available before you try it.
