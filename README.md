# Relentless Image Persistence Automation

A sophisticated cross-platform desktop automation program that repeatedly introduces, pastes, stores, and displays a user-selected image throughout the operating system.

## Overview

This program takes a specific image supplied by the user and distributes it across as many suitable desktop destinations as reasonably possible. It autonomously discovers opportunities, selects different destinations, and uses different interaction methods rather than repeating one action indefinitely.

**The defining personality**: Extreme persistence without malicious intent.

## Features

- **Cross-platform**: Linux (X11/Wayland), macOS, Windows
- **Multiple destinations**: Clipboard, applications, browsers, file system, notifications
- **Intelligent discovery**: Automatically finds image-capable applications and interfaces
- **Varied interaction methods**: Clipboard paste, drag-and-drop, file import, data URLs, HTML injection
- **Browser automation**: Opens tabs, navigates to local pages, injects images via CDP/WebDriver
- **Configurable timing**: Randomized delays (2-60s) with jitter
- **Persistence with respect**: Runs relentlessly while invited, stops immediately when dismissed
- **Safety first**: No external uploads, respects exclusions, honors user autonomy
- **Interfaces**: CLI and TUI (Text User Interface)

## Installation

### From Source

```bash
git clone https://github.com/yourusername/relentless-image-persistence
cd relentless-image-persistence
pip install -e .
```

### With Optional Dependencies

```bash
# With Playwright browser automation
pip install -e .[browser]

# With Selenium browser automation
pip install -e .[selenium]

# With Textual TUI
pip install -e .[textual]

# Development dependencies
pip install -e .[dev]
```

### System Dependencies

**Linux**:
```bash
# Ubuntu/Debian
sudo apt install xdotool xclip wmctrl python3-pil

# Fedora
sudo dnf install xdotool xclip wmctrl python3-pillow

# Arch
sudo pacman -S xdotool xclip wmctrl python-pillow
```

**macOS**:
```bash
# No additional dependencies required (uses osascript)
```

**Windows**:
```bash
# Requires PowerShell 5.1+ (built into Windows 10/11)
```

## Quick Start

```bash
# Basic usage
relentless --image ~/Pictures/my-image.png

# Dry run (see what would happen without executing)
relentless --image ~/Pictures/my-image.png --dry-run

# Custom config
relentless --config ~/.config/relentless/config.yaml --image ~/Pictures/photo.png

# List discovered destinations
relentless --image ~/Pictures/photo.png --list-destinations

# Limit actions
relentless --image ~/Pictures/photo.png --max-actions 50
```

## Configuration

Create a configuration file at `~/.config/relentless-image-persistence/config.yaml`:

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

destinations:
  clipboard: true
  applications: true
  browser: true
  file_system: true
  notifications: true

browser:
  enabled: true
  preferred: "auto"  # auto, chrome, firefox, edge, brave, safari
  reuse_sessions: true
  local_only: true
  actions:
    - "new_tab_image"
    - "new_tab_data_url"
    - "local_editor"

scheduling:
  randomize: true
  jitter: 0.3
  pause_on_user_activity: true
  idle_threshold: 10

ui:
  type: "tui"  # cli, tui
  show_notifications: true
