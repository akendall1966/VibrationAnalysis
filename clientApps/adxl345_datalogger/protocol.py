"""Version-1 USB CDC protocol implementation for the ADXL345 firmware."""

from __future__ import annotations

from dataclasses import dataclass
import struct
import time
from typing import Callable, Iterable


MAGIC = b"ADXL"
PROTOCOL_VERSION = 1
HEADER_SIZE = 12
MAX_PAYLOAD = 128
SAMPLE_METADATA_SIZE = 20
MAX_SAMPLES_PER_FRAME = 16

FRAME_COMMAND = 1
FRAME_RESPONSE = 2
FRAME_SAMPLES = 3
FRAME_EVENT = 4

COMMAND_INFO = 0x01
COMMAND_STATUS = 0x02
COMMAND_CONFIG = 0x03
COMMAND_START = 0x04
COMMAND_ARM_TRIGGER = 0x05
COMMAND_STOP = 0x06
COMMAND_SELF_TEST = 0x07

STATUS_NAMES = {
    1: "unknown command",
    2: "invalid command length",
    3: "command not valid in the current state",
    4: "invalid configuration",
    5: "sensor error",
}

CAPTURE_STATES = {
    0: "Idle",
    1: "Continuous",
    2: "Armed",
    3: "Triggered",
    4: "Draining",
}

EVENT_NAMES = {
    1: "Sensor interrupt",
    2: "Trigger",
    3: "Capture complete",
    4: "Data loss",
}

TRIGGER_REASONS = {
    1: "Software threshold",
    2: "ADXL345 event",
}

EVENT_BITS = {
    "Activity": 0x10,
    "Inactivity": 0x08,
    "Free fall": 0x04,
    "Single tap": 0x40,
    "Double tap": 0x20,
}

ODR_HZ = (
    0.1, 0.2, 0.39, 0.78, 1.56, 3.13, 6.25, 12.5,
    25.0, 50.0, 100.0, 200.0, 400.0, 800.0, 1600.0, 3200.0,
)

RANGE_G = (2, 4, 8, 16)

CSV_FIELDS = (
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


class ProtocolError(RuntimeError):
    """Raised for malformed or unsupported device protocol data."""


class CommandError(ProtocolError):
    """Raised when the device rejects a command."""

    def __init__(self, command: int, status: int):
        self.command = command
        self.status = status
        explanation = STATUS_NAMES.get(status, "unknown device status")
        super().__init__(f"Command 0x{command:02X} rejected: {explanation} ({status})")


@dataclass(frozen=True)
class Frame:
    version: int
    frame_type: int
    sequence: int
    payload: bytes


@dataclass(frozen=True)
class DeviceInfo:
    firmware_major: int
    firmware_minor: int
    device_id: int
    interrupt_gpio: int
    ring_capacity: int
    maximum_rate_millihz: int


@dataclass(frozen=True)
class DeviceStatus:
    device_id: int
    capture_state: int
    sensor_present: bool
    sensor_fault: bool
    odr_code: int
    range_code: int
    watermark: int
    event_mask: int
    fifo_occupancy: int
    sample_index: int
    dropped_samples: int
    fifo_overruns: int
    trigger_threshold_counts: int
    pre_trigger_samples: int
    post_trigger_samples: int

    @property
    def state_name(self) -> str:
        return CAPTURE_STATES.get(self.capture_state, f"Unknown ({self.capture_state})")


@dataclass(frozen=True)
class SampleBlock:
    first_sample_index: int
    block_timestamp_us: int
    rate_millihz: int
    range_code: int
    data_format: int
    flags: int
    samples: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True)
class DeviceEvent:
    event_code: int
    reason: int
    sample_index: int
    detail: int


def encode_frame(frame_type: int, sequence: int, payload: bytes) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"Payload exceeds {MAX_PAYLOAD} bytes")
    return struct.pack(
        "<4sBBHI", MAGIC, PROTOCOL_VERSION, frame_type, len(payload), sequence
    ) + payload


