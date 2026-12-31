"""
Tests for platform adapters.

Covers key-notation parsing, window-list parsing, SendKeys/AppleScript
escaping, open_file dispatch and the cancellation-safe subprocess helper.
Adapter command execution is mocked; no real desktop automation runs.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from src.core.types import Platform
from src.platform_adapter.linux_adapter import LinuxAdapter
from src.platform_adapter.macos_adapter import MacOSAdapter, escape_applescript
from src.platform_adapter.windows_adapter import WindowsAdapter
from src.utils.subprocess import CommandTimeoutError, run_cmd


class TestLinuxAdapter:
    """Linux adapter behavior."""

    @pytest.fixture
    def adapter(self):
        return LinuxAdapter({})

    def test_platform(self, adapter):
        assert adapter.platform == Platform.LINUX

    def test_parse_keys_simple(self, adapter):
        assert adapter._parse_keys('ctrl+v') == ['ctrl', 'v']

    def test_parse_keys_multi_modifier(self, adapter):
        assert adapter._parse_keys('Ctrl+Shift+Delete') == ['ctrl', 'shift', 'delete']

    def test_parse_keys_super(self, adapter):
        assert adapter._parse_keys('super+d') == ['super', 'd']

    def test_drag_drop_reports_unsupported(self, adapter):
        """The adapter must not pretend to support drag-and-drop."""
        assert adapter.supports_drag_drop is False

    @pytest.mark.asyncio
    async def test_paste_requires_xdotool(self, adapter):
        with patch('src.platform_adapter.linux_adapter.shutil.which', return_value=None):
            assert await adapter.paste() is False

    @pytest.mark.asyncio
    async def test_paste_sends_ctrl_v(self, adapter):
        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'xdotool' else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.paste('0x123') is True
        # focus first, then key
        assert mock_run.await_count == 2
        assert mock_run.call_args_list[-1].args[0] == ['xdotool', 'key', 'ctrl+v']

    @pytest.mark.asyncio
    async def test_list_windows_parses_wmctrl(self, adapter):
        # wmctrl -l -x layout: id, desktop, class, host, title
        output = (
            b'0x00a0001  0 gnome-shell Gnome-shell host\n'
            b'0x0230005  0 firefox-bin myhost Firefox Browser\n'
            b'0x0340002  1 gimp myhost GIMP Image Window\n'
        )
        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'wmctrl' else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, output, b'')):
            windows = await adapter.list_windows()

        assert len(windows) == 3
        assert windows[1]['id'] == '0x0230005'
        assert windows[1]['title'] == 'Firefox Browser'
        assert windows[2]['desktop'] == 1

    @pytest.mark.asyncio
    async def test_list_windows_empty_title(self, adapter):
        output = b'0x0120001  0 some.class myhost \n'
        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'wmctrl' else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, output, b'')):
            windows = await adapter.list_windows()
        assert len(windows) == 1
        assert windows[0]['title'] == ''

    @pytest.mark.asyncio
    async def test_open_file_tries_xdg_open(self, adapter, tmp_path):
        target = tmp_path / 'x.png'
        target.write_bytes(b'x')
        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'xdg-open' else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.open_file(target) is True
        assert mock_run.call_args.args[0][0] == 'xdg-open'

    @pytest.mark.asyncio
    async def test_open_file_no_mechanism(self, adapter, tmp_path):
        with patch('src.platform_adapter.linux_adapter.shutil.which', return_value=None):
            assert await adapter.open_file(tmp_path / 'x.png') is False

    @pytest.mark.asyncio
    async def test_open_file_with_preferred_app(self, adapter, tmp_path):
        target = tmp_path / 'x.png'
        target.write_bytes(b'x')
        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'xdg-open' else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.open_file(target, 'gimp') is True
        assert mock_run.call_args.args[0] == ['xdg-open', '-a', 'gimp', str(target)]

    @pytest.mark.asyncio
    async def test_open_file_app_falls_back_to_default(self, adapter, tmp_path):
        """If the preferred-app open fails, fall back to the default chain."""
        target = tmp_path / 'x.png'
        target.write_bytes(b'x')
        calls = []

        async def fake_run(args, input_data=None, timeout=30.0, capture_stdout=True):
            calls.append(args)
            return (1 if '-a' in args else 0, b'', b'')

        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'xdg-open' else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd', side_effect=fake_run):
            assert await adapter.open_file(target, 'nonexistent-app') is True
        assert len(calls) == 2
        assert calls[1] == ['xdg-open', str(target)]

    @pytest.mark.asyncio
    async def test_focus_window_falls_back_to_wmctrl(self, adapter):
        calls = []

        async def fake_run(args, input_data=None, timeout=30.0, capture_stdout=True):
            calls.append(args[0])
            return (1 if args[0] == 'xdotool' else 0, b'', b'')

        with patch('src.platform_adapter.linux_adapter.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t in ('xdotool', 'wmctrl') else None), \
             patch('src.platform_adapter.linux_adapter.run_cmd', side_effect=fake_run):
            assert await adapter.focus_window('0x2a00007') is True
        assert calls == ['xdotool', 'wmctrl']


class TestMacOSAdapter:
    """macOS adapter behavior."""

    @pytest.fixture
    def adapter(self):
        return MacOSAdapter({})

    def test_escape_applescript(self):
        assert escape_applescript('say "hi"') == 'say \\"hi\\"'
        assert escape_applescript('back\\slash') == 'back\\\\slash'

    def test_parse_keys_single(self, adapter):
        key, mods = adapter._parse_keys('v')
        assert key == 'v'
        assert mods == []

    def test_parse_keys_multiple_modifiers(self, adapter):
        """Regression: only the first modifier used to be parsed."""
        key, mods = adapter._parse_keys('ctrl+shift+v')
        assert key == 'v'
        assert mods == ['control down', 'shift down']

    def test_parse_keys_cmd_return(self, adapter):
        key, mods = adapter._parse_keys('cmd+return')
        assert key == 'return'
        assert mods == ['command down']

    def test_parse_keys_unknown_key_passes_through(self, adapter):
        key, mods = adapter._parse_keys('ctrl+F5')
        assert key.lower() == 'f5'
        assert mods == ['control down']

    def test_parse_window_list(self, adapter):
        output = "Window A\tSafari\t123\nWindow B\tSafari\t123\n"
        windows = adapter._parse_window_list(output)
        assert len(windows) == 2
        assert windows[0]['title'] == 'Window A'
        assert windows[0]['app'] == 'Safari'
        assert windows[0]['pid'] == 123

    def test_parse_window_list_malformed_lines_skipped(self, adapter):
        output = "garbage-line\n\nGood\tApp\t42\n"
        windows = adapter._parse_window_list(output)
        assert len(windows) == 1

    def test_drag_drop_reports_unsupported(self, adapter):
        assert adapter.supports_drag_drop is False

    @pytest.mark.asyncio
    async def test_send_keys_escapes_key(self, adapter):
        with patch('src.platform_adapter.macos_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.send_keys('ctrl+v') is True
        script = mock_run.call_args.args[0][2]
        assert 'keystroke "v"' in script
        assert 'using {control down}' in script

    @pytest.mark.asyncio
    async def test_open_file_uses_open_command(self, adapter, tmp_path):
        with patch('src.platform_adapter.macos_adapter.shutil.which',
                   side_effect=lambda t: f'/usr/bin/{t}' if t == 'open' else None), \
             patch('src.platform_adapter.macos_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.open_file(tmp_path / 'x.png') is True
        assert mock_run.call_args.args[0][0] == 'open'

    @pytest.mark.asyncio
    async def test_open_file_with_app(self, adapter, tmp_path):
        with patch('src.platform_adapter.macos_adapter.shutil.which',
                   side_effect=lambda t: f'/usr/bin/{t}' if t == 'open' else None), \
             patch('src.platform_adapter.macos_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.open_file(tmp_path / 'x.png', 'Preview') is True
        assert mock_run.call_args.args[0] == ['open', '-a', 'Preview', str(tmp_path / 'x.png')]

    @pytest.mark.asyncio
    async def test_notification_escapes_quotes(self, adapter):
        with patch('src.platform_adapter.macos_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.show_notification('Say "this"', "It's fine") is True
        script = mock_run.call_args.args[0][2]
        assert '\\"this\\"' in script


class TestWindowsAdapter:
    """Windows adapter behavior."""

    @pytest.fixture
    def adapter(self):
        return WindowsAdapter({})

    def test_sendkeys_f_function_keys(self, adapter):
        """Regression: F-keys used to be double-braced ({{F1}} sends literal text)."""
        assert adapter._convert_to_sendkeys('f1') == '{F1}'
        assert adapter._convert_to_sendkeys('ctrl+f5') == '^{F5}'

    def test_sendkeys_modifiers(self, adapter):
        assert adapter._convert_to_sendkeys('ctrl+shift+v') == '^+v'
        assert adapter._convert_to_sendkeys('alt+tab') == '%{TAB}'

    def test_sendkeys_special_characters_escaped(self, adapter):
        # A literal '+' must be brace-escaped; 'plus' disambiguates it from
        # the modifier separator.
        assert adapter._convert_to_sendkeys('plus') == '{+}'
        assert adapter._convert_to_sendkeys('shift+plus') == '+{+}'

    def test_sendkeys_plain_letter(self, adapter):
        assert adapter._convert_to_sendkeys('a') == 'a'

    def test_sendkeys_empty_returns_none(self, adapter):
        assert adapter._convert_to_sendkeys('') is None

    def test_sendkeys_win_key_skipped(self, adapter):
        """The Windows key has no SendKeys equivalent; it must be ignored, not faked."""
        assert adapter._convert_to_sendkeys('win+d') == 'd'

    def test_drag_drop_reports_unsupported(self, adapter):
        assert adapter.supports_drag_drop is False

    @pytest.mark.asyncio
    async def test_focus_window_rejects_non_numeric(self, adapter):
        assert await adapter.focus_window('not-a-hwnd') is False

    @pytest.mark.asyncio
    async def test_list_windows_parses_pipe_output(self, adapter):
        output = (
            'Untitled - Notepad|131324|4244|notepad\n'
            'Photo.png - Paint|66212|992|mspaint\n'
        )
        with patch('src.platform_adapter.windows_adapter._powershell', return_value='powershell'), \
             patch('src.platform_adapter.windows_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, output.encode(), b'')):
            windows = await adapter.list_windows()

        assert len(windows) == 2
        assert windows[0]['id'] == '131324'
        assert windows[0]['pid'] == 4244
        assert windows[1]['title'] == 'Photo.png - Paint'

    @pytest.mark.asyncio
    async def test_open_file_escapes_path(self, adapter, tmp_path):
        weird = tmp_path / "it's a.png"
        weird.write_bytes(b'x')
        with patch('src.platform_adapter.windows_adapter._powershell', return_value='powershell'), \
             patch('src.platform_adapter.windows_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.open_file(weird) is True
        script = mock_run.call_args.args[0][3]
        assert "it''s a.png" in script  # single quote doubled for PowerShell

    @pytest.mark.asyncio
    async def test_open_file_with_app_uses_start_process(self, adapter, tmp_path):
        target = tmp_path / 'x.png'
        target.write_bytes(b'x')
        with patch('src.platform_adapter.windows_adapter._powershell', return_value='powershell'), \
             patch('src.platform_adapter.windows_adapter.run_cmd',
                   new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            assert await adapter.open_file(target, 'mspaint.exe') is True
        script = mock_run.call_args.args[0][3]
        assert 'Start-Process' in script
        assert 'mspaint.exe' in script


class TestSubprocessHelper:
    """Cancellation-safe command execution."""

    @pytest.mark.asyncio
    async def test_run_cmd_success(self):
        code, out, err = await run_cmd(['echo', 'hello'])
        assert code == 0
        assert b'hello' in out

    @pytest.mark.asyncio
    async def test_run_cmd_missing_binary(self):
        code, out, err = await run_cmd(['definitely-not-a-real-binary-xyz'])
        assert code == -1

    @pytest.mark.asyncio
    async def test_run_cmd_timeout_kills_and_raises(self):
        with pytest.raises(CommandTimeoutError):
            await run_cmd(['sleep', '30'], timeout=0.2)

    @pytest.mark.asyncio
    async def test_run_cmd_input_data(self):
        code, out, _ = await run_cmd(['cat'], input_data=b'piped-input')
        assert code == 0
        assert out == b'piped-input'

    @pytest.mark.asyncio
    async def test_run_cmd_empty_args(self):
        code, _, _ = await run_cmd([])
        assert code == -1

    @pytest.mark.asyncio
    async def test_cancellation_kills_child(self):
        """A cancelled task must not leave the child process running."""
        async def runner():
            return await run_cmd(['sleep', '30'])

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.2)  # let the child start
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Give the killer coroutine a moment; then verify no stray 'sleep 30'
        # owned by this test remains. (Best-effort: check via pgrep.)
        await asyncio.sleep(0.3)
        import shutil
        import subprocess as sp
        if shutil.which('pgrep'):
            result = sp.run(['pgrep', '-f', '^sleep 30$'], capture_output=True)
            pids = [p for p in result.stdout.decode().split() if p]
            # Filter out any pre-existing sleeps not owned by us is not
            # possible portably; assert none exist that started < 2s ago.
            for pid in pids:
                stat = sp.run(['ps', '-o', 'etimes=', '-p', pid], capture_output=True)
                age = int(stat.stdout.decode().strip() or '999')
                assert age > 1, f"orphaned child process {pid} survived cancellation"
