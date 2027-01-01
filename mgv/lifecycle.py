"""Single-instance lifecycle and bounded continuous desktop actions."""

from __future__ import annotations

import json
import hashlib
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .platforms import Desktop, image_mime


POLL_SECONDS = 0.2
CLIPBOARD_SECONDS = 8.0
PASTE_SECONDS = 10.0
STOP_SECONDS = 8.0
MAX_IMAGE_BYTES = 100 * 1024 * 1024


def app_home() -> Path:
    override = os.environ.get("MGV_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "MGV"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "mgv"


def default_image() -> Path:
    return Path(__file__).with_name("assets") / "MGV.png"


def read_image(image: Path | str | None) -> tuple[Path, bytes, str]:
    path = Path(image).expanduser() if image else default_image()
    try:
        path = path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError(f"Image file not found: {path}") from exc
    if not path.is_file():
        raise ValueError(f"Image is not a file: {path}")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("Image is larger than the 100 MB limit.")
    data = path.read_bytes()
    if not data:
        raise ValueError("Image file is empty.")
    return path, data, image_mime(data)


def _cache_frozen_image(path: Path, data: bytes, mime: str) -> Path:
    """Copy image bytes into user data so a read-only USB is never needed again."""
    extension = path.suffix.lower()
    if extension not in {".png", ".jpg", ".jpeg", ".gif", ".bmp"}:
        extension = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/bmp": ".bmp"}[mime]
    digest = hashlib.sha256(data).hexdigest()
    directory = app_home() / "images"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{digest}{extension}"
    if target.exists() and target.read_bytes() == data:
        return target
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


@contextmanager
def file_lock(path: Path) -> Iterator[bool]:
    """Hold a kernel lock; it is released automatically after a crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    if path.stat().st_size == 0:
        handle.write(b"\0")
        handle.flush()
    acquired = False
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError:
                acquired = False
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                acquired = False
        yield acquired
    finally:
        if acquired:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _write_json(path: Path, value: dict[str, object]) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value), encoding="utf-8")
    os.replace(temp, path)


def _read_json(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def is_running() -> bool:
    path = app_home() / "service.lock"
    if not path.exists():
        return False
    with file_lock(path) as acquired:
        return not acquired


def _state_path() -> Path:
    return app_home() / "state.json"


def start_background(image: Path | str | None, *, visual_only: bool = False) -> tuple[bool, str]:
    home = app_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"MGV cannot write its per-user data directory {home}: {exc}"
    # Serialize startup attempts while the service takes its own durable lock.
    with file_lock(home / "start.lock") as can_start:
        if not can_start:
            return False, "MGV is already starting."
        with file_lock(home / "service.lock") as can_check:
            if not can_check:
                return False, "MGV is already running."
        try:
            selected, image_data, mime = read_image(image)
        except (OSError, ValueError) as exc:
            return False, str(exc)
        if getattr(sys, "frozen", False):
            try:
                selected = _cache_frozen_image(selected, image_data, mime)
            except OSError as exc:
                return False, f"MGV cannot prepare image data in {home}: {exc}"

        token = uuid.uuid4().hex
        stop_file = home / "stop.json"
        stop_file.unlink(missing_ok=True)
        if getattr(sys, "frozen", False):
            # A frozen executable is also the service entry point. portable.main
            # forwards this private argument to the regular CLI parser. Image
            # bytes have already been copied to writable user data, so the
            # service remains independent of the removable bundle's location.
            command = [sys.executable, "_service", "--token", token, "--image", str(selected)]
        else:
            command = [sys.executable, "-m", "mgv", "_service", "--token", token, "--image", str(selected)]
        if visual_only:
            command.append("--visual-only")
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        try:
            child = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=(os.name != "nt"),
                creationflags=flags,
            )
        except OSError as exc:
            return False, f"Could not start MGV: {exc}"

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if child.poll() is not None:
                return False, "The MGV process exited during startup. Run `mgv` to see the desktop error."
            state = _read_json(_state_path())
            if state and state.get("token") == token and state.get("ready") is True and is_running():
                warnings = state.get("warnings", [])
                message = f"MGV started (PID {child.pid})."
                if isinstance(warnings, list):
                    message += "".join(f"\nMGV: {warning}" for warning in warnings)
                return True, message
            time.sleep(POLL_SECONDS)
        try:
            child.terminate()
            child.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                child.kill()
                child.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass
        return False, "MGV did not finish starting within 10 seconds."


def stop_background() -> tuple[bool, str]:
    home = app_home()
    deadline = time.monotonic() + STOP_SECONDS
    while time.monotonic() < deadline:
        with file_lock(home / "start.lock") as can_stop:
            if can_stop:
                if not is_running():
                    return False, "MGV is not running."
                state = _read_json(home / "state.json")
                if state is None or not isinstance(state.get("token"), str):
                    return False, "MGV could not read its active instance state."
                _write_json(home / "stop.json", {"token": str(state["token"])})
                while time.monotonic() < deadline:
                    if not is_running():
                        # The service releases its kernel lock just before its
                        # interpreter exits. Let that final handle close before
                        # callers remove the per-user directory on Windows.
                        time.sleep(POLL_SECONDS)
                        if not is_running():
                            return True, "MGV stopped."
                    time.sleep(POLL_SECONDS)
                break
        time.sleep(POLL_SECONDS)
    return False, "MGV did not stop within 8 seconds; its desktop operation may be waiting on the operating system."


def run_service(
    image: Path | str | None, token: str, *, foreground: bool, visual_only: bool = False
) -> int:
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    with file_lock(home / "service.lock") as acquired:
        if not acquired:
            if foreground:
                print("MGV is already running.", file=sys.stderr)
            return 1
        try:
            selected, data, mime = read_image(image)
        except (OSError, ValueError) as exc:
            if foreground:
                print(f"MGV: {exc}", file=sys.stderr)
            return 2

        stop_path = home / "stop.json"
        stop_path.unlink(missing_ok=True)
        state: dict[str, object] = {
            "token": token,
            "pid": os.getpid(),
            "image": str(selected),
            "started": time.time(),
            "ready": False,
            "visual_only": visual_only,
            "warnings": [],
        }
        _write_json(_state_path(), state)
        desktop = Desktop()
        if os.environ.get("MGV_TEST_MODE") == "1":
            class NoopDesktop(Desktop):
                def wallpaper_support(self) -> tuple[bool, str]:
                    return True, ""

                def wallpaper_snapshot(self) -> dict[str, object]:
                    return {"test": True}

                def set_wallpaper(self, path: Path) -> tuple[bool, str]:
                    return True, ""

                def restore_wallpaper(
                    self, snapshot: dict[str, object] | None, *, expected_path: Path | None = None
                ) -> tuple[bool, str]:
                    return True, ""

                def start_overlay(self, _path: Path) -> tuple[None, str]:
                    return None, ""

                def stop_overlay(self, _process: object) -> None:
                    return None

                def clipboard_support(self) -> tuple[bool, str]:
                    return True, ""

                def set_clipboard(self, path: Path, data: bytes, mime: str) -> tuple[bool, str]:
                    return True, ""

                def paste_support(self) -> tuple[bool, str]:
                    return True, ""

                def paste(self) -> tuple[bool, str]:
                    return True, ""

                def stop_clipboard_owner(self) -> None:
                    return None

            desktop = NoopDesktop()
        stop_event = threading.Event()
        previous_handler: dict[int, object] = {}

        def request_stop(_signum: int, _frame: object) -> None:
            stop_event.set()

        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                previous_handler[signum] = signal.signal(signum, request_stop)
            except (ValueError, OSError):
                pass

        def stop_requested() -> bool:
            request = _read_json(stop_path)
            return stop_event.is_set() or bool(request and request.get("token") == token)

        def report_issue(action: str, detail: str) -> None:
            warning = f"{action}: {detail or 'operation failed'}"
            warnings = state.setdefault("warnings", [])
            if isinstance(warnings, list) and warning not in warnings:
                warnings.append(warning)
                _write_json(_state_path(), state)
            print(f"MGV: {warning}", file=sys.stderr)

        overlay_process: subprocess.Popen[bytes] | None = None
        try:
            snapshot = desktop.wallpaper_snapshot()
        except Exception as exc:
            snapshot = None
            report_issue("wallpaper", str(exc))
        try:
            supports_wallpaper, why = desktop.wallpaper_support()
            if supports_wallpaper and not stop_requested():
                ok, detail = desktop.set_wallpaper(selected)
                if not ok:
                    report_issue("wallpaper", detail or why)
            elif not supports_wallpaper:
                report_issue("wallpaper disabled", why)
        except Exception as exc:
            report_issue("wallpaper", str(exc))

        try:
            overlay_process, detail = desktop.start_overlay(selected)
            if detail:
                report_issue("desktop overlay", detail)
        except Exception as exc:
            report_issue("desktop overlay", str(exc))

        supports_clipboard = False
        if not visual_only:
            try:
                supports_clipboard, why = desktop.clipboard_support()
                if supports_clipboard and not stop_requested():
                    ok, detail = desktop.set_clipboard(selected, data, mime)
                    if not ok:
                        supports_clipboard = False
                        report_issue("clipboard", detail or why)
                elif not supports_clipboard:
                    report_issue("clipboard disabled", why)
            except Exception as exc:
                supports_clipboard = False
                report_issue("clipboard", str(exc))

        supports_paste = False
        paste_reason = "Visual-only mode leaves normal input untouched."
        if not visual_only:
            try:
                supports_paste, paste_reason = desktop.paste_support()
                if not supports_paste:
                    report_issue("paste disabled", paste_reason)
            except Exception as exc:
                supports_paste, paste_reason = False, str(exc)
                report_issue("paste disabled", paste_reason)
        if foreground:
            print("MGV is running. Press Ctrl+C to stop.")
            if visual_only:
                print("Visual-only mode is active; normal app input is untouched.")
            else:
                print("Wallpaper and clipboard actions start now; paste repeats every 10 seconds.")
            if not supports_paste:
                print(f"MGV: continuous paste unavailable: {paste_reason}")

        state["ready"] = True
        _write_json(_state_path(), state)

        last_clipboard = time.monotonic()
        last_paste = time.monotonic()
        next_paste = last_paste + PASTE_SECONDS
        next_overlay_check = time.monotonic() + 5.0
        try:
            while not stop_event.is_set():
                if stop_requested():
                    break
                now = time.monotonic()
                if supports_clipboard and not stop_requested() and now - last_clipboard >= CLIPBOARD_SECONDS:
                    try:
                        ok, detail = desktop.set_clipboard(selected, data, mime)
                    except Exception as exc:
                        ok, detail = False, str(exc)
                    if not ok:
                        supports_clipboard = False
                        report_issue("clipboard", detail)
                    last_clipboard = now
                if supports_paste and not stop_requested() and now >= next_paste:
                    try:
                        ok, detail = desktop.paste()
                    except Exception as exc:
                        ok, detail = False, str(exc)
                    if not ok:
                        supports_paste = False
                        report_issue("paste", detail)
                    next_paste = now + PASTE_SECONDS
                if getattr(desktop, "system", "") == "windows" and overlay_process is not None and now >= next_overlay_check:
                    if overlay_process.poll() is not None:
                        try:
                            overlay_process, detail = desktop.start_overlay(selected)
                            if detail:
                                report_issue("desktop overlay", detail)
                        except Exception as exc:
                            report_issue("desktop overlay", str(exc))
                    next_overlay_check = now + 5.0
                stop_event.wait(POLL_SECONDS)
        except KeyboardInterrupt:
            pass
        finally:
            restored_wallpaper = False
            try:
                desktop.stop_overlay(overlay_process)
            except Exception as exc:
                report_issue("desktop overlay cleanup", str(exc))
            try:
                desktop.stop_clipboard_owner()
            except Exception as exc:
                report_issue("clipboard cleanup", str(exc))
            try:
                restored_wallpaper, detail = desktop.restore_wallpaper(snapshot, expected_path=selected)
                if not restored_wallpaper and detail:
                    report_issue("wallpaper restore", detail)
            except Exception as exc:
                report_issue("wallpaper restore", str(exc))
            finally:
                if restored_wallpaper and getattr(sys, "frozen", False) and selected.parent == home / "images":
                    try:
                        selected.unlink(missing_ok=True)
                    except OSError as exc:
                        report_issue("cached image cleanup", str(exc))
                current = _read_json(_state_path())
                if current and current.get("token") == token:
                    _state_path().unlink(missing_ok=True)
                stop_path.unlink(missing_ok=True)
            for signum, handler in previous_handler.items():
                try:
                    signal.signal(signum, handler)
                except (ValueError, OSError):
                    pass
        return 0
