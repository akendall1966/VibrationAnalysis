import argparse
import csv
from pathlib import Path
import sys

import numpy as np


AXES = ("x", "y", "z")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Check an ADXL345 logger CSV and calculate its amplitude spectrum."
    )
    parser.add_argument("csv_file", type=Path, help="sample CSV created by adxl345_logger.py")
    parser.add_argument(
        "-o",
        "--spectrum",
        type=Path,
        help="output spectrum CSV (default: <input>_spectrum.csv)",
    )
    parser.add_argument("--start-sec", type=float, help="include samples from this nominal time")
    parser.add_argument("--end-sec", type=float, help="include samples through this nominal time")
    parser.add_argument("--min-hz", type=float, default=5.0, help="lowest peak-search frequency")
    parser.add_argument("--max-hz", type=float, default=800.0, help="highest spectrum frequency")
    parser.add_argument(
        "--fundamental",
        type=float,
        default=75.0,
        help="frequency for the harmonic summary (default: 75 Hz)",
    )
    parser.add_argument("--harmonics", type=int, default=8, help="number of harmonics to report")
    parser.add_argument("--top", type=int, default=10, help="number of strongest peaks per axis")
    args = parser.parse_args()

    if args.start_sec is not None and args.start_sec < 0:
        parser.error("--start-sec cannot be negative")
    if args.end_sec is not None and args.end_sec <= 0:
        parser.error("--end-sec must be greater than zero")
    if (args.start_sec is not None and args.end_sec is not None
            and args.end_sec <= args.start_sec):
        parser.error("--end-sec must be greater than --start-sec")
    if args.min_hz < 0 or args.max_hz <= args.min_hz:
        parser.error("frequency limits must satisfy 0 <= --min-hz < --max-hz")
    if args.fundamental <= 0 or args.harmonics <= 0 or args.top <= 0:
        parser.error("--fundamental, --harmonics, and --top must be positive")
    if args.spectrum is None:
        args.spectrum = args.csv_file.with_name(
            args.csv_file.stem + "_spectrum.csv"
        )
    return args


