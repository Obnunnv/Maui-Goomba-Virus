# MGV

MGV puts one image on the desktop and clipboard, then pastes it into the active app every 10 seconds. Press `Ctrl+C` in the foreground, or run `mgv stop`, to stop it and restore the previous wallpaper.

## Install

Linux and macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/master/install.sh | bash
```

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/master/install.ps1 | iex
```

The installer gets a private Python runtime, installs the required desktop helpers on Debian/Ubuntu or Fedora, and starts MGV. No Python setup or boot/login registration is needed.

## Use

```bash
mgv
mgv start --image ~/Pictures/example.png
mgv status
mgv stop
mgv uninstall
```

`mgv` runs in the foreground and stops with `Ctrl+C`. `mgv start` runs in the background. Without `--image`, MGV uses its bundled image.

Windows and macOS use their built-in desktop tools. Linux supports GNOME wallpaper, X11 paste, and X11 or Wayland clipboard; Wayland global paste is disabled because desktops do not provide a reliable common interface. On macOS, macOS may ask for Accessibility permission before paste can be sent. Other Linux desktops report wallpaper controls as unavailable.

CI runs the test suite on Ubuntu, macOS, and Windows, and smoke-tests install, reinstall, status, stop, and uninstall through the published one-command installers. Those installer checks use MGV's no-op test mode; native desktop behavior is covered by mocked platform tests. The local Windows run also used mocked desktop APIs.
