"""Manually launched, self-contained desktop application for removable media."""

from __future__ import annotations

import os
import sys
from typing import Callable

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QCloseEvent, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import cli
from .lifecycle import app_home, default_image, file_lock, is_running, start_background, stop_background


class ImageCycle:
    """Use one timer and at most one scheduled image callback."""

    def __init__(self, timer: QTimer, callback: Callable[[], None], interval_seconds: int) -> None:
        self.timer = timer
        self.callback = callback
        self.active = False
        self.timer.timeout.connect(self.callback)
        self.timer.setInterval(interval_seconds * 1000)

    def start(self) -> None:
        if self.active:
            return
        self.active = True
        self.callback()
        self.timer.start()

    def set_interval(self, seconds: int) -> None:
        self.timer.setInterval(seconds * 1000)

    def pause(self) -> None:
        self.active = False
        self.timer.stop()

    def resume(self) -> None:
        self.start()


class ImagePopup(QDialog):
    """Keep one popup instance reusable after the user closes its window."""

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.hide()


class PortableWindow(QWidget):
    """User-controlled periodic image display with one visible popup at most."""

    DISPLAY_SECONDS = 15

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MGV — Maui Goomba Virus")
        self.setMinimumSize(420, 560)
        self.setStyleSheet(
            "QWidget { background: #17110f; color: #f1e7dc; }"
            "QLabel#brand { color: #f0b26e; font-size: 18px; font-weight: 700; }"
            "QPushButton { padding: 8px 12px; }"
        )
        self.image_path = default_image()
        self.setWindowIcon(QIcon(str(self.image_path)))
        self.pixmap = QPixmap(str(self.image_path))
        if self.pixmap.isNull():
            raise OSError(f"MGV could not load its bundled image: {self.image_path}")

        self.popup: QDialog | None = None
        self.popup_hide_timer: QTimer | None = None
        self.paused = False
        self.cleanup_requested = False
        self.status = QLabel("Starting MGV…")
        self.status.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        preview = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        preview.setPixmap(
            self.pixmap.scaled(280, 292, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        )
        layout.addWidget(preview, alignment=Qt.AlignmentFlag.AlignCenter)
        brand = QLabel("MAUI GOOMBA VIRUS", objectName="brand", alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(brand)
        instructions = QLabel(
            "The image appears in one window at a time. Close a display to dismiss it; pause reminders or quit here to stop.",
            alignment=Qt.AlignmentFlag.AlignCenter,
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)

        interval_row = QHBoxLayout()
        interval_row.addStretch(1)
        interval_row.addWidget(QLabel("Repeat every"))
        self.interval = QComboBox()
        for seconds in (30, 60, 120, 300):
            self.interval.addItem(f"{seconds} seconds", seconds)
        self.interval.setCurrentIndex(1)
        self.interval.currentIndexChanged.connect(self.change_interval)
        interval_row.addWidget(self.interval)
        interval_row.addStretch(1)
        layout.addLayout(interval_row)

        buttons = QHBoxLayout()
        self.pause_button = QPushButton("Pause reminders")
        self.pause_button.clicked.connect(self.toggle_pause)
        buttons.addWidget(self.pause_button)
        show_button = QPushButton("Show now")
        show_button.clicked.connect(self.show_image)
        buttons.addWidget(show_button)
        stop_button = QPushButton("Stop MGV")
        stop_button.clicked.connect(self.stop_service)
        buttons.addWidget(stop_button)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        quit_button = QPushButton("Quit and stop MGV")
        quit_button.clicked.connect(self.quit)
        layout.addWidget(quit_button)
        uninstall_button = QPushButton("Uninstall MGV and clean local data")
        uninstall_button.clicked.connect(self.request_uninstall)
        layout.addWidget(uninstall_button)

        self.cycle_timer = QTimer(self)
        self.cycle = ImageCycle(self.cycle_timer, self.show_image, int(self.interval.currentData()))
        self.start_service()
        self.cycle.start()

    def start_service(self) -> None:
        if is_running():
            self.status.setText("MGV desktop identity is already running.")
            return
        started, message = start_background(self.image_path, visual_only=True)
        self.status.setText(message)
        if not started and not is_running():
            QMessageBox.critical(self, "MGV could not start", message)

    def change_interval(self, _index: int) -> None:
        self.cycle.set_interval(int(self.interval.currentData()))

    def toggle_pause(self) -> None:
        if self.paused:
            self.paused = False
            self.pause_button.setText("Pause reminders")
            self.cycle.resume()
        else:
            self.paused = True
            self.pause_button.setText("Resume reminders")
            self.cycle.pause()
            if self.popup is not None:
                self.popup.hide()

    def show_image(self) -> None:
        if self.popup is None:
            popup = ImagePopup(self, Qt.WindowType.Window)
            self.popup = popup
            popup.setWindowTitle("MGV")
            popup.setStyleSheet("QDialog { background: #17110f; }")
            image_label = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
            image_label.setPixmap(self.pixmap)
            popup_layout = QVBoxLayout(popup)
            popup_layout.setContentsMargins(10, 10, 10, 10)
            popup_layout.addWidget(image_label)
            self.popup_hide_timer = QTimer(popup)
            self.popup_hide_timer.setSingleShot(True)
            self.popup_hide_timer.timeout.connect(popup.hide)
        self.popup.show()
        self.popup.raise_()
        # Deliberately don't activate the window or steal keyboard focus.
        self.popup_hide_timer.start(self.DISPLAY_SECONDS * 1000)

    def stop_service(self) -> None:
        if not is_running():
            self.status.setText("MGV desktop identity is stopped.")
            return
        stopped, message = stop_background()
        self.status.setText(message)
        if stopped:
            self.cycle.pause()
            if self.popup is not None:
                self.popup.hide()
        else:
            QMessageBox.critical(self, "MGV did not stop", message)

    def quit(self) -> None:
        self.close()

    def request_uninstall(self) -> None:
        answer = QMessageBox.question(
            self,
            "Uninstall MGV",
            "Stop MGV and remove its per-user runtime data from this computer? The USB copy will remain on the drive.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if is_running():
            stopped, message = stop_background()
            self.status.setText(message)
            if not stopped and is_running():
                QMessageBox.critical(self, "MGV did not stop", message)
                return
        self.cycle.pause()
        self.cleanup_requested = True
        self.close()

    def closeEvent(self, event: object) -> None:
        self.cycle.pause()
        if self.popup is not None:
            self.popup.hide()
        if is_running():
            stopped, message = stop_background()
            if not stopped and is_running():
                QMessageBox.critical(self, "MGV did not stop", message)
                event.ignore()
                return
        event.accept()


def run_portable() -> int:
    app = QApplication(sys.argv[:1])
    app.setApplicationName("MGV")
    app.setQuitOnLastWindowClosed(True)
    try:
        home = app_home()
        home.mkdir(parents=True, exist_ok=True)
        with file_lock(home / "portable-ui.lock") as acquired:
            if not acquired:
                QMessageBox.information(None, "MGV is open", "MGV's portable control window is already open.")
                return 0
            try:
                window = PortableWindow()
            except OSError as exc:
                QMessageBox.critical(None, "MGV image error", str(exc))
                return 1
            window.show()
            smoke_seconds = os.environ.get("MGV_PORTABLE_SMOKE_SECONDS", "")
            if smoke_seconds.isdigit() and int(smoke_seconds) > 0:
                QTimer.singleShot(int(smoke_seconds) * 1000, window.close)
            result = app.exec()
            cleanup_requested = window.cleanup_requested
        if cleanup_requested:
            if getattr(sys, "frozen", False) and sys.stdout is None:
                sys.stdout = open(os.devnull, "w", encoding="utf-8")
            if getattr(sys, "frozen", False) and sys.stderr is None:
                sys.stderr = open(os.devnull, "w", encoding="utf-8")
            return cli.main(["uninstall"])
        return result
    except OSError as exc:
        QMessageBox.critical(None, "MGV cannot use this computer", f"MGV could not create its user data: {exc}")
        return 1


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        # Frozen builds relaunch themselves with the internal service arguments.
        if getattr(sys, "frozen", False):
            if sys.stdout is None:
                sys.stdout = open(os.devnull, "w", encoding="utf-8")
            if sys.stderr is None:
                sys.stderr = open(os.devnull, "w", encoding="utf-8")
        return cli.main(arguments)
    return run_portable()


if __name__ == "__main__":
    raise SystemExit(main())
