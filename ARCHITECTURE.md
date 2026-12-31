# Architecture Documentation

## Overview

Relentless Image Persistence Automation is a cross-platform desktop automation system designed to persistently distribute a user-selected image across various desktop destinations.

Design invariants (enforced in code, covered by tests where noted):

1. **No fake successes.** An action reports SUCCESS only when the underlying
   operation actually completed. Unsupported capabilities (e.g. drag-and-drop)
   are reported as unsupported, never simulated.
2. **Nothing hangs the loop.** Every external command runs through a
   cancellation-safe helper with a timeout; every provider action runs under an
   executor watchdog; hung clipboard backends are abandoned, not retried.
3. **Dismissal is absolute.** SIGINT/SIGTERM/emergency-stop cancel in-flight
   work and kill child processes; an emergency-stopped engine refuses to start
   again until explicitly reset.
4. **Long sessions stay bounded.** Histories, logs, error lists, file
   retention, duplicate suppression, failure cooldowns and backoff all have caps.

## Project Structure

```
relentless-image-persistence/
├── src/
│   ├── core/                 # Core orchestration and types
│   │   ├── engine.py         # Main orchestration engine
│   │   └── types.py          # Core data types, enums, abstract bases
│   ├── config/               # Configuration management
│   │   └── manager.py        # Layered YAML config, tolerant of drift
│   ├── image/                # Image loading and processing
│   │   └── manager.py        # PIL-based handling, hot reload on change
│   ├── clipboard/            # Cross-platform clipboard
│   │   └── manager.py        # Per-platform ops, contention retries,
│   │                         #   hang detection, monitor with backoff
│   ├── platform_adapter/     # Platform-specific implementations
│   │   ├── __init__.py       # Factory and platform detection
│   │   ├── linux_adapter.py  # X11/Wayland via xdotool, xclip, wmctrl
│   │   ├── macos_adapter.py  # macOS via osascript (escaped interpolation)
│   │   └── windows_adapter.py # Windows via PowerShell (Get-Process based)
│   ├── browser/              # Browser automation
│   │   └── automation.py     # CDP (page-target aware) + Playwright/Selenium
│   ├── discovery/            # Destination providers
│   │   └── providers.py      # clipboard/apps/browser/fs/notify/wallpaper
│   ├── registry/             # Destination registry
│   │   └── destination_registry.py # Stats, selection, cooldowns, pruning
│   ├── scheduling/           # Timing and execution
│   │   └── engine.py         # Scheduler loop + ActionExecutor (timeouts,
│   │                         #   bounded retries with method fallback)
│   ├── ui/                   # User interfaces
│   │   ├── cli.py            # Command-line interface (in-memory overrides)
│   │   └── tui.py            # Curses TUI on a dedicated engine-loop thread
│   └── utils/                # Utilities
│       ├── logging.py        # Structured logging (JSON + console, bounded)
│       └── subprocess.py     # Cancellation-safe command execution
├── config/
│   └── default.yaml          # Default configuration
├── tests/                    # Unit and integration tests (324)
├── pyproject.toml            # Package configuration
└── README.md                 # User documentation
```

## Core Components

### 1. Orchestration Engine (`core/engine.py`)

The `RelentlessEngine` class coordinates all components:

- Layered configuration load with in-memory CLI overrides applied pre-init
- Initializes image manager, platform adapter, clipboard (shared with
  providers), browser manager, providers, registry, discovery, executor,
  scheduler
- Lifecycle: start/stop/pause/resume/emergency_stop; `stop()` is idempotent
  and always releases `wait_for_shutdown()` (even when called before start)
- Signals via `loop.add_signal_handler` (SIGINT/SIGTERM) with a
  `signal.signal` fallback; handlers removed on cleanup
- Session stats synchronized from scheduler action callbacks
- Session ends automatically when the scheduler hits `max_actions_per_session`
  (session-end callback → engine.stop())
- Source-image hot reload: the scheduler refreshes the image each cycle via a
  refresher backed by `ImageManager.reload_if_changed()`

### 2. Platform Adapters (`platform_adapter/`)