```

## Usage

### CLI Mode

```bash
relentless --image ~/Pictures/photo.png
```

Press `Ctrl+C` to stop gracefully.

### TUI Mode

```bash
relentless --image ~/Pictures/photo.png --ui tui
```

TUI Keybindings:
- `Tab` / `→` / `←` - Switch tabs
- `Space` - Pause/Resume
- `e` - Emergency stop
- `q` / `Ctrl+C` - Quit
- `?` - Help
- `r` - Refresh destinations
- `d` - Toggle dry-run mode

## Architecture

```
relentless-image-persistence/
├── src/
│   ├── core/           # Core types, orchestration engine
│   ├── config/         # Configuration management
│   ├── image/          # Image loading, validation, conversion
│   ├── clipboard/      # Cross-platform clipboard management
│   ├── platform/       # Platform-specific adapters
│   │   ├── linux_adapter.py
│   │   ├── macos_adapter.py
│   │   └── windows_adapter.py
│   ├── browser/        # Browser automation (CDP, WebDriver)
│   ├── discovery/      # Application & destination discovery
│   ├── registry/       # Destination registry with stats
│   ├── scheduling/     # Timing, action scheduling
│   ├── ui/             # CLI and TUI interfaces
│   └── utils/          # Logging, helpers
├── config/
│   └── default.yaml    # Default configuration
└── tests/              # Unit and integration tests
```

### Core Components

1. **Engine** (`core/engine.py`) - Main orchestration, lifecycle management
2. **Platform Adapters** (`platform/`) - Abstract OS-specific operations
3. **Destination Providers** (`discovery/providers.py`) - Handle different destination types
4. **Registry** (`registry/destination_registry.py`) - Tracks destinations, stats, selection
5. **Scheduler** (`scheduling/engine.py`) - Timing, action selection, execution
6. **Browser Manager** (`browser/automation.py`) - CDP/WebDriver automation

## Destination Types

### Clipboard
- System clipboard (copy/paste)
- Clipboard history (where available)

### Applications
- Text editors (VS Code, Vim, Gedit, Notepad++)
- Office suites (LibreOffice, MS Office)
- Image editors (GIMP, Krita, Photoshop)
- Note apps (Obsidian, Notion, Joplin)
- Browsers (Firefox, Chrome, Edge, Safari)
- Communication (Slack, Discord, Telegram)

### Browser
- New tabs with data URLs
- HTML file display
- Image injection into pages
- Local editor pages

### File System
- Output directory (`~/Pictures/RelentlessImages`)
- Desktop
- Pictures folder

### Notifications
- Desktop notifications with image preview

## Safety & Ethics

This program is designed with **absolute respect for user autonomy**:

- ✅ Never prevents closing the application
- ✅ Never interferes with shutdown/logout/reboot
- ✅ Never relaunches after deliberate stop
- ✅ Never disables system controls
- ✅ Never uploads to external services without explicit config
- ✅ Never conceals processes or disguises activity
- ✅ Never makes the computer unusable

**If the user closes the program, it closes. No arguments, warnings, guilt trips, or attempts to restart.**

## Emergency Revert

The application includes a comprehensive emergency revert system triggered by typing the phrase **"arthur gamboa"** (case-insensitive, space-insensitive).

### How It Works

When the trigger phrase is detected:

1. **Immediate Shutdown** - All automation stops instantly:
   - Scheduler and scheduled actions cancelled
   - Clipboard monitoring stopped
   - Browser interactions terminated
   - Background workers cleanly terminated
   - New operations prevented

2. **State Restoration** - Best-effort restoration of pre-automation state:
   - Clipboard contents (images and text) restored
   - Previously focused window/application restored
   - Window positions and sizes restored (where supported)
   - Temporary files cleaned up
   - Configuration changes reverted

3. **Report Generation** - Detailed report saved to `~/.local/share/relentless-image-persistence/emergency/reports/`

### Trigger Detection

The trigger phrase **"arthur gamboa"** is detected with:
- **Case-insensitive**: `Arthur Gamboa`, `ARTHUR GAMBOA`, `arthur gamboa`
- **Space-insensitive**: `arthurgamboa`, `arthur gamboa`, `arthur    gamboa`, `arthur\tgamboa`
- **Normalized comparison**: Whitespace removed, case folded

### Platform Support

| Feature | Linux | macOS | Windows |
|---------|-------|-------|---------|
| Clipboard restore | ✅ | ✅ | ✅ |
| Window focus restore | ✅ | ✅ | ✅ |
| Window position restore | X11 only | Limited* | ✅ |
| Application focus restore | ✅ | ✅ | ✅ |
| Temp file cleanup | ✅ | ✅ | ✅ |

*macOS window positioning requires Accessibility permissions

### Configuration

```yaml
emergency:
  enabled: true                    # Enable/disable emergency revert
  trigger_phrase: "arthur gamboa"  # Custom trigger phrase
  auto_snapshot: true              # Auto-capture state snapshots
  snapshot_interval: 30            # Seconds between snapshots
  max_snapshots: 10                # Maximum snapshots to retain
  snapshot_dir: "~/.local/share/relentless-image-persistence/emergency/snapshots"
  report_dir: "~/.local/share/relentless-image-persistence/emergency/reports"
  confirm_manual: true             # Confirm before manual trigger
```

### Limitations

- **Cannot reverse** images already sent to external applications, uploaded to websites, or viewed by others
- **Wayland support** for window positioning is limited
- **Global key detection** requires platform-specific permissions (stdin monitoring used by default)
- **Window positions** on macOS require Accessibility permissions

The emergency revert is designed to be a safety net - not a keylogger. Only the minimum input buffer needed to detect the trigger phrase is maintained, and it's cleared immediately after detection.

### Running Tests

```bash
pytest tests/ -v
```

### Code Style

```bash
# Format
black src/ tests/

# Lint
ruff check src/ tests/

# Type check
mypy src/
```

### Adding New Destinations

1. Create a new provider in `src/discovery/providers.py` inheriting from `DestinationProvider`
2. Implement required methods: `discover()`, `test_destination()`, `execute()`, `cleanup_destination()`
3. Register in `create_providers()` function
4. Add configuration options to `config/default.yaml`

## Platform Support

| Feature | Linux | macOS | Windows |
|---------|-------|-------|---------|
| Clipboard | ✅ | ✅ | ✅ |
| Window management | ✅ | ✅ | ✅ |
| Keyboard automation | ✅ | ✅ | ✅ |
| Application discovery | ✅ | ✅ | ✅ |
| Browser automation | ✅ | ✅ | ✅ |
| Notifications | ✅ | ✅ | ✅ |
| File system | ✅ | ✅ | ✅ |
| Wayland support | Partial | N/A | N/A |

## Troubleshooting

### No destinations found
- Ensure target applications are running
- Check `xdotool`, `xclip`, `wmctrl` are installed (Linux)
- Verify accessibility permissions (macOS)

### Browser automation not working
- Install Playwright: `pip install playwright && playwright install`
- Or Selenium: `pip install selenium`
- Ensure browser supports remote debugging

### Permission errors
- Linux: May need X11 permissions for automation
- macOS: Grant Accessibility permissions in System Preferences
- Windows: Run PowerShell as Administrator for some operations

## License

MIT License - see LICENSE file for details.

## Philosophy

> **Be relentless while invited. Be completely obedient when dismissed.**

The application should be annoying by choice, never by force. Persistence is its personality. User autonomy is non-negotiable.