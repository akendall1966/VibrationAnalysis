# ADXL345 CSV Analysis App — Architecture Proposal

## 1. Purpose

Create a desktop application for exploring captures produced by the RP2040
ADXL345 datalogger. An operator should be able to open a sample CSV, inspect
capture quality, select a time interval and axes, calculate an FFT-based
amplitude spectrum, view waveform and frequency plots, and export plots as PNG
images.

The first release is an offline analysis tool. It does not connect to the
sensor, alter CSV data, or replace the existing command-line analysis workflow.

## 2. Existing data and analysis

The logger writes one row per sample using the 13-column schema documented in
[`adxl345_datalogger/README.md`](./adxl345_datalogger/README.md):

`sample_index, nominal_time_s, block_timestamp_us, sample_rate_hz, range_g, range_code, data_format, frame_sequence, block_sample_offset, block_flags, x_raw, y_raw, z_raw`

`x_raw`, `y_raw`, and `z_raw` are signed raw sensor counts. `nominal_time_s` is
reconstructed from sample index and nominal ODR. `block_timestamp_us` is a
FIFO-service/block timestamp, not an individual sample timestamp. The analysis
app should use sample index and nominal ODR as its uniform sampling reference,
and must not treat block timestamps as per-sample times or label raw counts as
calibrated acceleration.

[`Testing/analyze_adxl345.py`](../Testing/analyze_adxl345.py) already validates
required columns, supports start/end time selection, calculates a Hann-windowed
one-sided amplitude spectrum with NumPy, writes spectrum CSV, reports dominant
peaks, and summarizes harmonics around a configurable fundamental (75 Hz by
default). The app should reuse these established analysis choices and preserve
the existing command-line tool as a scriptable option.

## 3. Recommended implementation

Build a separate Python desktop package under `clientApps`, using **PySide6**
for the UI, **NumPy** for CSV-backed sample arrays and FFT calculations, and
**Matplotlib** with its Qt canvas for interactive plots and PNG export. This
keeps retrospective analysis independent of serial capture while sharing the
Python ecosystem already used by the datalogger.

```text
PySide6 main window
  ├─ CSV open / file metadata / quality warnings
  ├─ Time interval, axis, and spectrum controls
  ├─ Waveform and FFT plot tabs
  ├─ Peak and harmonic results
  └─ PNG export controls
          │
          ▼
Analysis controller
  ├─ CSV schema and value validation
  ├─ Selection and gap-quality assessment
  ├─ FFT / peak / harmonic calculations (NumPy)
  └─ Plot model and export (Matplotlib)
```

Keep parsing, numerical analysis, and plotting logic independent of Qt widgets.
Load and analyze files in a worker thread so large captures do not freeze the
window. Send progress, results, and errors back to the UI through Qt signals.
For plotting very large captures, decimate only the displayed waveform; retain
the original selected samples for FFT calculations.

## 4. User workflow and UI

1. Select **Open CSV** and load a capture from the datalogger.
2. Display the file path, row/sample count, nominal rate, captured time span,
   selected range and format metadata, and a data-quality summary.
3. Choose an analysis interval using start/end seconds or an interactive
   waveform selection. Default to the full capture.
4. Choose X, Y, Z, or multiple axes to plot. Provide a configurable frequency
   range, with the upper limit constrained to Nyquist; start with 5–800 Hz when
   available, consistent with the current analysis script.
5. Run analysis and show the time waveform, amplitude spectrum, dominant peak
   list, and (optionally) a harmonic summary.
6. Export the visible plot or all plot views as PNG files.

### Main window layout

- **File and capture summary:** Open/reload CSV, file name, sample count, sample
  rate, duration, range, data format, and CSV validation status.
- **Interval and axes:** Start/end time inputs, a waveform range selector, and
  X/Y/Z visibility controls.
- **Analysis settings:** Frequency minimum/maximum, optional fundamental
  frequency and harmonic count, peak count, and an explicit analysis action.
- **Plot area:** Tabs for time waveform and frequency spectrum. Each plot has
  labelled axes, units, grid, legend, and pan/zoom interaction. Offer separate
  axes or overlaid axes; keep axis colours consistent between plots.
- **Results and quality:** Resolution, Nyquist frequency, strongest peaks by
  axis, harmonic amplitudes, missing-index count, loss-flagged blocks, and
  warnings.
- **Export:** Save the current plot as PNG and export all views to a selected
  folder (or a user-selected base filename). Never silently overwrite existing
  images.

## 5. CSV validation and data-quality behavior

Require these columns for plotting and analysis:

- `sample_index`, `nominal_time_s`, `sample_rate_hz`
- `block_flags`, `frame_sequence`
- `x_raw`, `y_raw`, `z_raw`

Use `range_g`, `range_code`, and `data_format` when present for display
metadata; allow a clear validation error if optional descriptive columns are
absent. Reject unreadable files, missing required columns, invalid numeric
values, non-finite times/rates, zero or inconsistent sample rates, and empty
selections with actionable messages.