def load_samples(args):
    indices = []
    times = []
    axes = {axis: [] for axis in AXES}
    sample_rate = None
    expected_index = None
    gap_count = 0
    loss_blocks = set()

    with args.csv_file.open("r", newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        required = {
            "sample_index", "nominal_time_s", "sample_rate_hz", "block_flags",
            "x_raw", "y_raw", "z_raw", "frame_sequence",
        }
        missing = required.difference(reader.fieldnames or ())
        if missing:
            raise ValueError("CSV is missing columns: " + ", ".join(sorted(missing)))

        for row in reader:
            index = int(row["sample_index"])
            nominal_time = float(row["nominal_time_s"])
            rate = float(row["sample_rate_hz"])
            if sample_rate is None:
                sample_rate = rate
            elif abs(rate - sample_rate) > 0.001:
                raise ValueError("CSV contains inconsistent sample rates")

            if expected_index is not None and index != expected_index:
                gap_count += abs(index - expected_index)
            expected_index = index + 1
            if int(row["block_flags"]) & 0x01:
                loss_blocks.add(row["frame_sequence"])

            if args.start_sec is not None and nominal_time < args.start_sec:
                continue
            if args.end_sec is not None and nominal_time > args.end_sec:
                continue

            indices.append(index)
            times.append(nominal_time)
            for axis in AXES:
                axes[axis].append(int(row[f"{axis}_raw"]))

    if sample_rate is None or not indices:
        raise ValueError("No samples found in the selected time interval")
    if len(indices) < 4:
        raise ValueError("At least four samples are required for an FFT")
    return (
        np.asarray(indices, dtype=np.uint32),
        np.asarray(times, dtype=np.float64),
        {axis: np.asarray(values, dtype=np.float64) for axis, values in axes.items()},
        sample_rate,
        gap_count,
        len(loss_blocks),
    )


def amplitude_spectrum(values, sample_rate):
    count = len(values)
    window = np.hanning(count)
    centered = values - np.mean(values)
    transformed = np.fft.rfft(centered * window)
    amplitude = np.abs(transformed) / np.sum(window)
    if count % 2 == 0:
        amplitude[1:-1] *= 2.0
    else:
        amplitude[1:] *= 2.0
    frequencies = np.fft.rfftfreq(count, d=1.0 / sample_rate)
    return frequencies, amplitude


def local_peaks(frequencies, amplitude, minimum_hz, maximum_hz):
    candidates = np.flatnonzero(
        (frequencies >= minimum_hz) & (frequencies <= maximum_hz)
    )
    return [
        index for index in candidates
        if index > 0
        and index < len(amplitude) - 1
        and amplitude[index] >= amplitude[index - 1]
        and amplitude[index] >= amplitude[index + 1]
    ]


def main():
    args = parse_args()
    indices, times, axes, sample_rate, gap_count, loss_blocks = load_samples(args)
    sample_count = len(indices)
    resolution_hz = sample_rate / sample_count
    nyquist_hz = sample_rate / 2.0
    maximum_hz = min(args.max_hz, nyquist_hz)

    if gap_count:
        print(f"WARNING: found {gap_count} missing/duplicate sample indices.", file=sys.stderr)
    if loss_blocks:
        print(
            f"WARNING: {loss_blocks} sample frame(s) have the firmware data-loss flag.",
            file=sys.stderr,
        )

    spectra = {}
    for axis in AXES:
        frequencies, amplitudes = amplitude_spectrum(axes[axis], sample_rate)
        spectra[axis] = amplitudes

    with args.spectrum.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(("frequency_hz", "x_amp_counts", "y_amp_counts", "z_amp_counts"))
        for index, frequency in enumerate(frequencies):
            writer.writerow(
                (
                    f"{frequency:.6f}",
                    f"{spectra['x'][index]:.9g}",
                    f"{spectra['y'][index]:.9g}",
                    f"{spectra['z'][index]:.9g}",
                )
            )

    duration = (indices[-1] - indices[0]) / sample_rate
    print(f"Samples: {sample_count}; nominal rate: {sample_rate:g} Hz")
    print(
        f"Interval: {times[0]:.3f}-{times[-1]:.3f} s; "
        f"FFT resolution: {resolution_hz:.4f} Hz; Nyquist: {nyquist_hz:.1f} Hz"
    )
    print(
        f"Raw-count range: X {np.ptp(axes['x']):.1f}, "
        f"Y {np.ptp(axes['y']):.1f}, Z {np.ptp(axes['z']):.1f}"
    )
    print(f"Spectrum written to: {args.spectrum}")
    if duration <= 0:
        print("WARNING: sample indices do not span a positive time interval.", file=sys.stderr)

    print("\nStrongest peaks (frequency Hz, amplitude counts):")
    for axis in AXES:
        peaks = local_peaks(
            frequencies, spectra[axis], args.min_hz, maximum_hz
        )
        peaks.sort(key=lambda index: spectra[axis][index], reverse=True)
        print(f"{axis.upper()}:")
        for index in peaks[:args.top]:
            print(f"  {frequencies[index]:9.3f} Hz  {spectra[axis][index]:.3f}")

    tolerance_hz = max(2.0 * resolution_hz, 1.0)
    print(
        f"\nExpected harmonics of {args.fundamental:g} Hz "
        f"(+/-{tolerance_hz:.3g} Hz):"
    )
    for harmonic in range(1, args.harmonics + 1):
        target_hz = args.fundamental * harmonic
        if target_hz > maximum_hz:
            break
        lower = max(args.min_hz, target_hz - tolerance_hz)
        upper = min(maximum_hz, target_hz + tolerance_hz)
        band = np.flatnonzero((frequencies >= lower) & (frequencies <= upper))
        if len(band) == 0:
            continue
        values = []
        for axis in AXES:
            index = band[np.argmax(spectra[axis][band])]
            values.append(
                f"{axis.upper()} {frequencies[index]:.2f} Hz/"
                f"{spectra[axis][index]:.3f}"
            )
        print(f"  {target_hz:7.2f} Hz: " + ", ".join(values))


if __name__ == "__main__":
    main()
