"""Windowed FFT, peak, and harmonic calculations."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .csv_data import AXES, CaptureData, IndexBreak


class AnalysisError(ValueError):
    """Raised for invalid analysis settings or selections."""


class SelectionHasGaps(AnalysisError):
    def __init__(
        self,
        breaks: tuple[IndexBreak, ...],
        missing_samples: int,
    ) -> None:
        self.breaks = breaks
        self.missing_samples = missing_samples
        super().__init__(
            f"Selected interval has {len(breaks)} sample-index discontinuity "
            f"(missing samples: {missing_samples})"
        )


@dataclass(frozen=True)
class AnalysisSettings:
    start_time_s: float
    end_time_s: float
    axes: tuple[str, ...]
    minimum_hz: float
    maximum_hz: float
    fundamental_hz: float = 75.0
    harmonic_count: int = 8
    peak_count: int = 10
    allow_gaps: bool = False


@dataclass(frozen=True)
class Peak:
    frequency_hz: float
    amplitude_counts: float


@dataclass(frozen=True)
class HarmonicResult:
    harmonic_number: int
    target_frequency_hz: float
    axis_peaks: dict[str, Peak | None]


@dataclass(frozen=True)
class AnalysisResult:
    sample_count: int
    sample_rate_hz: float
    resolution_hz: float
    nyquist_hz: float
    start_time_s: float
    end_time_s: float
    sample_indices: np.ndarray
    times_s: np.ndarray
    selected_axes: tuple[str, ...]
    axis_samples: dict[str, np.ndarray]
    frequencies_hz: np.ndarray
    spectra: dict[str, np.ndarray]
    peaks: dict[str, tuple[Peak, ...]]
    harmonics: tuple[HarmonicResult, ...]
    warnings: tuple[str, ...]
    settings: AnalysisSettings


def amplitude_spectrum(values: np.ndarray, sample_rate_hz: float) -> tuple[np.ndarray, np.ndarray]:
    count = len(values)
    window = np.hanning(count)
    centered = values - np.mean(values)
    transformed = np.fft.rfft(centered * window)
    amplitude = np.abs(transformed) / np.sum(window)
    if count % 2 == 0:
        amplitude[1:-1] *= 2.0
    else:
        amplitude[1:] *= 2.0
    frequencies = np.fft.rfftfreq(count, d=1.0 / sample_rate_hz)
    return frequencies, amplitude


def local_peaks(
    frequencies_hz: np.ndarray,
    amplitudes: np.ndarray,
    minimum_hz: float,
    maximum_hz: float,
    count: int,
) -> tuple[Peak, ...]:
    candidates = np.flatnonzero(
        (frequencies_hz >= minimum_hz) & (frequencies_hz <= maximum_hz)
    )
    peaks = [
        Peak(float(frequencies_hz[index]), float(amplitudes[index]))
        for index in candidates
        if index > 0
        and index < len(amplitudes) - 1
        and amplitudes[index] >= amplitudes[index - 1]
        and amplitudes[index] >= amplitudes[index + 1]
    ]
    peaks.sort(key=lambda peak: peak.amplitude_counts, reverse=True)
    return tuple(peaks[:count])


def _selected_breaks(
    data: CaptureData,
    start_row: int,
    end_row: int,
) -> tuple[IndexBreak, ...]:
    offset_breaks: list[IndexBreak] = []
    for item in data.index_breaks:
        if start_row < item.row_after < end_row:
            offset_breaks.append(
                IndexBreak(
                    row_after=item.row_after - start_row,
                    previous_index=item.previous_index,
                    current_index=item.current_index,
                    kind=item.kind,
                    missing_samples=item.missing_samples,
                )
            )
    return tuple(offset_breaks)


def analyze_capture(
    data: CaptureData,
    settings: AnalysisSettings,
) -> AnalysisResult:
    if not settings.axes or any(axis not in AXES for axis in settings.axes):
        raise AnalysisError("Select at least one valid axis (X, Y, or Z)")
    if len(set(settings.axes)) != len(settings.axes):
        raise AnalysisError("An axis cannot be selected more than once")
    if not np.isfinite(settings.start_time_s) or not np.isfinite(settings.end_time_s):
        raise AnalysisError("Analysis times must be finite")
    if settings.end_time_s <= settings.start_time_s:
        raise AnalysisError("End time must be greater than start time")
    if not np.isfinite(settings.minimum_hz) or not np.isfinite(settings.maximum_hz):
        raise AnalysisError("Frequency limits must be finite")
    if settings.minimum_hz < 0 or settings.maximum_hz <= settings.minimum_hz:
        raise AnalysisError("Frequency limits must satisfy 0 ≤ minimum < maximum")
    if (not isinstance(settings.harmonic_count, int)
            or not isinstance(settings.peak_count, int)
            or settings.harmonic_count <= 0
            or settings.peak_count <= 0):
        raise AnalysisError("Harmonic count and peak count must be positive")
    if not np.isfinite(settings.fundamental_hz) or settings.fundamental_hz <= 0:
        raise AnalysisError("Fundamental frequency must be greater than zero")

    start_row = int(np.searchsorted(data.times_s, settings.start_time_s, side="left"))
    end_row = int(np.searchsorted(data.times_s, settings.end_time_s, side="right"))
    if end_row - start_row < 4:
        raise AnalysisError("Select at least four samples for the FFT")
    selected_indices = data.sample_indices[start_row:end_row]
    selected_times = data.times_s[start_row:end_row]
    breaks = _selected_breaks(data, start_row, end_row)
    missing_samples = sum(item.missing_samples for item in breaks)
    if breaks and not settings.allow_gaps:
        raise SelectionHasGaps(breaks, missing_samples)

    nyquist_hz = data.sample_rate_hz / 2.0
    if settings.maximum_hz > nyquist_hz:
        raise AnalysisError(
            f"Maximum frequency cannot exceed Nyquist ({nyquist_hz:g} Hz)"
        )

    count = len(selected_indices)
    resolution_hz = data.sample_rate_hz / count
    warnings: list[str] = []
    if breaks:
        warnings.append(
            f"Selected data contains {len(breaks)} index discontinuity "
            f"({missing_samples} missing samples). FFT assumes the retained rows "
            "are uniformly spaced; interpret this result with caution."
        )

    selected_flags = data.block_flags[start_row:end_row]
    flagged_sequences = {
        int(data.frame_sequences[row])
        for row in range(start_row, end_row)
        if selected_flags[row - start_row] & 0x01
    }
    if flagged_sequences:
        warnings.append(
            f"{len(flagged_sequences)} selected sample block(s) carry the firmware "
            "data-loss flag."
        )

    axis_samples = {
        axis: data.axes[axis][start_row:end_row]
        for axis in settings.axes
    }
    spectra: dict[str, np.ndarray] = {}
    peaks: dict[str, tuple[Peak, ...]] = {}
    frequencies_hz: np.ndarray | None = None
    for axis, values in axis_samples.items():
        frequencies_hz, amplitudes = amplitude_spectrum(values, data.sample_rate_hz)
        spectra[axis] = amplitudes
        peaks[axis] = local_peaks(
            frequencies_hz,
            amplitudes,
            settings.minimum_hz,
            settings.maximum_hz,
            settings.peak_count,
        )

    assert frequencies_hz is not None
    tolerance_hz = max(2.0 * resolution_hz, 1.0)
    harmonics: list[HarmonicResult] = []
    for harmonic_number in range(1, settings.harmonic_count + 1):
        target = settings.fundamental_hz * harmonic_number
        if target > settings.maximum_hz:
            break
        lower = max(settings.minimum_hz, target - tolerance_hz)
        upper = min(settings.maximum_hz, target + tolerance_hz)
        band = np.flatnonzero((frequencies_hz >= lower) & (frequencies_hz <= upper))
        if band.size == 0:
            continue
        axis_peaks: dict[str, Peak | None] = {}
        for axis, amplitudes in spectra.items():
            index = int(band[np.argmax(amplitudes[band])])
            axis_peaks[axis] = Peak(
                float(frequencies_hz[index]), float(amplitudes[index])
            )
        harmonics.append(HarmonicResult(harmonic_number, target, axis_peaks))

    return AnalysisResult(
        sample_count=count,
        sample_rate_hz=data.sample_rate_hz,
        resolution_hz=resolution_hz,
        nyquist_hz=nyquist_hz,
        start_time_s=float(selected_times[0]),
        end_time_s=float(selected_times[-1]),
        sample_indices=selected_indices,
        times_s=selected_times,
        selected_axes=settings.axes,
        axis_samples=axis_samples,
        frequencies_hz=frequencies_hz,
        spectra=spectra,
        peaks=peaks,
        harmonics=tuple(harmonics),
        warnings=tuple(warnings),
        settings=settings,
    )
