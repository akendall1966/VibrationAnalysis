"""CSV serialization using the schema consumed by the existing analysis tool."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import TextIO

from .protocol import CSV_FIELDS, RANGE_G, SampleBlock


class CsvCapture:
    def __init__(self, path: Path, *, overwrite: bool = False) -> None:
        self.path = path
        self._output: TextIO = path.open(
            "w" if overwrite else "x",
            newline="",
            encoding="utf-8",
        )
        self._writer = csv.writer(self._output, lineterminator="\n")
        self._writer.writerow(CSV_FIELDS)
        self._output.flush()
        self.samples = 0
        self.blocks = 0
        self.gap_count = 0
        self.missing_samples = 0
        self.loss_flag_blocks = 0
        self.expected_index: int | None = None
        self.last_sample: tuple[int, int, int] | None = None
        self.closed = False

    def write_block(self, frame_sequence: int, block: SampleBlock) -> None:
        if self.expected_index is not None and block.first_sample_index != self.expected_index:
            difference = (block.first_sample_index - self.expected_index) & 0xFFFFFFFF
            self.gap_count += 1
            self.missing_samples += difference if difference < 0x80000000 else 0
        if block.flags & 0x01:
            self.loss_flag_blocks += 1

        rate_hz = block.rate_millihz / 1000.0
        for offset, xyz in enumerate(block.samples):
            sample_index = (block.first_sample_index + offset) & 0xFFFFFFFF
            self._writer.writerow(
                (
                    sample_index,
                    f"{sample_index / rate_hz:.9f}",
                    block.block_timestamp_us,
                    f"{rate_hz:.3f}",
                    RANGE_G[block.range_code],
                    block.range_code,
                    block.data_format,
                    frame_sequence,
                    offset,
                    block.flags,
                    xyz[0],
                    xyz[1],
                    xyz[2],
                )
            )
            self.last_sample = xyz
        self._output.flush()
        self.samples += len(block.samples)
        self.blocks += 1
        self.expected_index = (block.first_sample_index + len(block.samples)) & 0xFFFFFFFF

    def close(self) -> None:
        if not self.closed:
            self._output.flush()
            self._output.close()
            self.closed = True

    def summary(self) -> dict[str, int | tuple[int, int, int] | str]:
        return {
            "path": str(self.path.resolve()),
            "samples": self.samples,
            "blocks": self.blocks,
            "gaps": self.gap_count,
            "missing_samples": self.missing_samples,
            "loss_flag_blocks": self.loss_flag_blocks,
            "last_sample": self.last_sample or (),
        }
