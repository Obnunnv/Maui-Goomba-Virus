# macOS Static Analysis Report

## Summary
Static analysis of the macOS implementation in the `relentless-image-persistence` project. All existing tests pass (21 macOS-specific tests pass), mypy and ruff are clean, but several potential issues were identified through static analysis.

---

## Critical Issues

### 1. Incomplete AppleScript String Escaping (`macos_adapter.py:27-29`)
**Severity: HIGH**

The `escape_applescript` function only escapes backslashes and double quotes:
```python
def escape_applescript(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')
```

**Missing escapes:**
- Newlines (`\n` → `\n` in AppleScript)
- Tabs (`\t` → `\t`)
- Carriage returns (`\r`)
- Other control characters
- Single quotes are not escaped (though AppleScript uses double quotes for string literals)

**Impact:** User-provided strings with newlines or special characters could break AppleScript execution or cause injection vulnerabilities.

**Fix:** Extend `escape_applescript` to handle all necessary escape sequences for AppleScript string literals.

---

### 2. Incomplete Key Mapping in `_parse_keys` (lines 243-271)
**Severity: MEDIUM**

The `_parse_keys` function is missing mappings for several common keys:
- **Navigation:** `page_up`, `page_down`, `home`, `end`
- **Editing:** `insert`, `clear`
- **Function keys:** Only F1-F12 mapped (missing F13-F19 if applicable)
- **Numpad keys:** `num_0`-`num_9`, `num_+`, `num_-`, `num_*`, `num_/`, `num_enter`, `num_delete`
- **Special characters:** `,`, `.`, `/`, `;`, `'`, `[`, `]`, `\`, `` ` ``, `-`, `=`

**Impact:** Users cannot send these keys via the automation.

---

### 3. send_keys Special Character Handling
**Severity: MEDIUM**

The `send_keys` method uses `escape_applescript(key)` but:
1. The `key_literal` is interpolated directly into an AppleScript string literal
2. If `key` contains characters like `\n`, `\t`, or `"` that aren't fully escaped, the AppleScript will fail
2. No validation that the resulting AppleScript is syntactically valid

---

### 4. Clipboard Only Supports PNG on macOS
**Severity: MEDIUM** (clipboard/manager.py:274-314)

```python
async def _set_image_macos(self, image_bytes: bytes, mime_type: str) -> bool:
    # Only PNG is supported
    data_to_write = image_bytes
    suffix = 'png'
    
    if mime_type != 'image/png':
        converted = self._convert_to_png(image_bytes)
        ...
```

**Issue:** The code only uses the PNG pasteboard type (`«class PNGf»`). macOS pasteboard supports multiple formats:
- `«class PNGf»` - PNG
- `«class TIFF»` - TIFF
- `«class JPEG»` - JPEG (via conversion)
- `«class BMPf»` - BMP

**Impact:** Non-PNG images are converted to PNG (losing quality for JPEG, losing transparency handling for some formats), or fail if Pillow isn't available.

**Recommendation:** Support multiple pasteboard types based on the source image format.

---

### 5. Idle Detection Requires Accessibility Permissions
**Severity: MEDIUM** (utils/idle.py:57-72)

```python
async def _macos_idle() -> float | None:
    returncode, stdout, _ = await run_cmd(
        ['ioreg', '-c', 'IOHIDSystem', '-d', '1'], timeout=IDLE_QUERY_TIMEOUT
    )
```

**Issue:** On macOS 10.15+ (Catalina), `ioreg -c IOHIDSystem` requires:
- Full Disk Access, or
- Accessibility permissions for the terminal/app

Without these, the command returns no data or fails silently. The function returns `None` on failure, falling back to wall-clock heuristic.

**Impact:** `pause_on_user_activity` feature won't work correctly on macOS without manual permission granting.

---

### 6. Notification Image Support is Misleading
**Severity: LOW** (macos_adapter.py:305-325)

```python
async def show_notification(self, title: str, message: str, image_path: Path | None = None) -> bool:
    # ...
    if image_path:
        safe_message = f"{safe_message} ({escape_applescript(image_path.name)})"
    script = f'display notification "{safe_message}" with title "{safe_title}"'
```

**Issue:** The comment says "macOS notifications cannot embed arbitrary images through osascript" but the code still accepts `image_path` parameter and just appends the filename to the message. This is misleading - users might expect actual image embedding.

**Recommendation:** Either implement actual image support via `osascript` with `sound name` and custom bundle identifier, or remove the `image_path` parameter and document that images aren't supported.

