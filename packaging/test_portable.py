"""GUI event-loop smoke checks run on the native build host."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["MGV_TEST_MODE"] = "1"

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from mgv.lifecycle import default_image, is_running
from mgv.portable import ImageCycle, PortableWindow


app = QApplication(["MGV portable smoke"])
app.setQuitOnLastWindowClosed(False)
with tempfile.TemporaryDirectory(prefix="mgv-portable-smoke-") as scratch:
    os.environ["MGV_HOME"] = str(Path(scratch) / "state")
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
    window.cycle_timer.setInterval(20)
    QTimer.singleShot(10, window.cycle_timer.timeout.emit)
    QTimer.singleShot(70, app.quit)
    app.exec()
    assert window.popup is first_popup and first_popup.isVisible(), "dismissed image did not return on the next cycle"

    calls = []
    timer = QTimer()
    cycle = ImageCycle(timer, lambda: calls.append("show"), 1)
    timer.setInterval(20)
    cycle.start()
    assert len(calls) == 1
    QTimer.singleShot(90, cycle.pause)
    QTimer.singleShot(130, app.quit)
    app.exec()
    assert len(calls) >= 3, f"periodic timer only fired {len(calls)} times"
    stopped_count = len(calls)
    QTimer.singleShot(50, app.quit)
    app.exec()
    assert len(calls) == stopped_count, "paused image timer fired again"

    window.close()
    assert not is_running(), "closing the portable app left MGV's desktop service running"

print(f"Portable GUI smoke passed; exact image={default_image()}")
