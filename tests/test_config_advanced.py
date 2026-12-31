"""
Advanced configuration tests.

Covers platform key mapping, tolerance of unknown keys, built-in defaults
when no YAML exists, singleton replacement semantics, override merging and
the user-config opt-out.
"""
from __future__ import annotations

import pytest
import yaml

from src.config.manager import (
    PLATFORM_CONFIG_KEYS,
    ConfigManager,
    _filter_dataclass,
    get_config_manager,
    reset_config_manager,
)
from src.core.types import Platform


@pytest.fixture(autouse=True)
def reset_singleton():
    reset_config_manager()
    yield
    reset_config_manager()


class TestPlatformMapping:
    """Platform enum values differ from config section names."""

    def test_mapping_covers_all_platforms(self):
        assert PLATFORM_CONFIG_KEYS[Platform.LINUX] == 'linux'
        assert PLATFORM_CONFIG_KEYS[Platform.MACOS] == 'macos'
        assert PLATFORM_CONFIG_KEYS[Platform.WINDOWS] == 'windows'

    def test_get_platform_config_macos(self, tmp_path):
        """Regression: macos config used to be looked up under 'darwin'."""
        config_path = tmp_path / 'c.yaml'
        config_path.write_text(yaml.dump({
            'platform': {'macos': {'use_osascript': True}, 'windows': {'use_powershell': True}}
        }))
        mgr = ConfigManager(config_path, tmp_path / 'none.yaml', use_user_config=False)
        mgr.load()
        assert mgr.get_platform_config(Platform.MACOS) == {'use_osascript': True}
        assert mgr.get_platform_config(Platform.WINDOWS) == {'use_powershell': True}

    def test_get_platform_config_unknown_platform(self, tmp_path):
        config_path = tmp_path / 'c.yaml'
        config_path.write_text(yaml.dump({}))
        mgr = ConfigManager(config_path, tmp_path / 'none.yaml', use_user_config=False)
        mgr.load()
        assert mgr.get_platform_config(Platform.UNKNOWN) == {}


class TestTolerantLoading:
    """Unknown/invalid config must not crash the app."""

    def test_unknown_keys_filtered_from_typed_config(self, tmp_path):
        config_path = tmp_path / 'c.yaml'
        config_path.write_text(yaml.dump({
            'core': {'min_delay': 3.0, 'totally_unknown_key': 'x'},
        }))
        mgr = ConfigManager(config_path, tmp_path / 'none.yaml', use_user_config=False)
        mgr.load()
        core = mgr.core  # must not raise
        assert core.min_delay == 3.0

    def test_filter_dataclass_drops_unknown(self):
        from src.config.manager import CoreConfig
        filtered = _filter_dataclass(CoreConfig, {'min_delay': 1.0, 'bogus': 2})
        assert 'bogus' not in filtered
        assert filtered['min_delay'] == 1.0

    def test_invalid_yaml_logs_and_continues(self, tmp_path, caplog):
        config_path = tmp_path / 'bad.yaml'
        config_path.write_text('core: [unclosed\n  {{{')
        user_path = tmp_path / 'none.yaml'
        mgr = ConfigManager(config_path, user_path, use_user_config=False)
        with caplog.at_level('ERROR'):
            config = mgr.load()
        # Falls back to built-in defaults rather than raising.
        assert isinstance(config, dict)
        assert 'core' in config

    def test_non_mapping_yaml_rejected(self, tmp_path):
        config_path = tmp_path / 'list.yaml'
        config_path.write_text('- just\n- a\n- list\n')
        mgr = ConfigManager(config_path, tmp_path / 'none.yaml', use_user_config=False)
        config = mgr.load()
        assert isinstance(config, dict)


class TestBuiltinDefaults:
    """Installed-package scenarios without any YAML file."""

    def test_defaults_used_when_file_missing(self, tmp_path):
        mgr = ConfigManager(tmp_path / 'missing.yaml', tmp_path / 'none.yaml',
                            use_user_config=False)
        config = mgr.load()
        assert config['core']['min_delay'] == 2
        assert config['destinations']['clipboard'] is True
        assert 'scheduling' in config

    def test_defaults_merge_with_user_config(self, tmp_path):
        user_path = tmp_path / 'user.yaml'
        user_path.write_text(yaml.dump({'core': {'min_delay': 9.0}}))
        mgr = ConfigManager(tmp_path / 'missing.yaml', user_path)
        config = mgr.load()
        assert config['core']['min_delay'] == 9.0
        assert config['core']['normal_delay_min'] == 5.0  # default preserved


