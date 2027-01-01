"""Small native integrations for wallpaper, clipboard, and paste."""

from __future__ import annotations

import ast
import ctypes
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any


TIMEOUT = 3.0
PASTE_TIMEOUT = 1.0
PROTECTED_APPS = {
    "taskmgr", "regedit", "mmc", "services", "eventvwr", "msconfig", "sechealthui",
    "securityhealthhost", "credentialuibroker", "logonui", "winlogon", "lsass", "msmpeng",
    "cmd", "powershell", "pwsh", "windowsterminal", "conhost", "openconsole", "securityagent",
    "loginwindow", "system settings", "passwords", "keychain access", "activity monitor",
    "terminal", "iterm2", "gnome-screensaver", "gnome-shell", "gnome-keyring-daemon",
    "polkit", "pkexec", "sudo", "keepassxc", "seahorse",
}
IMAGE_TYPES = {
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
    b"BM": "image/bmp",
}


def image_mime(data: bytes) -> str:
    for signature, mime in IMAGE_TYPES.items():
        if data.startswith(signature):
            return mime
    raise ValueError("Image must be a PNG, JPEG, GIF, or BMP file.")


def protected_app(name: str) -> bool:
    """Return true for shells, system controls, and common credential surfaces."""
    base = Path(name.strip()).name.lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base in PROTECTED_APPS


