import argparse
import csv
from datetime import datetime
from pathlib import Path
import struct
import sys
import time

import serial


FRAME_HEADER_SIZE = 12
FRAME_MAX_PAYLOAD = 128
FRAME_TYPE_COMMAND = 1
FRAME_TYPE_RESPONSE = 2
FRAME_TYPE_SAMPLES = 3
FRAME_TYPE_EVENT = 4

COMMAND_INFO = 0x01
COMMAND_STATUS = 0x02
COMMAND_START = 0x04
COMMAND_STOP = 0x06

STATUS_OK = 0
CAPTURE_IDLE = 0
EVENT_CAPTURE_COMPLETE = 3
SAMPLE_METADATA_SIZE = 20
SAMPLE_BLOCK_SIZE = 16
RANGE_G = (2, 4, 8, 16)


class FrameReader:
    def __init__(self, port):
        self.port = port
        self.buffer = bytearray()

    def read(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while True:
                marker = self.buffer.find(b"ADXL")
                if marker < 0:
                    del self.buffer[:-3]
                    break
                if marker:
                    del self.buffer[:marker]
                if len(self.buffer) < FRAME_HEADER_SIZE:
                    break

                version, frame_type, payload_length, sequence = (
                    struct.unpack_from("<BBHI", self.buffer, 4)
                )
                if version != 1 or payload_length > FRAME_MAX_PAYLOAD:
                    del self.buffer[0]
                    continue
                frame_length = FRAME_HEADER_SIZE + payload_length
                if len(self.buffer) < frame_length:
                    break

                payload = bytes(self.buffer[FRAME_HEADER_SIZE:frame_length])
                del self.buffer[:frame_length]
                return frame_type, sequence, payload

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.buffer.extend(self.port.read(256))
        return None


class Device:
    def __init__(self, port):
        self.port = port
        self.reader = FrameReader(port)
        self.next_sequence = 1

    def send_command(self, command):
        sequence = self.next_sequence
        self.next_sequence = (self.next_sequence + 1) & 0xFFFFFFFF
        payload = bytes((command,))
        header = struct.pack(
            "<4sBBHI", b"ADXL", 1, FRAME_TYPE_COMMAND, len(payload), sequence
        )
        self.port.write(header + payload)
        return sequence

    def command(self, command, timeout=3.0):
        sequence = self.send_command(command)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = self.reader.read(deadline - time.monotonic())
            if frame is None:
                continue
            frame_type, rx_sequence, payload = frame
            if frame_type != FRAME_TYPE_RESPONSE or rx_sequence != sequence:
                continue
            if len(payload) < 2 or payload[0] != command:
                raise RuntimeError("Malformed command response")
            if payload[1] != STATUS_OK:
                raise RuntimeError(
                    f"Command 0x{command:02x} failed with status {payload[1]}"
                )
            return payload[2:]
        raise TimeoutError(f"No response to command 0x{command:02x}")


class CsvLogger:
    FIELDS = (
        "sample_index",
        "nominal_time_s",
        "block_timestamp_us",
        "sample_rate_hz",
        "range_g",
        "range_code",
        "data_format",
        "frame_sequence",
        "block_sample_offset",
        "block_flags",
        "x_raw",
        "y_raw",
        "z_raw",
    )

    def __init__(self, output):
        self.output = output
        self.writer = csv.writer(output, lineterminator="\n")
        self.writer.writerow(self.FIELDS)
        self.samples = 0
        self.blocks = 0
        self.expected_index = None
        self.start_time = time.monotonic()
        self.next_report = self.start_time + 1.0

    def write_sample_frame(self, sequence, payload):
        if len(payload) < SAMPLE_METADATA_SIZE:
            raise RuntimeError("Truncated sample-frame metadata")

        first_index = struct.unpack_from("<I", payload, 0)[0]
        block_timestamp_us = struct.unpack_from("<Q", payload, 4)[0]
        rate_millihz = struct.unpack_from("<I", payload, 12)[0]
        range_code = payload[16]
        data_format = payload[17]
        count = payload[18]
        flags = payload[19]

        if count == 0 or count > SAMPLE_BLOCK_SIZE:
            raise RuntimeError(f"Invalid sample count in frame: {count}")
        if len(payload) != SAMPLE_METADATA_SIZE + count * 6:
            raise RuntimeError("Sample-frame length does not match sample count")
        if rate_millihz == 0 or range_code >= len(RANGE_G):
            raise RuntimeError("Invalid sample-rate or range metadata")

        if self.expected_index is not None and first_index != self.expected_index:
            print(
                f"WARNING: sample index jumped from {self.expected_index} "
                f"to {first_index}",
                file=sys.stderr,
            )
        if flags & 0x01:
            print(
                f"WARNING: firmware marked data loss at sample {first_index}",
                file=sys.stderr,
            )

        for offset in range(count):
            sample_index = first_index + offset
            xyz_offset = SAMPLE_METADATA_SIZE + offset * 6
            x, y, z = struct.unpack_from("<hhh", payload, xyz_offset)
            self.writer.writerow(
                (
                    sample_index,
                    f"{sample_index * 1000.0 / rate_millihz:.9f}",
                    block_timestamp_us,
                    f"{rate_millihz / 1000.0:.3f}",
                    RANGE_G[range_code],
                    range_code,
                    data_format,
                    sequence,
                    offset,
                    flags,
                    x,
                    y,
                    z,
                )
            )

        self.output.flush()
        self.samples += count
        self.blocks += 1
        self.expected_index = (first_index + count) & 0xFFFFFFFF

        now = time.monotonic()
        if now >= self.next_report:
            elapsed = now - self.start_time
            print(
                f"\rLogged {self.samples} samples "
                f"({self.samples / elapsed:.0f}/s), latest XYZ=({x}, {y}, {z})",
                end="",
                flush=True,
            )
            self.next_report = now + 1.0


def report_event(payload):
    if len(payload) != 10:
        print("Received malformed event frame", file=sys.stderr)
        return None
    event, reason = payload[0], payload[1]
    sample_index, detail = struct.unpack_from("<II", payload, 2)
    print(
        f"\nDevice event {event}, reason {reason}, "
        f"sample {sample_index}, detail {detail}",
        file=sys.stderr,
    )
    return event


def stop_and_drain(device, logger, timeout=15.0):
    sequence = device.send_command(COMMAND_STOP)
    stop_acknowledged = False
    capture_complete = False
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        frame = device.reader.read(min(0.25, deadline - time.monotonic()))
        if frame is None:
            continue

        frame_type, rx_sequence, payload = frame
        if frame_type == FRAME_TYPE_RESPONSE and rx_sequence == sequence:
            if len(payload) < 2 or payload[0] != COMMAND_STOP:
                raise RuntimeError("Malformed STOP response")
            if payload[1] != STATUS_OK:
                raise RuntimeError(f"STOP failed with status {payload[1]}")
            stop_acknowledged = True
        elif frame_type == FRAME_TYPE_SAMPLES:
            logger.write_sample_frame(rx_sequence, payload)
        elif frame_type == FRAME_TYPE_EVENT:
            event = report_event(payload)
            capture_complete = capture_complete or event == EVENT_CAPTURE_COMPLETE

        if stop_acknowledged and capture_complete:
            return

    missing = []
    if not stop_acknowledged:
        missing.append("STOP response")
    if not capture_complete:
        missing.append("capture-complete event")
    raise TimeoutError("Timed out waiting for " + " and ".join(missing))


def parse_args():
    parser = argparse.ArgumentParser(
        description="Log ADXL345 sample frames from the RP2040 USB sensor to CSV."
    )
    parser.add_argument("port", help="Windows serial port, for example COM9")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="CSV output path (default: timestamped file in the current folder)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        help="capture duration in seconds; omit to log until Ctrl+C",
    )
    args = parser.parse_args()
    if args.duration is not None and args.duration <= 0:
        parser.error("--duration must be greater than zero")
    if args.output is None:
        args.output = Path(
            f"adxl345_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        )
    return args


def main():
    args = parse_args()
    output_path = args.output.expanduser()

    with serial.Serial(args.port, baudrate=115200, timeout=0.1) as port:
        device = Device(port)
        info = device.command(COMMAND_INFO)
        if len(info) != 10:
            raise RuntimeError("Unexpected INFO response length")
        if info[2] != 0xE5:
            raise RuntimeError(f"Unexpected ADXL345 ID: 0x{info[2]:02X}")

        status = device.command(COMMAND_STATUS)
        if len(status) < 29:
            raise RuntimeError("Unexpected STATUS response length")
        if status[1] != CAPTURE_IDLE:
            raise RuntimeError(
                "Device is not idle; stop the active capture or reconnect it first"
            )
        if status[2] != 1 or status[3] != 0:
            raise RuntimeError("ADXL345 is absent or the firmware reports a fault")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        started = False
        with output_path.open("w", newline="", encoding="utf-8") as output:
            logger = CsvLogger(output)
            device.command(COMMAND_START)
            started = True
            print(
                f"Logging on {args.port} to {output_path}. "
                "Press Ctrl+C to stop."
            )
            try:
                deadline = (
                    None if args.duration is None
                    else time.monotonic() + args.duration
                )
                while deadline is None or time.monotonic() < deadline:
                    timeout = 0.25
                    if deadline is not None:
                        timeout = min(timeout, max(0.01, deadline - time.monotonic()))
                    frame = device.reader.read(timeout)
                    if frame is None:
                        continue
                    frame_type, sequence, payload = frame
                    if frame_type == FRAME_TYPE_SAMPLES:
                        logger.write_sample_frame(sequence, payload)
                    elif frame_type == FRAME_TYPE_EVENT:
                        report_event(payload)
            except KeyboardInterrupt:
                print("\nStopping capture...")
            finally:
                if started:
                    stop_and_drain(device, logger)
                    started = False

        final_status = device.command(COMMAND_STATUS)
        dropped = struct.unpack_from("<I", final_status, 13)[0]
        fifo_overruns = struct.unpack_from("<I", final_status, 17)[0]
        print(f"Saved {logger.samples} samples in {logger.blocks} blocks.")
        print(f"Firmware drop count: {dropped}; FIFO overruns: {fifo_overruns}.")
        print(f"CSV: {output_path.resolve()}")


if __name__ == "__main__":
    main()
