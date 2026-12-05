# ADXL345 Vibration Analysis

Offline desktop application for inspecting the datalogger's CSV captures,
calculating Hann-windowed FFT amplitude spectra, viewing waveform and spectrum
plots, and exporting plot images as PNG.

## Install and run

From the project root in PowerShell:

```powershell
py -m pip install -r .\clientApps\adxl345_analysis\requirements.txt
Set-Location .\clientApps\adxl345_analysis
py -m adxl345_analysis.app
```

Open a CSV created by `Testing\adxl345_logger.py`, choose a time interval and
axes, set the frequency range and optional harmonic settings, and select
**Analyze**. If the selected sample indices contain gaps or duplicates, the
app will warn that the FFT assumes uniform spacing and ask before proceeding.
It does not interpolate missing samples.

The time plot uses nominal seconds and raw signed counts. The FFT uses the
nominal sample rate and reports one-sided amplitude in raw counts. It does not
convert values to calibrated g. Use the plot toolbar to zoom/pan, then export
the current plot or both plot tabs as PNG. Existing PNGs are not replaced
without confirmation.

## Tests

From the `clientApps\adxl345_analysis` folder:

```powershell
py -m unittest discover -s .\tests -v
```

The analysis is intended for one capture per CSV. Check file quality warnings
for sample-index discontinuities and firmware data-loss flags before interpreting
spectral results. The block timestamp is not used as a per-sample timebase.
