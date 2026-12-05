from pathlib import Path
import unittest

import numpy as np

from adxl345_analysis.analysis import (
    AnalysisError,
    AnalysisSettings,
    SelectionHasGaps,
    analyze_capture,
)
from adxl345_analysis.csv_data import CaptureData, IndexBreak


def make_capture(*, gap: bool = False, loss: bool = False) -> CaptureData:
    sample_rate = 1000.0
    count = 1000
    indices = np.arange(count, dtype=np.uint64)
    if gap:
        indices[500:] += 1
    times = np.arange(count, dtype=np.float64) / sample_rate
    x = 2.0 * np.sin(2.0 * np.pi * 50.0 * times)
    y = 0.5 * np.sin(2.0 * np.pi * 100.0 * times)
    z = np.zeros(count)
    flags = np.zeros(count, dtype=np.uint8)
    sequences = np.arange(count, dtype=np.uint32) // 16
    breaks = (
        (IndexBreak(500, 499, 501, "gap", 1),)
        if gap else ()
    )
    if loss:
        flags[100:116] |= 1
    return CaptureData(
        path=Path("synthetic.csv"),
        sample_indices=indices,
        times_s=times,
        sample_rate_hz=sample_rate,
        block_flags=flags,
        frame_sequences=sequences,
        axes={"x": x, "y": y, "z": z},
        range_g=16.0,
        range_code=3,
        data_format=11,
        index_breaks=breaks,
        loss_flagged_frame_count=1 if loss else 0,
    )


def settings(**overrides) -> AnalysisSettings:
    values = {
        "start_time_s": 0.0,
        "end_time_s": 0.999,
        "axes": ("x", "y", "z"),
        "minimum_hz": 5.0,
        "maximum_hz": 400.0,
        "fundamental_hz": 50.0,
        "harmonic_count": 4,
        "peak_count": 5,
    }
    values.update(overrides)
    return AnalysisSettings(**values)


class AnalysisTests(unittest.TestCase):
    def test_recovers_sine_peak_and_amplitude(self):
        result = analyze_capture(make_capture(), settings())
        peak = result.peaks["x"][0]
        self.assertAlmostEqual(peak.frequency_hz, 50.0, delta=result.resolution_hz)
        self.assertAlmostEqual(peak.amplitude_counts, 2.0, delta=0.01)
        self.assertAlmostEqual(result.resolution_hz, 1.0)
        self.assertEqual(result.nyquist_hz, 500.0)

    def test_requires_confirmation_for_gaps_and_warns_when_allowed(self):
        data = make_capture(gap=True)
        with self.assertRaises(SelectionHasGaps):
            analyze_capture(data, settings())
        result = analyze_capture(data, settings(allow_gaps=True))
        self.assertTrue(any("discontinuity" in warning for warning in result.warnings))

    def test_reports_loss_flagged_frames(self):
        result = analyze_capture(make_capture(loss=True), settings())
        self.assertTrue(any("data-loss flag" in warning for warning in result.warnings))

    def test_rejects_frequency_above_nyquist(self):
        with self.assertRaisesRegex(AnalysisError, "Nyquist"):
            analyze_capture(make_capture(), settings(maximum_hz=501))

    def test_requires_four_samples(self):
        with self.assertRaisesRegex(AnalysisError, "at least four"):
            analyze_capture(
                make_capture(),
                settings(start_time_s=0, end_time_s=0.002),
            )


if __name__ == "__main__":
    unittest.main()