def _run(
    args: list[str], *, input: bytes | None = None, timeout: float = TIMEOUT
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        args,
        input=input,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def _system_parameters_info() -> Any:
    function = ctypes.windll.user32.SystemParametersInfoW
    function.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    return function


class Desktop:
    """Operations available on this desktop; unsupported actions return a reason."""

    def __init__(self) -> None:
        self.system = "windows" if os.name == "nt" else (
            "macos" if __import__("sys").platform == "darwin" else "linux"
        )
        self.wayland = self.system == "linux" and bool(os.environ.get("WAYLAND_DISPLAY"))
        desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + " " + os.environ.get("DESKTOP_SESSION", "")).lower()
        self.gnome = self.system == "linux" and "gnome" in desktop
        self._clipboard_process: subprocess.Popen[bytes] | None = None

    def wallpaper_support(self) -> tuple[bool, str]:
        if self.system in ("windows", "macos"):
            return True, ""
        if self.gnome and shutil.which("gsettings"):
            return True, ""
        return False, "Wallpaper control is available on Windows, macOS, and GNOME desktops."

    def clipboard_support(self) -> tuple[bool, str]:
        if self.system == "windows":
            return (shutil.which("powershell.exe") is not None, "Windows PowerShell is unavailable.")
        if self.system == "macos":
            return (shutil.which("pbcopy") is not None and shutil.which("sips") is not None,
                    "macOS pbcopy or sips is unavailable.")
        command = "wl-copy" if self.wayland else "xclip"
        if shutil.which(command):
            return True, ""
        return False, f"Clipboard support needs {command}; install it with your Linux package manager."

    def paste_support(self) -> tuple[bool, str]:
        if self.system == "windows":
            return True, ""
        if self.system == "macos":
            if shutil.which("osascript"):
                return True, ""
            return False, "AppleScript (osascript) is unavailable."
        if self.wayland:
            return False, "Global paste is unavailable on this Wayland session; clipboard and wallpaper remain available."
        if shutil.which("xdotool"):
            return True, ""
        return False, "Paste support needs xdotool; install it with your Linux package manager."

    def wallpaper_snapshot(self) -> dict[str, Any] | None:
        if self.system == "windows":
            buffer = ctypes.create_unicode_buffer(32768)
            if _system_parameters_info()(0x0073, len(buffer), ctypes.cast(buffer, ctypes.c_void_p), 0):
                return {"path": buffer.value}
            return None
        if self.system == "macos":
            try:
                result = _run(["osascript", "-e", "tell application \"System Events\" to get POSIX path of picture of desktop 1"])
                if result.returncode == 0:
                    return {"path": result.stdout.decode(errors="replace").strip()}
            except (OSError, subprocess.TimeoutExpired):
                pass
            return None
        if not self.gnome:
            return None
        try:
            result = _run(["gsettings", "get", "org.gnome.desktop.background", "picture-uri"])
            if result.returncode != 0:
                return None
            value = ast.literal_eval(result.stdout.decode().strip())
            if not isinstance(value, str):
                return None
            return {"picture-uri": value}
        except (OSError, ValueError, SyntaxError, subprocess.TimeoutExpired):
            return None

    def start_overlay(self, path: Path) -> tuple[subprocess.Popen[bytes] | None, str]:
        """Start the Windows desktop identity layer behind desktop icons."""
        if self.system != "windows":
            return None, ""
        powershell = shutil.which("powershell.exe")
        script = Path(__file__).with_name("assets") / "desktop_overlay.ps1"
        if not powershell or not script.is_file():
            return None, "Windows desktop overlay resources are unavailable."
        ready_path = Path(tempfile.gettempdir()) / f"mgv-overlay-{os.getpid()}-{time.time_ns()}.ready"
        command = [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-ImagePath",
            str(path.resolve()),
            "-ReadyPath",
            str(ready_path),
        ]
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if ready_path.is_file() and ready_path.read_text(encoding="utf-8") == "attached" and process.poll() is None:
                    return process, ""
                if process.poll() is not None:
                    return None, "The Windows desktop overlay exited during startup."
                time.sleep(0.1)
            self.stop_overlay(process)
            detail = ready_path.read_text(encoding="utf-8") if ready_path.is_file() else "no readiness signal"
            return None, f"The Windows desktop overlay could not attach to Explorer's desktop layer ({detail})."
        except (OSError, subprocess.SubprocessError) as exc:
            return None, str(exc)
        finally:
            ready_path.unlink(missing_ok=True)

    @staticmethod
    def stop_overlay(process: subprocess.Popen[bytes] | None) -> None:
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2.0)

    def set_wallpaper(self, path: Path) -> tuple[bool, str]:
        if self.system == "windows":
            ok = bool(_system_parameters_info()(0x0014, 0, ctypes.cast(ctypes.c_wchar_p(str(path)), ctypes.c_void_p), 0x0001 | 0x0002))
            return ok, "Windows rejected the wallpaper update." if not ok else ""
        if self.system == "macos":
            script = "on run argv\n tell application \"System Events\" to set picture of every desktop to POSIX file (item 1 of argv)\nend run"
            try:
                result = _run(["osascript", "-e", script, str(path)])
                return result.returncode == 0, result.stderr.decode(errors="replace").strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, str(exc)
        if self.gnome:
            uri = path.resolve().as_uri()
            try:
                result = _run(["gsettings", "set", "org.gnome.desktop.background", "picture-uri", uri])
                return result.returncode == 0, result.stderr.decode(errors="replace").strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, str(exc)
        return False, self.wallpaper_support()[1]

    def restore_wallpaper(
        self, snapshot: dict[str, Any] | None, *, expected_path: Path | None = None
    ) -> tuple[bool, str]:
        if not snapshot or not snapshot.get("path") and not snapshot.get("picture-uri"):
            return True, ""
        if self.system == "windows":
            if expected_path is not None:
                current = self.wallpaper_snapshot()
                if not current or not current.get("path"):
                    return True, ""
                if os.path.normcase(os.path.abspath(str(current["path"]))) != os.path.normcase(
                    os.path.abspath(str(expected_path))
                ):
                    return True, ""
            path = str(snapshot["path"])
            ok = bool(_system_parameters_info()(0x0014, 0, ctypes.cast(ctypes.c_wchar_p(path), ctypes.c_void_p), 0x0001 | 0x0002))
            return ok, "Could not restore the previous wallpaper." if not ok else ""
        if self.system == "macos":
            return self.set_wallpaper(Path(str(snapshot["path"])))
        if self.gnome:
            try:
                result = _run(["gsettings", "set", "org.gnome.desktop.background", "picture-uri", str(snapshot["picture-uri"])])
                return result.returncode == 0, result.stderr.decode(errors="replace").strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, str(exc)
        return True, ""

    def set_clipboard(self, path: Path, data: bytes, mime: str) -> tuple[bool, str]:
        if self.system == "windows":
            shell = shutil.which("powershell.exe")
            if not shell:
                return False, self.clipboard_support()[1]
            escaped = str(path.resolve()).replace("'", "''")
            script = (
                "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                f"$i=[System.Drawing.Image]::FromFile('{escaped}'); "
                "try {[System.Windows.Forms.Clipboard]::SetImage($i)} finally {$i.Dispose()}"
            )
            try:
                result = _run([shell, "-NoProfile", "-NonInteractive", "-STA", "-Command", script])
                return result.returncode == 0, result.stderr.decode(errors="replace").strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, str(exc)
        if self.system == "macos":
            try:
                if mime == "image/png":
                    result = _run(["pbcopy", "-Prefer", "png"], input=data)
                    return result.returncode == 0, result.stderr.decode(errors="replace").strip()
                with tempfile.TemporaryDirectory(prefix="mgv-") as folder:
                    png = Path(folder) / "clipboard.png"
                    converted = _run(["sips", "-s", "format", "png", "--out", str(png), str(path)])
                    if converted.returncode != 0:
                        return False, converted.stderr.decode(errors="replace").strip()
                    result = _run(["pbcopy", "-Prefer", "png"], input=png.read_bytes())
                    return result.returncode == 0, result.stderr.decode(errors="replace").strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, str(exc)
        command = "wl-copy" if self.wayland else "xclip"
        if not shutil.which(command):
            return False, self.clipboard_support()[1]
        try:
            self.stop_clipboard_owner()
            if self.wayland:
                args = [command, "--foreground", "--type", mime]
            else:
                args = [command, "-quiet", "-selection", "clipboard", "-t", mime, "-i"]
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                assert proc.stdin is not None
                proc.stdin.write(data)
                proc.stdin.close()
            except (BrokenPipeError, OSError) as exc:
                proc.terminate()
                proc.wait(timeout=TIMEOUT)
                return False, str(exc)
            code = proc.poll()
            if code not in (0, None):
                error = proc.stderr.read() if proc.stderr else b""
                return False, error.decode(errors="replace").strip()
            self._clipboard_process = proc
            return True, ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, str(exc)

    def stop_clipboard_owner(self) -> None:
        """End an X11 or Wayland clipboard owner started by this process."""
        proc = self._clipboard_process
        self._clipboard_process = None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=TIMEOUT)

    def paste(self) -> tuple[bool, str]:
        if self.system == "windows":
            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.argtypes = []
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
            user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ulong, ctypes.c_size_t]
            user32.keybd_event.restype = None
            # Avoid system management/security surfaces and command-line shells.
            hwnd = user32.GetForegroundWindow()
            title = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title, len(title))
            lowered = title.value.lower()
            blocked = ("task manager", "registry editor", "windows security", "credential", "password", "virus & threat protection")
            if any(term in lowered for term in blocked):
                return False, "Paste skipped in a system or credential window."
            pid = ctypes.c_ulong()
            if not hwnd or not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
                return False, "Paste skipped because the active window could not be identified."
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
            kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            process = kernel32.OpenProcess(0x1000, False, pid.value)
            if not process:
                return False, "Paste skipped because the active process could not be identified."
            try:
                name = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(len(name))
                if not kernel32.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size)):
                    return False, "Paste skipped because the active process could not be identified."
                if protected_app(name.value):
                    return False, "Paste skipped in a system, security, credential, or command window."
            finally:
                kernel32.CloseHandle(process)
            for key in (0x11, 0x56):  # Ctrl+V
                user32.keybd_event(key, 0, 0, 0)
            for key in (0x56, 0x11):
                user32.keybd_event(key, 0, 2, 0)
            return True, ""
        if self.system == "macos":
            script = (
                "tell application \"System Events\"\n"
                "set frontName to name of first application process whose frontmost is true\n"
                "if frontName is in {\"SecurityAgent\", \"loginwindow\", \"System Settings\", \"Passwords\", \"Keychain Access\", \"Activity Monitor\", \"Terminal\", \"iTerm2\"} then error \"protected window\"\n"
                "keystroke \"v\" using command down\nend tell"
            )
            try:
                result = _run(["osascript", "-e", script], timeout=PASTE_TIMEOUT)
                return result.returncode == 0, result.stderr.decode(errors="replace").strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, str(exc)
        if self.wayland:
            return False, self.paste_support()[1]
        xdotool = shutil.which("xdotool")
        if not xdotool:
            return False, self.paste_support()[1]
        try:
            active = _run([xdotool, "getactivewindow"], timeout=PASTE_TIMEOUT)
            if active.returncode != 0:
                return False, "Paste skipped because the active window could not be identified."
            pid = _run([xdotool, "getwindowpid", active.stdout.decode().strip()], timeout=PASTE_TIMEOUT)
            if pid.returncode != 0:
                return False, "Paste skipped because the active process could not be identified."
            process = _run(["ps", "-p", pid.stdout.decode().strip(), "-o", "comm="], timeout=PASTE_TIMEOUT)
            if process.returncode != 0 or protected_app(process.stdout.decode(errors="replace").strip()):
                return False, "Paste skipped in a system, security, credential, or command window."
            result = _run([xdotool, "key", "--clearmodifiers", "ctrl+v"], timeout=PASTE_TIMEOUT)
            return result.returncode == 0, result.stderr.decode(errors="replace").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, str(exc)
