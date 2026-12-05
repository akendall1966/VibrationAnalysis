"""PySide6 desktop interface for the RP2040 ADXL345 logger."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys

from PySide6.QtCore import QElapsedTimer, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .protocol import EVENT_BITS, ODR_HZ, RANGE_G
from .worker import DeviceWorker


class MainWindow(QMainWindow):
    scan_requested = Signal()
    connect_requested = Signal(str)
    disconnect_requested = Signal()
    apply_requested = Signal(object)
    start_requested = Signal(str, str, object, bool)
    stop_requested = Signal()
    self_test_requested = Signal()
    shutdown_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ADXL345 RP2040 Datalogger")
        self.resize(900, 760)
        self._connected = False
        self._capture_owned = False
        self._state = "Disconnected"
        self._device_info = None
        self._device_status = None
        self._capture_elapsed = QElapsedTimer()

        self._build_ui()
        self._worker_thread = QThread(self)
        self._worker = DeviceWorker()
        self._worker.moveToThread(self._worker_thread)
        self.scan_requested.connect(self._worker.scan_ports)
        self.connect_requested.connect(self._worker.connect_port)
        self.disconnect_requested.connect(self._worker.disconnect_device)
        self.apply_requested.connect(self._worker.apply_configuration)
        self.start_requested.connect(self._worker.start_capture)
        self.stop_requested.connect(self._worker.stop_capture)
        self.self_test_requested.connect(self._worker.run_self_test)
        self.shutdown_requested.connect(self._worker.shutdown)
        self._worker_thread.started.connect(self._worker.initialize)
        self._worker_thread.started.connect(self._worker.scan_ports)
        self._worker.ports_found.connect(self._on_ports_found)
        self._worker.connected.connect(self._on_connected)
        self._worker.disconnected.connect(self._on_disconnected)
        self._worker.status_updated.connect(self._on_status)
        self._worker.state_changed.connect(self._on_state_changed)
        self._worker.capture_started.connect(self._on_capture_started)
        self._worker.progress_updated.connect(self._on_progress)
        self._worker.event_received.connect(self._append_log)
        self._worker.capture_finished.connect(self._on_capture_finished)
        self._worker.self_test_result.connect(self._on_self_test)
        self._worker.message.connect(self._append_log)
        self._worker.error.connect(self._on_error)
        self._worker.shutdown_complete.connect(
            self._worker_thread.quit, Qt.ConnectionType.DirectConnection
        )
        self._worker_thread.start()

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(250)
        self._elapsed_timer.timeout.connect(self._update_elapsed)
        self._elapsed_timer.start()
        self._refresh_controls()

    def _build_ui(self) -> None:
        root = QWidget(self)
        layout = QVBoxLayout(root)

        device_box = QGroupBox("Device")
        device_layout = QGridLayout(device_box)
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(390)
        self.scan_button = QPushButton("Rescan")
        self.connect_button = QPushButton("Connect")
        self.device_label = QLabel("Not connected")
        self.state_label = QLabel("Disconnected")
        self.sensor_label = QLabel("Sensor: —")
        device_layout.addWidget(QLabel("Serial port:"), 0, 0)
        device_layout.addWidget(self.port_combo, 0, 1)
        device_layout.addWidget(self.scan_button, 0, 2)
        device_layout.addWidget(self.connect_button, 0, 3)
        device_layout.addWidget(QLabel("Device:"), 1, 0)
        device_layout.addWidget(self.device_label, 1, 1, 1, 3)
        device_layout.addWidget(QLabel("State:"), 2, 0)
        device_layout.addWidget(self.state_label, 2, 1)
        device_layout.addWidget(self.sensor_label, 2, 2, 1, 2)
        layout.addWidget(device_box)

        settings_box = QGroupBox("Acquisition configuration")
        settings_layout = QGridLayout(settings_box)
        left_form = QFormLayout()
        right_form = QFormLayout()

        self.odr_combo = QComboBox()
        for code, rate in enumerate(ODR_HZ):
            self.odr_combo.addItem(f"{rate:g} Hz (code 0x{code:02X})", code)
        self.odr_combo.setCurrentIndex(15)

        self.range_combo = QComboBox()
        for code, value in enumerate(RANGE_G):
            self.range_combo.addItem(f"±{value} g", code)
        self.range_combo.setCurrentIndex(3)

        self.watermark_spin = self._spin_box(1, 31, 16)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Continuous", "continuous")
        self.mode_combo.addItem("Triggered", "triggered")

        self.threshold_spin = self._spin_box(0, 65535, 0)
        self.pre_spin = self._spin_box(0, 8191, 320)
        self.post_spin = self._spin_box(0, 8191, 3200)
        self.duration_label = QLabel()

        left_form.addRow("Output data rate:", self.odr_combo)
        left_form.addRow("Measurement range:", self.range_combo)
        left_form.addRow("FIFO watermark:", self.watermark_spin)
        left_form.addRow("Capture mode:", self.mode_combo)
        right_form.addRow("Software threshold (raw counts):", self.threshold_spin)
        right_form.addRow("Pre-trigger samples:", self.pre_spin)
        right_form.addRow("Post-trigger samples:", self.post_spin)
        right_form.addRow("Trigger window:", self.duration_label)
        settings_layout.addLayout(left_form, 0, 0)
        settings_layout.addLayout(right_form, 0, 1)

        self.event_checks: dict[str, QCheckBox] = {}
        event_layout = QHBoxLayout()
        for name in EVENT_BITS:
            checkbox = QCheckBox(name)
            self.event_checks[name] = checkbox
            event_layout.addWidget(checkbox)
        event_box = QGroupBox("ADXL345 event trigger sources (fixed firmware thresholds)")
        event_box.setLayout(event_layout)
        settings_layout.addWidget(event_box, 1, 0, 1, 2)

        settings_actions = QHBoxLayout()
        self.apply_button = QPushButton("Apply configuration")
        self.self_test_button = QPushButton("Run sensor self-test")
        settings_actions.addWidget(self.apply_button)
        settings_actions.addWidget(self.self_test_button)
        settings_actions.addStretch(1)
        settings_layout.addLayout(settings_actions, 2, 0, 1, 2)
        layout.addWidget(settings_box)

        output_box = QGroupBox("CSV output")
        output_layout = QHBoxLayout(output_box)
        self.output_edit = QLineEdit()
        default_name = f"adxl345_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        self.output_edit.setText(str(Path.cwd() / default_name))
        self.browse_button = QPushButton("Browse…")
        output_layout.addWidget(self.output_edit, 1)
        output_layout.addWidget(self.browse_button)
        layout.addWidget(output_box)

        capture_actions = QHBoxLayout()
        self.start_button = QPushButton("Start continuous capture")
        self.stop_button = QPushButton("Stop capture")
        self.stop_button.setEnabled(False)
        capture_actions.addWidget(self.start_button)
        capture_actions.addWidget(self.stop_button)
        self.elapsed_label = QLabel("Elapsed: 00:00:00")
        capture_actions.addStretch(1)
        capture_actions.addWidget(self.elapsed_label)
        layout.addLayout(capture_actions)

        status_box = QGroupBox("Capture status")
        status_layout = QGridLayout(status_box)
        self.counter_label = QLabel("Samples: 0 | Blocks: 0 | Gaps: 0")
        self.last_sample_label = QLabel("Latest XYZ: —")
        self.loss_label = QLabel("Firmware drops: 0 | FIFO overruns: 0")
        status_layout.addWidget(self.counter_label, 0, 0, 1, 2)
        status_layout.addWidget(self.last_sample_label, 1, 0)
        status_layout.addWidget(self.loss_label, 1, 1)
        layout.addWidget(status_box)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(170)
        self.log_view.setPlaceholderText("Device messages and capture events appear here.")
        layout.addWidget(self.log_view, 1)
        self.setCentralWidget(root)
        self.statusBar().showMessage("Ready")

        self.scan_button.clicked.connect(self.scan_requested.emit)
        self.connect_button.clicked.connect(self._connect_or_disconnect)
        self.apply_button.clicked.connect(self._apply_configuration)
        self.start_button.clicked.connect(self._start_capture)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.self_test_button.clicked.connect(self.self_test_requested.emit)
        self.browse_button.clicked.connect(self._browse_output)
        self.mode_combo.currentIndexChanged.connect(self._refresh_controls)
        self.odr_combo.currentIndexChanged.connect(self._update_trigger_duration)
        self.pre_spin.valueChanged.connect(self._update_trigger_duration)
        self.post_spin.valueChanged.connect(self._update_trigger_duration)
        self._update_trigger_duration()

    @staticmethod
    def _spin_box(minimum: int, maximum: int, value: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        spin.setGroupSeparatorShown(True)
        return spin

    def _connect_or_disconnect(self) -> None:
        if self._connected:
            self.disconnect_requested.emit()
            return
        port_name = self.port_combo.currentData()
        if not port_name:
            QMessageBox.warning(self, "No port selected", "Select a serial port first.")
            return
        self.connect_requested.emit(str(port_name))

    @Slot(list)
    def _on_ports_found(self, ports: list) -> None:
        selected = self.port_combo.currentData()
        self.port_combo.clear()
        for item in ports:
            detail = item["description"]
            if item["vid"] is not None and item["pid"] is not None:
                detail += f" (VID:PID {item['vid']:04X}:{item['pid']:04X})"
            self.port_combo.addItem(f"{item['device']} — {detail}", item["device"])
        if selected:
            index = self.port_combo.findData(selected)
            if index >= 0:
                self.port_combo.setCurrentIndex(index)
        self._refresh_controls()

    @Slot(object, object)
    def _on_connected(self, info, status) -> None:
        self._connected = True
        self._device_info = info
        self.device_label.setText(
            f"Firmware {info.firmware_major}.{info.firmware_minor} | "
            f"ADXL345 ID 0x{info.device_id:02X} | Ring {info.ring_capacity} samples | "
            f"INT GPIO {info.interrupt_gpio}"
        )
        self._on_status(status)
        self._append_log(
            f"Connected; firmware maximum nominal rate is "
            f"{info.maximum_rate_millihz / 1000:g} Hz."
        )
        if status.capture_state != 0:
            self._append_log(
                f"Device is already {status.state_name.lower()}; this app cannot "
                "save or stop a session started by another host."
            )
        self._refresh_controls()

    @Slot()
    def _on_disconnected(self) -> None:
        self._connected = False
        self._capture_owned = False
        self._device_info = None
        self._device_status = None
        self.device_label.setText("Not connected")
        self.sensor_label.setText("Sensor: —")
        self._state = "Disconnected"
        self.state_label.setText(self._state)
        self._refresh_controls()

    @Slot(object)
    def _on_status(self, status) -> None:
        if self._device_status is None:
            self._load_configuration(status)
        self._device_status = status
        self.sensor_label.setText(
            "Sensor: present" if status.sensor_present and not status.sensor_fault
            else "Sensor: FAULT / unavailable"
        )
        self.loss_label.setText(
            f"Device sample index: {status.sample_index:,} | "
            f"Firmware drops: {status.dropped_samples:,} | "
            f"FIFO overruns: {status.fifo_overruns:,} | "
            f"FIFO: {status.fifo_occupancy}"
        )
        self._refresh_controls()

    @Slot(str)
    def _on_capture_started(self, _mode: str) -> None:
        self._capture_owned = True
        self._refresh_controls()

    def _load_configuration(self, status) -> None:
        self.odr_combo.setCurrentIndex(status.odr_code)
        self.range_combo.setCurrentIndex(status.range_code)
        self.watermark_spin.setValue(status.watermark)
        self.threshold_spin.setValue(status.trigger_threshold_counts)
        self.pre_spin.setValue(status.pre_trigger_samples)
        self.post_spin.setValue(status.post_trigger_samples)
        for name, checkbox in self.event_checks.items():
            checkbox.setChecked(bool(status.event_mask & EVENT_BITS[name]))
        self._update_trigger_duration()

    @Slot(str)
    def _on_state_changed(self, state: str) -> None:
        previous = self._state
        self._state = state
        self.state_label.setText(state)
        if state in ("Continuous", "Armed") and previous != state:
            self._capture_elapsed.start()
        self._refresh_controls()

    @Slot(object)
    def _on_progress(self, summary: dict) -> None:
        self.counter_label.setText(
            f"Samples: {summary['samples']:,} | Blocks: {summary['blocks']:,} | "
            f"Index gaps: {summary['gaps']:,} "
            f"(missing samples: {summary['missing_samples']:,})"
        )
        last_sample = summary["last_sample"]
        if last_sample:
            self.last_sample_label.setText(f"Latest XYZ: {last_sample}")

    @Slot(object, bool, str)
    def _on_capture_finished(self, summary: dict, clean: bool, reason: str) -> None:
        self._capture_owned = False
        status = "Complete" if clean else "INCOMPLETE"
        self._append_log(
            f"{status}: {reason}. Saved {summary['samples']:,} samples in "
            f"{summary['blocks']:,} blocks to {summary['path']}. "
            f"Index gaps: {summary['gaps']:,}; missing samples: "
            f"{summary['missing_samples']:,}; loss-flag blocks: "
            f"{summary['loss_flag_blocks']:,}; firmware drops: "
            f"{summary.get('firmware_dropped_samples', 'unknown')}; FIFO overruns: "
            f"{summary.get('fifo_overruns', 'unknown')}."
        )
        self.counter_label.setText(
            f"Samples: {summary['samples']:,} | Blocks: {summary['blocks']:,} | "
            f"Index gaps: {summary['gaps']:,} "
            f"(missing samples: {summary['missing_samples']:,})"
        )
        self.statusBar().showMessage(f"{status}: {summary['path']}", 15000)
        self._refresh_controls()

    @Slot(object)
    def _on_self_test(self, result: tuple[int, int, int]) -> None:
        QMessageBox.information(
            self,
            "ADXL345 self-test result",
            "Raw stimulated-minus-baseline deltas (not a pass/fail verdict):\n\n"
            f"X: {result[0]} counts\nY: {result[1]} counts\nZ: {result[2]} counts",
        )

    @Slot(str)
    def _append_log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.append(f"[{stamp}] {message}")
        self.statusBar().showMessage(message, 8000)

    @Slot(str)
    def _on_error(self, message: str) -> None:
        self._append_log(f"ERROR: {message}")

    def _get_configuration(self) -> dict:
        event_mask = 0
        for name, checkbox in self.event_checks.items():
            if checkbox.isChecked():
                event_mask |= EVENT_BITS[name]
        return {
            "odr_code": int(self.odr_combo.currentData()),
            "range_code": int(self.range_combo.currentData()),
            "watermark": self.watermark_spin.value(),
            "event_mask": event_mask,
            "trigger_threshold_counts": self.threshold_spin.value(),
            "pre_trigger_samples": self.pre_spin.value(),
            "post_trigger_samples": self.post_spin.value(),
        }

    def _apply_configuration(self) -> None:
        if not self._validate_configuration(for_capture=False):
            return
        self.apply_requested.emit(self._get_configuration())

    def _start_capture(self) -> None:
        if not self._validate_configuration(for_capture=True):
            return
        path_text = self.output_edit.text().strip()
        if not path_text:
            QMessageBox.warning(self, "CSV destination required", "Choose an output CSV path.")
            return
        path = Path(path_text).expanduser()
        overwrite = False
        if path.exists():
            answer = QMessageBox.question(
                self,
                "Replace existing file?",
                f"The file already exists:\n{path}\n\nReplace it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            overwrite = True
        self.counter_label.setText("Samples: 0 | Blocks: 0 | Gaps: 0")
        self.last_sample_label.setText("Latest XYZ: —")
        self.start_requested.emit(
            str(path),
            str(self.mode_combo.currentData()),
            self._get_configuration(),
            overwrite,
        )

    def _validate_configuration(self, *, for_capture: bool) -> bool:
        config = self._get_configuration()
        if config["pre_trigger_samples"] + config["post_trigger_samples"] >= 8192:
            QMessageBox.warning(
                self, "Invalid trigger window",
                "Pre-trigger plus post-trigger samples must total less than 8,192.",
            )
            return False
        if for_capture and self.mode_combo.currentData() == "triggered":
            has_sensor_event = bool(config["event_mask"])
            has_software_threshold = config["trigger_threshold_counts"] > 0
            if not has_sensor_event and not has_software_threshold:
                QMessageBox.warning(
                    self, "No trigger source",
                    "Enable at least one ADXL345 event or set a software threshold.",
                )
                return False
        return True

    def _browse_output(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Choose CSV output", self.output_edit.text(), "CSV files (*.csv)"
        )
        if path:
            self.output_edit.setText(path)

    def _update_trigger_duration(self) -> None:
        rate = ODR_HZ[int(self.odr_combo.currentData())]
        pre_seconds = self.pre_spin.value() / rate
        post_seconds = self.post_spin.value() / rate
        self.duration_label.setText(
            f"{pre_seconds:.3g} s pre + {post_seconds:.3g} s post"
        )

    def _refresh_controls(self, *_args) -> None:
        idle = self._connected and self._state == "Idle"
        active = self._connected and self._state in (
            "Continuous", "Armed", "Triggered", "Stopping", "Draining"
        )
        self.port_combo.setEnabled(not self._connected)
        self.scan_button.setEnabled(not self._connected)
        self.connect_button.setEnabled(
            self._connected or self.port_combo.count() > 0
        )
        self.connect_button.setText("Disconnect" if self._connected else "Connect")
        self.mode_combo.setEnabled(idle)
        config_enabled = idle
        for widget in (
            self.odr_combo, self.range_combo, self.watermark_spin,
            self.threshold_spin, self.pre_spin, self.post_spin,
            self.apply_button,
        ):
            widget.setEnabled(config_enabled)
        triggered = config_enabled and self.mode_combo.currentData() == "triggered"
        self.threshold_spin.setEnabled(triggered)
        self.pre_spin.setEnabled(triggered)
        self.post_spin.setEnabled(triggered)
        for checkbox in self.event_checks.values():
            checkbox.setEnabled(triggered)
        self.start_button.setEnabled(idle)
        self.start_button.setText(
            "Arm trigger" if self.mode_combo.currentData() == "triggered"
            else "Start continuous capture"
        )
        self.stop_button.setEnabled(active and self._capture_owned)
        supported_self_test_rate = (
            self._device_status is not None
            and self._device_status.odr_code in (0x0A, 0x0B, 0x0C, 0x0D, 0x0F)
        )
        self.self_test_button.setEnabled(idle and supported_self_test_rate)
        self.browse_button.setEnabled(not active)
        self.output_edit.setEnabled(not active)

    def _update_elapsed(self) -> None:
        if self._capture_elapsed.isValid() and self._state in (
            "Continuous", "Armed", "Triggered", "Stopping", "Draining"
        ):
            seconds = self._capture_elapsed.elapsed() // 1000
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            self.elapsed_label.setText(f"Elapsed: {hours:02}:{minutes:02}:{seconds:02}")

    def closeEvent(self, event) -> None:
        if self._capture_owned and self._state in (
            "Continuous", "Armed", "Triggered", "Stopping", "Draining"
        ):
            QMessageBox.warning(
                self,
                "Capture or operation in progress",
                "Stop the capture and wait for it to finish before closing the app.",
            )
            event.ignore()
            return
        self.shutdown_requested.emit()
        if not self._worker_thread.wait(6000):
            event.ignore()
            return
        event.accept()


def main() -> int:
    application = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
