"""Small command line for starting, stopping, and removing MGV."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import __version__
from .lifecycle import app_home, default_image, is_running, read_image, run_service, start_background, stop_background


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mgv", description="Put an image on your desktop, clipboard, and active app.")
    parser.add_argument("--version", action="version", version=f"MGV {__version__}")
    commands = parser.add_subparsers(dest="command")
    start = commands.add_parser("start", help="start MGV in the background")
    start.add_argument("--image", "-i", help="image file (PNG, JPEG, GIF, or BMP)")
    start.add_argument(
        "--visual-only",
        action="store_true",
        help="show the MGV desktop identity without changing the clipboard or sending paste input",
    )
    commands.add_parser("stop", help="stop MGV immediately")
    commands.add_parser("status", help="show whether MGV is running")
    commands.add_parser("uninstall", help="stop MGV and remove the application")
    internal = commands.add_parser("_service", help=argparse.SUPPRESS)
    internal.add_argument("--token", required=True)
    internal.add_argument("--image", required=True)
    internal.add_argument("--visual-only", action="store_true")
    return parser


def _remove_login_startup() -> None:
    if os.name != "nt":
        return
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            try:
                winreg.DeleteValue(key, "MGV")
            except FileNotFoundError:
                pass
    except OSError:
        pass


def _remove_path_entry(entry: Path) -> None:
    if os.name == "nt":
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE)
            try:
                path, kind = winreg.QueryValueEx(key, "Path")
                kept = [part for part in path.split(os.pathsep) if os.path.normcase(os.path.expandvars(part.strip('"'))) != os.path.normcase(str(entry))]
                winreg.SetValueEx(key, "Path", 0, kind, os.pathsep.join(kept))
            finally:
                winreg.CloseKey(key)
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 2, 2000, None)
        except OSError:
            pass
        return

    marker = "# MGV command path"
    for name in (".profile", ".bashrc", ".zprofile", ".zshrc"):
        profile = Path.home() / name
        try:
            content = profile.read_text(encoding="utf-8")
        except OSError:
            continue
        rows = content.splitlines(keepends=True)
        kept: list[str] = []
        skip_next = False
        for row in rows:
            if skip_next:
                skip_next = False
                continue
            if row.strip() == marker:
                skip_next = True
                continue
            kept.append(row)
        if kept != rows:
            try:
                profile.write_text("".join(kept), encoding="utf-8")
            except OSError:
                pass


def _uninstall() -> int:
    home = app_home()
    _remove_login_startup()
    if is_running():
        stopped, message = stop_background()
        print(message)
        if not stopped:
            return 1
    if os.name == "nt":
        _remove_path_entry(home / "bin")
        powershell = shutil.which("powershell.exe")
        if not powershell:
            print("MGV stopped, but Windows PowerShell could not schedule removal of its files.", file=sys.stderr)
            return 1
        target = str(home).replace("'", "''")
        script_path = Path(tempfile.gettempdir()) / f"mgv-uninstall-{os.getpid()}-{time.time_ns()}.ps1"
        helper = str(script_path).replace("'", "''")
        log_path = str(script_path.with_suffix(".log")).replace("'", "''")
        script = f"""$target = '{target}'
$helper = '{helper}'
$log = '{log_path}'
Start-Sleep -Seconds 2
for ($i = 0; $i -lt 40; $i++) {{
    try {{
        Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop
        Start-Sleep -Milliseconds 100
        Remove-Item -LiteralPath $helper -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue
        exit 0
    }} catch {{
        $_.Exception.Message | Add-Content -LiteralPath $log
        Start-Sleep -Milliseconds 500
    }}
}}
"MGV uninstall helper exhausted its retries." | Add-Content -LiteralPath $log
"""
        script_path.write_text(script, encoding="utf-8-sig")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
    else:
        _remove_path_entry(home / "bin")
        shim = Path.home() / ".local" / "bin" / "mgv"
        try:
            if shim.is_symlink() and shim.resolve().is_relative_to(home):
                shim.unlink()
            elif str(home) in shim.read_text(encoding="utf-8"):
                shim.unlink()
        except (OSError, UnicodeError):
            pass
        if home.exists():
            shutil.rmtree(home, ignore_errors=False)
    print("MGV was uninstalled. The application files and its private Python environment were removed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = args.command

    if command == "_service":
        return run_service(args.image, args.token, foreground=False, visual_only=args.visual_only)
    if command == "start":
        try:
            read_image(args.image)
        except (OSError, ValueError) as exc:
            print(f"MGV: {exc}", file=sys.stderr)
            return 2
        started, message = start_background(args.image, visual_only=args.visual_only)
        print(message)
        return 0 if started else (0 if "already running" in message else 1)
    if command == "stop":
        _remove_login_startup()
        stopped, message = stop_background()
        print(message)
        return 0 if stopped else 1
    if command == "status":
        if is_running():
            print("MGV is running.")
            try:
                state = json.loads((app_home() / "state.json").read_text(encoding="utf-8"))
                if state.get("visual_only") is True:
                    print("MGV mode: visual only.")
                for warning in state.get("warnings", []):
                    print(f"MGV: {warning}")
            except (OSError, ValueError, AttributeError):
                pass
            return 0
        print("MGV is stopped.")
        return 1
    if command == "uninstall":
        return _uninstall()

    image = default_image()
    if command is None:
        return run_service(image, "foreground-" + str(os.getpid()), foreground=True)
    return 0
