"""
Installation/startup lifecycle tests.

Covers the daemon lifecycle (mgv start/stop/status), duplicate-start
protection, stale PID cleanup, and clean Ctrl+C (SIGINT) shutdown — all
against real subprocesses with a sandboxed HOME so the developer's own
MGV state is never touched.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from src.utils import pid as pid_module

REPO_ROOT = Path(__file__).resolve().parent.parent
POSIX_ONLY = pytest.mark.skipif(os.name == 'nt', reason='POSIX signal/HOME sandbox')


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_config(tmp_path: Path, image: Path, *, dry_run: bool = True) -> Path:
    """Config that keeps the daemon alive (no session end) and side-effect free."""
    config = {
        'core': {
            'min_delay': 3600, 'normal_delay_min': 3600, 'normal_delay_max': 3601,
            'long_delay_min': 3600, 'long_delay_max': 3601, 'long_delay_probability': 0.0,
            'max_actions_per_session': 0, 'dry_run': dry_run, 'log_level': 'ERROR',
            'persist_logs': False, 'log_dir': str(tmp_path / 'logs'),
        },
        'image': {'source_path': str(image), 'copy_on_startup': False},
        'destinations': {
            'clipboard': False, 'applications': False, 'browser': False,
            'file_system': True, 'notifications': False, 'widgets': False,
        },
        'discovery': {'scan_interval': 0, 'cache_enabled': False,
                      'cache_path': str(tmp_path / 'cache.json')},
        'clipboard': {'monitor': False},
        'scheduling': {'pause_on_user_activity': False, 'randomize': False, 'jitter': 0.0},
        'file_system': {'output_dir': str(tmp_path / 'out'), 'skip_duplicates': True,
                        'max_files': 10},
    }
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.dump(config))
    return path


def make_image(tmp_path: Path) -> Path:
    from PIL import Image
    path = tmp_path / 'life.png'
    Image.new('RGB', (8, 8), (9, 9, 9)).save(path, 'PNG')
    return path


def run_cli(home: Path, *args: str, timeout: float = 90) -> subprocess.CompletedProcess:
    """Run the CLI in a subprocess with HOME sandboxed to `home`."""
    env = {**os.environ, 'HOME': str(home)}
    return subprocess.run(
        [sys.executable, '-u', '-m', 'src.ui.cli', *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=timeout,
    )


def wait_for_pid_file(home: Path, timeout: float = 45) -> int | None:
    """Wait until the daemon in the sandboxed HOME publishes its PID."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid = _read_home_pid(home)
        if pid:
            return pid
        time.sleep(0.25)
    return None


def _read_home_pid(home: Path) -> int | None:
    pid_file = home / '.local' / 'share' / 'mgv' / 'mgv.pid'
    if not pid_file.exists():
        return None
    try:
        pid = int(pid_file.read_text().strip())
    except ValueError:
        return None
    try:
        os.kill(pid, 0)
        return pid
    except OSError:
        return None


# ---------------------------------------------------------------------------
# PID file unit tests
# ---------------------------------------------------------------------------

class TestPidFile:
    def test_write_read_remove(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pid_module, 'PID_FILE', tmp_path / 'mgv.pid')
        assert pid_module.read_pid() is None
        pid_module.write_pid(4242)
        assert pid_module.read_pid() == 4242
        assert pid_module.is_running(4242) is False  # nobody there
        assert pid_module.get_running_pid() is None  # stale -> cleaned up
        assert not (tmp_path / 'mgv.pid').exists()

    def test_remove_missing_is_safe(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pid_module, 'PID_FILE', tmp_path / 'nope.pid')
        pid_module.remove_pid()  # must not raise
        assert pid_module.read_pid() is None

    def test_get_running_pid_live_process(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pid_module, 'PID_FILE', tmp_path / 'mgv.pid')
        proc = subprocess.Popen(['sleep', '30'])
        try:
            pid_module.write_pid(proc.pid)
            assert pid_module.get_running_pid() == proc.pid
        finally:
            proc.kill()
            proc.wait()

    def test_stop_process_terminates(self):
        # The victim is our child, so it stays a zombie until reaped and
        # stop_process cannot observe its death; the real assertion is that
        # SIGTERM terminated it. Cross-process success is covered by the
        # daemon lifecycle tests.
        proc = subprocess.Popen(['sleep', '30'])
        try:
            pid_module.stop_process(proc.pid)
            assert proc.wait(timeout=15) != 0
            assert proc.returncode == -signal.SIGTERM
        finally:
            if proc.poll() is None:
                proc.kill()

    def test_stop_process_not_running(self):
        assert pid_module.stop_process(999999) is True


