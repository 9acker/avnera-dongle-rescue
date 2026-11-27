# Windows (untested)

On Windows both the bootloader and the running dongle are ordinary HID devices. Feature reports
work without installing a driver. The tool uses the `hidapi` Python package for this:

```bat
py -m pip install hidapi
py -m pip install .
avnera-rescue detect
avnera-rescue rescue --gg "C:\Program Files\SteelSeries\GG"
```

**This path has not been tested yet.** If you try it, please report the output of `detect` and
`info` (see [devices.md](devices.md)). Close SteelSeries GG while the tool runs so that the two
programs do not talk to the dongle at the same time.

Things that may need adjusting:

* Windows may need the report length without or with the report id. The tool sends 64 bytes
  including the id `0xFF`.
* If several HID collections of the same dongle are listed, `--device PATH` (path from `detect`)
  selects one.
