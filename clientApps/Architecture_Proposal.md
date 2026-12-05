# ADXL345 RP2040 Datalogger App — Architecture Proposal

## 1. Purpose

Build a desktop Python application that lets an operator find and connect to the RP2040/ADXL345 USB device, configure every setting the current firmware exposes, capture data, and save the raw samples and capture metadata to CSV.

The existing command-line logger in `Testing/adxl345_logger.py` is a useful protocol and CSV reference, but it currently exercises only `INFO`, `STATUS`, continuous `START`, and `STOP`. This application should also expose firmware configuration, triggered capture, sensor-event selection, and self-test through the UI.

## 2. What the current firmware supports

The source of truth is the running firmware protocol (version 1) implemented in `VibrationAnalysis.c`, with sensor behavior in `adxl345.c`. The firmware provides:

| Capability | UI behavior |
|---|---|
| Device discovery and identification | Scan USB serial ports, probe candidates with `INFO` and `STATUS`, show sensor ID, firmware version, port, and ready/fault state. |
| Live device status | Show capture state, sensor presence/fault, FIFO occupancy, total sample index, dropped samples, FIFO overruns, and active settings. |
| ODR configuration | Offer all 16 firmware ODR codes: 0.1, 0.2, 0.39, 0.78, 1.56, 3.13, 6.25, 12.5, 25, 50, 100, 200, 400, 800, 1600, and 3200 Hz. |
| Measurement range | Offer ±2 g, ±4 g, ±8 g, and ±16 g. |
| FIFO watermark | Offer values 1–31 samples. |
| Trigger setup | Configure a software peak threshold in raw counts (0 disables it), pre-trigger samples, and post-trigger samples. |
| ADXL345 event triggers | Enable any combination of activity, inactivity, free-fall, single-tap, and double-tap. The device uses firmware-fixed event thresholds; the UI must not imply these thresholds are adjustable. |
| Continuous capture | Start streaming immediately and stop on operator request. |
| Triggered capture | Arm the device; capture the configured pre-trigger history and post-trigger samples when the software threshold or selected sensor event fires. Show trigger reason and completion. |
| Sensor self-test | Run while idle at supported ODRs, then display the raw X/Y/Z stimulated-minus-baseline deltas. The firmware does not return a pass/fail verdict. |
| Loss and device events | Display and preserve sample-index gaps, data-loss flags, FIFO-overrun counts, trigger events, and capture completion. |
| Raw sample output | Write signed X/Y/Z counts and per-block/sample metadata to CSV. |

Configuration can only be changed while idle. The firmware rejects invalid values, unknown event-mask bits, and pre/post-trigger totals that are **8,192 samples or greater** (the ring capacity is 8,192 samples). The UI should validate these conditions before sending `CONFIG`, and still display any device-side rejection.

The self-test is supported by this firmware only at ODR codes `0x0A`–`0x0D` and `0x0F` (100–800 Hz or 3,200 Hz); disable the control for other ODRs and while capturing. Surface sensor errors instead of presenting a failed or missing result as a successful test.

## 3. Recommended implementation

Use Python 3 with **PySide6** for the desktop UI and **pyserial** for USB CDC. This keeps the application aligned with the existing Python logger and provides a responsive, maintainable Windows UI. Keep the first release focused on reliable setup, capture, and CSV output; live plotting and analysis can follow without changing the protocol/data layers.

```text
PySide6 main window
  ├─ Device discovery / connection controls
  ├─ Configuration and capture controls
  ├─ Status, event, and error presentation
  └─ Output path and capture summary
          │ UI-safe event queue
          ▼
Capture controller (state machine)
          │ owns all serial operations
          ▼
USB CDC transport + version-1 frame parser
          ├─ command/response matching
          ├─ sample and event frame dispatch
          └─ status polling
          │
          ▼
CSV writer (worker-owned; flush at sample-block boundaries)
```

### Responsibilities

- **Main window:** Render device state, settings, file selection, capture controls, status counters, and event messages. Enable/disable controls according to connection and capture state.
- **Device discovery:** Enumerate serial ports (for example via `serial.tools.list_ports`), display friendly port metadata, and probe candidate ports using the firmware protocol. Do not select a port solely by a COM number or USB VID/PID.
- **Protocol/transport:** Own the serial port, frame buffering/resynchronization, command sequence numbers, timeouts, response validation, and decoding. Keep the protocol implementation separate from Qt widgets.
- **Capture controller:** Enforce legal UI transitions and serialize commands. Suggested states: disconnected, connecting, idle, configuring, starting/armed, continuous, triggered, stopping/draining, self-test, and error.
- **CSV writer:** Create the selected output file before starting acquisition, write one row per sample, flush at block boundaries, and close only after the capture is drained or clearly marked incomplete.
- **UI event delivery:** Run serial reads and disk writes outside the GUI thread. Pass status, samples, events, and failures to the UI through a thread-safe queue or Qt signals; never update widgets from the worker thread.

