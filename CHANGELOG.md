# Changelog

## v1.1.0

### Reliability (bugs fixed)

- **Scheduler**: pausing during the inter-action delay silently killed the
  scheduling loop; pause/resume now works from any state, including repeated
  cycles. (`scheduling/engine.py`)
- **Scheduler**: a hung provider action could wedge the loop forever; every
  action now runs under a bounded watchdog (`scheduling.action_timeout`).
- **Engine**: `stop()` before `start()` left `wait_for_shutdown()` hanging;
  shutdown is now always signalled. Double-stop and stop-while-stopped are safe.
- **Engine**: emergency stop was a no-op flag; it now halts scheduling
  immediately, blocks restarts until explicitly reset, and works before start.
- **Engine**: the CLI hung forever when `max_actions_per_session` was reached
  (the scheduler ended on its own but nobody told the engine). Session-end
  callbacks now finish the session cleanly.
- **Engine**: engine-level session stats were never updated (always zero);
  they are now synchronized from scheduler action callbacks, and skipped
  (duplicate) actions are counted separately from failures.
- **Engine**: signal handling moved to `loop.add_signal_handler` (with a
  fallback), replacing a fragile `asyncio.create_task` inside `signal.signal`.
- **Scheduler**: discovery refreshed destinations by polluting `last_attempt`
  (skewing selection scores); discovery now updates `last_seen` metadata only.
- **Config**: `get_platform_config()` looked up `platform.darwin`/`platform.win32`
  while the YAML sections are `macos`/`windows` — macOS/Windows platform
  settings were silently ignored.
- **Config**: the global config manager singleton leaked one caller's config
  to callers requesting different paths; mismatched requests now get a fresh
  manager. Unknown YAML keys crashed typed config access; they are now
  filtered with a warning. Corrupt/missing YAML falls back to built-in
  defaults.
- **CLI**: running the tool rewrote the user's config file with the fully
  merged (and path-expanded) config; CLI flags are now in-memory overrides
  and config files are never modified. `--max-actions 0` / `--min-delay 0`
  were silently ignored.
- **TUI**: `asyncio.run()` was called from the UI thread against coroutines
  bound to a different loop — pause/resume/stop/exclude could not work and
  exclude/enable/emergency-reset raised `TypeError` at runtime. The engine
  now runs on a dedicated loop thread with thread-safe submission; the
  sync registry operations are called directly.
- **Packaging**: the console script pointed at an async function (the
  installed entry point returned a coroutine instead of running); package
  discovery installed top-level `core`/`ui`/... while code and entry points
  referenced `src.*`; a malformed `[project.entry-points]` table conflicted
  with `[project.scripts]`. Missing `__init__.py` files added for all
  subpackages.
- **Windows adapter**: SendKeys conversion emitted `{{F1}}` (literal text)
  instead of `{F1}`; window enumeration via EnumWindows delegates silently
  failed on many systems (replaced with `Get-Process MainWindowTitle`);
  notifications and paths are now escaped for PowerShell.
- **macOS adapter**: only the first modifier in key combos was parsed
  (`ctrl+shift+v` sent `ctrl+v`); window listing returned nothing
  (unimplemented parser); AppleScript interpolation now escapes quotes.
- **Linux adapter**: window listing dropped windows with empty titles;
  focus falls back to wmctrl when xdotool fails; screenshot tool order fixed
  (stdout-capable tools first, PNG magic verified).
- **Clipboard**: `import base64` lived at the bottom of the module; the macOS
  setter only worked for PNG (non-PNG images now convert via Pillow);
  hung backends (e.g. `wl-copy` without a compositor) were retried 3x at 30s
  each — hangs are now detected (10s cap) and final, contention retries are
  bounded; the monitor loop backs off exponentially on errors.
- **Browser (CDP)**: `Page.navigate`/`Runtime.evaluate` were sent to the
  browser-level WebSocket, which cannot serve them — commands now go to a
  page target's WebSocket URL; `/json/new` used POST (modern Chromium
  requires PUT, GET fallback retained); JS payloads are JSON-escaped;
  generated HTML temp files leaked (session dir, removed on cleanup);
  browsers launched by the tool were never terminated (now tracked and
  killed; reused user browsers are never touched); all HTTP/WS calls have
  timeouts; non-Chromium browsers are declined quickly instead of hanging.
- **Providers**: browser "clipboard paste" reported success without pasting
  (fake success removed — real paste via adapter or explicit failure);
  per-action `ClipboardManager` instances spawned monitor tasks (shared
  manager injected); file-system destinations grew unboundedly and rewrote
  identical images every cycle (duplicate suppression + retention cap that
  only deletes generated files); Desktop/Pictures destinations were
  registered (and created) even when absent; vanished windows/tabs were
  never pruned from the registry.
