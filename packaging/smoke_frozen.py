"""Run a packaged portable app briefly and verify it stops its service cleanly."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def main(archive_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="mgv-frozen-smoke-") as scratch:
        scratch_path = Path(scratch)
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["MGV_TEST_MODE"] = "1"
        env["MGV_PORTABLE_SMOKE_SECONDS"] = "2"
        env["MGV_HOME"] = str(scratch_path / "state")
        bundle = scratch_path / "removable drive mounted in a folder with spaces"
        if platform.system() == "Darwin":
            bundle.mkdir()
            subprocess.run(["ditto", "-x", "-k", str(archive_path), str(bundle)], check=True)
        else:
            with zipfile.ZipFile(archive_path) as package:
                package.extractall(bundle)
        if os.name != "nt":
            for item in [*bundle.rglob("*"), bundle]:
                if item.is_symlink():
                    continue
                item.chmod(item.stat().st_mode & ~0o222)
        mapped_drive: str | None = None
        readonly_identity: str | None = None
        try:
            if os.name == "nt":
                username = os.environ.get("USERNAME", "")
                domain = os.environ.get("USERDOMAIN", "")
                if username:
                    readonly_identity = f"{domain}\\{username}" if domain else username
                    subprocess.run(
                        [
                            "icacls",
                            str(bundle),
                            "/deny",
                            f"{readonly_identity}:(OI)(CI)(W)",
                            "/T",
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                for letter in "ZYXWVUTSRQPONMLKJIHGF":
                    if Path(f"{letter}:\\").exists():
                        continue
                    mapped = subprocess.run(
                        ["subst", f"{letter}:", str(bundle)], capture_output=True, text=True
                    )
                    if mapped.returncode == 0:
                        mapped_drive = letter
                        break
                if mapped_drive is None:
                    raise SystemExit("Could not map the smoke-test bundle to a spare Windows drive letter.")
            if platform.system() == "Darwin":
                app_path = next(bundle.glob("MGV.app"))
                executable = app_path / "Contents" / "MacOS" / "MGV"
            elif os.name == "nt":
                executable = Path(f"{mapped_drive}:\\MGV.exe")
            else:
                executable = bundle / "MGV"
            if os.name != "nt":
                executable.chmod(executable.stat().st_mode | 0o111)
            command = [str(executable)]
            if platform.system() == "Linux" and (bundle / "autorun.sh").is_file():
                command = ["/bin/sh", str(bundle / "autorun.sh")]
            completed = subprocess.run(command, env=env, timeout=30, capture_output=True, text=True)
        finally:
            if mapped_drive is not None:
                subprocess.run(["subst", f"{mapped_drive}:", "/d"], check=True)
            if readonly_identity is not None:
                subprocess.run(
                    ["icacls", str(bundle), "/remove:d", readonly_identity, "/T", "/C"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
        if completed.returncode != 0:
            raise SystemExit(
                f"Packaged app failed ({completed.returncode}).\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        state = Path(env["MGV_HOME"])
        if (state / "state.json").exists():
            raise SystemExit("Packaged app exited but left the MGV desktop service state behind.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python packaging/smoke_frozen.py PATH_TO_PORTABLE_ZIP")
    main(Path(sys.argv[1]).resolve())
