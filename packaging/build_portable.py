"""Build a native MGV portable package for the host operating system."""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import sys
import zipfile
import hashlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
WORK = ROOT / "build" / "portable"


def build() -> Path:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "x64"
    if system not in {"windows", "linux", "darwin"}:
        raise SystemExit(f"Unsupported build host: {platform.system()}")
    if system == "windows" and arch != "x64":
        raise SystemExit("The current Windows portable build target is x64.")

    DIST.mkdir(parents=True, exist_ok=True)
    package_os = "macos" if system == "darwin" else system
    package_name = f"MGV-{package_os}-{arch}"
    target_dist = DIST / package_name
    if target_dist.exists():
        shutil.rmtree(target_dist)
    target_dist.mkdir(parents=True)

    spec_path = WORK / package_name / "spec"
    work_path = WORK / package_name / "work"
    spec_path.mkdir(parents=True, exist_ok=True)
    work_path.mkdir(parents=True, exist_ok=True)
    data_arg = f"{ROOT / 'mgv' / 'assets'}{os.pathsep}mgv/assets"
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        "--windowed",
        "--name",
        "MGV",
        "--paths",
        str(ROOT),
        "--add-data",
        data_arg,
        "--distpath",
        str(target_dist),
        "--workpath",
        str(work_path),
        "--specpath",
        str(spec_path),
    ]
    if system == "darwin":
        target_arch = os.environ.get("MGV_TARGET_ARCH")
        if target_arch:
            command.extend(["--target-arch", target_arch])
        command.extend(["--osx-bundle-identifier", "com.mgv.desktop", "--onedir"])
    else:
        command.append("--onefile")
    command.append(str(ROOT / "portable_launcher.py"))
    subprocess.run(command, cwd=ROOT, check=True)

    if system == "darwin":
        app = target_dist / "MGV.app"
        if not app.is_dir():
            raise SystemExit(f"PyInstaller did not produce the expected app bundle: {app}")
        resources = app / "Contents" / "Resources"
        shutil.copy2(ROOT / "USB-DEPLOYMENT.md", resources / "USB-DEPLOYMENT.txt")
        executable = app / "Contents" / "MacOS" / "MGV"
        archive = DIST / f"{package_name}.zip"
        verify_image_is_packaged(executable, app)
        subprocess.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(archive)],
            check=True,
        )
        return archive

    executable = target_dist / ("MGV.exe" if system == "windows" else "MGV")
    if not executable.is_file():
        raise SystemExit(f"PyInstaller did not produce the expected executable: {executable}")
    verify_image_is_packaged(executable)
    archive = DIST / f"{package_name}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.write(executable, executable.name)
        package.write(ROOT / "USB-DEPLOYMENT.md", "USB-DEPLOYMENT.txt")
        if system == "linux":
            autorun = zipfile.ZipInfo("autorun.sh")
            autorun.external_attr = (stat.S_IFREG | 0o755) << 16
            package.writestr(
                autorun,
                '#!/bin/sh\nset -eu\nscript_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\nexec "$script_dir/MGV"\n',
            )
    return archive


def verify_image_is_packaged(executable: Path, app_bundle: Path | None = None) -> None:
    expected = "46BA38B15C2A8EA0ED163C2C2F607BCEB10A346CE4AE32C2FD048A3249198D4A"
    if app_bundle is not None:
        images = list(app_bundle.rglob("MGV.png"))
        if len(images) != 1:
            raise SystemExit(f"Expected one MGV.png inside {app_bundle}, found {len(images)}.")
        digest = hashlib.sha256(images[0].read_bytes()).hexdigest().upper()
    else:
        from PyInstaller.archive.readers import CArchiveReader

        archive = CArchiveReader(str(executable))
        names = [
            name
            for name in archive.toc
            if Path(str(name).replace("\\", "/")).name.casefold() == "mgv.png"
        ]
        if len(names) != 1:
            candidates = [name for name in archive.toc if "mgv" in str(name).casefold()]
            raise SystemExit(
                f"Expected one packaged MGV image in {executable}; found {names}. "
                f"MGV archive entries: {candidates}"
            )
        digest = hashlib.sha256(archive.extract(names[0])).hexdigest().upper()
        if platform.system().lower() == "windows":
            scripts = [
                name
                for name in archive.toc
                if Path(str(name).replace("\\", "/")).name.casefold() == "desktop_overlay.ps1"
            ]
            if len(scripts) != 1:
                raise SystemExit(f"Expected the Windows desktop overlay in {executable}; found {scripts}.")
    if digest != expected:
        raise SystemExit(f"Packaged image SHA-256 mismatch: {digest}")


if __name__ == "__main__":
    print(build())
