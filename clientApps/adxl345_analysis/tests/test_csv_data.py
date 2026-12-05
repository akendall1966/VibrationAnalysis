import csv
from pathlib import Path
import tempfile
import unittest

from adxl345_analysis.csv_data import CsvValidationError, load_capture


ROOT = Path(__file__).resolve().parents[3]
SAMPLE_CSV = ROOT / "Testing" / "vibration.csv"


class CsvDataTests(unittest.TestCase):
    def test_loads_project_sample_and_metadata(self):
        data = load_capture(SAMPLE_CSV)
        self.assertGreater(data.sample_count, 4)
        self.assertEqual(data.sample_rate_hz, 3200.0)
        self.assertEqual(data.range_g, 16.0)
        self.assertEqual(data.range_code, 3)
        self.assertEqual(data.data_format, 11)
        self.assertEqual(data.index_breaks, ())

    def test_rejects_missing_required_columns(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "missing.csv"
            path.write_text("sample_index,x_raw\n0,1\n", encoding="utf-8")
            with self.assertRaisesRegex(CsvValidationError, "missing required columns"):
                load_capture(path)

    def test_reports_gaps_duplicates_and_firmware_loss_frames(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "gapped.csv"
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow((
                    "sample_index", "nominal_time_s", "sample_rate_hz",
                    "block_flags", "frame_sequence", "x_raw", "y_raw", "z_raw",
                ))
                for row_index, (index, flags, sequence) in enumerate((
                    (0, 0, 1),
                    (1, 0, 1),
                    (4, 1, 2),
                    (4, 0, 3),
                    (5, 0, 3),
                )):
                    writer.writerow((index, row_index / 100, 100, flags, sequence, 1, 2, 3))

            data = load_capture(path)
            self.assertEqual([item.kind for item in data.index_breaks], ["gap", "duplicate"])
            self.assertEqual(data.missing_sample_count, 2)
            self.assertEqual(data.loss_flagged_frame_count, 1)

    def test_rejects_non_finite_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "invalid.csv"
            path.write_text(
                "sample_index,nominal_time_s,sample_rate_hz,block_flags,"
                "frame_sequence,x_raw,y_raw,z_raw\n"
                "0,nan,100,0,1,1,2,3\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(CsvValidationError, "finite"):
                load_capture(path)

    def test_rejects_inconsistent_sample_rates(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "rates.csv"
            path.write_text(
                "sample_index,nominal_time_s,sample_rate_hz,block_flags,"
                "frame_sequence,x_raw,y_raw,z_raw\n"
                "0,0,100,0,1,1,2,3\n"
                "1,0.01,99,0,1,1,2,3\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(CsvValidationError, "inconsistent sample rates"):
                load_capture(path)


if __name__ == "__main__":
    unittest.main()
