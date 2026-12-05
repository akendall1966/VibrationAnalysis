# Affordable Vibration Analysis Toolkit

This project is a suite of tools for vibration measurement and analysis using
readily available, low-cost hardware. It targets the BIGTREETECH (BTT) ADXL345
V2 board, using custom firmware for its RP2040 to stream accelerometer data to
a computer, plus Python client applications to capture and analyze that data.

The workflow is designed to be approachable: configure and capture a
measurement, save it as CSV, then inspect its waveform and frequency spectrum
and export plots. The firmware and applications are intended for experimentation
and evaluation; validate measurements against a known source and suitable
instrumentation before relying on them for critical work.

## Project map

| Component | Purpose |
|---|---|
| RP2040 firmware | Reads the ADXL345 FIFO and streams timestamped blocks of raw XYZ samples over USB CDC. Supports continuous and triggered capture, sensor events, status, and self-test. |
| Desktop datalogger | Configures the device, discovers or selects its serial port, starts/stops capture, and writes samples and metadata to CSV. |
| Desktop analysis app | Loads capture CSVs, reports data-quality issues, calculates FFT spectra and peak/harmonic summaries, plots waveforms, and exports PNG images. |
| Command-line tools | Provides Python CSV logging and spectrum analysis for scripts and terminal workflows. |

## Typical workflow

1. Build and flash the firmware to the BTT ADXL345 V2 board.
2. Install and launch the [desktop datalogger](clientApps/adxl345_datalogger/README.md),
   configure acquisition, and save a capture as CSV.
3. Open that CSV in the [desktop analysis app](clientApps/adxl345_analysis/README.md),
   choose the time interval and axes, analyze the vibration signature, and
   export plots as PNG.

The firmware, CSV format, and host tools are described below. The UI apps can
also be used independently with existing compatible captures.

## Hardware and firmware

The custom firmware replaces Klipper on the BTT ADXL345 V2 board with a USB CDC
sensor device. It uses hardware SPI1, the ADXL345 FIFO, and a binary USB
protocol. The default configuration is 3,200 samples/s, ±16 g, full-resolution
format, and a 16-sample FIFO watermark.

The firmware reports raw signed axis counts. It does not convert values to g
or perform FFTs; the capture app preserves configuration metadata, and analysis
is performed offline.

### Hardware

| Function | GPIO |
|---|---:|
| ADXL345 MISO / SPI1 RX | 8 |
| ADXL345 CS | 9 |
| ADXL345 SCLK / SPI1 SCK | 10 |
| ADXL345 MOSI / SPI1 TX | 11 |
| ADXL345 INT1 | 4 |

The BTT V2 sample config also lists INT2 on GPIO3. The implementation uses INT1/GPIO4 and polls the FIFO every 6 ms as a fallback if the interrupt is absent. SPI runs at 4 MHz, within the ADXL345's recommended 2–5 MHz range for its two highest output data rates.

The event-detection thresholds are conservative defaults in `adxl345.c`; tune them for the mounting and application. A software trigger threshold is configured in raw sensor counts and detects deviations from a slowly tracking per-axis baseline.

After measurement starts, the firmware waits for the selected ODR's sensor wake-up time and clears the FIFO before accepting samples. This prevents startup transients from entering captures.

### Build

Requirements:

- Raspberry Pi Pico SDK (including its TinyUSB submodule)
- CMake
- ARM GNU embedded toolchain

For example, after installing the SDK and tools, set `PICO_SDK_PATH` and build from PowerShell in this project folder:

```powershell
$env:PICO_SDK_PATH = "C:\path\to\pico-sdk"
cmake -S . -B build -DPICO_BOARD=pico
cmake --build build
```

The UF2 image is generated under `build` when `picotool` is installed and available on `PATH`. Preserve the original Klipper firmware and confirm the board's bootloader/recovery method before flashing. The project currently uses development USB IDs (`0xCAFE:0x4010`); replace them with assigned VID/PID values before distributing firmware.

### Firmware capture capabilities

1. Send `CONFIG` while idle to select ODR, range, watermark, ADXL345 event mask, software trigger threshold, and pre/post-trigger sample counts.
2. Send `START` for continuous streaming or `ARM_TRIGGER` for triggered capture.
3. Send `STOP` to stop acquisition and flush already-buffered samples.
4. Use `STATUS` to inspect sensor state, FIFO occupancy, sample count, drop count and FIFO overrun count.

