import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Cancelled, Control
from gameauto.logs import LogParser
from gameauto.models import RunResult, Status, TaskResult
from gameauto.notifications import format_report
from gameauto.runner import TaskRunner
from gameauto.windows import WindowsBackend


class MultiAccountLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.cfg = normalize_config({'okww_run_mode': 2, 'ww_account_strategy': 'external',
            'okww_expected_accounts': ['1234', '5678', '9012'], 'process_start_wait': 0})

    def test_external_multi_command_cannot_exit_the_game(self):
        self.assertEqual(GAMES[0].command(self.cfg), [self.cfg['okww_exe'], '-t', '1'])

    def test_single_and_engine_modes_keep_their_exit_policy(self):
        self.cfg['okww_run_mode'] = 1
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', '1', '-e'])
        self.cfg.update(okww_run_mode=2, ww_account_strategy='engine')
        self.assertEqual(GAMES[0].command(self.cfg)[1:], ['-t', '2', '-e'])
        self.assertEqual(GAMES[2].command(self.cfg)[1:], ['-t', '2', '-e'])
        self.assertIn('--quit-after-run', GAMES[1].command(self.cfg))

    def test_external_account_finishes_without_an_exit_marker(self):
        for marker in ('DailyTask:Daily Task Completed', 'DailyTask:Task completed'):
            with self.subTest(marker=marker):
                parser = LogParser('ww', '当前账号', finish_on_daily=True)
                self.assertEqual(parser.feed([marker]).status, Status.SUCCESS)
                self.assertEqual(parser.result.progress, 1)

    def test_engine_managed_accounts_require_full_coverage(self):
        parser = LogParser('ww', expected_accounts=['1234', '5678', '9012'], finish_on_daily=True)
        result = parser.feed(['登录成功：1234', 'DailyTask:Daily Task Completed'])
        self.assertNotEqual(result.status, Status.SUCCESS)
        parser.feed(['all tasks completed'])
        self.assertEqual(result.status, Status.FAILED)
        self.assertIn('5678', result.error)

    def test_generic_daily_text_is_not_a_completion(self):
        parser = LogParser('ww', finish_on_daily=True)
        self.assertNotEqual(parser.feed(['DailyTask:claim daily', '退出事件已设置']).status, Status.SUCCESS)
        parser.process_exited(0)
        self.assertEqual(parser.result.status, Status.FAILED)

    def test_real_nonzero_exit_overrides_daily_completion(self):
        parser = LogParser('ww', finish_on_daily=True)
        parser.feed(['DailyTask:Daily Task Completed'])
        self.assertEqual(parser.process_exited(7).status, Status.FAILED)

    def test_keep_game_stops_engine_without_a_normal_exit_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backend = WindowsBackend.__new__(WindowsBackend)
            backend.config = normalize_config({'okww_path': str(root / 'tool'), 'ww_game_exe': str(root / 'game/Game.exe'), 'cleanup_wait_check': 3})
            backend.owned = {(11, 100): ('ww', str(root / 'tool/engine.exe')), (12, 101): ('ww', str(root / 'game/Game.exe'))}
            procs = {pid: Mock(pid=pid) for pid in (11, 12)}
            procs[11].create_time.return_value = 100
            procs[12].create_time.return_value = 101
            backend.psutil = SimpleNamespace(Process=lambda pid: procs[pid], NoSuchProcess=ProcessLookupError)
            backend._terminate = Mock()
            process = SimpleNamespace(spec=GAMES[0], capture=Mock(), close=Mock(), poll=Mock(return_value=None), popen=Mock(pid=11))
            process.popen.poll.return_value = 0
            with patch('gameauto.windows.time.sleep') as sleep:
                backend.stop_process(process, keep_game=True)
            process.poll.assert_not_called()
            sleep.assert_not_called()
            process.close.assert_called_once()
            self.assertEqual([p.pid for p in backend._terminate.call_args.args[0]], [11])

    def sequence(self, start, *, cancel_after=None, fail_account=None):
        runner = TaskRunner(self.cfg)
        runner.cfg = self.cfg
        runner.control = Control()
        runner.logger = Mock()
        runner.result = RunResult(expected_accounts=self.cfg['okww_expected_accounts'])
        state = {'game_alive': False, 'current': start, 'events': []}

        def begin(spec, control):
            state['game_alive'] = True
            state['events'].append('begin')

        def retry(spec, account, round_number):
            self.assertTrue(state['game_alive'], 'game disappeared between accounts')
            current = state['current']
            state['events'].append('daily:' + current)
            status = Status.FAILED if current == fail_account else Status.SUCCESS
            task = TaskResult('ww', status, account=account, progress=1 if status == Status.SUCCESS else 0)
            runner.result.tasks.append(task)
            return task

        def logout(spec, accounts, ai=None):
            self.assertTrue(state['game_alive'])
            state['events'].append('logout:' + state['current'])
            if cancel_after == state['current']:
                raise Cancelled('用户停止')
            return state['current']

        def login(spec, target, current):
            self.assertTrue(state['game_alive'])
            state['events'].append('login:' + target)
            state['current'] = target
            return True

        def end(spec):
            state['events'].append('end')
            state['game_alive'] = False

        runner._retry = retry
        runner.backend = SimpleNamespace(begin_game=begin, end_game=end,
            switcher=lambda control: SimpleNamespace(logout=logout, login=login))
        return runner, state

    def test_three_account_sequence_keeps_client_until_the_final_account(self):
        for start in self.cfg['okww_expected_accounts']:
            with self.subTest(start=start):
                runner, state = self.sequence(start)
                runner._game(GAMES[0], 1)
                index = self.cfg['okww_expected_accounts'].index(start)
                rotated = self.cfg['okww_expected_accounts'][index:] + self.cfg['okww_expected_accounts'][:index]
                self.assertEqual([task.account for task in runner.result.tasks], rotated)
                expected = ['begin', 'daily:' + rotated[0], 'logout:' + rotated[0],
                    'login:' + rotated[1], 'daily:' + rotated[1], 'logout:' + rotated[1],
                    'login:' + rotated[2], 'daily:' + rotated[2], 'end']
                self.assertEqual(state['events'], expected)
                self.assertFalse(state['game_alive'])
                self.assertIn('3/3', format_report(runner.result))

    def test_cancellation_during_switch_cleans_the_game(self):
        runner, state = self.sequence('1234', cancel_after='1234')
        with self.assertRaises(Cancelled):
            runner._game(GAMES[0], 1)
        self.assertEqual(state['events'], ['begin', 'daily:1234', 'logout:1234', 'end'])
        self.assertFalse(state['game_alive'])

    def test_second_account_failure_stops_sequence_and_cleans_the_game(self):
        runner, state = self.sequence('1234', fail_account='5678')
        runner._game(GAMES[0], 1)
        self.assertEqual(state['events'], ['begin', 'daily:1234', 'logout:1234', 'login:5678', 'daily:5678', 'end'])
        self.assertEqual([task.status for task in runner.result.tasks], [Status.SUCCESS, Status.FAILED])
        self.assertFalse(state['game_alive'])

    def test_report_log_failure_cannot_skip_final_game_cleanup(self):
        runner, state = self.sequence('1234')
        runner.logger.log.side_effect = OSError('report disk unavailable')
        with self.assertRaises(OSError):
            runner._game(GAMES[0], 1)
        self.assertEqual(state['events'][-1], 'end')
        self.assertFalse(state['game_alive'])