## 4. Device discovery and connection

1. Enumerate serial ports on startup and on an explicit **Rescan** action; optionally refresh periodically while disconnected.
2. Show each candidate’s port name and available manufacturer/product/VID/PID metadata. Current firmware descriptors use development IDs `0xCAFE:0x4010`; these may change before distribution and are a hint, not the identity check.
3. Open likely candidates at 115200 baud (matching the existing Python tools; USB CDC does not use a physical UART baud rate).
4. Send `INFO`, validate its response, check the ADXL345 ID (`0xE5`), then send `STATUS`. Mark a candidate as this logger’s device only if the protocol and sensor checks succeed.
5. If several matching devices are found, ask the operator to choose; if none are found, show actionable port/connection errors and retain manual selection/rescan.
6. On connect, present the current configuration and counters from `STATUS`; do not silently overwrite the device configuration.

`INFO` currently returns firmware major/minor, ADXL345 device ID, interrupt GPIO, ring capacity, and maximum ODR. There is no unique device serial number in the current information response, so the app should identify a connection by its live port and probe result rather than promise persistent per-board identity.

## 5. UI proposal

### Device panel

- Connection state, selected COM port, port details, **Rescan**, and **Connect/Disconnect**.
- Sensor present/fault indication and firmware/protocol version.
- Current capture state and last communication/error message.

### Acquisition settings

- ODR selector with Hz labels and firmware code, plus a note that the configured rate is nominal.
- Range selector (±2/4/8/16 g).
- FIFO watermark (1–31).
- Trigger mode: **Continuous** or **Triggered**.
- Trigger options, enabled only for triggered mode:
  - Software threshold in raw counts; zero disables this trigger source.
  - Pre-trigger samples and post-trigger samples.
  - Event checkboxes: activity, inactivity, free-fall, single tap, double tap.
- Show calculated pre/post durations using the selected sample rate and validate that the combined counts are below 8,192. Explain that sensor event thresholds are firmware defaults.
- **Apply configuration** while idle. Report an explicit success or device rejection; refresh the displayed active values from `STATUS`.

### Output and capture panel

- CSV destination text field and **Browse** action; default to a timestamped filename.
- Avoid silent overwrite; ask before replacing an existing file. Create parent folders only with clear error reporting.
- **Start continuous**, **Arm trigger**, and **Stop** controls enabled according to state. Open the output file before issuing a start/arm command so a file error cannot leave acquisition running without a destination.
- During capture, show elapsed time, sample and block counts, latest sample values, sample-index gaps, loss flags, FIFO overruns, and current trigger state/reason.
- On completion, show the full output path and a summary of rows, gaps, firmware drops, overruns, and whether the file completed cleanly.
- Provide **Self-test** while idle at supported ODRs, display signed raw deltas per axis, and explicitly label the output as diagnostic data (not an automatic pass/fail).

## 6. Protocol and CSV data handling

### Protocol client

Implement the version-1 frame format exactly as documented by the firmware:

- Header: ASCII `ADXL`, version byte, frame type, little-endian payload length, and 32-bit sequence.
- Command frame type 1, response type 2, sample type 3, event type 4; maximum payload 128 bytes.
- Match responses to command sequence and command byte; validate status and payload lengths.
- Support commands `INFO (0x01)`, `STATUS (0x02)`, `CONFIG (0x03)`, `START (0x04)`, `ARM_TRIGGER (0x05)`, `STOP (0x06)`, and `SELF_TEST (0x07)`.
- Decode sample-block metadata (first sample index, device block timestamp, nominal rate in mHz, range, data format, count, flags) and signed little-endian XYZ values.
- Decode 10-byte event payloads, including sensor interrupt, trigger, capture-complete, and data-loss events.
- Treat timeouts, malformed frames, unexpected response contents, USB disconnects, and sensor faults as visible errors. Use the existing parser’s magic-marker resynchronization behavior.

The host must not use USB arrival time as the sample clock. Reconstruct nominal sample time from sample index and reported ODR, and preserve the firmware’s block timestamp as block-level metadata.

### CSV format

Reuse the established 13-column schema from `Testing/adxl345_logger.py` so existing analysis scripts remain compatible:

`sample_index, nominal_time_s, block_timestamp_us, sample_rate_hz, range_g, range_code, data_format, frame_sequence, block_sample_offset, block_flags, x_raw, y_raw, z_raw`

