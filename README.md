# Relentless Image Persistence Automation

A sophisticated cross-platform desktop automation program that repeatedly introduces, pastes, stores, and displays a user-selected image throughout the operating system.

## Overview

This program takes a specific image supplied by the user and distributes it across as many suitable desktop destinations as reasonably possible. It autonomously discovers opportunities, selects different destinations, and uses different interaction methods rather than repeating one action indefinitely.

**The defining personality**: Extreme persistence without malicious intent.

## Features

- **Cross-platform**: Linux (X11/Wayland), macOS, Windows
- **Multiple destinations**: clipboard, application windows, browsers, file system, notifications, desktop wallpaper
- **Intelligent discovery**: finds image-capable applications and open windows; prunes destinations that vanish
- **Varied interaction methods**: clipboard paste, open-with-default-app, data URLs, HTML pages, wallpaper
- **Browser automation**: Chromium DevTools Protocol (page-target aware) with Playwright/Selenium fallback
- **Reliable scheduling**: randomized delays with jitter, per-action timeouts, bounded retries with method fallback, failure cooldowns
- **Long-session stability**: duplicate suppression, file retention limits, source-image hot reload, bounded logs and histories
- **Persistence with respect**: runs relentlessly while invited, stops immediately when dismissed
- **Safety first**: no external uploads, respects exclusions and protected processes, honors user autonomy
- **Interfaces**: CLI and a fixed curses TUI (pause/resume, emergency stop, live stats, destination exclusion)

## Installation

### From Source

```bash
git clone https://github.com/yourusername/relentless-image-persistence
cd relentless-image-persistence
pip install -e .
```

The bundled `./relentless` script also runs directly from a checkout without installation.

### With Optional Dependencies

```bash
# With Playwright browser automation
pip install -e .[browser]

# With Selenium browser automation
pip install -e .[selenium]

# Development dependencies (pytest, ruff, black, mypy)
pip install -e .[dev]
```

### System Dependencies

**Linux** (X11 session recommended):
```bash
# Ubuntu/Debian
sudo apt install xdotool xclip wmctrl python3-pil

# Fedora
sudo dnf install xdotool xclip wmctrl python3-pillow

# Arch
sudo pacman -S xdotool xclip wmctrl python-pillow
```

Wayland sessions use `wl-clipboard` (`wl-copy`/`wl-paste`) for the clipboard; wallpaper
detection uses `gsettings` (GNOME), `feh`, `pcmanfm`, or `nitrogen`.

**macOS**:
```bash
# No additional dependencies required (uses osascript/screencapture)
# Grant Accessibility permission for window focusing/keystrokes.
```

**Windows**:
```bash
# Requires PowerShell 5.1+ or PowerShell 7 (pwsh), built into Windows 10/11.
```

## Quick Start

```bash
# Basic usage
relentless --image ~/Pictures/my-image.png

# Dry run (see what would happen without executing)
relentless --image ~/Pictures/my-image.png --dry-run

# Custom config, ignoring the user config layer
relentless --config ~/.config/relentless/config.yaml --no-user-config --image ~/Pictures/photo.png

# List discovered destinations
relentless --image ~/Pictures/photo.png --list-destinations

# Limit actions / tune delay
relentless --image ~/Pictures/photo.png --max-actions 50 --min-delay 5

# Exclude destinations by id or name fragment (repeatable)
relentless --image ~/Pictures/photo.png --exclude slack --exclude "My Browser"

# Interactive TUI
relentless --image ~/Pictures/photo.png --tui

# Enable the desktop wallpaper destination (opt-in)
relentless --image ~/Pictures/photo.png --widgets

# Diagnose what this machine can do (tools, browsers, config) — no side effects
relentless --doctor
```

Press `Ctrl+C` (or send `SIGTERM`) to stop gracefully at any time.

## Configuration

Configuration layers, in order of precedence:

1. Built-in defaults (always available, even without any YAML file)
2. `config/default.yaml` from the project (or `--config FILE`)
3. `~/.config/relentless-image-persistence/config.yaml` (user config; skip with `--no-user-config`)
4. CLI flags (in-memory overrides; **the CLI never rewrites your config files**)