- **All adapters**: external commands run through a cancellation-safe helper
  — emergency stop and timeouts can no longer orphan child processes.

### Features

- **`relentless --doctor`**: diagnostic report of everything this machine can
  actually do (clipboard/window/browser/wallpaper/idle tooling, dependency
  and config status) — no side effects, supports the honest platform story.
- **Browser process-group lifecycle**: Chromium browsers daemonize (the
  tracked child exits while the real tree reparents to init). Browsers are
  now launched in their own process group (`start_new_session`) and the
  whole group is signalled on cleanup — verified live with headless Brave:
  0 surviving processes and a closed debug port after exit. A duplicate
  launch is also refused when the debug port already serves (Chromium would
  hand off to the existing instance and exit, leaving an untracked browser).
- **`browser.headless`** option: run the CDP backend without a visible
  window (useful on display-less hosts and for verification).
- **Precise CDP tab targeting**: `new_tab()` records the created target id
  and page commands (`navigate`, `inject_image`) target that exact tab,
  falling back to the last page target only when the tracked tab is gone.
- **Desktop wallpaper destination** (opt-in: `--widgets` /
  `destinations.widgets`): GNOME gsettings, XFCE xfconf, feh, pcmanfm,
  nitrogen on Linux; AppleScript on macOS; SystemParametersInfo via
  PowerShell on Windows. Image staged to a stable path first (backends
  require files). gsettings path verified live.
- **Real user-idle detection** backing `pause_on_user_activity`:
  `xprintidle` (Linux), `IOHIDSystem.HIDIdleTime` (macOS),
  `GetLastInputInfo` (Windows), with bounded query timeout and a
  wall-clock fallback when no detector exists.
- **Bounded retries with method fallback** in the action executor
  (`scheduling.max_retries`, `retry_delay`); fatal failures (dead window,
  missing backend) skip retries.
- **Failure cooldowns**: destinations failing `max_consecutive_failures`
  times back off exponentially (capped) instead of being hot-looped;
  selection never dead-ends when everything is cooling down.
- **Source-image hot reload**: long sessions pick up edits to the source
  file and re-sync the clipboard.
- **Advisory known-app confidence boost**: startup application discovery
  (previously dead code) now slightly prefers windows of known
  image-capable applications. Nothing is ever launched from it.
- **`image.preferred_viewer`**: open images with a user-chosen application
  (`xdg-open -a` / `open -a` / `Start-Process`) instead of the system
  default.
- **CLI**: `--tui`, `--exclude PATTERN` (repeatable), `--widgets`,
  `--no-user-config`, fixed `--max-actions`/`--min-delay` zero handling,
  error reporting on init failure, skip-aware final stats.
- **TUI**: destination selection (up/down), exclude (`x`) / re-enable
  (`n`), dry-run toggle, emergency stop with reset flow, transient status
  messages, resize-safe curses drawing.
- **Honest capability reporting**: adapters expose `supports_drag_drop`
  (false everywhere — genuine synthesis is not reliably possible) and
  `open_file()`; providers only offer methods that can actually run.

### Tests & quality

- Test suite grown from **48 to 324** tests, all hermetic (mocked
  subprocess/CDP/clipboard; no display or OS permissions needed):
  clipboard failures/hangs/contention, browser protocol fallbacks and
  cleanup, provider exclusions/retention/dedupe/wallpaper backends,
  engine shutdown/emergency-stop/crash isolation, SIGINT/SIGTERM handling,
  scheduler pause/timeout/retry/cooldown regressions, config tolerance,
  CLI integration runs, TUI loop-thread mechanics, adapter parsing/escaping,
  subprocess cancellation (orphan-process check).
- **ruff**: all checks passed (documented ignore list in `pyproject.toml`).
- **mypy**: 0 issues in 28 source files (advisory baseline; strict
  annotation modes documented as future work).
- Live-verified on Linux: discovery → scheduling → file-system writes →
  dedupe → retention → stats → clean exit, plus dry-run and list flows.
- macOS/Windows code paths are unit-tested (parsing/escaping/command
  construction) but **not verified on real devices** — see the verification
  ledger in ARCHITECTURE.md.

### Safety & philosophy

- Emergency stop remains immediate and irreversible until reset; the engine
  never relaunches after shutdown, never blocks termination, never uploads,
  never hides, never targets protected/excluded processes, and never
  deletes user files.
- New config keys documented; reserved keys (`max_concurrent`, safety
  resource limits) are explicitly marked as not-yet-enforced.
