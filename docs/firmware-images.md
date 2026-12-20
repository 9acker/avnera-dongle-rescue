# Firmware images

The tool needs the plain-text `.ff` image of your dongle's firmware. This project does not
distribute it. It comes with the vendor software (SteelSeries GG), which you install yourself.

## Where to find them

Windows, default installation:

```
C:\Program Files\SteelSeries\GG\apps\engine\firmware\<product id>\*.ff
```

| product id folder | image |
|---|---|
| `272110253` | `firmware-arctis-7-2018-tx-v*.ff` (Arctis 7 2018, `1038:12ad`) |
| `272110176` | `firmware-arctis7dongle-*.ff` (Arctis 7 2017, `1038:1260`) |
| `272110259` | `firmware-arctis-1w-tx-v*.ff` (Arctis 1 Wireless) |
| `272110288` | `firmware-cyberpunk-arctis-1w-tx-v*.ff` |
| `272110262` | `firmware-arctis-1x-tx-v*.ff` (Arctis 1 Wireless Xbox) |
| `272110290` | Arctis 1 Wireless Xbox Cyberpunk |
| `272110293` | `firmware-arctis-7p-tx-v*.ff` |
| `272110295` | `firmware-arctis-7x-tx-v*.ff` |

You can pass any of these to `--gg`: the GG folder, `apps\engine\firmware`, one product folder,
or a single `.ff` file. `--image FILE.ff` uses exactly one file.

On Linux with a mounted Windows partition the tool also searches
`/run/media/*/*/Program Files/SteelSeries/GG` and similar paths. `--no-default-paths` turns that off.

## Matching build

The image must be the **same build** as the firmware on your dongle. The tool checks this by
comparing the version record in the flash with the image. If GG has updated its image in the
meantime, the tool refuses and tells you which build it found on the dongle. Changing the
firmware version is deliberately not supported.

`avnera-rescue images` marks builds whose SHA-256 is listed in the tool as "known build".
Unknown builds are still used, but you should report them.

## Logitech G933

Not from GG. The images are embedded as `.ff` text in `G933Update_v27.exe`, which comes with
Logitech Gaming Software 9.04.49. This tool does not use them. Run that updater instead. For the source, hashes and an
extraction snippet, see [logitech-g933.md](logitech-g933.md#firmware-source).
