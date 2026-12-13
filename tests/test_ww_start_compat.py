"""Task selection and startup-cancellation checks without launching ok-ww."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Control
from gameauto.logs import LogParser
from gameauto.models import Status
from gameauto.runner import TaskRunner
from gameauto.ww import supports_named_tasks
from gameauto.windows import WindowsBackend


PARSER = '''
def parse_arguments_to_map():
    parser.add_argument('-t', '--task', type=str, default='0')
'''
RUNTIME = '''
class Runtime:
    def start_runtime(self):
        task_arg = self.args.get('task', 0)
        if isinstance(task_arg, str):
            task = self.get_onetime_task(task_arg)
            self.app.start_controller.start(task)
'''
CANCEL = ('2026-11-13 09:41:38,713 INFO ok.core.start_controller start_controller:'
          '<src.task.DailyTask.DailyTask object at 0x00000226F61813A0> was cancelled while the game was starting')


class StartCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = normalize_config({'okww_path': str(self.root), 'okww_exe': str(self.root / 'ok-ww.exe'),
            'okww_run_mode': 2, 'okww_expected_accounts': ['1234', '5678', '9012']})

    def install(self, parser=PARSER, runtime=RUNTIME, relative='data/apps/ok-ww/working'):
        base = self.root / relative / 'ok'
        (base / 'util').mkdir(parents=True, exist_ok=True)
        (base / 'util/process.py').write_text(parser, encoding='utf-8')
        (base / '__init__.py').write_text(runtime, encoding='utf-8')

    def test_modern_external_accounts_select_daily_class_without_exit_flag(self):
        self.install()
        self.assertTrue(supports_named_tasks(self.cfg))
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', 'DailyTask'])

    def test_single_and_engine_multi_modes_keep_the_correct_task_and_exit_policy(self):
        self.install()
        self.cfg['okww_run_mode'] = 1
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', 'DailyTask', '-e'])
        self.cfg.update(okww_run_mode=2, ww_account_strategy='engine')
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', 'MultiAccountDailyTask', '-e'])

    def test_numeric_only_legacy_parser_keeps_existing_arguments(self):
        self.install(parser=PARSER.replace('type=str', 'type=int'))
        self.assertFalse(supports_named_tasks(self.cfg))
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', '1'])

    def test_string_parser_alone_is_insufficient_without_named_runtime_support(self):
        self.install(runtime='class Runtime:\n    def start_runtime(self):\n        pass\n')
        self.assertFalse(supports_named_tasks(self.cfg))
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', '1'])

    def test_missing_or_malformed_installed_sources_fall_back(self):
        self.assertFalse(supports_named_tasks(self.cfg))
        self.install(parser='broken(')
        self.assertFalse(supports_named_tasks(self.cfg))

    def test_site_packages_layout_is_supported(self):
        self.install(relative='data/apps/ok-ww/python/Lib/site-packages')
        self.assertEqual(GAMES[0].command(self.cfg)[2], 'DailyTask')

    def test_capability_is_rechecked_after_an_updater_replaces_files(self):
        self.install(parser=PARSER.replace('type=str', 'type=int'))
        self.assertEqual(GAMES[0].command(self.cfg)[2], '1')
        self.install()
        self.assertEqual(GAMES[0].command(self.cfg)[2], 'DailyTask')

    def test_source_inspection_never_executes_the_third_party_file(self):
        sentinel = self.root / 'must-not-exist'
        self.install(parser=f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n" + PARSER)
        self.assertTrue(supports_named_tasks(self.cfg))
        self.assertFalse(sentinel.exists())

    def test_nte_command_is_not_changed_by_ww_capability(self):
        self.install()
        self.assertEqual(GAMES[2].command(self.cfg)[1:], ['-t', '2', '-e'])

    def test_backend_forwards_named_cli_and_preserves_the_game_for_switching(self):
        self.install()
        backend = WindowsBackend.__new__(WindowsBackend)
        backend.config, backend.logger = self.cfg, Mock()
        with patch('gameauto.windows.subprocess.Popen') as launch, \
                patch('gameauto.windows.WindowsProcess') as process:
            self.assertIs(backend.launch(GAMES[0], Control()), process.return_value)
        self.assertEqual(launch.call_args.args[0][1:], ['-t', 'DailyTask'])
        self.assertFalse(launch.call_args.kwargs['shell'])
        self.assertEqual(launch.call_args.kwargs['cwd'], self.cfg['okww_path'])

    def test_explicit_daily_start_cancellation_is_an_immediate_failure(self):
        parser = LogParser('ww', finish_on_daily=True)
        parser._event('启动引擎与环境初始化', 1)
        parser.feed([CANCEL, 'TaskExecutor:start execute', 'AutoCombatTask:角色加载成功：ShoreKeeper'])
        self.assertEqual((parser.result.status, parser.result.progress), (Status.FAILED, 0))
        self.assertTrue(parser.terminal)
        self.assertIn('取消了日常启动请求', parser.result.error)
        self.assertEqual(len(parser.result.timeline), 1)
        self.assertEqual(parser.result.timeline[0].status, 'failed')
        self.assertIsNotNone(parser.result.timeline[0].ended)

    def test_unrelated_or_quoted_cancellation_is_not_a_daily_failure(self):
        for line in (CANCEL.replace('DailyTask.DailyTask', 'AutoCombatTask.AutoCombatTask'),
                     CANCEL.replace('start_controller:', 'OtherLogger:'),
                     'OtherLogger: quoted ' + CANCEL):
            with self.subTest(line=line):
                parser = LogParser('ww', finish_on_daily=True)
                parser.feed([line])
                self.assertFalse(parser.terminal)

    def test_confirmed_multi_account_task_cancellation_is_not_success(self):
        parser = LogParser('ww', expected_accounts=['1234', '5678'])
        parser.feed([CANCEL.replace('DailyTask.DailyTask', 'MultiAccountDailyTask.MultiAccountDailyTask')])
        self.assertEqual(parser.result.status, Status.FAILED)

    def test_user_cancel_is_not_confused_with_engine_cancelling_its_start_request(self):
        parser = LogParser('ww', finish_on_daily=True)
        parser.feed(['INFO ok.core.start_controller start_controller:cancel_start requested'])
        self.assertFalse(parser.terminal)

    def test_runner_reports_start_cancellation_without_waiting_for_silence(self):
        cfg = normalize_config({'process_start_wait': 0, 'okww_run_mode': 2,
                                'okww_expected_accounts': ['1234', '5678']})
        runner = TaskRunner(cfg, simulate=True)
        runner.cfg, runner.control, runner.logger = runner.config, Control(), Mock()
        process = SimpleNamespace(poll=lambda: None, lines=lambda: [CANCEL])
        runner.backend = SimpleNamespace(launch=Mock(return_value=process), stop_process=Mock())
        result = runner._attempt(GAMES[0], '当前账号', 1, 1)
        self.assertEqual(result.status, Status.FAILED)
        self.assertLess(result.duration, 2)
        runner.backend.stop_process.assert_called_once()