---

### 7. Safari Detected but Not Supported
**Severity: LOW** (browser/automation.py:89-91, 167-170)

```python
'safari': {
    'darwin': ['/Applications/Safari.app/Contents/MacOS/Safari'],
},

# In CDPBrowserAutomation.initialize():
if self._browser not in CHROMIUM_BROWSERS:
    logger.debug(f"{self._browser} does not speak CDP; skipping CDP backend")
    return False
```

**Issue:** Safari is detected and may be selected as default browser, but CDP doesn't support Safari. The code falls back to WebDriver (Playwright/Selenium), but Safari support in WebDriver is limited/unstable.

**Impact:** Users on macOS with only Safari may have broken browser automation.

---

### 8. Incomplete Window Information
**Severity: LOW** (macos_adapter.py:167-189)

The `_parse_window_list` only extracts:
- Window name
- Process name
- Process ID

**Missing:**
- Window bounds (position/size)
- Window layer (normal, floating, etc.)
- Minimized/maximized state
- Window visibility
- Window ID (distinct from process ID)

---

### 9. Safari WebDriver Support Not Implemented
**Severity: LOW**

The WebDriver fallback (`WebDriverBrowserAutomation`) tries Playwright then Selenium, but:
- Playwright's Safari support is experimental/limited
- Selenium's Safari driver requires manual setup (safaridriver)
- No explicit Safari WebDriver configuration in the code

---

### 10. Notification Sound Not Configurable
**Severity: LOW**

The `show_notification` method uses default system sound. No option to:
- Disable sound
- Use custom sound
- Control sound behavior

---

### 11. Window Focus by Name Fallback is Fragile
**Severity: LOW** (macos_adapter.py:191-206)

```python
async def focus_window(self, window_id: str) -> bool:
    if str(window_id).isdigit():
        # Focus by PID
        script = f'tell application "System Events" to set frontmost of (first application process whose unix id is {window_id}) to true'
    else:
        # Fallback: treat as app name
        app_name = escape_applescript(str(window_id))
        script = f'tell application "System Events" to set frontmost of process "{app_name}" to true'
```

**Issues:**
- If `window_id` is a string that looks like a number but isn't a valid PID, it fails silently
- The fallback uses process name which may match multiple processes
- No verification that the target window actually received focus

---

### 12. Screenshot Format Fixed to PNG
**Severity: LOW** (macos_adapter.py:289-303)

```python
args = ['screencapture', '-x', '-t', 'png']
```

The format is hardcoded to PNG. No option for JPEG, TIFF, or other formats supported by `screencapture`.

---

## Positive Findings

The following areas are **well-implemented**:

1. ✅ **AppleScript escaping** - Basic escaping for backslashes and quotes exists
2. ✅ **Key parsing** - Basic modifier keys (ctrl, alt, shift, cmd) work correctly
3. ✅ **Window listing** - Tab-separated AppleScript output parsing works
4. ✅ **Clipboard PNG support** - Works correctly for PNG images
5. ✅ **File opening** - `open` command with `-a` for specific apps works
5. ✅ **Wallpaper setting** - AppleScript for desktop pictures works correctly
6. ✅ **Screencapture** - PNG screenshots work
7. ✅ **Idle detection** - `ioreg` approach is correct for macOS
7. ✅ **Notification basics** - Text notifications work
8. ✅ **Tests pass** - All 21 macOS-specific tests pass

---

## Recommendations Priority Order

1. **Fix escape_applescript** - Critical for security and correctness
2. **Expand key mapping** - Add missing keys to `_parse_keys`
3. **Improve clipboard format support** - Add TIFF/JPEG support
4. **Add idle detection permission guidance** - Document requirements
7. **Fix notification image parameter** - Remove or implement properly
8. **Document Safari limitations** - Update docs and fallback logic
9. **Add more window metadata** - Bounds, state, etc.
9. **Make screenshot format configurable**
10. **Improve window focus verification**

---

## Test Coverage Gaps

The following areas lack test coverage:
- `escape_applescript` with special characters
- `_parse_keys` with edge cases
- Clipboard non-PNG formats
- Idle detection without permissions
- Notification with images
- Safari WebDriver fallback
- Window focus edge cases

---

## Conclusion

The macOS implementation is functional for basic use cases but has several correctness and completeness issues. The most critical fix needed is the `escape_applescript` function which could lead to AppleScript injection or syntax errors. The other issues are primarily completeness gaps that would improve the user experience on macOS.