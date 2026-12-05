"""Serial-device worker. All port access is confined to this QObject's thread."""

from __future__ import annotations

import csv
from pathlib import Path
import struct
import time

import serial
from serial.tools import list_ports
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .csv_output import CsvCapture
from .protocol import (
    COMMAND_ARM_TRIGGER,
    COMMAND_CONFIG,
    COMMAND_INFO,
    COMMAND_SELF_TEST,
    COMMAND_START,
    COMMAND_STATUS,
    COMMAND_STOP,
    EVENT_NAMES,
    FRAME_EVENT,
    FRAME_SAMPLES,
    TRIGGER_REASONS,
    DeviceClient,
    DeviceInfo,
    DeviceStatus,
    Frame,
    ProtocolError,
    decode_event,
    decode_info,
    decode_sample_block,
    decode_status,
    encode_config,
)


USB_VID = 0xCAFE
USB_PID = 0x4010
DEVICE_ID = 0xE5
STOP_DRAIN_TIMEOUT_S = 15.0
STATUS_REFRESH_S = 1.0


class DeviceWorker(QObject):
    ports_found = Signal(list)
    connected = Signal(object, object)
    disconnected = Signal()
    status_updated = Signal(object)
    state_changed = Signal(str)
    capture_started = Signal(str)
    progress_updated = Signal(object)
    event_received = Signal(str)
    capture_finished = Signal(object, bool, str)
    self_test_result = Signal(object)
    message = Signal(str)
    error = Signal(str)
    shutdown_complete = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._timer: QTimer | None = None
        self._serial = None
        self._client: DeviceClient | None = None
        self._info: DeviceInfo | None = None
        self._status: DeviceStatus | None = None
        self._capture: CsvCapture | None = None
        self._capture_state = "Disconnected"
        self._capture_mode = ""
        self._trigger_seen = False
        self._complete_seen = False
        self._output_failed = False
        self._unsaved_stream_warned = False
        self._stop_deadline: float | None = None
        self._next_status_at = 0.0
        self._stop_after_error = False

    @Slot()
    def initialize(self) -> None:
        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    @Slot()
    def scan_ports(self) -> None:
        try:
            ports = list(list_ports.comports())
            descriptions = [
                {
                    "device": item.device,
                    "description": item.description or item.device,
                    "manufacturer": item.manufacturer or "",
                    "product": item.product or "",
                    "vid": item.vid,
                    "pid": item.pid,
                }
                for item in ports
            ]
            self.ports_found.emit(descriptions)
            if self._client is not None:
                self.message.emit("Device is already connected.")
                return
            matches = [
                item.device for item in ports
                if item.vid == USB_VID and item.pid == USB_PID
            ]
            if len(matches) == 1:
                self.connect_port(matches[0])
            elif len(matches) > 1:
                self.message.emit(
                    "More than one device has the development USB ID. "
                    "Select the device to connect."
                )
            else:
                self.message.emit(
                    "No development-ID device found. Select a port manually "
                    "and choose Connect to probe it."
                )
        except Exception as exc:
            self.error.emit(f"Could not scan serial ports: {exc}")

    @Slot(str)
    def connect_port(self, port_name: str) -> None:
        if self._capture is not None:
            self.error.emit("Stop and finish the active capture before reconnecting.")
            return
        self._close_port()
        self.state_changed.emit("Connecting")
        try:
            self._serial = serial.Serial(
                port=port_name,
                baudrate=115200,
                timeout=0,
                write_timeout=1.0,
            )
            self._client = DeviceClient(self._serial)
            info_payload = self._client.command(COMMAND_INFO, timeout=2.0)
            info = decode_info(info_payload)
            if info.device_id != DEVICE_ID:
                raise ProtocolError(
                    f"Unexpected ADXL345 ID 0x{info.device_id:02X}; expected 0xE5"
                )
            status_payload = self._client.command(COMMAND_STATUS, timeout=2.0)
            status = decode_status(status_payload)
            if not status.sensor_present or status.sensor_fault:
                raise ProtocolError(
                    "Firmware reports the sensor absent or in a fault state"
                )
            self._info = info
            self._status = status
            self._unsaved_stream_warned = False
            self.connected.emit(info, status)
            self.status_updated.emit(status)
            self.state_changed.emit(status.state_name)
            self.message.emit(f"Connected to ADXL345 device on {port_name}.")
            if status.capture_state != 0:
                self.message.emit(
                    "The device was already capturing. This app did not start or log "
                    "that session; stop it from its originating host, then reconnect."
                )
        except Exception as exc:
            self._close_port()
            self.state_changed.emit("Disconnected")
            self.error.emit(f"Could not connect to {port_name}: {exc}")

    @Slot()
    def disconnect_device(self) -> None:
        if self._capture is not None:
            self.error.emit("Stop and finish the active capture before disconnecting.")
            return
        self._close_port()
        self.state_changed.emit("Disconnected")
        self.disconnected.emit()

    @Slot(object)
    def apply_configuration(self, config: dict) -> None:
        try:
            self._require_idle()
            self._send_configuration(config)
            self._refresh_status()
            self.message.emit("Configuration applied.")
        except Exception as exc:
            self.error.emit(f"Configuration was not applied: {exc}")

    @Slot(str, str, object, bool)
    def start_capture(
        self,
        output_path: str,
        mode: str,
        config: dict,
        overwrite: bool,
    ) -> None:
        capture: CsvCapture | None = None
        try:
            self._require_idle()
            self._send_configuration(config)
            command = COMMAND_START if mode == "continuous" else COMMAND_ARM_TRIGGER
            if mode not in ("continuous", "triggered"):
                raise ValueError(f"Unknown capture mode: {mode}")

            path = Path(output_path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            capture = CsvCapture(path, overwrite=overwrite)
            self._capture = capture
            self._capture_mode = mode
            self._trigger_seen = False
            self._complete_seen = False
            self._output_failed = False
            self._stop_deadline = None
            self._stop_after_error = False
            self._capture_state = "Continuous" if mode == "continuous" else "Armed"
            self._client_required().command(command, timeout=3.0, on_frame=self._dispatch_frame)
            if self._trigger_seen:
                self._capture_state = "Triggered"
            self._next_status_at = time.monotonic() + STATUS_REFRESH_S
            self.state_changed.emit(self._capture_state)
            self.capture_started.emit(mode)
            self.message.emit(
                f"{'Continuous capture started' if mode == 'continuous' else 'Trigger armed'}: "
                f"{capture.path}"
            )
        except Exception as exc:
            if capture is not None and self._capture is capture and self._client is not None:
                try:
                    status_payload = self._client.command(
                        COMMAND_STATUS,
                        timeout=2.0,
                        on_frame=self._dispatch_frame,
                    )
                    self._status = decode_status(status_payload)
                    self.status_updated.emit(self._status)
                    if self._status.capture_state != 0:
                        self._capture_state = self._status.state_name
                        self._trigger_seen = self._status.capture_state == 3
                        self._next_status_at = time.monotonic() + STATUS_REFRESH_S
                        self.state_changed.emit(self._capture_state)
                        self.capture_started.emit(mode)
                        self.error.emit(
                            f"Start command response failed ({exc}), but the device "
                            "reports an active capture. The CSV remains open; use Stop "
                            "to drain and close it."
                        )
                        return
                except Exception as status_error:
                    self._fail_connection(
                        f"Start outcome is unknown ({exc}); status reconciliation "
                        f"also failed: {status_error}"
                    )
                    return
            if capture is not None:
                try:
                    capture.close()
                except OSError as close_error:
                    self.error.emit(f"Could not close the CSV after start failure: {close_error}")
            self._capture = None
            self._capture_mode = ""
            self._capture_state = "Idle" if self._client is not None else "Disconnected"
            self.state_changed.emit(self._capture_state)
            self.error.emit(f"Could not start capture: {exc}")

    @Slot()
    def stop_capture(self) -> None:
        self._request_stop("Stopped by operator")

    @Slot()
    def run_self_test(self) -> None:
        try:
            self._require_idle()
            if self._status is None or self._status.odr_code not in (
                0x0A, 0x0B, 0x0C, 0x0D, 0x0F
            ):
                raise ValueError("Self-test requires an ODR of 100–800 Hz or 3,200 Hz")
            payload = self._client_required().command(
                COMMAND_SELF_TEST, timeout=6.0, on_frame=self._dispatch_frame
            )
            if len(payload) != 6:
                raise ProtocolError(f"Unexpected SELF_TEST response length: {len(payload)}")
            result = struct.unpack("<hhh", payload)
            self.self_test_result.emit(result)
            self.message.emit("Self-test returned raw stimulated-minus-baseline deltas.")
            self._refresh_status()
        except Exception as exc:
            self.error.emit(f"Self-test failed: {exc}")

    @Slot()
    def shutdown(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        if self._capture is not None:
            try:
                self._capture.close()
            except OSError as exc:
                self.error.emit(f"Could not close the CSV during shutdown: {exc}")
            self._capture = None
        self._close_port()
        self.shutdown_complete.emit()

    def _client_required(self) -> DeviceClient:
        if self._client is None:
            raise RuntimeError("No device is connected")
        return self._client

    def _require_idle(self) -> None:
        if self._client is None or self._status is None:
            raise RuntimeError("Connect to a device first")
        if self._status.capture_state != 0:
            raise RuntimeError(
                f"Device is {self._status.state_name}; configuration requires an idle device"
            )
        if self._capture is not None:
            raise RuntimeError("A capture is already active")
        if not self._status.sensor_present or self._status.sensor_fault:
            raise RuntimeError("Firmware reports the sensor absent or faulted")

    def _send_configuration(self, config: dict) -> None:
        body = encode_config(**config)
        self._client_required().command(
            COMMAND_CONFIG, body, timeout=3.0, on_frame=self._dispatch_frame
        )

    def _refresh_status(self) -> None:
        payload = self._client_required().command(
            COMMAND_STATUS, timeout=2.0, on_frame=self._dispatch_frame
        )
        self._status = decode_status(payload)
        self.status_updated.emit(self._status)
        self.state_changed.emit(self._status.state_name)

    def _dispatch_frame(self, frame: Frame) -> None:
        if frame.frame_type == FRAME_SAMPLES:
            block = decode_sample_block(frame.payload)
            if self._capture is None:
                if not self._unsaved_stream_warned:
                    self._unsaved_stream_warned = True
                    self.event_received.emit(
                        "Sample data received without an active CSV capture; "
                        "data is not being saved."
                    )
                return
            if self._output_failed:
                return
            try:
                self._capture.write_block(frame.sequence, block)
            except (OSError, ValueError, csv.Error) as exc:
                self._output_failed = True
                self._stop_after_error = True
                self.error.emit(f"CSV write failed; capture will be stopped: {exc}")
                return
            self.progress_updated.emit(self._capture.summary())
        elif frame.frame_type == FRAME_EVENT:
            event = decode_event(frame.payload)
            event_name = EVENT_NAMES.get(event.event_code, f"Unknown event {event.event_code}")
            if event.event_code == 2:
                self._trigger_seen = True
                self._capture_state = "Triggered"
                self.state_changed.emit(self._capture_state)
                reason = TRIGGER_REASONS.get(event.reason, f"reason {event.reason}")
                message = (
                    f"Trigger: {reason} at sample {event.sample_index}; "
                    f"detail {event.detail}"
                )
            elif event.event_code == 1:
                message = f"Sensor interrupt at sample {event.sample_index}; mask 0x{event.detail:02X}"
            elif event.event_code == 3:
                self._complete_seen = True
                message = (
                    f"Capture complete at sample {event.sample_index}; "
                    f"firmware drop count {event.detail}"
                )
            elif event.event_code == 4:
                message = (
                    f"Data loss event at sample {event.sample_index}; "
                    f"detail {event.detail}"
                )
            else:
                message = (
                    f"{event_name} at sample {event.sample_index}; "
                    f"reason {event.reason}, detail {event.detail}"
                )
            self.event_received.emit(message)

    @Slot()
    def _poll(self) -> None:
        if self._client is None:
            return
        try:
            for frame in self._client.poll_frames():
                self._dispatch_frame(frame)

            if self._stop_after_error and self._capture is not None:
                self._request_stop("CSV write failure")

            if self._complete_seen and self._capture is not None:
                self._finish_capture(not self._output_failed, "Capture complete")
                return

            if self._stop_deadline is not None and time.monotonic() >= self._stop_deadline:
                self._finish_capture(False, "Timed out while draining stopped capture")
                return

            if self._capture is not None and time.monotonic() >= self._next_status_at:
                self._refresh_status()
                self._next_status_at = time.monotonic() + STATUS_REFRESH_S
                if self._complete_seen:
                    self._finish_capture(not self._output_failed, "Capture complete")
        except Exception as exc:
            self._fail_connection(f"Device communication failed: {exc}")

    def _request_stop(self, reason: str) -> None:
        if self._capture is None or self._capture_state in ("Stopping", "Draining"):
            return
        previous_state = self._capture_state
        self._capture_state = "Stopping"
        self.state_changed.emit(self._capture_state)
        try:
            self._client_required().command(
                COMMAND_STOP, timeout=3.0, on_frame=self._dispatch_frame
            )
            if previous_state == "Armed" and not self._trigger_seen:
                self._finish_capture(False, f"{reason}; cancelled before trigger")
                return
            if self._complete_seen:
                self._finish_capture(not self._output_failed, reason)
                return
            self._capture_state = "Draining"
            self._stop_deadline = time.monotonic() + STOP_DRAIN_TIMEOUT_S
            self.state_changed.emit(self._capture_state)
        except Exception as exc:
            self._fail_connection(f"Could not stop capture: {exc}")

    def _finish_capture(self, clean: bool, reason: str) -> None:
        capture = self._capture
        if capture is None:
            return
        close_error = ""
        try:
            capture.close()
        except OSError as exc:
            clean = False
            close_error = f"CSV close failed: {exc}"
        summary = capture.summary()
        if self._status is not None:
            summary["firmware_dropped_samples"] = self._status.dropped_samples
            summary["fifo_overruns"] = self._status.fifo_overruns
        self._capture = None
        self._capture_mode = ""
        self._trigger_seen = False
        self._complete_seen = False
        self._output_failed = False
        self._stop_after_error = False
        self._stop_deadline = None
        self._capture_state = "Idle"
        self._unsaved_stream_warned = False
        self.state_changed.emit(self._capture_state)
        if close_error:
            reason = f"{reason}; {close_error}"
        self.capture_finished.emit(summary, clean, reason)
        try:
            self._refresh_status()
        except Exception as exc:
            self.error.emit(f"Capture ended, but final status could not be read: {exc}")

    def _fail_connection(self, reason: str) -> None:
        if self._capture is not None:
            capture = self._capture
            try:
                capture.close()
            except OSError as exc:
                reason = f"{reason}; CSV close failed: {exc}"
            self.capture_finished.emit(capture.summary(), False, reason)
            self._capture = None
        self._close_port()
        self._capture_state = "Disconnected"
        self.state_changed.emit(self._capture_state)
        self.disconnected.emit()
        self.error.emit(reason)

    def _close_port(self) -> None:
        port = self._serial
        self._client = None
        self._serial = None
        self._info = None
        self._status = None
        if port is not None and port.is_open:
            port.close()
