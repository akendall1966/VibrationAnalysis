"""PySide6 offline CSV vibration analysis application."""

from __future__ import annotations

from pathlib import Path
import sys

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .analysis import AnalysisResult, AnalysisSettings
from .csv_data import AXES, CaptureData
from .plots import create_spectrum_figure, create_waveform_figure, save_png
from .worker import AnalysisWorker


class AnalysisWindow(QMainWindow):
    load_requested = Signal(str)
    analyze_requested = Signal(object)
    shutdown_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ADXL345 Vibration Analysis")
        self.resize(1250, 900)
        self._data: CaptureData | None = None
        self._result: AnalysisResult | None = None
        self._busy = False
        self._waveform_figure: Figure | None = None
        self._spectrum_figure: Figure | None = None

        self._build_ui()
        self._worker_thread = QThread(self)
        self._worker = AnalysisWorker()
        self._worker.moveToThread(self._worker_thread)
        self.load_requested.connect(self._worker.load_csv)
        self.analyze_requested.connect(self._worker.analyze)
        self.shutdown_requested.connect(self._worker.shutdown)
        self._worker.capture_loaded.connect(self._on_capture_loaded)
        self._worker.analysis_ready.connect(self._on_analysis_ready)
        self._worker.quality_warning.connect(self._on_quality_warning)
        self._worker.operation_started.connect(self._on_operation_started)
        self._worker.operation_finished.connect(self._on_operation_finished)
        self._worker.error.connect(self._on_error)
        self._worker.shutdown_complete.connect(
            self._worker_thread.quit, Qt.ConnectionType.DirectConnection
        )
        self._worker_thread.start()
        self._set_controls()

    def _build_ui(self) -> None:
        root = QWidget(self)
        main_layout = QVBoxLayout(root)

        file_row = QHBoxLayout()
        self.open_button = QPushButton("Open CSV…")
        self.file_label = QLabel("No capture loaded")
        self.file_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        file_row.addWidget(self.open_button)
        file_row.addWidget(self.file_label, 1)
        main_layout.addLayout(file_row)

        self.capture_summary = QLabel("Open a datalogger CSV to inspect and analyze it.")
        self.capture_summary.setWordWrap(True)
        main_layout.addWidget(self.capture_summary)

        controls_box = QGroupBox("Analysis selection")
        controls_layout = QHBoxLayout(controls_box)
        interval_form = QFormLayout()
        self.start_time_spin = self._float_spin(0, 1_000_000_000, 0, 6)
        self.end_time_spin = self._float_spin(0, 1_000_000_000, 1, 6)
        interval_form.addRow("Start time (s):", self.start_time_spin)
        interval_form.addRow("End time (s):", self.end_time_spin)
        controls_layout.addLayout(interval_form)

        frequency_form = QFormLayout()
        self.minimum_hz_spin = self._float_spin(0, 100000, 5, 3)
        self.maximum_hz_spin = self._float_spin(0.001, 100000, 800, 3)
        self.fundamental_spin = self._float_spin(0.001, 100000, 75, 3)
        self.harmonics_spin = self._int_spin(1, 100, 8)
        self.peaks_spin = self._int_spin(1, 100, 10)
        frequency_form.addRow("Minimum frequency (Hz):", self.minimum_hz_spin)
        frequency_form.addRow("Maximum frequency (Hz):", self.maximum_hz_spin)
        frequency_form.addRow("Fundamental (Hz):", self.fundamental_spin)
        frequency_form.addRow("Harmonics:", self.harmonics_spin)
        frequency_form.addRow("Peaks per axis:", self.peaks_spin)
        controls_layout.addLayout(frequency_form)

        axes_box = QGroupBox("Axes")
        axes_layout = QVBoxLayout(axes_box)
        self.axis_checks = {axis: QCheckBox(axis.upper()) for axis in AXES}
        for checkbox in self.axis_checks.values():
            checkbox.setChecked(True)
            axes_layout.addWidget(checkbox)
        self.overlay_check = QCheckBox("Overlay axes")
        axes_layout.addWidget(self.overlay_check)
        controls_layout.addWidget(axes_box)

        actions_layout = QVBoxLayout()
        self.analyze_button = QPushButton("Analyze")
        self.export_current_button = QPushButton("Export current plot as PNG…")
        self.export_all_button = QPushButton("Export both plots as PNG…")
        self.dpi_spin = self._int_spin(50, 600, 150)
        dpi_form = QFormLayout()
        dpi_form.addRow("PNG DPI:", self.dpi_spin)
        actions_layout.addWidget(self.analyze_button)
        actions_layout.addWidget(self.export_current_button)
        actions_layout.addWidget(self.export_all_button)
        actions_layout.addLayout(dpi_form)
        actions_layout.addStretch(1)
        controls_layout.addLayout(actions_layout)
        main_layout.addWidget(controls_box)

        self.plot_tabs = QTabWidget()
        self.waveform_page, self.waveform_layout = self._make_plot_page()
        self.spectrum_page, self.spectrum_layout = self._make_plot_page()
        self.plot_tabs.addTab(self.waveform_page, "Waveform")
        self.plot_tabs.addTab(self.spectrum_page, "FFT spectrum")
        main_layout.addWidget(self.plot_tabs, 1)

        results_box = QGroupBox("Results and data quality")
        results_layout = QVBoxLayout(results_box)
        self.results_text = QTextEdit()
        self.results_text.setReadOnly(True)
        self.results_text.setMaximumHeight(190)
        self.results_text.setPlaceholderText(
            "FFT resolution, peak frequencies, harmonic summary, and quality warnings."
        )
        results_layout.addWidget(self.results_text)
        main_layout.addWidget(results_box)

        self.setCentralWidget(root)
        self.statusBar().showMessage("Ready")
        self.open_button.clicked.connect(self._open_csv)
        self.analyze_button.clicked.connect(self._analyze)
        self.export_current_button.clicked.connect(self._export_current)
        self.export_all_button.clicked.connect(self._export_all)
        self.overlay_check.toggled.connect(self._redraw_plots)

    @staticmethod
    def _float_spin(minimum: float, maximum: float, value: float, decimals: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(minimum, maximum)
        spin.setDecimals(decimals)
        spin.setValue(value)
        spin.setKeyboardTracking(False)
        return spin

    @staticmethod
    def _int_spin(minimum: int, maximum: int, value: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        return spin

    @staticmethod
    def _make_plot_page() -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        placeholder = QLabel("Load a CSV and run analysis to display this plot.")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(placeholder)
        return page, layout

    def _open_csv(self) -> None:
        initial = str(self._data.path) if self._data else str(Path.cwd())
        path, _ = QFileDialog.getOpenFileName(
            self, "Open datalogger CSV", initial, "CSV files (*.csv);;All files (*.*)"
        )
        if path:
            self.load_requested.emit(path)

    @Slot(object)
    def _on_capture_loaded(self, data: CaptureData) -> None:
        self._data = data
        self._result = None
        self.file_label.setText(str(data.path))
        range_text = (
            f"±{data.range_g:g} g (code {data.range_code})"
            if data.range_g is not None and data.range_code is not None
            else "range metadata unavailable"
        )
        format_text = (
            f"data format {data.data_format}"
            if data.data_format is not None
            else "data format unavailable"
        )
        self.capture_summary.setText(
            f"{data.sample_count:,} samples | {data.sample_rate_hz:g} Hz nominal | "
            f"{data.start_time_s:.6f}–{data.end_time_s:.6f} s "
            f"({data.duration_s:.6f} s) | {range_text} | {format_text}"
        )
        self.start_time_spin.setRange(data.start_time_s, data.end_time_s)
        self.end_time_spin.setRange(data.start_time_s, data.end_time_s)
        self.start_time_spin.setValue(data.start_time_s)
        self.end_time_spin.setValue(data.end_time_s)

        nyquist = data.sample_rate_hz / 2.0
        self.minimum_hz_spin.setRange(0, nyquist)
        self.maximum_hz_spin.setRange(0.001, nyquist)
        minimum = min(5.0, nyquist / 2.0)
        maximum = min(800.0, nyquist)
        if maximum <= minimum:
            minimum = 0.0
        self.minimum_hz_spin.setValue(minimum)
        self.maximum_hz_spin.setValue(maximum)
        self.fundamental_spin.setRange(min(0.001, nyquist), nyquist)
        self.fundamental_spin.setValue(min(75.0, nyquist))

        quality = [
            f"File: {data.path}",
            f"Rows: {data.sample_count:,}; nominal rate: {data.sample_rate_hz:g} Hz; "
            f"FFT Nyquist: {nyquist:g} Hz.",
        ]
        if data.index_breaks:
            quality.append(
                f"WARNING: {len(data.index_breaks)} sample-index discontinuity "
                f"(missing samples: {data.missing_sample_count}). Select a contiguous "
                "interval or explicitly confirm analysis with gaps."
            )
            kinds = sorted({item.kind for item in data.index_breaks})
            quality.append("Index issues: " + ", ".join(kinds) + ".")
        if data.loss_flagged_frame_count:
            quality.append(
                f"WARNING: {data.loss_flagged_frame_count} frame(s) have firmware "
                "data-loss flags."
            )
        if data.range_g is None or data.range_code is None:
            quality.append("Range metadata is incomplete; sample values remain raw counts.")
        self.results_text.setPlainText("\n".join(quality))
        self._clear_plots()
        self._set_controls()
        self.statusBar().showMessage("CSV loaded; choose an interval and analyze.")

    @Slot(object)
    def _on_analysis_ready(self, result: AnalysisResult) -> None:
        self._result = result
        self._redraw_plots()
        self.results_text.setPlainText(self._format_results(result))
        self.plot_tabs.setCurrentIndex(1)
        self._set_controls()
        self.statusBar().showMessage(
            f"Analysis complete: {result.sample_count:,} samples; "
            f"{result.resolution_hz:.6g} Hz resolution."
        )

    @Slot(int, int)
    def _on_quality_warning(self, discontinuities: int, missing_samples: int) -> None:
        answer = QMessageBox.warning(
            self,
            "Sample-index discontinuities",
            f"The selected interval contains {discontinuities} index "
            f"discontinuity/discontinuities ({missing_samples} missing samples).\n\n"
            "The FFT assumes uniformly spaced retained rows. Missing samples will "
            "not be interpolated; the result may be inaccurate. Analyze anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._request_analysis(allow_gaps=True)

    @Slot(str)
    def _on_operation_started(self, message: str) -> None:
        self._busy = True
        self.statusBar().showMessage(message)
        self._set_controls()

    @Slot()
    def _on_operation_finished(self) -> None:
        self._busy = False
        self._set_controls()

    @Slot(str)
    def _on_error(self, message: str) -> None:
        self.statusBar().showMessage(message, 15000)
        QMessageBox.critical(self, "Analysis error", message)

    def _analyze(self) -> None:
        self._request_analysis(allow_gaps=False)

    def _request_analysis(self, *, allow_gaps: bool) -> None:
        selected_axes = tuple(
            axis for axis, checkbox in self.axis_checks.items() if checkbox.isChecked()
        )
        settings = AnalysisSettings(
            start_time_s=self.start_time_spin.value(),
            end_time_s=self.end_time_spin.value(),
            axes=selected_axes,
            minimum_hz=self.minimum_hz_spin.value(),
            maximum_hz=self.maximum_hz_spin.value(),
            fundamental_hz=self.fundamental_spin.value(),
            harmonic_count=self.harmonics_spin.value(),
            peak_count=self.peaks_spin.value(),
            allow_gaps=allow_gaps,
        )
        self.analyze_requested.emit(settings)

    def _format_results(self, result: AnalysisResult) -> str:
        lines = [
            f"Selected samples: {result.sample_count:,} | "
            f"Rate: {result.sample_rate_hz:g} Hz | "
            f"Resolution: {result.resolution_hz:.6g} Hz | "
            f"Nyquist: {result.nyquist_hz:g} Hz",
            f"Interval: {result.start_time_s:.6f}–{result.end_time_s:.6f} s | "
            f"Axes: {', '.join(axis.upper() for axis in result.selected_axes)}",
        ]
        for axis in result.selected_axes:
            axis_peaks = result.peaks[axis]
            peak_text = ", ".join(
                f"{peak.frequency_hz:.3f} Hz / {peak.amplitude_counts:.3g} counts"
                for peak in axis_peaks
            ) or "no local peaks in search range"
            lines.append(f"{axis.upper()} strongest peaks: {peak_text}")

        if result.harmonics:
            tolerance = max(2.0 * result.resolution_hz, 1.0)
            lines.append(
                f"Harmonics of {result.settings.fundamental_hz:g} Hz "
                f"(±{tolerance:.3g} Hz tolerance):"
            )
            for harmonic in result.harmonics:
                details = []
                for axis in result.selected_axes:
                    peak = harmonic.axis_peaks.get(axis)
                    if peak is None:
                        details.append(f"{axis.upper()}: no bin")
                    else:
                        details.append(
                            f"{axis.upper()} {peak.frequency_hz:.3f} Hz/"
                            f"{peak.amplitude_counts:.3g} counts"
                        )
                lines.append(
                    f"  {harmonic.harmonic_number}× {harmonic.target_frequency_hz:g} Hz: "
                    + ", ".join(details)
                )
        lines.extend(f"WARNING: {warning}" for warning in result.warnings)
        return "\n".join(lines)

    def _redraw_plots(self, *_args) -> None:
        if self._data is None or self._result is None:
            return
        overlay = self.overlay_check.isChecked()
        self._waveform_figure = create_waveform_figure(
            self._data, self._result, overlay_axes=overlay
        )
        self._spectrum_figure = create_spectrum_figure(
            self._data, self._result, overlay_axes=overlay
        )
        self._show_figure(
            self.waveform_layout, self._waveform_figure
        )
        self._show_figure(
            self.spectrum_layout, self._spectrum_figure
        )
        self._set_controls()

    @staticmethod
    def _show_figure(layout: QVBoxLayout, figure: Figure) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        canvas = FigureCanvasQTAgg(figure)
        toolbar = NavigationToolbar2QT(canvas, layout.parentWidget())
        layout.addWidget(toolbar)
        layout.addWidget(canvas, 1)
        canvas.draw()

    def _clear_plots(self) -> None:
        self._waveform_figure = None
        self._spectrum_figure = None
        for layout in (self.waveform_layout, self.spectrum_layout):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            placeholder = QLabel("Run analysis to display this plot.")
            placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(placeholder)

    def _export_current(self) -> None:
        figure = (
            self._waveform_figure
            if self.plot_tabs.currentIndex() == 0
            else self._spectrum_figure
        )
        if figure is None or self._data is None:
            return
        suffix = "waveform" if self.plot_tabs.currentIndex() == 0 else "spectrum"
        default = self._data.path.with_name(
            f"{self._data.path.stem}_{suffix}.png"
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "Export plot as PNG", str(default), "PNG images (*.png)"
        )
        if path:
            self._save_one_figure(figure, path)

    def _export_all(self) -> None:
        if (self._waveform_figure is None or self._spectrum_figure is None
                or self._data is None):
            return
        default = self._data.path.with_name(f"{self._data.path.stem}_analysis.png")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export plots as PNG", str(default), "PNG images (*.png)"
        )
        if not path:
            return
        base = Path(path).expanduser()
        if base.suffix.lower() == ".png":
            base = base.with_suffix("")
        outputs = (
            base.with_name(f"{base.name}_waveform.png"),
            base.with_name(f"{base.name}_spectrum.png"),
        )
        existing = [str(output) for output in outputs if output.exists()]
        if existing and not self._confirm_overwrite("\n".join(existing)):
            return
        try:
            save_png(self._waveform_figure, outputs[0], self.dpi_spin.value())
            save_png(self._spectrum_figure, outputs[1], self.dpi_spin.value())
            self.statusBar().showMessage(
                f"Exported plots: {outputs[0]} and {outputs[1]}", 15000
            )
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.critical(self, "PNG export failed", str(exc))

    def _save_one_figure(self, figure: Figure, path: str) -> None:
        output = Path(path).expanduser()
        if output.suffix.lower() != ".png":
            output = output.with_suffix(".png")
        if output.exists() and not self._confirm_overwrite(str(output)):
            return
        try:
            saved = save_png(figure, output, self.dpi_spin.value())
            self.statusBar().showMessage(f"Exported PNG: {saved}", 15000)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.critical(self, "PNG export failed", str(exc))

    def _confirm_overwrite(self, paths: str) -> bool:
        answer = QMessageBox.question(
            self,
            "Replace existing image(s)?",
            f"These file(s) already exist:\n{paths}\n\nReplace them?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _set_controls(self) -> None:
        loaded = self._data is not None
        self.open_button.setEnabled(not self._busy)
        self.analyze_button.setEnabled(loaded and not self._busy)
        has_figures = self._result is not None
        self.export_current_button.setEnabled(has_figures and not self._busy)
        self.export_all_button.setEnabled(has_figures and not self._busy)
        for widget in (
            self.start_time_spin,
            self.end_time_spin,
            self.minimum_hz_spin,
            self.maximum_hz_spin,
            self.fundamental_spin,
            self.harmonics_spin,
            self.peaks_spin,
            self.overlay_check,
        ):
            widget.setEnabled(loaded and not self._busy)
        for checkbox in self.axis_checks.values():
            checkbox.setEnabled(loaded and not self._busy)
        self.dpi_spin.setEnabled(has_figures and not self._busy)

    def closeEvent(self, event) -> None:
        self.shutdown_requested.emit()
        if not self._worker_thread.wait(5000):
            event.ignore()
            return
        event.accept()


def main() -> int:
    application = QApplication(sys.argv)
    window = AnalysisWindow()
    window.show()
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