Triggered mode supports an optional software peak threshold and ADXL345 activity, inactivity, free-fall, single-tap and double-tap interrupts. The ADXL345 event thresholds are fixed defaults in this firmware; only event selection is configurable. The 8,192-sample RP2040 ring buffer limits the combined configured pre- and post-trigger capture to fewer than 8,192 samples.

`SELF_TEST` is available only while idle and at 100–800 Hz or 3,200 Hz. It returns the raw X/Y/Z stimulated-minus-baseline deltas; the host should compare them to the datasheet limits for the actual supply, range and operating conditions. It does not report a pass/fail verdict.

## Host tools and applications

### Command-line logger and analyzer

`../Testing/adxl345_logger.py` is a command-line host logger. It uses `pyserial`, starts continuous acquisition with the device's current configuration, writes one CSV row per XYZ sample, and stops/drains buffered data on Ctrl+C or after an optional duration. The default output is a timestamped CSV in the current directory.

```powershell
py -m pip install pyserial
py ..\Testing\adxl345_logger.py COM9 --output vibration.csv --duration 30
```

Omit `--duration` to keep logging until Ctrl+C. CSV values are raw signed sensor counts. `nominal_time_s` is reconstructed from the sample index and nominal ODR; `block_timestamp_us` is the device's FIFO-service timestamp, not an individual timestamp for each sample.

Analyze the CSV with `../Testing/analyze_adxl345.py`. It checks sample indices and firmware loss flags, writes an amplitude spectrum CSV, and reports the strongest peaks on each axis plus bins around 75 Hz and its harmonics:

```powershell
py -m pip install numpy
py ..\Testing\analyze_adxl345.py vibration.csv --start-sec 2 --end-sec 12
```

The default 3,200 Hz ODR has a 1,600 Hz Nyquist frequency; a 10-second analysis interval gives approximately 0.1 Hz FFT-bin spacing. The spectrum is in raw counts. Remove startup/transient portions with the time options and use a known vibration source to validate frequency and amplitude before relying on measurements.

### Desktop datalogger app

A Windows desktop UI is available in `clientApps/adxl345_datalogger/`. It uses
the same USB CDC protocol and CSV schema as the command-line logger, and exposes
the firmware capabilities through the UI:

- Scan serial ports and automatically probe one device using the current
  development USB ID (`CAFE:4010`). If the board has different USB IDs or more
  than one candidate is present, select a port manually; other serial ports
  are not probed automatically.
- Configure all firmware ODRs (0.1–3,200 Hz), measurement range (±2/4/8/16 g),
  FIFO watermark, software trigger threshold, pre/post-trigger sample counts,
  and ADXL345 event trigger sources.
- Start continuous capture or arm a triggered capture; stop and drain buffered
  samples to a chosen CSV file.
- View live device/capture state, sample counters, data-loss indicators,
  FIFO-overrun counts, trigger/device events, and self-test deltas.

The app preserves raw signed XYZ counts and writes the established 13-column
CSV format so files can be analyzed with `Testing/analyze_adxl345.py`. It asks
before replacing an existing file. Sensor-event thresholds are fixed in the
current firmware. Self-test is available while idle at 100–800 Hz or 3,200 Hz
and displays raw deltas without assigning a pass/fail result.

#### Install and launch

From the project root in PowerShell:

```powershell
py -m pip install -r .\clientApps\adxl345_datalogger\requirements.txt
Set-Location .\clientApps
py -m adxl345_datalogger.app
```

For setup details and first-test limitations, see
[`clientApps/adxl345_datalogger/README.md`](clientApps/adxl345_datalogger/README.md).
The design and feature mapping are documented in
[`clientApps/Architecture_Proposal.md`](clientApps/Architecture_Proposal.md).

Run the app's protocol and CSV tests without hardware:

```powershell
Set-Location .\clientApps
py -m unittest discover -s .\adxl345_datalogger\tests -v
```

Physical validation is still required for device enumeration, trigger timing,
self-test interpretation, and high-rate capture quality.

### Desktop vibration analysis app

