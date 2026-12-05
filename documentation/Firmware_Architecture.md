# BTT ADXL345 V2 Vibration Sensor Firmware Architecture

## Purpose and requirements

Replace the Klipper firmware on the BIGTREETECH ADXL345 V2 board with custom RP2040 firmware that presents the accelerometer to a Windows 11 logger over USB. Support both continuous acquisition and triggered captures. Send raw acceleration samples so the logger can perform scaling and analysis offline.

Initial target: capture vibration around a 75 Hz fundamental and its harmonics or resonances to at least 600 Hz.

## Recommended design

Use the Raspberry Pi Pico SDK in C/C++ with TinyUSB configured as a USB CDC ACM device (virtual COM port). Keep the first implementation bare-metal with a cooperative main loop; the sample rate and data volume do not require an RTOS or the second RP2040 core. Use a framed binary protocol for commands and sample blocks.

```text
Windows logger
      |
USB CDC ACM (TinyUSB)
      |
Command parser / capture manager / SRAM ring buffer
      |
ADXL345 driver (hardware SPI1, FIFO, interrupt handling)
      |
GPIO8/9/10/11: MISO/CS/SCLK/MOSI
GPIO4 or GPIO3: INT1 or INT2 (confirm board wiring)
```

### Sampling configuration

- Start with an output data rate (ODR) of **3,200 samples/s**. The ADXL345 datasheet specifies bandwidth as ODR/2, giving a nominal **1,600 Hz −3 dB bandwidth** and margin above the initial 600 Hz measurement target.
- The ADXL345 tops out at 3,200 samples/s. Its response is not flat up to the bandwidth limit, so validate the frequency and amplitude range of interest on the mounted board.
- Configure the ADXL345’s 32-sample stream FIFO with a **16-sample watermark**. At 3,200 samples/s this requests a FIFO drain about every 5 ms, rather than generating an interrupt for every sample.
- The ADXL345 FIFO alone provides only about 10 ms of samples at 3,200 samples/s. Use an RP2040 SRAM ring buffer for longer pre-trigger history.
- Make the measurement range configurable: ±2 g, ±4 g, ±8 g or ±16 g. Select the initial range based on expected vibration amplitude; report the selected range and format with each capture.
- Preserve the sensor’s raw output values. Scaling to g, offset correction, filtering, FFTs and logging can be performed by the PC application.

At 1,600 and 3,200 Hz, ADXL345 output formatting differs from lower ODRs. In some high-rate modes, the least-significant output bit is always zero; the bit position and interpretation also depend on range and format. The firmware should report the rate, range and data format and the logger must decode accordingly. Raw output cannot recover precision lost inside the sensor.

### Board pin mapping

BTT’s V2 sample config identifies the hardware SPI bus as `spi1_gpio8_gpio11_gpio10`:

| Signal | RP2040 GPIO |
|---|---:|
| MISO / SPI1 RX | 8 |
| ADXL345 CS | 9 |
| SCLK / SPI1 SCK | 10 |
| MOSI / SPI1 TX | 11 |

Use hardware SPI, not software SPI. Configure the ADXL345 for four-wire SPI and run SCLK between **2 MHz and 5 MHz**: the datasheet recommends at least 2 MHz for 1,600/3,200 Hz operation and specifies 5 MHz as the maximum.

BTT’s V2 sample config also indicates INT1 is connected to GPIO4 and INT2 to GPIO3. Confirm the wiring against the board or its manual before depending on it. If an interrupt input is not usable, FIFO polling is a fallback, but watermark interrupts are preferable for predictable servicing.

BTT’s sample Klipper config maps the axes as `-x,-y,-z`. Keep a clear axis convention in the firmware protocol: preferably transmit the chip’s raw axis order and include the board/axis mapping as metadata, rather than applying a silent transform.

### Capture and data path

1. On boot, initialize USB and SPI, then read the ADXL345 device ID (`0xE5`). Report a sensor communication error explicitly if the ID is wrong or unavailable.
2. Configure the sensor while in standby, then enable measurement, stream FIFO mode, the selected ODR and range, and the watermark interrupt.
3. Keep the GPIO interrupt handler short: capture a timestamp or event flag and return. Drain the SPI FIFO in normal firmware context, not in the interrupt handler.
4. Put drained samples into an SRAM ring buffer. The USB sender transmits available blocks while continuing to service the sensor and USB task.
5. Track FIFO overruns, ring-buffer overflow, sequence numbers and dropped samples. Report any loss explicitly; do not silently represent an incomplete capture as complete.