Abstract base class `PlatformAdapter` with platform-specific implementations.
All command execution goes through `utils.subprocess.run_cmd` (timeouts,
kill-on-cancel). Adapters expose optional capabilities as attributes:

- `supports_drag_drop: bool` — providers only offer DRAG_AND_DROP when true
  (currently false everywhere; genuine synthesis is not reliably possible)
- `open_file(path)` — open with the default application (xdg-open / open /
  Invoke-Item); backs the FILE_WRITE method honestly

**Linux** (`linux_adapter.py`):
- `xdotool` keyboard/window automation, `wmctrl` window enumeration,
  `xprop` window details; Wayland clipboard via `wl-copy`
- Window listing tolerates empty titles; focus falls back to wmctrl

**macOS** (`macos_adapter.py`):
- `osascript` for windows/keystrokes/clipboard/notifications
- All interpolated strings escaped (`escape_applescript`)
- Window list uses TAB-separated AppleScript records, parsed defensively
- Key parsing handles multiple modifiers (`ctrl+shift+v` regression fixed)

**Windows** (`windows_adapter.py`):
- PowerShell for everything; window enumeration via `Get-Process
  MainWindowTitle` (reliable) instead of fragile EnumWindows delegates
- SendKeys conversion: correct `{F1}`-style function keys, brace-escaped
  special characters, `plus` keyword for literal `+`
- PowerShell string literals escaped (single-quote doubling)

### 3. Destination Providers (`discovery/providers.py`)

- **ClipboardProvider**: system clipboard via the *shared* ClipboardManager
  (no per-action monitors); backend failure is marked `fatal` (no pointless
  method retries)
- **ApplicationProvider**: open windows; honours `discovery.excluded_apps`,
  `excluded_windows`, `discovery.preferred_apps` (confidence boost),
  `discovery.min_confidence` and `safety.protected_processes`; verifies the
  window still exists before acting; closed windows → `fatal` failure so the
  registry prunes them
- **BrowserProvider**: CDP/WebDriver destinations (tabs are dynamic and
  pruned); no fake paste — clipboard paste into a browser goes through the
  real adapter; HTML pages written to a pruned cache dir, never deleted while
  loading
- **FileSystemProvider**: output dir + existing Desktop/Pictures only (never
  creates stray dirs); duplicate suppression by checksum; retention cap that
  deletes *only* generated `relentless_*` files; collision-safe filenames
- **NotificationProvider**: stages the image to a temp file, always cleaned up
- **WallpaperProvider** (opt-in): backend detection (gsettings/feh/pcmanfm/
  nitrogen, osascript, SystemParametersInfo); stages a stable wallpaper copy
  first because backends require persistent files

### 4. Destination Registry (`registry/destination_registry.py`)

- Per-destination stats: attempts, per-method success counts, average
  duration, consecutive failures
- **Failure cooldowns**: after `max_consecutive_failures` consecutive
  failures, selection skips the destination with exponential backoff
  (capped); if everything is cooling down, the soonest-to-expire candidate is
  returned so progress is never permanently blocked
- **Intelligent selection** balances reliability, recency and variety
- **Pruning**: dynamic destinations (windows/tabs) missing from the latest
  discovery cycle are removed; static destinations never are
- Discovery refreshes `metadata['last_seen']` instead of polluting attempt
  stats (regression fixed)
- Persistent JSON cache with per-entry corruption tolerance and schema-safe
  enum filtering

### 5. Scheduling Engine + Executor (`scheduling/engine.py`)

**SchedulingEngine**
- Loop survives pause/resume cycles (regression fixed: pausing during the
  inter-action delay used to silently kill scheduling)
- Interruptible sleeps: pause/stop take effect within ~0.5s even during long
  delays
- Bounded backoff when no destinations exist (5s → 60s cap)
- Idle detection with computed waits instead of busy polling
- Emergency stop flag checked every iteration; `start()` refuses afterwards
- Session-end callbacks notify the engine when the loop ends on its own
  (max actions) so the CLI/TUI exit instead of waiting forever
- Action + session-end callback hooks for observability

