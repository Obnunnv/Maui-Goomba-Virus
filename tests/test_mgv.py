from __future__ import annotations

import json
import ctypes
import io
import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import patch

from mgv.lifecycle import read_image, run_service
from mgv import platforms
from mgv.platforms import Desktop, image_mime, protected_app


ROOT = Path(__file__).resolve().parents[1]


def environment(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["MGV_HOME"] = str(home)
    env["MGV_TEST_MODE"] = "1"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def run_cli(home: Path, *args: str, timeout: float = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mgv", *args],
        cwd=ROOT,
        env=environment(home),
        text=True,
        capture_output=True,
        timeout=timeout,
    )


class MGVTests(unittest.TestCase):
    def test_bundled_image_is_valid(self) -> None:
        path, data, mime = read_image(None)
        self.assertEqual(path.name, "MGV.png")
        self.assertEqual(hashlib.sha256(data).hexdigest().upper(), "46BA38B15C2A8EA0ED163C2C2F607BCEB10A346CE4AE32C2FD048A3249198D4A")
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(mime, "image/png")

    def test_missing_and_invalid_images_fail_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.png"
            with self.assertRaisesRegex(ValueError, "not found"):
                read_image(missing)
            invalid = Path(directory) / "not-an-image.png"
            invalid.write_bytes(b"nope")
            with self.assertRaisesRegex(ValueError, "PNG, JPEG"):
                read_image(invalid)

            result = run_cli(Path(directory) / "home", "start", "--image", str(invalid))
            self.assertEqual(result.returncode, 2)
            self.assertIn("PNG, JPEG", result.stderr)

    def test_image_mime_types(self) -> None:
        self.assertEqual(image_mime(b"\xff\xd8\xffdata"), "image/jpeg")
        self.assertEqual(image_mime(b"GIF89adata"), "image/gif")
        self.assertEqual(image_mime(b"BMdata"), "image/bmp")

    def test_protected_windows_and_credential_apps_are_skipped(self) -> None:
        for name in ("taskmgr.exe", "pwsh.exe", "SecurityAgent", "keepassxc"):
            with self.subTest(name=name):
                self.assertTrue(protected_app(name))
        self.assertFalse(protected_app("firefox.exe"))

    def test_windows_wallpaper_read_set_and_restore_use_native_api(self) -> None:
        user32 = Mock()

        def wallpaper_api(action: int, _size: int, value: object, _flags: int) -> int:
            if action == 0x0073:
                old = ctypes.create_unicode_buffer("C:\\old-wallpaper.png")
                ctypes.memmove(value, old, ctypes.sizeof(old))
            return 1

        user32.SystemParametersInfoW.side_effect = wallpaper_api
        desktop = Desktop()
        desktop.system = "windows"
        apis = SimpleNamespace(user32=user32, kernel32=Mock())
        with patch.object(platforms.ctypes, "windll", apis, create=True):
            snapshot = desktop.wallpaper_snapshot()
            self.assertEqual(snapshot, {"path": "C:\\old-wallpaper.png"})
            self.assertEqual(desktop.set_wallpaper(Path("C:\\new.png")), (True, ""))
            self.assertEqual(desktop.restore_wallpaper(snapshot), (True, ""))
        self.assertEqual(user32.SystemParametersInfoW.call_count, 3)

    def test_windows_stop_does_not_replace_a_wallpaper_the_user_changed(self) -> None:
        desktop = Desktop()
        desktop.system = "windows"
        user32 = Mock()
        with patch.object(platforms.ctypes, "windll", SimpleNamespace(user32=user32), create=True), \
             patch.object(desktop, "wallpaper_snapshot", return_value={"path": "C:\\user-wallpaper.png"}):
            self.assertEqual(
                desktop.restore_wallpaper(
                    {"path": "C:\\before-mgv.png"}, expected_path=Path("C:\\MGV.png")
                ),
                (True, ""),
            )
        user32.SystemParametersInfoW.assert_not_called()

    def test_windows_overlay_uses_bundled_script_and_stops_cleanly(self) -> None:
        desktop = Desktop()
        desktop.system = "windows"
        process = Mock()
        process.poll.return_value = None
        def launch_overlay(command, **_kwargs):
            Path(command[command.index("-ReadyPath") + 1]).write_text("attached", encoding="utf-8")
            return process
        with patch.object(platforms.shutil, "which", return_value="powershell.exe"), \
             patch.object(platforms.subprocess, "Popen", side_effect=launch_overlay) as popen, \
             patch.object(platforms.time, "sleep"):
            started, reason = desktop.start_overlay(ROOT / "mgv" / "assets" / "MGV.png")
        self.assertEqual(started, process)
        self.assertEqual(reason, "")
        command = popen.call_args.args[0]
        self.assertIn("-STA", command)
        self.assertEqual(command[command.index("-File") + 1], str(ROOT / "mgv" / "assets" / "desktop_overlay.ps1"))
        self.assertEqual(
            command[command.index("-ImagePath") + 1],
            str(ROOT / "mgv" / "assets" / "MGV.png"),
        )
        self.assertEqual(command[-2], "-ReadyPath")
        desktop.stop_overlay(process)
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=2.0)

    def test_windows_clipboard_uses_sta_powershell_without_interpolation(self) -> None:
        desktop = Desktop()
        desktop.system = "windows"
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "O'Brien.png"
            image.write_bytes(b"\x89PNG\r\n\x1a\ndata")
            completed = subprocess.CompletedProcess([], 0, b"", b"")
            with patch.object(platforms.shutil, "which", return_value="powershell.exe"), \
                 patch.object(platforms, "_run", return_value=completed) as run:
                self.assertEqual(desktop.set_clipboard(image, image.read_bytes(), "image/png"), (True, ""))
            command = run.call_args.args[0]
            self.assertIn("-STA", command)
            self.assertIn("O''Brien.png", command[-1])

    def test_wayland_clipboard_owner_is_cleaned_up(self) -> None:
        desktop = Desktop()
        desktop.system = "linux"
        desktop.wayland = True
        process = Mock()
        process.stdin = io.BytesIO()
        process.poll.return_value = None
        with patch.object(platforms.shutil, "which", return_value="wl-copy"), \
             patch.object(platforms.subprocess, "Popen", return_value=process) as popen:
            ok, reason = desktop.set_clipboard(Path("image.png"), b"image-bytes", "image/png")
            self.assertTrue(ok, reason)
            self.assertEqual(popen.call_args.args[0][:3], ["wl-copy", "--foreground", "--type"])
            desktop.stop_clipboard_owner()
        process.terminate.assert_called_once()
        process.wait.assert_called_once()

    def test_windows_paste_skips_shell_process_without_keypress(self) -> None:
        user32 = Mock()
        user32.GetForegroundWindow.return_value = 1
        user32.GetWindowThreadProcessId.side_effect = lambda _hwnd, pid: (setattr(pid._obj, "value", 7) or 1)
        kernel32 = Mock()
        kernel32.OpenProcess.return_value = 7

        def process_name(_handle: int, _flags: int, buffer: object, _size: object) -> int:
            buffer.value = "pwsh.exe"
            return 1

        kernel32.QueryFullProcessImageNameW.side_effect = process_name
        desktop = Desktop()
        desktop.system = "windows"
        with patch.object(platforms.ctypes, "windll", SimpleNamespace(user32=user32, kernel32=kernel32), create=True):
            ok, reason = desktop.paste()
        self.assertFalse(ok)
        self.assertIn("system", reason)
        user32.keybd_event.assert_not_called()

    def test_wayland_paste_limit_is_reported(self) -> None:
        desktop = Desktop()
        desktop.system = "linux"
        desktop.wayland = True
        supported, reason = desktop.paste_support()
        self.assertFalse(supported)
        self.assertIn("Wayland", reason)

    def test_gnome_wallpaper_is_read_set_and_restored(self) -> None:
        desktop = Desktop()
        desktop.system = "linux"
        desktop.gnome = True
        results = [
            subprocess.CompletedProcess([], 0, b"'file:///old.png'\n", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with patch.object(platforms.shutil, "which", return_value="gsettings"), \
             patch.object(platforms, "_run", side_effect=results) as run:
            snapshot = desktop.wallpaper_snapshot()
            self.assertEqual(snapshot, {"picture-uri": "file:///old.png"})
            self.assertEqual(desktop.set_wallpaper(Path("/tmp/new image.png")), (True, ""))
            self.assertEqual(desktop.restore_wallpaper(snapshot), (True, ""))
        self.assertEqual(run.call_args_list[1].args[0][-1], Path("/tmp/new image.png").resolve().as_uri())
        self.assertEqual(run.call_args_list[2].args[0][-1], "file:///old.png")

    def test_unknown_linux_desktop_disables_wallpaper_clearly(self) -> None:
        desktop = Desktop()
        desktop.system = "linux"
        desktop.gnome = False
        supported, reason = desktop.wallpaper_support()
        self.assertFalse(supported)
        self.assertIn("GNOME", reason)
        self.assertEqual(desktop.set_wallpaper(Path("/tmp/image.png")), (False, reason))

    def test_macos_clipboard_sets_png_with_native_copy_utility(self) -> None:
        desktop = Desktop()
        desktop.system = "macos"
        completed = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(platforms, "_run", return_value=completed) as run:
            self.assertEqual(desktop.set_clipboard(Path("image.png"), b"png-bytes", "image/png"), (True, ""))
        self.assertEqual(run.call_args.args[0], ["pbcopy", "-Prefer", "png"])
        self.assertEqual(run.call_args.kwargs["input"], b"png-bytes")

    def test_macos_wallpaper_is_read_set_and_restored(self) -> None:
        desktop = Desktop()
        desktop.system = "macos"
        results = [
            subprocess.CompletedProcess([], 0, b"/old wallpaper.png\n", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with patch.object(platforms, "_run", side_effect=results) as run:
            snapshot = desktop.wallpaper_snapshot()
            self.assertEqual(snapshot, {"path": "/old wallpaper.png"})
            self.assertEqual(desktop.set_wallpaper(Path("/new wallpaper.png")), (True, ""))
            self.assertEqual(desktop.restore_wallpaper(snapshot), (True, ""))
        self.assertEqual(run.call_args_list[1].args[0][0], "osascript")
        self.assertEqual(run.call_args_list[1].args[0][-1], str(Path("/new wallpaper.png")))
        self.assertEqual(run.call_args_list[2].args[0][-1], str(Path("/old wallpaper.png")))

    def test_x11_clipboard_owner_is_started_and_stopped(self) -> None:
        desktop = Desktop()
        desktop.system = "linux"
        desktop.wayland = False
        process = Mock()
        process.stdin = io.BytesIO()
        process.poll.return_value = None
        with patch.object(platforms.shutil, "which", return_value="xclip"), \
             patch.object(platforms.subprocess, "Popen", return_value=process) as popen:
            ok, reason = desktop.set_clipboard(Path("image.png"), b"image-bytes", "image/png")
            self.assertTrue(ok, reason)
            self.assertEqual(popen.call_args.args[0], ["xclip", "-quiet", "-selection", "clipboard", "-t", "image/png", "-i"])
            desktop.stop_clipboard_owner()
        process.terminate.assert_called_once()
        process.wait.assert_called_once()

    def test_x11_paste_targets_active_window_and_skips_protected_process(self) -> None:
        desktop = Desktop()
        desktop.system = "linux"
        desktop.wayland = False
        results = [
            subprocess.CompletedProcess([], 0, b"42\n", b""),
            subprocess.CompletedProcess([], 0, b"101\n", b""),
            subprocess.CompletedProcess([], 0, b"firefox\n", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with patch.object(platforms.shutil, "which", return_value="xdotool"), \
             patch.object(platforms, "_run", side_effect=results) as run:
            self.assertEqual(desktop.paste(), (True, ""))
        self.assertEqual(run.call_args_list[0].args[0], ["xdotool", "getactivewindow"])
        self.assertEqual(run.call_args_list[-1].args[0], ["xdotool", "key", "--clearmodifiers", "ctrl+v"])

        protected = [
            subprocess.CompletedProcess([], 0, b"42\n", b""),
            subprocess.CompletedProcess([], 0, b"101\n", b""),
            subprocess.CompletedProcess([], 0, b"powershell\n", b""),
        ]
        with patch.object(platforms.shutil, "which", return_value="xdotool"), \
             patch.object(platforms, "_run", side_effect=protected) as run:
            ok, reason = desktop.paste()
        self.assertFalse(ok)
        self.assertIn("system", reason)
        self.assertEqual(run.call_count, 3)

    def test_installers_pin_repository_install_dependencies_and_launch(self) -> None:
        shell = (ROOT / "install.sh").read_text(encoding="utf-8")
        powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")
        overlay = (ROOT / "mgv" / "assets" / "desktop_overlay.ps1").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for content in (shell, powershell):
            self.assertIn("Obnunnv", content)
            self.assertIn("Maui-Goomba-Virus", content)
            self.assertIn("master", content)
            self.assertIn("python install 3.12", content)
            self.assertIn("tool install --python 3.12 --force", content)
        self.assertIn('"$HOME/.local/bin/mgv" start', shell)
        self.assertIn("& $mgv start", powershell)
        self.assertIn("start --visual-only", powershell)
        self.assertIn("WorkerW", overlay)
        self.assertIn("MGV.png", (ROOT / "mgv" / "lifecycle.py").read_text(encoding="utf-8"))
        self.assertNotIn("C:\\Users\\", overlay)
        self.assertIn("apt-get install -y xclip xdotool wl-clipboard", shell)
        self.assertIn("dnf install -y xclip xdotool wl-clipboard", shell)
        self.assertIn("--retry 3", shell)
        self.assertIn("irm https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/master/install.ps1 | iex", readme)
        self.assertIn("curl -fsSL https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/master/install.sh | bash", readme)

    def test_startup_timeout_kills_child_process(self) -> None:
        from mgv import lifecycle

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            child = Mock()
            child.pid = 12345
            child.poll.return_value = None
            child.wait.side_effect = [subprocess.TimeoutExpired("mgv", 1), None]
            with patch.object(lifecycle, "app_home", return_value=home), \
                 patch.object(lifecycle.subprocess, "Popen", return_value=child), \
                 patch.object(lifecycle.time, "monotonic", side_effect=[0, 11]):
                started, message = lifecycle.start_background(ROOT / "mgv" / "assets" / "MGV.png")
            self.assertFalse(started)
            self.assertIn("did not finish starting", message)
            child.terminate.assert_called_once()
            child.kill.assert_called_once()
            child.wait.assert_has_calls([unittest.mock.call(timeout=1.0), unittest.mock.call(timeout=2.0)])

    def test_frozen_start_relaunches_the_bundle_and_uses_child_resource_path(self) -> None:
        from mgv import lifecycle

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            child = Mock()
            child.pid = 4321
            child.poll.return_value = None
            ready = {"token": "frozen-token", "ready": True, "warnings": []}
            with patch.object(lifecycle, "app_home", return_value=home), \
                 patch.object(lifecycle.sys, "frozen", True, create=True), \
                 patch.object(lifecycle.sys, "executable", "C:/portable/MGV.exe"), \
                 patch.object(lifecycle.uuid, "uuid4", return_value=SimpleNamespace(hex="frozen-token")), \
                 patch.object(lifecycle.subprocess, "Popen", return_value=child) as popen, \
                 patch.object(lifecycle, "_read_json", return_value=ready), \
                 patch.object(lifecycle, "is_running", return_value=True):
                started, _message = lifecycle.start_background(ROOT / "mgv" / "assets" / "MGV.png", visual_only=True)
            self.assertTrue(started)
            command = popen.call_args.args[0]
            self.assertEqual(command[:3], ["C:/portable/MGV.exe", "_service", "--token"])
            self.assertIn("--visual-only", command)
            self.assertIn("--image", command)
            cached = Path(command[command.index("--image") + 1])
            self.assertEqual(cached.parent, home / "images")
            self.assertEqual(hashlib.sha256(cached.read_bytes()).hexdigest().upper(), "46BA38B15C2A8EA0ED163C2C2F607BCEB10A346CE4AE32C2FD048A3249198D4A")

    def test_background_start_duplicate_status_stop_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            image = ROOT / "mgv" / "assets" / "MGV.png"
            started = run_cli(home, "start", "--image", str(image))
            self.assertEqual(started.returncode, 0, started.stderr)
            self.assertIn("started", started.stdout.lower())

            duplicate = run_cli(home, "start", "--image", str(image))
            self.assertEqual(duplicate.returncode, 0)
            self.assertIn("already running", duplicate.stdout.lower())

            status = run_cli(home, "status")
            self.assertEqual(status.returncode, 0)
            self.assertIn("running", status.stdout.lower())

            wrong_token = home / "stop.json"
            wrong_token.write_text(json.dumps({"token": "wrong-token"}), encoding="utf-8")
            time.sleep(0.35)
            self.assertEqual(run_cli(home, "status").returncode, 0)

            stopped = run_cli(home, "stop")
            self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
            self.assertIn("stopped", stopped.stdout.lower())
            self.assertFalse((home / "state.json").exists())
            self.assertEqual(run_cli(home, "status").returncode, 1)

            visual = run_cli(home, "start", "--visual-only")
            self.assertEqual(visual.returncode, 0, visual.stdout + visual.stderr)
            state = json.loads((home / "state.json").read_text(encoding="utf-8"))
            self.assertTrue(state["visual_only"])
            self.assertIn("visual only", run_cli(home, "status").stdout.lower())
            self.assertEqual(run_cli(home, "stop").returncode, 0)

    def test_service_stop_cancels_future_pastes_and_restores_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            paste_started = threading.Event()
            release_paste = threading.Event()
            calls = {"paste": 0, "restore": 0, "cleanup": 0}

            class FakeDesktop:
                def wallpaper_snapshot(self):
                    return {"path": "original"}

                def wallpaper_support(self):
                    return True, ""

                def set_wallpaper(self, _path):
                    return True, ""

                def restore_wallpaper(self, _snapshot, *, expected_path=None):
                    calls["restore"] += 1
                    return True, ""

                def start_overlay(self, _path):
                    return None, ""

                def stop_overlay(self, _process):
                    return None

                def clipboard_support(self):
                    return True, ""

                def set_clipboard(self, *_args):
                    return True, ""

                def paste_support(self):
                    return True, ""

                def paste(self):
                    calls["paste"] += 1
                    paste_started.set()
                    release_paste.wait(timeout=2)
                    return True, ""

                def stop_clipboard_owner(self):
                    calls["cleanup"] += 1

            result: list[int] = []
            with patch("mgv.lifecycle.app_home", return_value=home), \
                 patch("mgv.lifecycle.Desktop", return_value=FakeDesktop()), \
                 patch("mgv.lifecycle.PASTE_SECONDS", 0.01), \
                 patch("mgv.lifecycle.CLIPBOARD_SECONDS", 100):
                worker = threading.Thread(target=lambda: result.append(run_service(None, "cancel-token", foreground=False)))
                worker.start()
                deadline = time.monotonic() + 2
                while not (home / "state.json").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue((home / "state.json").exists())
                self.assertTrue(paste_started.wait(timeout=2))
                (home / "stop.json").write_text(json.dumps({"token": "cancel-token"}), encoding="utf-8")
                release_paste.set()
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
            self.assertEqual(result, [0])
            self.assertEqual(calls["paste"], 1)
            self.assertEqual(calls["restore"], 1)
            self.assertEqual(calls["cleanup"], 1)
            self.assertFalse((home / "state.json").exists())
            self.assertFalse((home / "stop.json").exists())

    def test_visual_only_service_skips_clipboard_and_paste(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            ready = threading.Event()
            calls = {"clipboard": 0, "paste": 0, "overlay_start": 0, "overlay_stop": 0}

            class VisualDesktop:
                def wallpaper_snapshot(self):
                    return {"path": "original"}

                def wallpaper_support(self):
                    return True, ""

                def set_wallpaper(self, _path):
                    return True, ""

                def restore_wallpaper(self, _snapshot, *, expected_path=None):
                    return True, ""

                def start_overlay(self, _path):
                    calls["overlay_start"] += 1
                    ready.set()
                    return object(), ""

                def stop_overlay(self, _process):
                    calls["overlay_stop"] += 1

                def clipboard_support(self):
                    calls["clipboard"] += 1
                    return True, ""

                def set_clipboard(self, *_args):
                    calls["clipboard"] += 1
                    return True, ""

                def paste_support(self):
                    calls["paste"] += 1
                    return True, ""

                def paste(self):
                    calls["paste"] += 1
                    return True, ""

                def stop_clipboard_owner(self):
                    return None

            result: list[int] = []
            with patch("mgv.lifecycle.app_home", return_value=home), \
                 patch("mgv.lifecycle.Desktop", return_value=VisualDesktop()):
                worker = threading.Thread(
                    target=lambda: result.append(
                        run_service(None, "visual-token", foreground=False, visual_only=True)
                    )
                )
                worker.start()
                self.assertTrue(ready.wait(timeout=2))
                deadline = time.monotonic() + 2
                while not (home / "state.json").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                (home / "stop.json").write_text(json.dumps({"token": "visual-token"}), encoding="utf-8")
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
            self.assertEqual(result, [0])
            self.assertEqual(calls, {"clipboard": 0, "paste": 0, "overlay_start": 1, "overlay_stop": 1})

    @unittest.skipIf(os.name == "nt", "Ctrl+C delivery needs an attached interactive Windows console.")
    def test_foreground_ctrl_c_cancels_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            proc = subprocess.Popen(
                [sys.executable, "-m", "mgv"],
                cwd=ROOT,
                env=environment(home),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 5
                while not (home / "state.json").exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue((home / "state.json").exists())
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=5)
                self.assertEqual(proc.returncode, 0)
                self.assertFalse((home / "state.json").exists())
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

    def test_uninstall_removes_private_installation(self) -> None:
        from mgv import cli

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "install"
            home.mkdir()
            (home / "marker").write_text("private runtime", encoding="utf-8")
            with patch.object(cli, "app_home", return_value=home), \
                 patch.object(cli, "is_running", return_value=False), \
                 patch.object(cli, "_remove_path_entry"):
                if os.name == "nt":
                    with patch("mgv.cli.shutil.which", return_value="powershell.exe"), \
                         patch("mgv.cli.subprocess.Popen") as popen:
                        self.assertEqual(cli._uninstall(), 0)
                        self.assertEqual(cli._uninstall(), 0)
                        self.assertEqual(popen.call_count, 2)
                else:
                    with patch.object(cli.Path, "home", return_value=Path(directory) / "user"):
                        self.assertEqual(cli._uninstall(), 0)
                        self.assertEqual(cli._uninstall(), 0)
                        self.assertFalse(home.exists())


if __name__ == "__main__":
    unittest.main()