# ---------------------------------------------------------------------------
# Daemon lifecycle: start / duplicate / status / stop / restart
# ---------------------------------------------------------------------------

@POSIX_ONLY
class TestDaemonLifecycle:
    def test_full_lifecycle(self, tmp_path):
        home = tmp_path / 'home'
        home.mkdir()
        config = make_config(tmp_path, make_image(tmp_path))

        # -- start: parent reports success and returns 0
        started = run_cli(home, 'start', '--config', str(config), '--no-user-config')
        assert started.returncode == 0, started.stderr
        assert 'running in the background' in started.stdout

        # -- readiness: PID file exists and points at a live process
        daemon_pid = wait_for_pid_file(home)
        assert daemon_pid, 'daemon never published its PID file'

        # -- status: running
        status = run_cli(home, 'status')
        assert status.returncode == 0
        assert f'PID {daemon_pid}' in status.stdout

        # -- duplicate start refused (no second process)
        dup = run_cli(home, 'start', '--config', str(config), '--no-user-config')
        assert dup.returncode == 1
        assert 'already running' in dup.stdout
        assert _read_home_pid(home) == daemon_pid  # same instance

        # -- stop: graceful SIGTERM via mgv stop
        stopped = run_cli(home, 'stop')
        assert stopped.returncode == 0, stopped.stderr
        assert 'MGV stopped' in stopped.stdout

        # -- process really exited, PID file gone
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                os.kill(daemon_pid, 0)
            except OSError:
                break
            time.sleep(0.2)
        else:
            raise AssertionError(f'daemon PID {daemon_pid} survived mgv stop')
        assert _read_home_pid(home) is None

        # -- status after stop
        status = run_cli(home, 'status')
        assert status.returncode == 1
        assert 'not running' in status.stdout

        # -- restart works
        restarted = run_cli(home, 'start', '--config', str(config), '--no-user-config')
        assert restarted.returncode == 0, restarted.stderr
        again = run_cli(home, 'stop')
        assert again.returncode == 0
        assert _read_home_pid(home) is None

    def test_stop_when_not_running_is_ok(self, tmp_path):
        home = tmp_path / 'home'
        home.mkdir()
        stopped = run_cli(home, 'stop')
        assert stopped.returncode == 0
        assert 'not running' in stopped.stdout

    def test_stale_pid_is_ignored(self, tmp_path):
        home = tmp_path / 'home'
        pid_dir = home / '.local' / 'share' / 'mgv'
        pid_dir.mkdir(parents=True)
        (pid_dir / 'mgv.pid').write_text('999999')  # dead PID
        status = run_cli(home, 'status')
        assert status.returncode == 1
        assert not (pid_dir / 'mgv.pid').exists()  # stale file cleaned

    def test_start_failure_reports_clear_error(self, tmp_path):
        home = tmp_path / 'home'
        home.mkdir()
        config = make_config(tmp_path, tmp_path / 'missing-image.png')
        failed = run_cli(home, 'start', '--config', str(config), '--no-user-config')
        assert failed.returncode == 1
        assert 'failed to start' in failed.stdout.lower()
        assert 'Image file not found' in failed.stdout


# ---------------------------------------------------------------------------
# Foreground Ctrl+C (SIGINT) shutdown
# ---------------------------------------------------------------------------

@POSIX_ONLY
class TestForegroundCtrlC:
    def test_sigint_stops_cleanly(self, tmp_path):
        home = tmp_path / 'home'
        home.mkdir()
        config = make_config(tmp_path, make_image(tmp_path))

        env = {**os.environ, 'HOME': str(home)}
        proc = subprocess.Popen(
            [sys.executable, '-u', '-m', 'src.ui.cli',
             '--config', str(config), '--no-user-config'],
            cwd=REPO_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            # Wait until the engine is running before interrupting.
            deadline = time.monotonic() + 45
            running = False
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if 'Engine started' in line:
                    running = True
                    break
                if proc.poll() is not None:
                    break
            assert running, 'engine never reached the running state'

            proc.send_signal(signal.SIGINT)  # the Ctrl+C path
            out = proc.communicate(timeout=30)[0]
            assert proc.returncode == 0, out
            assert 'SESSION STATISTICS' in out
            assert 'Engine stopped.' in out
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
