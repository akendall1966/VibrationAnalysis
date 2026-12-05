from pathlib import Path
import tempfile
import unittest

import numpy as np

from adxl345_analysis.analysis import AnalysisSettings, analyze_capture
from adxl345_analysis.csv_data import CaptureData
from adxl345_analysis.plots import (
    create_spectrum_figure,
    create_waveform_figure,
    save_png,
)


class PlotExportTests(unittest.TestCase):
    def test_exports_waveform_and_spectrum_as_png(self):
        sample_rate = 1000.0
        count = 1000
        times = np.arange(count, dtype=np.float64) / sample_rate
        indices = np.arange(count, dtype=np.uint64)
        values = np.sin(2 * np.pi * 50 * times)
        capture = CaptureData(
            path=Path("synthetic.csv"),
            sample_indices=indices,
            times_s=times,
            sample_rate_hz=sample_rate,
            block_flags=np.zeros(count, dtype=np.uint8),
            frame_sequences=np.zeros(count, dtype=np.uint32),
            axes={"x": values, "y": values * 0.5, "z": values * 0.25},
            range_g=16.0,
            range_code=3,
            data_format=11,
            index_breaks=(),
            loss_flagged_frame_count=0,
        )
        result = analyze_capture(
            capture,
            AnalysisSettings(
                start_time_s=0,
                end_time_s=0.999,
                axes=("x", "y", "z"),
                minimum_hz=5,
                maximum_hz=400,
            ),
        )

        with tempfile.TemporaryDirectory() as temporary:
            waveform = save_png(
                create_waveform_figure(capture, result),
                Path(temporary) / "waveform.png",
            )
            spectrum = save_png(
                create_spectrum_figure(capture, result),
                Path(temporary) / "spectrum.png",
            )
            for output in (waveform, spectrum):
                self.assertGreater(output.stat().st_size, 1000)
                self.assertEqual(output.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