**ActionExecutor**
- Provider lookup by destination type
- Per-action watchdog (`scheduling.action_timeout`, default 60s): a hung
  provider is cancelled (and its child processes killed), never awaited
- Bounded retries (`scheduling.max_retries`, default 1) with alternative
  methods, preferring historically successful ones; `fatal` failures skip
  retries
- Every attempt recorded in the registry (dry runs record nothing)
- Skips (duplicate suppression) counted separately from successes/failures

### 6. Browser Automation (`browser/automation.py`)

- **CDP backend** (Chromium only; Firefox/Safari are declined quickly):
  - HTTP REST calls with timeouts; `/json/new` tried as PUT then GET (modern
    Chromium requires PUT)
  - Page commands (`Page.navigate`, `Runtime.evaluate`) go to a *page
    target's* WebSocket URL — the browser-level endpoint cannot serve them
  - Injection payloads embedded as JSON string literals (no quote breaking)
  - Launched browser processes are tracked, terminated on cleanup; a reused
    user browser is never touched
  - HTML pages live in a per-session temp dir removed on cleanup
- **WebDriver backend**: Playwright preferred, Selenium fallback; blocking
  Selenium calls run via `asyncio.to_thread`; resources released in
  `cleanup()` with per-step error isolation
- **BrowserManager**: CDP-first selection, explicit enabled flag, cleanup
  that survives backend errors

### 7. Utilities

- `utils/subprocess.py`: `run_cmd()` — every external command in the project;
  guaranteed kill on timeout/cancellation; raises `CommandTimeoutError`
- `utils/logging.py`: console + rotating text + JSONL logs; handler close on
  reconfigure (no fd leaks); unwritable log dir degrades gracefully; bounded
  action log

## Configuration

Configuration hierarchy (later wins):

1. Built-in Python defaults (always available — installed packages need no YAML)
2. `config/default.yaml` or `--config FILE`
3. `~/.config/relentless-image-persistence/config.yaml` (skippable with
   `--no-user-config`)
4. CLI flags → in-memory overrides (never written back to disk)

Tolerance rules:

- Unknown keys in typed sections are dropped with a warning (no crashes)
- Invalid YAML falls back to built-in defaults with a logged error
- Platform sections are keyed by name (`linux`/`macos`/`windows`), mapped
  from `Platform` enum values explicitly

Key sections: `core` (timing, dry-run, logging), `image`, `destinations`,
`file_system` (output_dir, skip_duplicates, max_files), `scheduling`
(incl. action_timeout, max_retries, cooldowns), `discovery` (exclusions,
preferred apps), `browser`, `clipboard`, `wallpaper`, `platform`, `safety`.

## Safety & Ethics

The system is designed with absolute respect for user autonomy:

- **Never** prevents application closure; signals shut everything down
- **Never** interferes with system shutdown
- **Never** relaunches after deliberate stop; emergency stop is irreversible
  until explicitly reset
- **Never** disables system controls
- **Never** uploads to external services (browser flows are local-only)
- **Never** conceals processes
- **Never** deletes user files (retention removes only generated files)
- Emergency stop available in CLI (signal), TUI (`e`), and API
- Respects application and user exclusions and protected processes

## Testing

324 tests across 11 files, all hermetic (mocked subprocess/CDP/clipboard):

- `test_core.py`, `test_config.py`, `test_image.py`, `test_registry.py`,
  `test_scheduling.py` — original baseline (48)
- `test_clipboard.py` — capability detection, data URLs, contention retries,
  hang detection, monitor backoff, cleanup
- `test_browser.py` — detection, PUT/GET fallbacks, page-target connections,
  payload escaping, temp-file hygiene, process termination, backend fallback
- `test_providers.py` — exclusions, protected processes, method gating,
  dedupe/retention/collisions, wallpaper backends and command construction
- `test_engine.py` — init failures, overrides, stop-before-start, emergency
  stop semantics, session stats, callback isolation, cleanup robustness
- `test_scheduling_advanced.py` — pause-during-sleep regression, emergency
  stop, action timeout, retry/fallback, cooldowns, pruning, session-end
