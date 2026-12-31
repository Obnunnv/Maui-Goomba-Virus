# Architecture Documentation

## Overview

Relentless Image Persistence Automation is a cross-platform desktop automation system designed to persistently distribute a user-selected image across various desktop destinations.

## Project Structure

```
relentless-image-persistence/
├── src/
│   ├── core/                 # Core orchestration and types
│   │   ├── engine.py         # Main orchestration engine
│   │   └── types.py          # Core data types and enums
│   ├── config/               # Configuration management
│   │   └── manager.py        # YAML config with user overrides
│   ├── image/                # Image loading and processing
│   │   └── manager.py        # PIL-based image handling
│   ├── clipboard/            # Cross-platform clipboard
│   │   └── manager.py        # Clipboard operations per platform
│   ├── platform_adapter/     # Platform-specific implementations
│   │   ├── __init__.py       # Factory and platform detection
│   │   ├── linux_adapter.py  # X11/Wayland via xdotool, xclip, wmctrl
│   │   ├── macos_adapter.py  # macOS via osascript
│   │   └── windows_adapter.py # Windows via PowerShell
│   ├── browser/              # Browser automation
│   │   └── automation.py     # CDP and WebDriver backends
│   ├── discovery/            # Destination discovery
│   │   └── providers.py      # Destination providers per type
│   ├── registry/             # Destination registry
│   │   └── destination_registry.py # Stats, selection, caching
│   ├── scheduling/           # Timing and execution
│   │   └── engine.py         # Scheduler with variety algorithms
│   ├── ui/                   # User interfaces
│   │   ├── cli.py            # Command-line interface
│   │   └── tui.py            # Text-based UI (curses)
│   └── utils/                # Utilities
│       └── logging.py        # Structured logging (JSON + console)
├── config/
│   └── default.yaml          # Default configuration
├── tests/                    # Unit and integration tests
├── pyproject.toml            # Package configuration
└── README.md                 # User documentation
```

## Core Components

### 1. Orchestration Engine (`core/engine.py`)

The `RelentlessEngine` class coordinates all components:
- Initializes platform adapter, clipboard, browser, image manager
- Creates destination providers and registry
- Manages scheduler lifecycle (start/stop/pause/resume)
- Handles signals for graceful shutdown
- Provides callbacks for UI updates

### 2. Platform Adapters (`platform_adapter/`)

Abstract base class `PlatformAdapter` with platform-specific implementations:

**Linux** (`linux_adapter.py`):
- Uses `xdotool` for keyboard/window automation
- Uses `xclip`/`wl-copy` for clipboard
- Uses `wmctrl` for window enumeration
- Detects Wayland vs X11

**macOS** (`macos_adapter.py`):
- Uses `osascript` for AppleScript automation
- Uses `pbcopy`/`pbpaste` for clipboard
- Native notification support

**Windows** (`windows_adapter.py`):
- Uses PowerShell with .NET for automation
- Windows clipboard API via PowerShell
- UI Automation for window management

### 3. Destination Providers (`discovery/providers.py`)

Each provider handles a destination type:

- **ClipboardProvider**: System clipboard copy/paste
- **ApplicationProvider**: Running applications via window automation
- **BrowserProvider**: Browser tabs via CDP/WebDriver
- **FileSystemProvider**: Local file system directories
- **NotificationProvider**: Desktop notifications with images

### 4. Destination Registry (`registry/destination_registry.py`)

- Tracks all discovered destinations with statistics
- Intelligent selection algorithm balancing:
  - Reliability (success rate)
  - Recency (avoid recently used)
  - Variety (prefer different destinations/methods)
- Persistent caching to JSON

### 5. Scheduling Engine (`scheduling/engine.py`)

- Configurable timing with randomization and jitter
- Variety enforcement (avoid same destination/method repeatedly)
- Idle detection (pause when user active)
- Dry-run mode for testing
- Session statistics tracking

### 6. Browser Automation (`browser/automation.py`)

Two backends:
- **CDP (Chrome DevTools Protocol)**: Lightweight, connects to existing browser
- **WebDriver (Playwright/Selenium)**: Full browser control

Actions:
- New tab with data URL image display
- HTML file creation and navigation
- Image injection into existing pages

## Configuration

Configuration hierarchy:
1. `config/default.yaml` - Built-in defaults
2. `~/.config/relentless-image-persistence/config.yaml` - User overrides
3. CLI arguments - Runtime overrides

Key sections:
- `core`: Timing, dry-run, logging
- `image`: Source path, size limits
- `destinations`: Enable/disable destination categories
- `browser`: Browser selection, local-only mode
- `scheduling`: Randomization, idle detection
- `platform`: Platform-specific tool preferences

## Safety & Ethics

The system is designed with absolute respect for user autonomy:
- **Never** prevents application closure
- **Never** interferes with system shutdown
- **Never** relaunches after deliberate stop
- **Never** disables system controls
- **Never** uploads to external services without explicit config
- **Never** conceals processes
- Emergency stop via configurable key combination
- Respects application and user exclusions

## Testing

Unit tests cover:
- Core types and enums
- Configuration loading and validation
- Image loading and validation
- Destination registry operations
- Scheduling engine behavior
- Action execution (dry-run and normal)

Run tests: `PYTHONPATH=src python -m pytest tests/ -v`

## Usage

```bash
# Basic usage
relentless --image ~/Pictures/photo.png

# Dry run (preview actions)
relentless --image ~/Pictures/photo.png --dry-run

# Custom config
relentless --config ~/.config/relentless/config.yaml --image ~/Pictures/photo.png

# List destinations
relentless --image ~/Pictures/photo.png --list-destinations

# TUI mode
relentless --image ~/Pictures/photo.png --ui tui
```

## Extending

### Adding New Destination Types

1. Create a new provider in `discovery/providers.py` inheriting from `DestinationProvider`
2. Implement required methods: `discover()`, `test_destination()`, `execute()`, `cleanup_destination()`
3. Register in `create_providers()` function
4. Add configuration options to `config/default.yaml`

### Adding New Platforms

1. Create new adapter in `platform_adapter/` inheriting from `PlatformAdapter`
2. Implement all abstract methods
3. Add to factory in `platform_adapter/__init__.py`

### Adding New Browser Actions

1. Add action to `BrowserProvider` in `discovery/providers.py`
2. Implement in `CDPBrowserAutomation` and/or `WebDriverBrowserAutomation`
3. Register in `browser.actions` config