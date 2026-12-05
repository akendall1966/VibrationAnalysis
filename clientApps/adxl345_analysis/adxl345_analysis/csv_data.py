"""CSV loading and capture-quality checks for datalogger output."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np


AXES = ("x", "y", "z")
REQUIRED_COLUMNS = {
    "sample_index",
    "nominal_time_s",
    "sample_rate_hz",
    "block_flags",
    "frame_sequence",
    "x_raw",
    "y_raw",
    "z_raw",
}
UINT32_MAX = 0xFFFFFFFF


class CsvValidationError(ValueError):
    """Raised when a logger CSV cannot be interpreted safely."""


@dataclass(frozen=True)
class IndexBreak:
    row_after: int
    previous_index: int
    current_index: int
    kind: str
    missing_samples: int


@dataclass(frozen=True)
class CaptureData:
    path: Path
    sample_indices: np.ndarray
    times_s: np.ndarray
    sample_rate_hz: float
    block_flags: np.ndarray
    frame_sequences: np.ndarray
    axes: dict[str, np.ndarray]
    range_g: float | None
    range_code: int | None
    data_format: int | None
    index_breaks: tuple[IndexBreak, ...]
    loss_flagged_frame_count: int

    @property
    def sample_count(self) -> int:
        return int(self.sample_indices.size)

    @property
    def start_time_s(self) -> float:
        return float(self.times_s[0])

    @property
    def end_time_s(self) -> float:
        return float(self.times_s[-1])

    @property
    def duration_s(self) -> float:
        return self.end_time_s - self.start_time_s

    @property
    def missing_sample_count(self) -> int:
        return sum(item.missing_samples for item in self.index_breaks)


def _parse_int(value: str | None, column: str, line_number: int) -> int:
    try:
        if value is None or value.strip() == "":
            raise ValueError
        return int(value)
    except (TypeError, ValueError) as exc:
        raise CsvValidationError(
            f"Line {line_number}: invalid integer in '{column}'"
        ) from exc


def _parse_float(value: str | None, column: str, line_number: int) -> float:
    try:
        if value is None or value.strip() == "":
            raise ValueError
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise CsvValidationError(
            f"Line {line_number}: invalid number in '{column}'"
        ) from exc
    if not np.isfinite(result):
        raise CsvValidationError(
            f"Line {line_number}: '{column}' must be a finite number"
        )
    return result


def _find_index_breaks(indices: np.ndarray) -> tuple[IndexBreak, ...]:
    breaks: list[IndexBreak] = []
    for row in range(1, len(indices)):
        previous = int(indices[row - 1])
        current = int(indices[row])
        expected = (previous + 1) & UINT32_MAX
        if current == expected:
            continue
        forward_distance = (current - previous) & UINT32_MAX
        if forward_distance == 0:
            kind = "duplicate"
            missing = 0
        elif forward_distance < 0x80000000:
            kind = "gap"
            missing = forward_distance - 1
        else:
            kind = "out-of-order"
            missing = 0
        breaks.append(IndexBreak(row, previous, current, kind, missing))
    return tuple(breaks)


def load_capture(path: str | Path) -> CaptureData:
    csv_path = Path(path).expanduser()
    indices: list[int] = []
    times: list[float] = []
    rates: list[float] = []
    flags: list[int] = []
    sequences: list[int] = []
    axes: dict[str, list[int]] = {axis: [] for axis in AXES}
    ranges_g: list[float] = []
    range_codes: list[int] = []
    formats: list[int] = []

    try:
        source = csv_path.open("r", newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise CsvValidationError(f"Could not open CSV: {exc}") from exc

    try:
        with source:
            reader = csv.DictReader(source)
            if not reader.fieldnames:
                raise CsvValidationError("CSV is empty or has no header row")
            reader.fieldnames = [
                name.strip() if name is not None else "" for name in reader.fieldnames
            ]
            if len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise CsvValidationError("CSV header contains duplicate column names")
            missing = REQUIRED_COLUMNS.difference(reader.fieldnames)
            if missing:
                raise CsvValidationError(
                    "CSV is missing required columns: " + ", ".join(sorted(missing))
                )

            for line_number, row in enumerate(reader, start=2):
                if None in row:
                    raise CsvValidationError(
                        f"Line {line_number}: row has more values than the CSV header"
                    )
                if all(value is None or value.strip() == ""
                       for value in row.values()):
                    continue
                index = _parse_int(row.get("sample_index"), "sample_index", line_number)
                if index < 0 or index > UINT32_MAX:
                    raise CsvValidationError(
                        f"Line {line_number}: sample_index is outside uint32 range"
                    )
                nominal_time = _parse_float(
                    row.get("nominal_time_s"), "nominal_time_s", line_number
                )
                rate = _parse_float(
                    row.get("sample_rate_hz"), "sample_rate_hz", line_number
                )
                if rate <= 0:
                    raise CsvValidationError(
                        f"Line {line_number}: sample_rate_hz must be greater than zero"
                    )
                indices.append(index)
                times.append(nominal_time)
                rates.append(rate)
                block_flag = _parse_int(row.get("block_flags"), "block_flags", line_number)
                sequence = _parse_int(row.get("frame_sequence"), "frame_sequence", line_number)
                if not 0 <= block_flag <= 0xFF:
                    raise CsvValidationError(
                        f"Line {line_number}: block_flags is outside uint8 range"
                    )
                if not 0 <= sequence <= UINT32_MAX:
                    raise CsvValidationError(
                        f"Line {line_number}: frame_sequence is outside uint32 range"
                    )
                flags.append(block_flag)
                sequences.append(sequence)
                for axis in AXES:
                    sample = _parse_int(row.get(f"{axis}_raw"), f"{axis}_raw", line_number)
                    if not -32768 <= sample <= 32767:
                        raise CsvValidationError(
                            f"Line {line_number}: {axis}_raw is outside int16 range"
                        )
                    axes[axis].append(sample)
                if "range_g" in row and row["range_g"] not in (None, ""):
                    value = _parse_float(row["range_g"], "range_g", line_number)
                    if value <= 0:
                        raise CsvValidationError(
                            f"Line {line_number}: range_g must be greater than zero"
                        )
                    ranges_g.append(value)
                if "range_code" in row and row["range_code"] not in (None, ""):
                    value = _parse_int(row["range_code"], "range_code", line_number)
                    if not 0 <= value <= 3:
                        raise CsvValidationError(
                            f"Line {line_number}: range_code must be between 0 and 3"
                        )
                    range_codes.append(value)
                if "data_format" in row and row["data_format"] not in (None, ""):
                    value = _parse_int(row["data_format"], "data_format", line_number)
                    if not 0 <= value <= 0xFF:
                        raise CsvValidationError(
                            f"Line {line_number}: data_format is outside uint8 range"
                        )
                    formats.append(value)
    except csv.Error as exc:
        raise CsvValidationError(f"Could not parse CSV: {exc}") from exc

    if not indices:
        raise CsvValidationError("CSV contains no sample rows")
    if len(rates) > 1 and any(abs(rate - rates[0]) > 0.001 for rate in rates[1:]):
        raise CsvValidationError("CSV contains inconsistent sample rates")
    time_array = np.asarray(times, dtype=np.float64)
    if time_array.size > 1 and np.any(np.diff(time_array) <= 0):
        raise CsvValidationError(
            "nominal_time_s must be strictly increasing; the CSV is out of order"
        )
    for values, name in (
        (ranges_g, "range_g"),
        (range_codes, "range_code"),
        (formats, "data_format"),
    ):
        if values and len(set(values)) != 1:
            raise CsvValidationError(
                f"CSV contains inconsistent '{name}' metadata; analyze one capture at a time"
            )

    index_array = np.asarray(indices, dtype=np.uint64)
    flag_array = np.asarray(flags, dtype=np.uint8)
    sequence_array = np.asarray(sequences, dtype=np.uint32)
    breaks = _find_index_breaks(index_array)
    loss_frames = {
        int(sequence_array[row])
        for row, value in enumerate(flag_array)
        if value & 0x01
    }

    return CaptureData(
        path=csv_path.resolve(),
        sample_indices=index_array,
        times_s=time_array,
        sample_rate_hz=rates[0],
        block_flags=flag_array,
        frame_sequences=sequence_array,
        axes={
            axis: np.asarray(values, dtype=np.float64)
            for axis, values in axes.items()
        },
        range_g=ranges_g[0] if ranges_g else None,
        range_code=range_codes[0] if range_codes else None,
        data_format=formats[0] if formats else None,
        index_breaks=breaks,
        loss_flagged_frame_count=len(loss_frames),
    )