- `test_adapters.py` — key parsing, window parsing, SendKeys/AppleScript
  escaping, cancellation kills children
- `test_config_advanced.py`, `test_logging.py`, `test_cli.py`, `test_tui.py`,
  `test_idle_and_boost.py` (idle detection parsing, scheduler idle integration,
  known-app confidence boost)

Run: `python -m pytest tests/ -v`

Quality gates (all clean):
- Lint: `python -m ruff check src/ tests/`
- Types: `python -m mypy src/` (advisory baseline: `check_untyped_defs` on,
  strict annotation modes off — the desktop-API boundary is dynamically typed
  by nature; widening is tracked as future work)

### Idle detection

`pause_on_user_activity` is backed by a real platform idle detector
(`utils/idle.py`): `xprintidle` on Linux, `IOHIDSystem.HIDIdleTime` via
ioreg on macOS, `GetLastInputInfo` via PowerShell on Windows. When no
detector is available the scheduler falls back to a wall-clock heuristic
(idle after `idle_threshold` from startup) and logs once. The detector query
is timeout-bounded (`scheduling.idle_query_timeout`, default 8s) and failures
never wedge the loop.

### Known-app confidence boost

At startup the engine runs the platform application discovery
(`create_application_discovery`) to build an advisory set of image-capable
app names/executables. `ApplicationProvider` uses it to slightly boost the
selection confidence of matching open windows. Nothing is ever launched from
this set; discovery is timeout-bounded and failure-tolerant.

### Verification status (honesty ledger)

| Area | Status |
|------|--------|
| Core orchestration, scheduling, registry, config, image | Tested (unit + integration, mocked) |
| Linux adapters (command construction/parsing) | Tested with mocked tools |
| Linux end-to-end (discovery → FS writes → dedupe → retention) | **Verified live** on this Linux host |
| CLI (list/discover/dry-run/real runs, exit codes) | **Verified live** on this Linux host |
| Notifications (notify-send) | **Verified live**: action executed, temp file cleaned up |
| Clipboard hang handling (wl-copy without compositor) | **Verified live**: 10s cap, process killed, honest FAILED action, no retry storm |
| TUI (render → run → auto-stop → quit) | **Verified live** in a pty: screen rendered, engine ran on its loop thread, clean exit code 0 |
| macOS adapter logic | Parsing/escaping unit-tested; **not run on macOS** |
| Windows adapter logic | Parsing/escaping unit-tested; **not run on Windows** |
| CDP browser flows (Brave headless) | **Verified live**: launched with debug port, PUT /json/new tab creation, page-target navigation, HTML injection, and complete process-group teardown on exit (0 surviving processes, port closed) |
| Wallpaper (GNOME gsettings) | **Verified live**: backend detected, action executed, `picture-uri` actually changed to a valid unquoted `file://` URI and restored afterwards |
| Wallpaper (feh/pcmanfm/nitrogen/xfconf/macOS/Windows) | Command construction unit-tested; not run against those backends |

Anything marked "not run on X" must be treated as best-effort until verified
on a real device of that OS.

## Extending

### Adding New Destination Types

1. Create a provider in `discovery/providers.py` inheriting from `DestinationProvider`
2. Implement `discover()`, `test_destination()`, `execute()`, `cleanup_destination()`
3. Register in `create_providers()`
4. Add configuration to `config/default.yaml` and tests in `tests/test_providers.py`

Rules: no success without action; `metadata['fatal'] = True` for
non-retryable failures; dynamic destinations set `metadata['dynamic'] = True`;
all commands via `utils.subprocess.run_cmd`.

### Adding New Platforms

1. New adapter in `platform_adapter/` inheriting from `PlatformAdapter`
2. Implement abstract methods; set `supports_drag_drop` and `open_file` honestly
3. Add to the factory in `platform_adapter/__init__.py` and `PLATFORM_CONFIG_KEYS`

### Adding New Browser Actions

1. Add the action to `BrowserProvider` in `discovery/providers.py`
2. Implement in `CDPBrowserAutomation` and/or `WebDriverBrowserAutomation`
3. Register in the `browser.actions` config
