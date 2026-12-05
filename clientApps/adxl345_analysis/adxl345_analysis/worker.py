"""Background CSV loading and analysis jobs for the desktop application."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from .analysis import AnalysisSettings, SelectionHasGaps, analyze_capture
from .csv_data import CaptureData, load_capture


class AnalysisWorker(QObject):
    capture_loaded = Signal(object)
    analysis_ready = Signal(object)
    quality_warning = Signal(int, int)
    operation_started = Signal(str)
    operation_finished = Signal()
    error = Signal(str)
    shutdown_complete = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._data: CaptureData | None = None

    @Slot(str)
    def load_csv(self, path: str) -> None:
        self.operation_started.emit("Loading CSV…")
        try:
            data = load_capture(Path(path))
            self._data = data
            self.capture_loaded.emit(data)
        except Exception as exc:
            self.error.emit(f"Could not load CSV: {exc}")
        finally:
            self.operation_finished.emit()

    @Slot(object)
    def analyze(self, settings: AnalysisSettings) -> None:
        if self._data is None:
            self.error.emit("Open a CSV file before running analysis.")
            return
        self.operation_started.emit("Calculating FFT…")
        try:
            result = analyze_capture(self._data, settings)
            self.analysis_ready.emit(result)
        except SelectionHasGaps as exc:
            self.quality_warning.emit(len(exc.breaks), exc.missing_samples)
        except Exception as exc:
            self.error.emit(f"Analysis failed: {exc}")
        finally:
            self.operation_finished.emit()

    @Slot()
    def shutdown(self) -> None:
        self._data = None
        self.shutdown_complete.emit()
