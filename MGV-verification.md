# MGV cross-platform USB build and verification

Source: [`Obnunnv/Maui-Goomba-Virus` master](https://github.com/Obnunnv/Maui-Goomba-Virus) at `da63228ce15115c5c5d99cd94b93dfc599a8109a`. The packaged app code was tested at `4deccbbfb307caf0a295a1a448ec8af64a5b18d0`; master then received a documentation-only read-only USB clarification.

## Implemented

- Added a portable control window. It shows the exact MGV image at launch and then every 30, 60, 120, or 300 seconds; the display lasts 15 seconds. Closing it hides the same window, which returns on the next timer tick. Pause, Show now, Stop, Quit, and confirmed Uninstall controls are available.
- Kept the existing wallpaper replacement and visual service. The service caches the verified image and runtime state under the current user's data directory, so it does not need to write to USB and can continue if the drive is removed.
- Added native frozen builds: Windows x64 EXE; Linux x64 and arm64 executables; macOS x64 and arm64 `.app` bundles. The Linux ZIP includes an XDG removable-media `autorun.sh` suggestion that supported desktops must confirm before running.
- Kept USB startup user-confirmed. Windows does not get an `autorun.inf`; macOS does not get a launch agent or login item registered from removable media.

## Platform support

| OS | Package and launch | USB insertion behavior |
| --- | --- | --- |
| Windows 10/11 x64 | Extract the ZIP and open `MGV.exe`. | AutoPlay may offer an action depending on policy, but ordinary USB AutoRun is restricted. Open the drive and start the EXE. |
| Linux x64 / arm64 | Extract and open `MGV`, or run `./MGV`. Builds target systems compatible with Ubuntu 22.04's glibc. | GNOME settings can allow software prompts. XDG-compatible desktops must ask before `autorun.sh`; KDE Plasma's Device Notifier presents user-selected actions. |
| macOS x64 / arm64 | Extract and open `MGV.app`. | No universal removable-volume auto-launch. The user can open the app manually or add a copy to login items through normal macOS settings. |

All packages locate bundled resources relative to the frozen app. User runtime files go under `%LOCALAPPDATA%\\MGV` on Windows and `$XDG_DATA_HOME/mgv` (or `~/.local/share/mgv`) on Linux/macOS. If temporary or user-data storage is not writable, MGV reports an error and stops.

## Verification results

- Local unit suite: 25 tests, 24 passed, 1 skipped. The skip requires an attached interactive Windows console to deliver Ctrl+C. `compileall` also completed successfully.
- Exact attachment hash: `46BA38B15C2A8EA0ED163C2C2F607BCEB10A346CE4AE32C2FD048A3249198D4A`. PyInstaller archive checks and GUI image-load checks use the same digest. The provided attachment is PNG data (500 × 522), so the project keeps it byte-for-byte as `MGV.png`; it was not transcoded to WebP.
- GUI smoke checks exercise immediate display, close/dismiss, re-display, one-window reuse, pause, stop, and clean exit using Qt's event loop.
- Portable workflow [#14](https://github.com/Obnunnv/Maui-Goomba-Virus/actions/runs/53121215406) passed Windows x64 and Linux x64/arm64 builds, frozen launch, image verification, and clean shutdown. Linux bundles were made read-only before launch. The Windows smoke launched from a path with spaces through a temporary alternate drive letter and denied writes to the package directory; the executable remained readable and launchable. The documentation-updated build is [#15](https://github.com/Obnunnv/Maui-Goomba-Virus/actions/runs/53122046415). As of final verification, Windows x64 and Linux x64/arm64 jobs passed on the documentation-updated master revision; macOS jobs remained queued. Successful native macOS x64 and arm64 builds and frozen smoke checks are available from [run #11](https://github.com/Obnunnv/Maui-Goomba-Virus/actions/runs/53118485435). Changes after that macOS build only tightened Windows/Linux package verification and read-only documentation; the portable app and macOS packaging path are unchanged.
- Current cross-platform tests workflow [#27](https://github.com/Obnunnv/Maui-Goomba-Virus/actions/runs/53122046441): Linux and Windows on Python 3.10 and 3.13 passed, as did the Linux and Windows installer lifecycle smoke checks. macOS jobs were still queued.
- Regression coverage includes native wallpaper get/set/restore behavior, preserving a wallpaper changed by the user, duplicate-start handling, cleanup after stop, and the visual-only service path.
- Static search found no user-specific absolute filesystem paths in app code, packaging, or installation docs.

## Limits

- CI GUI checks use Qt's offscreen platform. They verify the timer/window state and packaged app launch, not placement on a live desktop. I did not perform a 24-hour soak, a physical USB insertion/removal test, or a literal Windows/macOS reboot in this session. Installer tests verify startup registration/removal without rebooting.
- The read-only check uses OS permissions on extracted bundles, and Windows additionally tests an alternate drive-letter mapping. Physical write-protected media and USB controller behavior can vary by machine.
- Windows ARM is not built. Linux builds need a compatible glibc and a working desktop session. The Windows smoke denies package-directory writes but does not emulate a physically read-only NTFS volume; the Linux and macOS smoke tests remove write permissions across the extracted bundle. macOS and Windows bundles are unsigned; SmartScreen or Gatekeeper may show their normal first-open warnings.
- A copied USB executable is not silently started on insertion. MGV does not bypass OS launch confirmation or security settings.

## Quick launch

Download the matching package from [portable build run #14](https://github.com/Obnunnv/Maui-Goomba-Virus/actions/runs/53121215406), extract it to the USB, and double-click `MGV.exe`, `MGV`, or `MGV.app` for the computer's operating system. See [MGV-USB-DEPLOYMENT.md](MGV-USB-DEPLOYMENT.md) for start, stop, removal, and launch-confirmation details.




