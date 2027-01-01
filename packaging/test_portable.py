"""GUI event-loop smoke checks run on the native build host."""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["MGV_TEST_MODE"] = "1"

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from mgv import portable
from mgv.lifecycle import default_image
from mgv.portable import ImageCycle, PortableWindow


app = QApplication(["MGV portable smoke"])
app.setQuitOnLastWindowClosed(False)


def process_events_for(seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)


with tempfile.TemporaryDirectory(prefix="mgv-portable-smoke-") as scratch:
    os.environ["MGV_HOME"] = str(Path(scratch) / "state")
    service = {"running": False}

    def start_service(_image: object, *, visual_only: bool = False) -> tuple[bool, str]:
        service["running"] = True
        return True, "MGV service started (GUI smoke)."

    def stop_service() -> tuple[bool, str]:
        service["running"] = False
        return True, "MGV service stopped (GUI smoke)."

    portable.start_background = start_service
    portable.is_running = lambda: service["running"]
    portable.stop_background = stop_service
    window = PortableWindow()
    window.show()
    assert hashlib.sha256(window.image_path.read_bytes()).hexdigest().upper() == (
        "46BA38B15C2A8EA0ED163C2C2F607BCEB10A346CE4AE32C2FD048A3249198D4A"
    )
    window.show_image()
    first_popup = window.popup
    assert first_popup is not None and first_popup.isVisible()
    window.show_image()
    assert window.popup is first_popup
    first_popup.close()
    assert not first_popup.isVisible()
    # Deliver one cycle tick after dismissal, then test real timer cadence below.
    window.cycle_timer.timeout.emit()
    assert window.popup is first_popup and first_popup.isVisible(), "dismissed image did not return on the next cycle"
    window.cycle.pause()

    calls = []
    timer = QTimer()
    cycle = ImageCycle(timer, lambda: calls.append("show"), 1)
    timer.setInterval(20)
    cycle.start()
    assert len(calls) == 1
    process_events_for(0.2)
    cycle.pause()
    assert len(calls) >= 2, f"periodic timer did not fire after startup ({len(calls)} calls)"
    stopped_count = len(calls)
    process_events_for(0.07)
    assert len(calls) == stopped_count, "paused image timer fired again"

    window.stop_service()
    assert not service["running"], "Stop MGV left the GUI smoke service running"
    window.close()
    assert not service["running"], "closing the portable app left MGV running"

print(f"Portable GUI smoke passed; exact image={default_image()}")
