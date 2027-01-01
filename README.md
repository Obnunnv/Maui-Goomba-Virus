Maui Goomba Virus (MGV)

 






### Windows
```powershell
irm https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/install.ps1 | iex
```

### Linux / macOS
```bash
curl -fsSL https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/install.sh | bash
```

That's the only command. The installer:
- Installs Python 3.10+ if it's missing (and desktop helper tools on Linux)
- Sets up MGV in its own isolated folder — it cannot touch your system Python
- **Starts MGV automatically** and tells you when it's ready
- Is safe to run again anytime — it upgrades in place, never creating duplicates

No image yet? MGV ships with a built-in default; point it at your own with `mgv start --image ~/Pictures/photo.png`.

---

## What It Does

Give MGV an image, and it will persistently place that image across your desktop:
- Always ready to paste
- Pastes into editors, browsers, office apps, chat apps
- Opens new tabs with the image
- Saves copies to your Pictures folder
- Desktop notifications with the image
- Sets as desktop background (opt-in)

---

## Start, Stop, Status

```bash
mgv start --image ~/Pictures/my-photo.png   # start in the background
mgv status                                  # is it running?
mgv stop                                    # stop it
```

Two ways to stop, both fully clean (no leftover processes):
- **`mgv stop`** — stops the background instance from any terminal
- **`Ctrl+C`** — when running in the foreground (`mgv --image photo.png`)

Prefer windows and buttons? `mgv start --image photo.png --tui` opens an interactive dashboard (press `e` for emergency stop, `q` to quit).

---

## Configuration

MGV works out of the box with sensible defaults. Create a config file only if you want to customize:

**Linux/macOS**: `~/.config/mgv/config.yaml`  
**Windows**: `%APPDATA%\mgv\config.yaml`

```yaml
image:
  source_path: ""  # Optional - uses bundled MGV logo if empty
  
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
| **Linux** | None to start — the installer adds Python (if needed) and `xdotool`, `xclip`/`wl-copy`, `wmctrl` |
| **macOS** | Built-in tools (`osascript`, `screencapture`, `open`) - grant Accessibility permission |
| **Windows** | PowerShell 5.1+ (built into Windows 10/11) |

Run `mgv --doctor` to check what MGV can use on your system.

---

## Uninstall

### Windows
```powershell
irm https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/uninstall.ps1 | iex
```

### Linux / macOS
```bash
curl -fsSL https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/uninstall.sh | bash
```

Or manually:
- Stop and remove the command: `mgv stop`, then delete `~/.local/bin/mgv` and `~/.local/share/mgv` (Linux/macOS)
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
