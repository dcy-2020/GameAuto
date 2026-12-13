"""Display-dependent checks run on Windows CI; no scheduler or real game calls."""
import importlib.util
import gc
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

HAS_DISPLAY = os.name == 'nt' or bool(os.environ.get('DISPLAY'))
HAS_CTK = importlib.util.find_spec('customtkinter') is not None


@unittest.skipUnless(HAS_DISPLAY and HAS_CTK, 'Requires a desktop display and CustomTkinter')
class GUITests(unittest.TestCase):
    def test_destroyed_ui_fonts_are_finalized_on_the_tk_thread(self):
        from tkinter.font import Font
        from gameauto.config import normalize_config
        from gui import GameAutoGUI
        gc.collect()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'GAMEAUTO_CONFIG': str(Path(directory) / 'config.json')}), patch.object(GameAutoGUI, '_refresh_schedule_status'):
            app = GameAutoGUI(normalize_config({}, directory))
            app.withdraw()
            interpreter = app.tk
            original_finalize = Font.__del__
            threads = []
            def finalize(font):
                if getattr(font, '_tk', None) is interpreter:
                    threads.append(threading.get_ident())
                original_finalize(font)
            with patch.object(Font, '__del__', finalize):
                app._switch_theme('深海蓝')
                app.destroy()
                worker = threading.Thread(target=gc.collect, daemon=True)
                worker.start()
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertTrue(threads)
                self.assertEqual(set(threads), {threading.get_ident()})

    def test_provider_change_presets_and_key_isolation(self):
        from gameauto.config import normalize_config
        from gui import GameAutoGUI
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'GAMEAUTO_CONFIG': str(Path(directory) / 'config.json'), 'OPENAI_API_KEY': 'private-key'
        }), patch.object(GameAutoGUI, '_refresh_schedule_status'):
            app = GameAutoGUI(normalize_config({'ai_provider': 'ustc', 'dashscope_api_key': 'old'}, directory))
            try:
                app.withdraw()
                for name in ['dashscope_api_key', 'openai_api_key', 'deepseek_api_key']:
                    self.assertNotIn(name, app._config_widgets)
                self.assertEqual(app.config['ai_provider'], 'aliyun')
                self.assertEqual(app.config['ai_model'], 'qwen3-vl-plus')
                app._config_widgets['ai_provider'][1].set('deepseek')
                app._select_ai_provider('deepseek')
                settings = app._read_config_from_ui()
                self.assertEqual(settings['ai_model'], 'deepseek-flash')
                self.assertEqual(settings['ai_base_url'], 'https://api.deepseek.com/v1')
                self.assertFalse(settings['enable_ai_assist'])
                self.assertNotIn('private-key', str(settings))
            finally:
                app.destroy()

    def test_reasoning_effort_persists_across_theme_change(self):
        from gameauto.config import normalize_config
        from gui import GameAutoGUI
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'GAMEAUTO_CONFIG': str(Path(directory) / 'config.json')
        }), patch.object(GameAutoGUI, '_refresh_schedule_status'):
            app = GameAutoGUI(normalize_config({}, directory))
            try:
                app.withdraw()
                original = app._read_config_from_ui()
                self.assertEqual(original['ai_patrol_effort'], 'low')
                self.assertEqual(original['ai_reasoning_effort'], 'medium')
                self.assertEqual(original['ai_escalation_effort'], 'high')
                custom = dict(ai_patrol_effort='medium', ai_reasoning_effort='xhigh', ai_escalation_effort='max')
                for key, value in custom.items():
                    app._config_widgets[key][1].set(value)
                app._switch_theme('深海蓝')
                restored = app._read_config_from_ui()
                for key, value in custom.items():
                    self.assertEqual(restored[key], value)
                self.assertEqual(app.config['ai_model'], 'qwen3-vl-plus')
            finally:
                app.destroy()

    def test_form_list_deletion_theme_and_main_thread_events(self):
        from gameauto.config import normalize_config
        from gui import GameAutoGUI
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'GAMEAUTO_CONFIG': str(Path(directory) / 'config.json')}), patch.object(GameAutoGUI, '_refresh_schedule_status'):
            app = GameAutoGUI(normalize_config({}, directory))
            try:
                app.withdraw()
                editor = app._config_widgets['okww_expected_accounts'][1]
                editor.set_items(['1234', '5678', '9012'])
                editor._remove_item(editor._item_frames[0], editor._entries[0])
                editor._entries[0].delete(0, 'end')
                editor._entries[0].insert(0, '4321')
                self.assertEqual(editor.get_items(), ['4321', '9012'])
                app._runner = Mock()
                app._runner.is_running.return_value = True
                app._switch_theme('深海蓝')
                self.assertEqual(app._read_config_from_ui()['okww_expected_accounts'], ['4321', '9012'])
                app._on_log('regression log', 'INFO')
                app._drain_events()
                self.assertEqual(app._stop_btn.cget('state'), 'normal')
                self.assertIn('regression log', app._log_viewer.textbox.get('1.0', 'end'))
                app.update_idletasks()
            finally:
                del editor
                app.destroy()


