"""Matplotlib figures for waveform, spectrum, and PNG export."""

from __future__ import annotations

from math import ceil
from pathlib import Path

import numpy as np
from matplotlib.figure import Figure

from .analysis import AnalysisResult
from .csv_data import CaptureData


AXIS_COLORS = {"x": "#2563eb", "y": "#16a34a", "z": "#dc2626"}
MAX_WAVEFORM_POINTS = 100_000


def _figure_title(data: CaptureData, result: AnalysisResult, label: str) -> str:
    range_label = f" | ±{data.range_g:g} g range" if data.range_g is not None else ""
    quality_label = (
        " | DATA QUALITY WARNING"
        if result.warnings
        else ""
    )
    return (
        f"{data.path.name} — {label}\n"
        f"{result.start_time_s:.3f}–{result.end_time_s:.3f} s, "
        f"{result.sample_count:,} samples at {result.sample_rate_hz:g} Hz"
        f"{range_label}{quality_label}"
    )


def _plot_indices(sample_count: int) -> np.ndarray:
    step = max(1, ceil(sample_count / MAX_WAVEFORM_POINTS))
    indices = np.arange(0, sample_count, step, dtype=np.int64)
    if indices[-1] != sample_count - 1:
        indices = np.append(indices, sample_count - 1)
    return indices


def create_waveform_figure(
    data: CaptureData,
    result: AnalysisResult,
    *,
    overlay_axes: bool = False,
) -> Figure:
    figure = Figure(figsize=(10, 6), constrained_layout=True)
    if overlay_axes:
        plot_axes = [figure.add_subplot(1, 1, 1)]
    else:
        plot_axes = [
            figure.add_subplot(len(result.selected_axes), 1, index + 1)
            for index in range(len(result.selected_axes))
        ]
    indices = _plot_indices(result.sample_count)
    for axis_name, plot_axis in zip(result.selected_axes, plot_axes):
        axes_to_draw = result.selected_axes if overlay_axes else (axis_name,)
        for selected_axis in axes_to_draw:
            plot_axis.plot(
                result.times_s[indices],
                result.axis_samples[selected_axis][indices],
                color=AXIS_COLORS[selected_axis],
                linewidth=0.8,
                label=selected_axis.upper(),
            )
        if not overlay_axes:
            plot_axis.set_ylabel(f"{axis_name.upper()} (counts)")
            plot_axis.set_title(f"{axis_name.upper()} axis")
        else:
            plot_axis.set_ylabel("Raw acceleration (counts)")
        plot_axis.grid(True, alpha=0.3)
        plot_axis.legend(loc="upper right")
    plot_axes[-1].set_xlabel("Nominal time (s)")
    figure.suptitle(_figure_title(data, result, "Vibration waveform"))
    return figure


def create_spectrum_figure(
    data: CaptureData,
    result: AnalysisResult,
    *,
    overlay_axes: bool = False,
) -> Figure:
    figure = Figure(figsize=(10, 6), constrained_layout=True)
    if overlay_axes:
        plot_axes = [figure.add_subplot(1, 1, 1)]
    else:
        plot_axes = [
            figure.add_subplot(len(result.selected_axes), 1, index + 1)
            for index in range(len(result.selected_axes))
        ]
    settings = result.settings
    frequency_mask = (
        (result.frequencies_hz >= settings.minimum_hz)
        & (result.frequencies_hz <= settings.maximum_hz)
    )
    for axis_name, plot_axis in zip(result.selected_axes, plot_axes):
        axes_to_draw = result.selected_axes if overlay_axes else (axis_name,)
        for selected_axis in axes_to_draw:
            amplitudes = result.spectra[selected_axis]
            plot_axis.plot(
                result.frequencies_hz[frequency_mask],
                amplitudes[frequency_mask],
                color=AXIS_COLORS[selected_axis],
                linewidth=0.9,
                label=selected_axis.upper(),
            )
            peaks = result.peaks[selected_axis]
            if peaks:
                plot_axis.scatter(
                    [peak.frequency_hz for peak in peaks],
                    [peak.amplitude_counts for peak in peaks],
                    color=AXIS_COLORS[selected_axis],
                    marker="x",
                    s=28,
                    zorder=3,
                    label=f"{selected_axis.upper()} peaks",
                )
        if not overlay_axes:
            plot_axis.set_ylabel(f"{axis_name.upper()} (counts)")
            plot_axis.set_title(f"{axis_name.upper()} axis")
        else:
            plot_axis.set_ylabel("Amplitude (raw counts)")
        plot_axis.grid(True, alpha=0.3)
        plot_axis.legend(loc="upper right")
        plot_axis.set_xlim(settings.minimum_hz, settings.maximum_hz)
    plot_axes[-1].set_xlabel("Frequency (Hz)")
    figure.suptitle(
        _figure_title(data, result, "One-sided Hann-window amplitude spectrum")
        + f"\n{settings.minimum_hz:g}–{settings.maximum_hz:g} Hz; "
        f"{result.resolution_hz:.4g} Hz resolution; "
        f"fundamental {settings.fundamental_hz:g} Hz"
    )
    return figure


def save_png(figure: Figure, path: str | Path, dpi: int = 150) -> Path:
    output = Path(path).expanduser()
    if dpi < 50 or dpi > 600:
        raise ValueError("PNG resolution must be between 50 and 600 DPI")
    figure.savefig(output, format="png", dpi=dpi, bbox_inches="tight")
    return output.resolve()
