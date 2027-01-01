# MGV

MGV makes its supplied Goomba image the center of a branded desktop scene. On Windows, a lightweight panel sits on the desktop layer behind icons and ordinary app windows; changing the wallpaper does not hide the panel. MGV also sets the wallpaper and keeps its bundled image ready for the clipboard. A normal `mgv start` pastes into the active app every 10 seconds, preserving the original behavior.

## Install

Linux and macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/master/install.sh | bash
```

Windows 10 or 11 (PowerShell):

Open PowerShell, paste this one line, and press Enter:

```powershell
irm https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/master/install.ps1 | iex
```

The single command downloads MGV and its private runtime, installs it, and starts it. At the next sign-in, Windows starts the visual-only desktop layer automatically. This logon mode does not modify the clipboard or send keystrokes. `mgv stop` stops MGV and removes the logon entry; installing it again enables logon startup.

## Use

```bash
mgv
mgv start --image ~/Pictures/example.png
mgv status
mgv stop
mgv uninstall
```

`mgv` runs in the foreground and stops with `Ctrl+C`. `mgv start` runs in the background. Without `--image`, MGV uses its bundled image.

Use `mgv start --visual-only` for the desktop scene without clipboard changes or repeated paste input. `mgv stop` removes the MGV logon entry as well as stopping the current instance. `mgv uninstall` removes the startup entry and the private installation.

Windows and macOS use their built-in desktop tools. Linux supports GNOME wallpaper, X11 paste, and X11 or Wayland clipboard; Wayland global paste is disabled because desktops do not provide a reliable common interface. On macOS, macOS may ask for Accessibility permission before paste can be sent. Other Linux desktops report wallpaper controls as unavailable.

The image bundled in `mgv/assets/MGV.png` is the supplied attachment, byte-for-byte (SHA-256 `46ba38b15c2a8ea0ed163c2c2f607bce10a346ce4ae32c2fd048a3249198d4a`). The desktop panel uses Windows Forms and the built-in Windows PowerShell runtime. On multi-monitor systems it spans the virtual desktop. The panel is behind desktop icons and normal windows; it does not cover open apps. Logon startup is per-user and can be removed with `mgv stop` or `mgv uninstall`.

CI runs tests on Ubuntu, macOS, and Windows, and smoke-tests install, reinstall, status, stop, and uninstall. Windows startup registration is per-user and the logon launch is hidden. The overlay requires a logged-in Explorer desktop host (`WorkerW` or `Progman`); if it cannot attach, MGV records a warning and the wallpaper image remains the fallback. Installer smoke tests use the no-op desktop mode, so they verify packaging and lifecycle but do not simulate a literal reboot or capture the live overlay. Exact placement on other Windows shells and multi-monitor layouts still needs an interactive check.
