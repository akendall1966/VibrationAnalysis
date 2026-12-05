import csv
import tempfile
import unittest
from pathlib import Path

from adxl345_datalogger.csv_output import CsvCapture
from adxl345_datalogger.protocol import CSV_FIELDS, SampleBlock


class CsvCaptureTests(unittest.TestCase):
    def test_writes_compatible_rows_and_tracks_index_gaps(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "capture.csv"
            capture = CsvCapture(path)
            capture.write_block(
                17,
                SampleBlock(
                    first_sample_index=10,
                    block_timestamp_us=123456,
                    rate_millihz=3200000,
                    range_code=3,
                    data_format=11,
                    flags=0,
                    samples=((-1, 2, -3), (4, -5, 6)),
                ),
            )
            capture.write_block(
                18,
                SampleBlock(
                    first_sample_index=13,
                    block_timestamp_us=124000,
                    rate_millihz=3200000,
                    range_code=3,
                    data_format=11,
                    flags=1,
                    samples=((7, 8, 9),),
                ),
            )
            summary = capture.summary()
            capture.close()

            with path.open(newline="", encoding="utf-8") as source:
                rows = list(csv.reader(source))
            self.assertEqual(tuple(rows[0]), CSV_FIELDS)
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[1][10:], ["-1", "2", "-3"])
            self.assertEqual(rows[1][1], "0.003125000")
            self.assertEqual(summary["samples"], 3)
            self.assertEqual(summary["blocks"], 2)
            self.assertEqual(summary["gaps"], 1)
            self.assertEqual(summary["missing_samples"], 1)
            self.assertEqual(summary["loss_flag_blocks"], 1)

    def test_refuses_overwrite_unless_explicitly_requested(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "existing.csv"
            path.write_text("keep", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                CsvCapture(path)
            capture = CsvCapture(path, overwrite=True)
            capture.close()
            self.assertNotEqual(path.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