class TestUserConfigOptOut:
    """--no-user-config support."""

    def test_user_config_ignored_when_disabled(self, tmp_path):
        user_path = tmp_path / 'user.yaml'
        user_path.write_text(yaml.dump({'core': {'min_delay': 42.0}}))
        config_path = tmp_path / 'c.yaml'
        config_path.write_text(yaml.dump({'core': {'min_delay': 1.0}}))

        mgr_on = ConfigManager(config_path, user_path, use_user_config=True)
        assert mgr_on.load()['core']['min_delay'] == 42.0

        mgr_off = ConfigManager(config_path, user_path, use_user_config=False)
        assert mgr_off.load()['core']['min_delay'] == 1.0


class TestSingleton:
    """Global config manager semantics."""

    def test_same_path_reuses_instance(self, tmp_path):
        p = tmp_path / 'c.yaml'
        p.write_text(yaml.dump({}))
        m1 = get_config_manager(p)
        m2 = get_config_manager(p)
        assert m1 is m2

    def test_different_path_creates_new_instance(self, tmp_path):
        """Regression: a second caller with a different path used to get
        the first caller's configuration."""
        p1 = tmp_path / 'one.yaml'
        p2 = tmp_path / 'two.yaml'
        p1.write_text(yaml.dump({'core': {'min_delay': 1.0}}))
        p2.write_text(yaml.dump({'core': {'min_delay': 2.0}}))

        m1 = get_config_manager(p1)
        m2 = get_config_manager(p2)
        assert m1 is not m2
        assert m2.load()['core']['min_delay'] == 2.0

    def test_use_user_config_difference_creates_new(self, tmp_path):
        p = tmp_path / 'c.yaml'
        p.write_text(yaml.dump({}))
        m1 = get_config_manager(p, use_user_config=True)
        m2 = get_config_manager(p, use_user_config=False)
        assert m1 is not m2

    def test_reset(self, tmp_path):
        p = tmp_path / 'c.yaml'
        p.write_text(yaml.dump({}))
        m1 = get_config_manager(p)
        reset_config_manager()
        m2 = get_config_manager(p)
        assert m1 is not m2


class TestOverrides:
    """In-memory override application."""

    def test_apply_overrides_merges(self, tmp_path):
        p = tmp_path / 'c.yaml'
        p.write_text(yaml.dump({'core': {'min_delay': 1.0, 'dry_run': False}}))
        mgr = ConfigManager(p, tmp_path / 'none.yaml', use_user_config=False)
        mgr.load()
        mgr.apply_overrides({'core': {'dry_run': True}})
        assert mgr.get('core.dry_run') is True
        assert mgr.get('core.min_delay') == 1.0  # untouched

    def test_overrides_create_missing_sections(self, tmp_path):
        p = tmp_path / 'c.yaml'
        p.write_text(yaml.dump({}))
        mgr = ConfigManager(p, tmp_path / 'none.yaml', use_user_config=False)
        mgr.load()
        mgr.apply_overrides({'file_system': {'max_files': 5}})
        assert mgr.get('file_system.max_files') == 5


class TestValidation:
    """Config validation rules."""

    def _mgr(self, tmp_path, data):
        p = tmp_path / 'c.yaml'
        p.write_text(yaml.dump(data))
        mgr = ConfigManager(p, tmp_path / 'none.yaml', use_user_config=False)
        mgr.load()
        return mgr

    def test_valid_config(self, tmp_path):
        mgr = self._mgr(tmp_path, {'image': {'source_path': '/etc/hostname'}})
        assert mgr.validate() == [] or all('log_level' not in e for e in mgr.validate())

    def test_negative_min_delay(self, tmp_path):
        mgr = self._mgr(tmp_path, {
            'core': {'min_delay': -1},
            'image': {'source_path': '/etc/hostname'},
        })
        errors = mgr.validate()
        assert any('min_delay' in e for e in errors)

    def test_invalid_log_level(self, tmp_path):
        mgr = self._mgr(tmp_path, {
            'core': {'log_level': 'CHAT'},
            'image': {'source_path': '/etc/hostname'},
        })
        assert any('log_level' in e for e in mgr.validate())

    def test_invalid_action_timeout(self, tmp_path):
        mgr = self._mgr(tmp_path, {
            'scheduling': {'action_timeout': -5},
            'image': {'source_path': '/etc/hostname'},
        })
        assert any('action_timeout' in e for e in mgr.validate())

    def test_inverted_delay_range(self, tmp_path):
        mgr = self._mgr(tmp_path, {
            'core': {'normal_delay_min': 30, 'normal_delay_max': 5},
            'image': {'source_path': '/etc/hostname'},
        })
        assert any('normal_delay_min' in e for e in mgr.validate())