Store raw signed counts (do not claim they are calibrated g values). Preserve block timestamp, ODR, range, data format, frame sequence, and flags on every sample row as the current logger does. Keep sequence/index gaps and firmware loss indicators visible in the UI and capture summary; do not silently drop or interpolate missing samples.

Write the CSV header once, flush after each received sample block, and close cleanly after draining. If the device disconnects or output fails during a capture, stop further commands as appropriate, close the file, and report that the file is incomplete along with its path and error.

## 7. Capture workflows and state handling

### Continuous mode

1. Confirm connection and idle status; validate output path and configuration.
2. Apply pending configuration if changed.
3. Open the CSV, issue `START`, and process sample/event frames until the operator stops capture or an error occurs.
4. On **Stop**, send `STOP`, continue receiving and writing buffered samples, wait for the stop response and capture-complete event, then close the CSV and fetch final status/counters.

### Triggered mode

1. Require at least one trigger source: a nonzero software threshold or one or more sensor events.
2. Apply configuration, open the CSV, then issue `ARM_TRIGGER`.
3. Show armed state while the device maintains its pre-trigger history. On trigger, display source/reason and continue until the device emits capture-complete.
4. On manual stop while still armed, treat the capture as cancelled/partial: firmware stops an armed capture without emitting the normal capture-complete event. Close the CSV with an explicit incomplete/cancelled status rather than waiting indefinitely.
5. If manually stopped after triggering, drain the available triggered samples and report that the requested post-trigger duration may not have completed.

The controller should also reconcile asynchronous events and `STATUS` after a timeout or interrupted stop. A command acknowledgement alone is not proof that all sample frames have been drained.

## 8. Failure handling and reliability

- Make a single worker the exclusive owner of a serial connection; prevent concurrent command writers.
- Use bounded timeouts and sequence matching for every command. Allow for capture-complete events and sample frames interleaved with command responses.
- Disable configuration changes during capture, but keep **Stop** available during continuous, armed, and triggered operation.
- On device removal, mark the session incomplete, stop attempting ordinary commands on the closed port, close/flush the CSV, and retain counters already received.
- Show malformed data, sample-index gaps, firmware data-loss flags, FIFO overruns, and host-side write failures distinctly.
- Do not report a successful capture unless the applicable stop/completion path finished and the CSV closed successfully.
- Store the last used output directory and benign UI preferences locally; do not persist a COM port as a guaranteed device identity.

## 9. Delivery sequence

1. **Protocol core:** Extract/reuse the frame logic from the test logger; add typed decoding for all commands, status, samples, events, and self-test results. Add focused parser/decoder tests using captured or synthetic protocol frames.
2. **Basic UI and continuous CSV:** Port scan/probe, manual selection, output path, continuous start/stop/drain, and completion/error summary.
3. **Full configuration and triggered acquisition:** Add all ODR/range/watermark/event/threshold/pre/post controls, validation, trigger state display, and early-stop behavior.
4. **Status and self-test polish:** Live/final counters, device events, self-test gating/results, user-facing diagnostics, and packaging/run instructions.
5. **Hardware validation:** Verify discovery, configuration readback, capture and clean stop, triggered pre/post history, all event selections that can be safely stimulated, self-test result reporting, disconnect handling, and CSV compatibility on the physical board.

## 10. Known constraints and follow-up checks

- Current USB VID/PID values are development identifiers and must be replaced with assigned identifiers before broad distribution.
- Event thresholds are fixed in firmware; exposing those numeric thresholds requires a firmware protocol/configuration extension.
- The app can show raw self-test deltas but cannot declare compliance without datasheet limits and validated conditions for the selected range, supply, and ODR.
- `STATUS` contains counters/configuration but does not expose a unique device serial number or explicit axis mapping. Preserve chip-axis order and do not silently apply the board’s `-x,-y,-z` Klipper mapping.
- The firmware’s sample timestamp is captured at FIFO service/watermark, not per sample; CSV nominal times are reconstructed from sample index and ODR.
- Confirm actual firmware behavior on hardware before treating maximum-rate data quality, event timing, or USB loss counters as validated.

## References in this project

- Firmware protocol and user-facing behavior: `README.md`
- Protocol implementation and capture state machine: `VibrationAnalysis.c`
- ADXL345 configuration and register operations: `adxl345.c`, `adxl345.h`
- Existing CSV schema and host protocol example: `Testing/adxl345_logger.py`
- Existing sample CSV and analysis workflow: `Testing/vibration.csv`, `Testing/analyze_adxl345.py`