The offline CSV analysis UI is available in `clientApps/adxl345_analysis/`. It
loads datalogger captures, checks their schema and sample quality, and provides
Hann-window FFT amplitude spectra, waveform plots, peak and harmonic summaries,
and PNG export. Results use raw counts; the app does not apply calibration or
convert values to g. Sample-index gaps and firmware loss flags remain visible,
and a gap warning must be explicitly acknowledged before analysis proceeds.

Install and launch from the project root in PowerShell:

```powershell
py -m pip install -r .\clientApps\adxl345_analysis\requirements.txt
Set-Location .\clientApps\adxl345_analysis
py -m adxl345_analysis.app
```

Select an interval and axes, set frequency and harmonic options, then choose
**Analyze**. Export the visible plot or both waveform and spectrum plots as PNG.
For the detailed feature and numerical behavior proposal, see
[`clientApps/Analysis_App_Proposal.md`](clientApps/Analysis_App_Proposal.md);
launch and test instructions are in
[`clientApps/adxl345_analysis/README.md`](clientApps/adxl345_analysis/README.md).

Run the analysis app tests from `clientApps\adxl345_analysis`:

```powershell
py -m unittest discover -s .\tests -v
```

## Firmware USB protocol reference

All integer fields are little-endian. There is no text console on the CDC interface.

### Frame

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | ASCII `ADXL` |
| 4 | 1 | Protocol version (`1`) |
| 5 | 1 | Type: command `1`, response `2`, samples `3`, event `4` |
| 6 | 2 | Payload length |
| 8 | 4 | Frame sequence |
| 12 | variable | Payload |

Payloads are limited to 128 bytes. A response echoes the command's sequence number. Device sample/event frames use a monotonically increasing device sequence number.

### Host commands

Each command payload starts with one command byte:

| Code | Command | Payload after command |
|---:|---|---|
| `0x01` | `INFO` | None |
| `0x02` | `STATUS` | None |
| `0x03` | `CONFIG` | ODR code (u8), range code (u8), watermark (u8), event mask (u8), software trigger threshold (u16), pre-trigger samples (u16), post-trigger samples (u32) |
| `0x04` | `START` | None |
| `0x05` | `ARM_TRIGGER` | None |
| `0x06` | `STOP` | None |
| `0x07` | `SELF_TEST` | None |

`CONFIG` has a 12-byte body after the command byte. ODR codes are the ADXL345 `BW_RATE` rate codes (`0x0A` = 100 Hz, `0x0D` = 800 Hz, `0x0E` = 1,600 Hz, `0x0F` = 3,200 Hz). Range codes `0` through `3` select ±2 g through ±16 g. The event mask uses ADXL345 interrupt-source bits: single tap `0x40`, double tap `0x20`, activity `0x10`, inactivity `0x08`, and free-fall `0x04`. A software threshold of zero disables the software trigger.

Responses have command byte, status byte, then response-specific data. Status codes are `0` success, `1` unknown command, `2` invalid length, `3` invalid state, `4` invalid configuration, and `5` sensor error.

`INFO` returns firmware major/minor, ADXL345 device ID, interrupt GPIO, ring capacity, and maximum ODR in millihertz. `STATUS` returns device ID, capture state, sensor-present/fault flags, selected ODR/range/watermark/event mask, FIFO occupancy, total sample index, dropped-sample count, FIFO-overrun count, software threshold, and pre/post-trigger counts.

### Sample frames

Sample payload metadata occupies the first 20 bytes:

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | Index of the first sample in this block |
| 4 | 8 | Device timestamp in microseconds, captured at FIFO service/watermark |
| 12 | 4 | Nominal sample rate in millihertz |
| 16 | 1 | Range code |
| 17 | 1 | ADXL345 `DATA_FORMAT` value |
| 18 | 1 | Number of samples in the block |
| 19 | 1 | Flags: data loss `0x01`, triggered capture `0x02` |
| 20 | 6 × N | N signed 16-bit samples, X then Y then Z |

The timestamp anchors the block service/watermark time; it is not an individual sensor timestamp for every sample. Reconstruct sample intervals using the reported nominal rate. Sequence gaps, the data-loss flag, and status counters indicate incomplete data.

### Event frames

Event payload is 10 bytes: event code (u8), reason (u8), sample index (u32), and detail (u32). Event codes are sensor interrupt `1`, trigger `2`, capture complete `3`, and data loss `4`. Trigger reasons are software threshold `1` and ADXL345 event `2`.

