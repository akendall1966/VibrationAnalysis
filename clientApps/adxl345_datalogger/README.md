# ADXL345 RP2040 Datalogger

Initial Windows desktop client for the project's RP2040/ADXL345 USB CDC firmware.
The app supports port discovery and protocol probing, firmware configuration,
continuous and triggered capture, raw CSV logging, status/event reporting, and
the firmware's raw self-test result.

## Run from PowerShell

From the project root:

```powershell
py -m pip install -r .\clientApps\adxl345_datalogger\requirements.txt
Set-Location .\clientApps
py -m adxl345_datalogger.app
```

The first scan automatically probes a single port with the firmware's current
development USB ID (`CAFE:4010`). If the board uses different identifiers or is
not detected automatically, choose its serial port and select **Connect**.
Other serial ports are not probed automatically.

Select an output CSV path, apply settings while the device is idle, then start a
continuous capture or arm a trigger. The app will ask before replacing a file.
Triggered captures require a nonzero software threshold, at least one selected
ADXL345 event, or both. The event thresholds themselves are fixed in the current
firmware.

The CSV uses the same 13-column schema as
`Testing\adxl345_logger.py`. Axis values are raw signed counts, not calibrated g.
`nominal_time_s` is reconstructed from sample index and nominal ODR; the recorded
device timestamp is at block/FIFO service time, not an individual sample time.

The self-test displays the firmware's signed stimulated-minus-baseline deltas.
It does not evaluate a pass/fail limit. The current firmware permits it at
100–800 Hz and 3,200 Hz while idle.

## Tests

Run the protocol and CSV unit tests without hardware:

```powershell
Set-Location .\clientApps
py -m unittest discover -s .\adxl345_datalogger\tests -v
```

## First-test notes

- The firmware must be running and expose USB CDC; the app communicates using
  protocol version 1 (not a line-oriented terminal).
- Configuration cannot be changed while the device is capturing.
- A triggered capture stopped before a trigger is reported as cancelled/incomplete.
- Sample gaps, firmware loss flags, FIFO overruns, sensor errors, communication
  failures, and output errors are shown rather than silently treated as success.
- Physical validation is still required for port enumeration, trigger timing,
  self-test interpretation, and high-rate capture quality.