The RP2040 has 264 KB of SRAM. As a sizing example, a 64 KiB ring holds about 3.4 seconds of six-byte, three-axis samples at 3,200 samples/s before accounting for firmware use or any per-sample metadata.

### Continuous and triggered modes

- **Continuous:** stream sample blocks to the logger as they become available.
- **Triggered:** continuously maintain a pre-trigger ring, then retain samples for a configurable post-trigger period after the trigger. Support ADXL345 activity, tap/double-tap and free-fall events. A configurable peak or windowed-RMS vibration threshold can also be evaluated on the sample stream.
- The ADXL345’s built-in FIFO is useful for short capture gaps, but its approximately 10 ms depth at the recommended ODR is not a substitute for the RP2040 pre-trigger ring.
- A host-side rolling buffer is an alternative for future trigger algorithms that are more convenient to implement in the PC logger.

### USB protocol

Use USB CDC ACM for the Windows 11 virtual COM port. Carry both control messages and samples in versioned binary frames. Include framing magic, message type, length, sequence number and status flags so the logger can resynchronize and detect gaps.

Suggested control operations:

- `INFO` and `STATUS`
- `CONFIG` (ODR, range, watermark and trigger settings)
- `START`, `ARM_TRIGGER` and `STOP`
- `SELF_TEST`

Each sample block should include:

- Protocol version, frame type, sequence number and sample count
- Device-side block timestamp and nominal ODR
- Raw signed X/Y/Z samples
- Selected range, data format and axis convention
- Trigger information and FIFO/ring-buffer/drop flags

Use the ADXL345’s configured ODR and the device-side timestamp as the sample time reference; host USB arrival time is not the sample clock. A block timestamp plus sample count and nominal ODR provides the logger a basis for reconstructing sample times. The logger should be able to identify missing blocks or samples from sequence numbers and status flags.

## Additional ADXL345 capabilities

Beyond continuous vibration streaming, firmware can expose:

- Activity and inactivity detection
- Single- and double-tap detection
- Free-fall detection
- FIFO watermark and overrun status
- Sensor self-test

These features can trigger or annotate captures without requiring the PC to poll sensor registers. For vibration-specific triggering, a peak or windowed-RMS threshold over streamed samples may be more useful than tap or free-fall detection.

## Bring-up and validation

1. Preserve the original Klipper firmware or recovery procedure and establish how to enter the RP2040 bootloader before flashing custom firmware.
2. Verify USB enumeration and CDC communication on Windows 11.
3. Verify ADXL345 device ID and register configuration; verify SPI data at a conservative rate before enabling 3,200 samples/s.
4. Confirm INT1/INT2 GPIO mapping and watermark behavior on the V2 board. Verify FIFO counts and overrun reporting.
5. Compare a static orientation and a repeatable vibration source against expected axis directions, frequencies, clipping and dropped-sample counts.
6. Validate high-rate data decoding and scaling for each supported range and data format. Perform self-test only at a rate supported by the ADXL345 datasheet; it notes that 1,600 Hz can produce self-test values outside the specified limits.

## Firmware implementation

The recommendation is implemented in [ADXL345RPi2040sensor/](./ADXL345RPi2040sensor/). The firmware source, build instructions and protocol details are in its [README.md](./ADXL345RPi2040sensor/README.md). The generated UF2 is `ADXL345RPi2040sensor/build/ADXL345RPi2040sensor.uf2`.

The firmware has been compiled and its UF2 image validated, but it has not been flashed or tested on physical hardware. Complete the bring-up checks above before relying on measurement results.

## Datasheet and board references

- [ADXL345.pdf](./ADXL345.pdf): specifications and ODR/bandwidth, pp. 3–4; SPI communications and timing, pp. 14–16; interrupts and FIFO, pp. 19–21; high-rate data formatting, p. 32; self-test, p. 22.
- [RP-008371-DS-2-rp2040-datasheet.pdf](./RP-008371-DS-2-rp2040-datasheet.pdf): RP2040 GPIO functions, DMA, PIO and USB controller details.
- [BTT ADXL345 V2 sample Klipper config](https://github.com/bigtreetech/ADXL345/blob/master/Firmware/sample-bigtreetech-adxl345-v2.0.cfg): SPI bus, axes map and optional interrupt GPIO mappings.
