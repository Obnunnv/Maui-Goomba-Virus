# Maui Goomba Virus (MGV)

A cross-platform desktop automation program that persistently distributes an image across your desktop - clipboard, applications, browsers, file system, notifications, and wallpaper.

**Simple. Persistent. Respectful.**

---

## Quick Install

### Windows
```powershell
irm https://raw.githubusercontent.com/yourusername/maui-goomba-virus/main/install.ps1 | iex
```

### Linux / macOS
```bash
curl -fsSL https://raw.githubusercontent.com/yourusername/maui-goomba-virus/main/install.sh | bash
```

Or download and run manually:
- **Windows**: Download `install.ps1`, right-click → "Run with PowerShell"
- **Linux/macOS**: Download `install.sh`, run `bash install.sh`

---

## What It Does

Give MGV an image, and it will persistently place that image across your desktop:
- 📋 **Clipboard** - Always ready to paste
- 🪟 **Application Windows** - Pastes into editors, browsers, office apps, chat apps
- 🌐 **Browser** - Opens new tabs with the image
- 📁 **File System** - Saves copies to your Pictures folder
- 🔔 **Notifications** - Desktop notifications with the image
- 🖼️ **Wallpaper** - Sets as desktop background (opt-in)

---

## Quick Start

```bash
# Basic usage
mgv --image ~/Pictures/my-photo.png

# See what would happen (dry run)
mgv --image ~/Pictures/my-photo.png --dry-run

# Interactive TUI mode
mgv --image ~/Pictures/my-photo.png --tui

# Enable wallpaper (opt-in)
mgv --image ~/Pictures/my-photo.png --widgets

# Check what MGV can do on this system
mgv --doctor
```

Press `Ctrl+C` to stop gracefully at any time.

---

## Configuration

MGV works out of the box with sensible defaults. Create a config file only if you want to customize:

**Linux/macOS**: `~/.config/mgv/config.yaml`  
**Windows**: `%APPDATA%\mgv\config.yaml`

```yaml
image:
  source_path: "~/Pictures/my-image.png"  # Required
  
destinations:
  clipboard: true
  applications: true
  browser: true
  file_system: true
  notifications: true
  widgets: false  # Set true for wallpaper

file_system:
  output_dir: "~/Pictures/MGVImages"
```

---

## System Requirements

| OS | Requirements |
|----|--------------|
| **Linux** | `xdotool`, `xclip`/`wl-copy`, `wmctrl`, `python3-pil` (auto-installed on Ubuntu/Debian/Fedora/Arch) |
| **macOS** | Built-in tools (`osascript`, `screencapture`, `open`) - grant Accessibility permission |
| **Windows** | PowerShell 5.1+ (built into Windows 10/11) |

The installer will attempt to install missing dependencies automatically.

---

## Uninstall

### Windows
```powershell
irm https://raw.githubusercontent.com/yourusername/maui-goomba-virus/main/uninstall.ps1 | iex
```

### Linux / macOS
```bash
curl -fsSL https://raw.githubusercontent.com/yourusername/maui-goomba-virus/main/uninstall.sh | bash
```

Or manually:
- Remove `mgv` command (`pip uninstall maui-goomba-virus`)
- Remove config: `~/.config/mgv` (Linux/macOS) or `%APPDATA%\mgv` (Windows)
- Remove data: `~/Pictures/MGVImages` (or your custom `output_dir`)

---

## Safety & Privacy

- **No network uploads** - Everything stays on your machine
- **No background services** - Runs only when you run it
- **Stops immediately** on `Ctrl+C` or `SIGTERM`
- **Emergency stop** in TUI: press `e` (irreversible until restart)
- **Respects exclusions** - Never targets protected system processes or excluded apps
- **No background daemons** - Stops completely when you close it

> **Philosophy**: *Be relentless while invited. Be completely obedient when dismissed.*

---

## Documentation

- [Configuration Guide](docs/config.md)
- [Architecture Overview](ARCHITECTURE.md)
- [Changelog](CHANGELOG.md)

---

## License

MIT License - see [LICENSE](LICENSE) file for details.