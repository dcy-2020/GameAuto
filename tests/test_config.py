import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gameauto.config import ConfigError, DEFAULT_CONFIG, effective_config, get_config_path, load_config, normalize_config, save_config, validate_config


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_v2_paths_unknown_fields_and_single_source_defaults(self):
        cfg = normalize_config({'okww_exe': 'tools/ok-ww.exe', '_theme': '深海蓝', 'private_extension': 7}, self.base)
        self.assertEqual(cfg['config_version'], 3)
        self.assertEqual(cfg['private_extension'], 7)
        self.assertEqual(cfg['okww_path'], str(self.base / 'tools'))
        self.assertEqual(cfg['okww_log_dir'], str(self.base / 'tools/logs'))
        self.assertEqual(cfg['max_program_runtime'], 10800)
        self.assertFalse(validate_config(cfg, False))

    def test_relative_paths_use_config_directory_not_cwd(self):
        path = self.base / 'config.json'
        path.write_text(json.dumps({'report_log_path': 'logs'}))
        self.assertEqual(load_config(path)['report_log_path'], str(self.base / 'logs'))

    def test_installed_exe_and_legacy_shortcut_use_one_project_profile(self):
        (self.base / 'main.py').touch()
        (self.base / 'gameauto').mkdir()
        (self.base / 'gameauto/__init__.py').touch()
        for name in ('dist', 'dist-ustc'):
            with self.subTest(name=name), patch('gameauto.config.app_dir', return_value=self.base / name), \
                    patch('gameauto.config.sys.frozen', True, create=True), patch.dict(os.environ, {'GAMEAUTO_CONFIG': ''}):
                self.assertEqual(get_config_path(), str(self.base / 'config.json'))
                with patch.dict(os.environ, {'GAMEAUTO_CONFIG': str(self.base / 'chosen.json')}):
                    self.assertEqual(get_config_path(), str(self.base / 'chosen.json'))

    def test_portable_exe_still_uses_its_adjacent_profile(self):
        directory = self.base / 'dist'
        with patch('gameauto.config.app_dir', return_value=directory), \
                patch('gameauto.config.sys.frozen', True, create=True), patch.dict(os.environ, {'GAMEAUTO_CONFIG': ''}):
            self.assertEqual(get_config_path(), str(directory / 'config.json'))

    def test_atomic_backup_and_invalid_input_does_not_replace(self):
        path = self.base / 'config.json'
        cfg = normalize_config({}, self.base)
        save_config(cfg, path)
        cfg['total_rounds'] = 2
        save_config(cfg, path)
        self.assertEqual(json.loads(path.with_suffix('.json.bak').read_text())['total_rounds'], 1)
        original = path.read_bytes()
        cfg['total_rounds'] = 'two'
        with self.assertRaises(ConfigError):
            save_config(cfg, path)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(list(self.base.glob('*.tmp')))

    def test_corrupt_configuration_is_never_silently_overwritten(self):
        path = self.base / 'config.json'
        path.write_text('{bad config')
        with self.assertRaises(ConfigError):
            load_config(path)
        with self.assertRaises(ValueError):
            save_config(DEFAULT_CONFIG, path)
        self.assertEqual(path.read_text(), '{bad config')

    def test_validation_rejects_types_ranges_and_duplicates(self):
        for key, value in [('watchdog_interval', '5'), ('log_timeout', 0), ('maaend_log_timeout', 0), ('maaend_log_timeout', '1800'), ('total_rounds', True), ('enable_okww', 'false'), ('ai_click_confidence', float('nan')), ('schedule_time', '25:61'), ('ww_max_retries', 0), ('okww_expected_accounts', ['1234', '1234']), ('okww_expected_accounts', ['../x'])]:
            with self.subTest(key=key, value=value):
                cfg = {**DEFAULT_CONFIG, key: value}
                self.assertTrue(validate_config(cfg, False))

    def test_runtime_paths_and_templates_are_checked(self):
        cfg = normalize_config({'enable_maaend': False, 'enable_oknte': False, 'okww_run_mode': 2, 'okww_expected_accounts': ['1234', '5678']}, self.base)
        errors = validate_config(cfg)
        self.assertTrue(any('可执行文件不存在' in e for e in errors))
        self.assertTrue(any('acc_1234.png' in e for e in errors))

    def test_single_account_does_not_require_account_templates(self):
        exe = self.base / 'ok.exe'
        exe.touch()
        cfg = normalize_config({'enable_maaend': False, 'enable_oknte': False, 'okww_exe': str(exe)}, self.base)
        self.assertFalse(validate_config(cfg))

    def test_env_secret_is_not_written_back(self):
        cfg = normalize_config({}, self.base)
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'private-test-key'}):
            self.assertNotIn('private-test-key', str(effective_config(cfg)))
            path = self.base / 'config.json'
            save_config(cfg, path)
            self.assertNotIn('private-test-key', path.read_text())

    def test_future_version_rejected(self):
        with self.assertRaises(ConfigError):
            normalize_config({'config_version': 99})

    def test_bundled_template_directory_is_not_persisted(self):
        path = self.base / 'config.json'
        save_config(normalize_config({}, self.base), path)
        self.assertEqual(json.loads(path.read_text())['switcher_template_dir'], '')
        with patch('gameauto.config.resource_dir', return_value=self.base / 'new-bundle'):
            cfg = load_config(path)
        self.assertEqual(cfg['switcher_template_dir'], str(self.base / 'new-bundle/Switcher/imgs'))