```yaml
core:
  min_delay: 2
  normal_delay_min: 5
  normal_delay_max: 20
  long_delay_min: 30
  long_delay_max: 60
  long_delay_probability: 0.1
  max_actions_per_session: 0  # 0 = unlimited
  dry_run: false
  log_level: "INFO"

image:
  source_path: "~/Pictures/my-image.png"
  max_size_mb: 50
  copy_on_startup: true
  verify_clipboard: true
  preferred_viewer: ""   # app to display opened images (e.g. "gimp"); "" = default

destinations:
  clipboard: true
  applications: true
  browser: true
  file_system: true
  notifications: true
  widgets: false  # desktop wallpaper (opt-in)

file_system:
  output_dir: "~/Pictures/RelentlessImages"
  skip_duplicates: true   # don't rewrite an unchanged image
  max_files: 200          # retention cap for generated files

scheduling:
  randomize: true
  jitter: 0.3
  pause_on_user_activity: true
  idle_threshold: 10
  action_timeout: 60            # per-action watchdog (seconds)
  max_retries: 1                # retries with alternative methods
  retry_delay: 0.5
  max_consecutive_failures: 5   # failures before cooldown
  cooldown_base_seconds: 60     # exponential, capped below
  cooldown_cap_seconds: 1800

discovery:
  scan_interval: 300
  min_confidence: 0.6
  excluded_apps: []        # never target (substring match on class/title)
  excluded_windows: []     # never target (substring match on title)
  preferred_apps: []       # confidence boost

browser:
  enabled: true
  preferred: "auto"    # auto, chrome, edge, brave, vivaldi (Chromium only for CDP)
  reuse_sessions: true
  headless: false      # run without a visible window
  new_tab_delay: 1

clipboard:
  monitor: true
  clear_on_stop: false
  check_interval: 1

safety:
  protected_processes: ["systemd", "init", "kernel", "Xorg", "wayland"]
  respect_exclusions: true
```

Unknown keys in user YAML are ignored with a warning instead of crashing.

## Usage

### CLI Mode

```bash
relentless --image ~/Pictures/photo.png
```

Final session statistics (actions, successes, failures, duplicates skipped,
per-action history) are printed on exit.

### TUI Mode

```bash
relentless --image ~/Pictures/photo.png --tui
```

The engine runs on a dedicated event loop; the curses UI communicates with it
thread-safely. Keybindings:

- `Tab` / `→` / `←` - Switch tabs
- `Up` / `Down` (`j`/`k`) - Select destination (Destinations tab)
- `Space` - Pause/Resume (or Start when stopped)
- `e` - **Emergency stop** (irreversible until reset with `r`)
- `r` - Refresh destinations / reset emergency stop
- `x` / `n` - Exclude / re-enable selected destination
- `d` - Toggle dry-run mode
- `q` / `Ctrl+C` - Quit
- `?` - Help

## Architecture

```
relentless-image-persistence/
├── src/
│   ├── core/           # Core types, orchestration engine
│   ├── config/         # Configuration management (layered, tolerant)
│   ├── image/          # Image loading, validation, conversion, hot reload
│   ├── clipboard/      # Cross-platform clipboard management
│   ├── platform_adapter/
│   │   ├── linux_adapter.py
│   │   ├── macos_adapter.py
│   │   └── windows_adapter.py
│   ├── browser/        # Browser automation (CDP, Playwright/Selenium)
│   ├── discovery/      # Destination providers (clipboard, apps, browser,
│   │                   #   file system, notifications, wallpaper)
│   ├── registry/       # Destination registry: stats, selection, cooldowns
│   ├── scheduling/     # Timing, action scheduling, executor w/ timeouts
│   ├── ui/             # CLI and TUI interfaces
│   └── utils/          # Logging, cancellation-safe subprocess helper
├── config/
│   └── default.yaml    # Default configuration
└── tests/              # Unit and integration tests (324, all hermetic)
```

### Core Components

1. **Engine** (`core/engine.py`) - orchestration, lifecycle, signals, session stats
2. **Platform Adapters** (`platform_adapter/`) - OS-specific operations, all
   command execution via the cancellation-safe subprocess helper
3. **Destination Providers** (`discovery/providers.py`) - one per destination type
4. **Registry** (`registry/destination_registry.py`) - tracking, scoring, cooldowns, pruning
5. **Scheduler + Executor** (`scheduling/engine.py`) - timing, selection, timeouts, retries
6. **Browser Manager** (`browser/automation.py`) - CDP / WebDriver backends

## Destination Types

### Clipboard
- System clipboard (X11 `xclip`, Wayland `wl-copy`, macOS pasteboard, Windows clipboard API)
- Hang detection: a stuck backend is abandoned instead of retried

### Applications
- Open windows of editors, office suites, image editors, note apps, browsers,
  communication apps (capability inference from window class/title)
- Methods: clipboard paste, open-with-default-app
- Closed windows are detected and pruned; protected/excluded apps are never targeted

### Browser
- New tabs displaying the image (Chromium CDP, page-target aware)
- Local HTML pages, image injection into the active page
- Playwright/Selenium fallback for non-CDP setups

