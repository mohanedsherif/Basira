# Omi Glass firmware (stock, XIAO ESP32-S3 Sense)

Unmodified copy of Omi's
[omiGlass firmware](https://github.com/BasedHardware/omi/tree/29b3c322998ccc9e9b65114003a87f3509353348/omiGlass/firmware)
by Based Hardware (MIT, see [licenses/OMI-MIT.txt](../../licenses/OMI-MIT.txt)),
taken at upstream commit `29b3c32`. Prebuilt release binaries were left out;
the upstream readme is kept as [UPSTREAM_README.md](UPSTREAM_README.md).

Use this firmware when Basira talks to the glasses over **Bluetooth** with the
Omi protocol (`Config.OMI_ENABLED = True`, code in `src/basira/omi/`). For the
WiFi setup (MJPEG camera + mic stream) use [basira_glass](../basira_glass/)
instead.

## Flash

```bash
cd hardware/omi_glass
pio run -t upload
```

If the device is paired with the Omi phone app, unpair it first. BLE allows
only one central device at a time. Then test it from the Pi with
`python -m basira.omi.scan --photo --audio 5`.

Keep this folder identical to upstream so Basira stays compatible with stock
Omi devices. Basira-specific firmware changes belong in `basira_glass/`.