class FrameParser:
    """Incrementally extracts frames and resynchronizes on the ADXL marker."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buffer.extend(data)
        frames: list[Frame] = []
        while True:
            marker = self._buffer.find(MAGIC)
            if marker < 0:
                # Retain a possible partial marker across serial reads.
                del self._buffer[:-3]
                break
            if marker:
                del self._buffer[:marker]
            if len(self._buffer) < HEADER_SIZE:
                break

            version, frame_type, payload_length, sequence = struct.unpack_from(
                "<BBHI", self._buffer, 4
            )
            if version != PROTOCOL_VERSION or payload_length > MAX_PAYLOAD:
                del self._buffer[0]
                continue
            frame_length = HEADER_SIZE + payload_length
            if len(self._buffer) < frame_length:
                break

            payload = bytes(self._buffer[HEADER_SIZE:frame_length])
            del self._buffer[:frame_length]
            frames.append(Frame(version, frame_type, sequence, payload))
        return frames


def decode_info(payload: bytes) -> DeviceInfo:
    if len(payload) != 10:
        raise ProtocolError(f"Unexpected INFO response length: {len(payload)}")
    major, minor, device_id, gpio, capacity, maximum_rate = struct.unpack(
        "<BBBBHI", payload
    )
    return DeviceInfo(major, minor, device_id, gpio, capacity, maximum_rate)


def decode_status(payload: bytes) -> DeviceStatus:
    if len(payload) != 29:
        raise ProtocolError(f"Unexpected STATUS response length: {len(payload)}")
    return DeviceStatus(
        device_id=payload[0],
        capture_state=payload[1],
        sensor_present=payload[2] == 1,
        sensor_fault=payload[3] == 1,
        odr_code=payload[4],
        range_code=payload[5],
        watermark=payload[6],
        event_mask=payload[7],
        fifo_occupancy=payload[8],
        sample_index=struct.unpack_from("<I", payload, 9)[0],
        dropped_samples=struct.unpack_from("<I", payload, 13)[0],
        fifo_overruns=struct.unpack_from("<I", payload, 17)[0],
        trigger_threshold_counts=struct.unpack_from("<H", payload, 21)[0],
        pre_trigger_samples=struct.unpack_from("<H", payload, 23)[0],
        post_trigger_samples=struct.unpack_from("<I", payload, 25)[0],
    )


def encode_config(
    *,
    odr_code: int,
    range_code: int,
    watermark: int,
    event_mask: int,
    trigger_threshold_counts: int,
    pre_trigger_samples: int,
    post_trigger_samples: int,
) -> bytes:
    values = (
        odr_code, range_code, watermark, event_mask, trigger_threshold_counts,
        pre_trigger_samples, post_trigger_samples,
    )
    bounds = (0x0F, 3, 31, 0x7C, 0xFFFF, 8191, 8191)
    if any(not isinstance(value, int) or value < 0 or value > maximum
           for value, maximum in zip(values, bounds)):
        raise ValueError("Configuration values are outside firmware limits")
    if watermark == 0:
        raise ValueError("FIFO watermark must be between 1 and 31")
    if event_mask & ~0x7C:
        raise ValueError("Event mask contains unsupported event bits")
    if pre_trigger_samples + post_trigger_samples >= 8192:
        raise ValueError("Pre/post-trigger samples must total less than 8192")
    return struct.pack(
        "<BBBBHHI",
        odr_code,
        range_code,
        watermark,
        event_mask,
        trigger_threshold_counts,
        pre_trigger_samples,
        post_trigger_samples,
    )


def decode_sample_block(payload: bytes) -> SampleBlock:
    if len(payload) < SAMPLE_METADATA_SIZE:
        raise ProtocolError("Truncated sample-frame metadata")
    first_index = struct.unpack_from("<I", payload, 0)[0]
    timestamp = struct.unpack_from("<Q", payload, 4)[0]
    rate_millihz = struct.unpack_from("<I", payload, 12)[0]
    range_code, data_format, count, flags = payload[16:20]
    if not 1 <= count <= MAX_SAMPLES_PER_FRAME:
        raise ProtocolError(f"Invalid sample count: {count}")
    if len(payload) != SAMPLE_METADATA_SIZE + count * 6:
        raise ProtocolError("Sample-frame length does not match sample count")
    if rate_millihz == 0:
        raise ProtocolError("Sample frame reports a zero sample rate")
    if range_code >= len(RANGE_G):
        raise ProtocolError(f"Invalid range code: {range_code}")
    samples = tuple(
        struct.unpack_from("<hhh", payload, SAMPLE_METADATA_SIZE + offset * 6)
        for offset in range(count)
    )
    return SampleBlock(
        first_sample_index=first_index,
        block_timestamp_us=timestamp,
        rate_millihz=rate_millihz,
        range_code=range_code,
        data_format=data_format,
        flags=flags,
        samples=samples,
    )


def decode_event(payload: bytes) -> DeviceEvent:
    if len(payload) != 10:
        raise ProtocolError(f"Unexpected event payload length: {len(payload)}")
    sample_index, detail = struct.unpack_from("<II", payload, 2)
    return DeviceEvent(payload[0], payload[1], sample_index, detail)


class DeviceClient:
    """Synchronous protocol client. Call it from one worker thread only."""

    def __init__(self, port: object) -> None:
        self.port = port
        self.parser = FrameParser()
        self._next_sequence = 1

    def _read_available(self) -> list[Frame]:
        available = int(getattr(self.port, "in_waiting", 0))
        chunk = self.port.read(max(available, 1))
        return self.parser.feed(chunk) if chunk else []

    def poll_frames(self) -> list[Frame]:
        frames: list[Frame] = []
        while True:
            batch = self._read_available()
            if not batch:
                return frames
            frames.extend(batch)

    def command(
        self,
        command: int,
        body: bytes = b"",
        *,
        timeout: float = 2.0,
        on_frame: Callable[[Frame], None] | None = None,
    ) -> bytes:
        sequence = self._next_sequence
        self._next_sequence = (self._next_sequence + 1) & 0xFFFFFFFF
        payload = bytes((command,)) + body
        request = encode_frame(FRAME_COMMAND, sequence, payload)
        written = self.port.write(request)
        if written is not None and written != len(request):
            raise ProtocolError(
                f"Serial write was incomplete ({written} of {len(request)} bytes)"
            )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for frame in self._read_available():
                if frame.frame_type == FRAME_RESPONSE and frame.sequence == sequence:
                    if len(frame.payload) < 2 or frame.payload[0] != command:
                        raise ProtocolError("Malformed command response")
                    if frame.payload[1] != 0:
                        raise CommandError(command, frame.payload[1])
                    return frame.payload[2:]
                if on_frame is not None:
                    on_frame(frame)
            time.sleep(0.005)
        raise TimeoutError(f"No response to command 0x{command:02X}")


def frames_from_chunks(chunks: Iterable[bytes]) -> list[Frame]:
    """Convenience for tests and protocol diagnostics."""
    parser = FrameParser()
    result: list[Frame] = []
    for chunk in chunks:
        result.extend(parser.feed(chunk))
    return result