FFT assumes uniformly spaced samples. Check sample-index continuity and ordering
for the selected interval, and inspect `block_flags` for firmware data-loss
flags. Do not silently sort, interpolate, or pretend missing samples are
uniformly spaced. If there are gaps or duplicates, warn clearly and require the
operator to select a contiguous segment or explicitly proceed with a prominent
quality warning. Show loss-flagged block counts even when sample indices appear
continuous.

Restrict a selection to one capture/file at a time in the first release. Logger
sample indices restart for each capture; combining files requires explicit
alignment and is outside this proposal's initial scope.

## 6. FFT and results behavior

For each selected axis:

1. Use the selected contiguous samples and the nominal sample rate from the
   CSV. Verify the reported rate is consistent throughout the selection.
2. Subtract the signal mean to remove the DC offset.
3. Apply a Hann window (the current script's default and initial app default).
4. Calculate `rfft`; normalize magnitude by the window sum to produce a
   one-sided amplitude spectrum in raw counts. Double non-DC positive-frequency
   bins, excluding the Nyquist bin for even sample counts.
5. Calculate frequency bins from the actual selected sample count and rate.
   Display frequency resolution (`sample_rate / sample_count`) and Nyquist
   frequency. Do not imply that display interpolation or zero-padding, if ever
   added, improves physical frequency resolution.

The spectrum plot should show frequency in Hz and amplitude in raw counts.
Support linear amplitude on the initial release; a logarithmic display can be
added later with carefully labelled reference units. Keep the time plot in
nominal seconds and raw counts. Any conversion to g should be a separate,
explicit feature requiring a documented scaling/calibration choice.

Peak detection should reuse the current local-maximum approach and let users
choose the search band and number of displayed peaks. The optional harmonic
summary should expose fundamental frequency, harmonic count, and tolerance;
show the selected peak frequency and amplitude per axis. Identify its tolerance
and avoid presenting nearby FFT bins as precise physical measurements beyond
the data's resolution.

Allow at least four selected samples, matching the existing script's minimum,
but display a warning when a short interval yields coarse frequency resolution.
Keep analysis errors and warnings distinct from valid low-amplitude results.

## 7. PNG export

- Export the currently visible waveform or spectrum plot as PNG.
- Offer **Export all plots** for the selected interval, producing clearly named
  waveform and spectrum images.
- Use a save dialog, default to the input CSV's directory and basename, and
  confirm before overwriting.
- Export at a configurable DPI (150 default; 300 suitable for reports), with
  readable titles, legends, axis labels, units, grid, and selected interval
  included. The exported figure should not contain application chrome.
- Treat export failures (invalid path, permission error, or rendering error) as
  visible UI errors and leave the open analysis intact.

An optional spectrum CSV export can preserve compatibility with the current
`*_spectrum.csv` output, but PNG plot export is the required first-release
deliverable.

## 8. Proposed package and dependencies

```text
clientApps/
  adxl345_analysis/
    README.md
    requirements.txt
    adxl345_analysis/
      __init__.py
      app.py
      csv_data.py
      analysis.py
      plots.py
    tests/
      test_csv_data.py
      test_analysis.py
      test_plot_export.py
```

Dependencies: Python 3.10+, PySide6, NumPy, and Matplotlib. Use the existing
[`Testing/analyze_adxl345.py`](../Testing/analyze_adxl345.py) as the numerical
behavior reference; avoid maintaining separate, divergent FFT formulas between
the UI and CLI.

## 9. Delivery and validation plan

1. Extract or reuse the CSV validation and FFT/peak calculations in a
   testable, UI-independent analysis module.
2. Implement CSV loading, sample-rate and sample-index checks, interval
   selection, and visible quality warnings.
3. Add waveform and FFT plotting, axis selection, frequency limits, peak
   results, and harmonic summary.
4. Add PNG export for individual plots and the complete plot set, including
   overwrite confirmation and error reporting.
5. Add focused tests:
   - Parse the existing logger CSV schema and reject missing/invalid columns.
   - Analyze a synthetic sine wave and verify peak frequency and amplitude
     within the selected record's FFT-bin resolution.
   - Detect index gaps, duplicates, inconsistent rates, and loss flags.
   - Export PNGs and verify that the files are non-empty and valid images.
   - Smoke-test UI startup and file-load/analysis interaction without hardware.
6. Validate the output against the existing CLI using
   `Testing/vibration.csv`; compare FFT bins and major peaks, then inspect PNG
   legibility at screen and report resolution.

## 10. Scope and limitations

- Initial release is offline and supports the current datalogger CSV format.
- Raw-count plots and FFT amplitudes are the default; no calibration, filtering,
  order tracking, or pass/fail vibration standard is implied.
- The default FFT is a single-window spectrum, not a time-varying spectrogram.
  A spectrogram may be considered later if users need to inspect changing
  vibration signatures within a capture.
- Gaps and firmware loss flags remain visible and are never silently repaired.
- PNGs describe the selected interval and settings so exported results can be
  interpreted separately from the interactive application.