### File System
- Configured output directory, Desktop, Pictures (only when they exist)
- Duplicate suppression + retention cap; only generated files are ever deleted

### Notifications
- Desktop notifications referencing the image (notify-send / macOS / Windows toast)

### Wallpaper (opt-in: `--widgets` or `destinations.widgets: true`)
- GNOME (`gsettings`), `feh`, `pcmanfm`, `nitrogen` on Linux
- AppleScript desktop picture on macOS
- `SystemParametersInfo` via PowerShell on Windows

## Safety & Ethics

This program is designed with **absolute respect for user autonomy**:

- ✅ Emergency stop is immediate and never blocked by in-flight work
- ✅ Never prevents closing the application; SIGINT/SIGTERM shut it down cleanly
- ✅ Never relaunches after a deliberate stop; an emergency-stopped engine
  refuses to start again until explicitly reset
- ✅ Never disables system controls
- ✅ Never uploads to external services (browser config is local-only by design)
- ✅ Never conceals processes or disguises activity
- ✅ Never makes the computer unusable: action timeouts, failure cooldowns,
  bounded retries, idle detection, retention limits
- ✅ Never targets protected processes or user-excluded destinations
- ✅ Never deletes user files (retention only removes files it generated)

**If the user closes the program, it closes. No arguments, warnings, guilt trips, or attempts to restart.**

## Development

### Running Tests

```bash
pytest tests/ -v          # 324 tests
```

Tests mock all desktop automation (subprocesses, CDP, clipboard tools); no
display, browser, or OS permissions are required. Integration paths that need
real desktops are documented in ARCHITECTURE.md under "Verification status".

### Code Style

```bash
ruff check src/ tests/    # lint (clean)
mypy src/                 # type check (clean, 28 files)
black src/ tests/         # format (optional)
```

### Adding New Destinations

1. Create a provider in `src/discovery/providers.py` inheriting from `DestinationProvider`
2. Implement `discover()`, `test_destination()`, `execute()`, `cleanup_destination()`
3. Register it in `create_providers()`
4. Add configuration to `config/default.yaml` and tests in `tests/test_providers.py`

Rules: never report success for an action that did not happen; mark
non-retryable failures with `metadata['fatal'] = True`; run all commands
through `src/utils/subprocess.run_cmd`.

## Platform Support

| Feature | Linux | macOS | Windows |
|---------|-------|-------|---------|
| Clipboard images | ✅ (xclip/wl-copy) | ✅ (osascript) | ✅ (PowerShell) |
| Window listing/focus | ✅ (wmctrl/xdotool) | ⚠️ AppleScript | ⚠️ PowerShell |
| Keystroke automation | ✅ (xdotool) | ⚠️ System Events | ⚠️ SendKeys |
| Open-with-default-app | ✅ (xdg-open) | ✅ (`open`) | ✅ (Invoke-Item) |
| Browser automation (CDP) | ✅ | ✅ | ✅ |
| Notifications | ✅ (notify-send) | ⚠️ osascript | ⚠️ toast |
| File system persistence | ✅ | ✅ | ✅ |
| Wallpaper | ✅ (gsettings/feh/...) | ⚠️ osascript | ⚠️ SystemParametersInfo |

✅ = logic covered by automated tests (mocked commands)
⚠️ = implemented but **not verified on a real desktop of that OS in this
environment**; treat as best-effort until tested on-device.

Drag-and-drop synthesis is deliberately **not** offered: no adapter can perform
genuine X11/macOS/Windows drag-and-drop reliably, and faking it would mean
reporting successes that never happened.

## Troubleshooting

### No destinations found
- Ensure target applications are running
- Check `xdotool`, `xclip`, `wmctrl` are installed (Linux X11)
- Verify accessibility permissions (macOS)

### Browser automation not working
- CDP backend requires a Chromium-based browser; Firefox/Safari are skipped
- Install Playwright: `pip install playwright && playwright install chromium`
- Or Selenium: `pip install selenium` + chromedriver

### Clipboard hangs or fails
- A hung backend (e.g. `wl-copy` without a compositor) is detected and abandoned
  after a 10s timeout instead of blocking the session
- On Wayland, ensure `wl-clipboard` is installed and a compositor is running

### Permission errors
- Linux: X11 session required for xdotool/wmctrl automation
- macOS: Grant Accessibility (System Settings → Privacy & Security)
- Windows: toast notifications may require a packed-app identity on some editions

## License

MIT License - see LICENSE file for details.

## Philosophy

> **Be relentless while invited. Be completely obedient when dismissed.**

The application should be annoying by choice, never by force. Persistence is its personality. User autonomy is non-negotiable.