@unittest.skipUnless(HAS_DISPLAY and HAS_CTK, 'Requires a desktop display and CustomTkinter')
class AutoExitTests(unittest.TestCase):
    def setUp(self):
        from gameauto.config import normalize_config
        from gui import GameAutoGUI
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {'GAMEAUTO_CONFIG': str(Path(self.temp.name) / 'config.json')})
        environment.start()
        self.addCleanup(environment.stop)
        scheduler = patch.object(GameAutoGUI, '_refresh_schedule_status')
        scheduler.start()
        self.addCleanup(scheduler.stop)
        self.app = GameAutoGUI(normalize_config({'auto_exit_on_finish': True}, self.temp.name))
        self.app.withdraw()
        self.addCleanup(self.app.destroy)
        self.callbacks = {}

    def capture_after(self, delay, callback):
        self.callbacks[delay] = callback
        return 'synthetic-exit-timer' if delay == 3000 else 'synthetic-poll-timer'

    def test_auto_exit_is_available_in_form_and_preserved_on_theme_change(self):
        self.assertIn('auto_exit_on_finish', self.app._config_widgets)
        self.assertTrue(self.app._read_config_from_ui()['auto_exit_on_finish'])
        self.app._switch_theme('深海蓝')
        self.assertTrue(self.app._read_config_from_ui()['auto_exit_on_finish'])

    def test_success_failure_and_timeout_schedule_exit_after_three_seconds(self):
        for status in ('success', 'failed', 'timeout'):
            with self.subTest(status=status), patch.object(self.app, 'after', side_effect=self.capture_after), \
                    patch.object(self.app, 'after_cancel'), patch.object(self.app, 'destroy') as destroy, \
                    patch.object(self.app, '_save_splitter_pos'):
                self.app._on_status_change(status)
                self.app._drain_events()
                self.assertIn(3000, self.callbacks)
                self.callbacks.pop(3000)()
                destroy.assert_called_once()

    def test_cancelled_or_disabled_option_never_schedules_exit(self):
        with patch.object(self.app, 'after', side_effect=self.capture_after):
            self.app._on_status_change('cancelled')
            self.app._drain_events()
            self.assertNotIn(3000, self.callbacks)
            self.app.config['auto_exit_on_finish'] = False
            self.app._on_status_change('success')
            self.app._drain_events()
            self.assertNotIn(3000, self.callbacks)

    def test_stop_invalidates_an_already_queued_exit_callback(self):
        with patch.object(self.app, 'after', side_effect=self.capture_after), patch.object(self.app, 'after_cancel'), \
                patch.object(self.app, 'destroy') as destroy:
            self.app._schedule_auto_exit()
            callback = self.callbacks[3000]
            self.app._stop_task()
            callback()
            destroy.assert_not_called()

    def test_new_run_cancels_old_timer_and_ignores_old_status(self):
        with patch.object(self.app, 'after', side_effect=self.capture_after), patch.object(self.app, 'after_cancel'), \
                patch.object(self.app, '_persist', return_value=True), patch.object(self.app, 'destroy') as destroy:
            self.app._schedule_auto_exit()
            callback = self.callbacks[3000]
            old_generation = self.app._task_generation
            factory = Mock()
            factory.return_value.is_running.return_value = True
            self.app._TaskRunner = factory
            self.app._start_task()
            self.assertEqual(self.app._task_generation, old_generation + 1)
            self.app._on_status_change('success', old_generation)
            self.app._drain_events()
            self.assertEqual(self.app._start_btn.cget('state'), 'disabled')
            callback()
            destroy.assert_not_called()
