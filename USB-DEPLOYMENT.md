# MGV portable USB builds

The portable build opens a small MGV control window, starts the existing visual-only desktop service, and shows the exact bundled MGV image immediately and at the selected interval. Only one image window can exist at a time. Closing an image dismisses that window; the next scheduled display can appear. The control window has Pause, Stop, Quit, and Uninstall controls. Quit stops the active MGV service and restores the previous wallpaper when MGV's wallpaper is still active.

## Build and download

The `portable-builds` GitHub Actions workflow builds platform-native ZIPs. Download the package for the host OS and CPU from the workflow's **Artifacts** section:

- `MGV-windows-x64.zip` — portable `MGV.exe`
- `MGV-linux-x64.zip` and `MGV-linux-arm64.zip` — portable Linux executable
- `MGV-macos-x64.zip` and `MGV-macos-arm64.zip` — native `MGV.app`

The package can be copied to a USB drive. No install command or Python runtime is required on the destination computer.

## Launch

- **Windows 10/11:** extract the ZIP, then double-click `MGV.exe`.
- **Linux:** extract the ZIP, then double-click `MGV` if the desktop permits launching downloaded executables. If prompted, choose **Run**. Otherwise open a terminal in the extracted folder and run `./MGV`.
- **macOS:** extract the ZIP and double-click `MGV.app`. The current build is unsigned and not notarized, so Gatekeeper may show its standard first-open warning. Follow Apple's normal user confirmation flow; MGV does not disable Gatekeeper or alter security settings.

MGV does not launch silently when a USB is inserted. Removable-media execution is intentionally left to the operating system and an explicit user action:

- **Windows:** AutoPlay can offer a user-selected action, but ordinary USB AutoRun is restricted and may be disabled by device policy. Users can open the drive and double-click `MGV.exe`.
- **GNOME and XDG-compatible desktops:** the Linux ZIP includes an `autorun.sh` suggestion. A desktop that honors the XDG mount-autostart specification must ask the user before executing it, and policy can disable the mechanism entirely. GNOME's removable-media settings also let the user choose whether to launch software or open the drive.
- **KDE Plasma:** the Device Notifier presents actions for a mounted device; the user selects an action. It is not a portable, universal silent-run mechanism.
- **macOS:** there is no general USB-volume auto-launch setting for third-party apps. Users open the mounted volume and launch `MGV.app`.

The app can be added to login items only through an explicit user action on the computer. A removable-drive path is not registered at login because its mount location may change or the drive may not be present.

## Stop and remove

Use **Quit and stop MGV** to stop the service and restore the wallpaper. Use **Uninstall MGV and clean local data** to stop MGV and remove its per-user state from the computer; the button asks before deleting data. Then delete the extracted package from the USB drive when convenient. The USB package itself is never deleted by the uninstall button.

## Read-only media and writable state

The executable and image are embedded in the package. MGV does not write to the USB. Since downloads are ZIPs, extract the package while the USB is writable before switching the drive to read-only; if the USB arrives already read-only, extract the ZIP to a writable location first. The extracted app can run from read-only media when the OS permits it. One-file builds extract their runtime to the OS temporary directory, so that temporary directory must be writable. Before starting the desktop service, MGV copies the image bytes into its per-user data directory; the service can then keep running if the USB is removed. MGV also stores its lock, state, and wallpaper snapshot there (`%LOCALAPPDATA%\MGV` on Windows or `$XDG_DATA_HOME/mgv` on Linux/macOS, falling back to `~/.local/share/mgv`). If temporary or per-user data storage is unavailable, MGV reports a startup error and does not keep running.

The package's image is the provided PNG attachment, retained byte-for-byte as `mgv/assets/MGV.png`; the brief calls it `MGV.webp`, but the delivered attachment is PNG. Its SHA-256 is `46BA38B15C2A8EA0ED163C2C2F607BCEB10A346CE4AE32C2FD048A3249198D4A`.

## Platform limits

- Windows also retains its desktop-layer panel. Linux and macOS use the existing native wallpaper support plus the portable image window; background desktop overlays are not portable across their window managers.
- Linux builds target glibc systems compatible with the Ubuntu 22.04 build environment. They do not provide a kernel or desktop environment.
- Windows executable and macOS app bundles are not code-signed. Windows SmartScreen or macOS Gatekeeper may display an initial reputation/security prompt. Do not disable those protections.
- USB removal while MGV is running does not stop MGV: the service uses the current user's data directory and a verified copy of the image. Use **Stop MGV** or **Quit and stop MGV** before removing the drive to restore the previous wallpaper.

## Automatic launch references

- [Microsoft: AutoRun on removable media](https://learn.microsoft.com/en-us/windows/win32/shell/autoplay-reg)
- [GNOME: Open applications for devices or discs](https://help.gnome.org/gnome-help/files-autorun.html)
- [XDG Autostart specification: autostart after mounting](https://agx.pages.freedesktop.org/xdg-specs/autostart-spec/latest/ar01s03.html)
- [KDE Plasma Device Notifier](https://docs.kde.org/stable_kf6/en/plasma-desktop/plasma-desktop/)
- [Apple: add or remove login items](https://support.apple.com/en-euro/guide/mac-help/mh15189/27/mac/27)

