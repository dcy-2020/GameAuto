import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Control
from gameauto.models import RunResult, Status, TimelineEvent
from gameauto.notifications import format_report, _timeline_line
from gameauto.runner import TaskRunner
from gameauto.windows import WindowsBackend
from test_runner import FakeBackend


class ReportAndLauncherTests(unittest.TestCase):
    def test_timeline_shows_start_and_end_without_grey_blocks(self):
        start = datetime(2026, 10, 14, 9, 40, 14).timestamp()
        end = datetime(2026, 10, 14, 9, 42, 41).timestamp()
        line = _timeline_line(TimelineEvent('启动引擎', start, end, 'observed'))
        self.assertIn('🔹', line)
        self.assertIn('[09:40:14 → 09:42:41]', line)
        self.assertIn('147.0s', line)
        self.assertNotIn('◻', line)
        self.assertNotIn('✅', line)

    def test_stopped_and_timed_out_events_have_distinct_icons(self):
        self.assertIn('⏹️', _timeline_line(TimelineEvent('切号', 1, 2, 'cancelled')))
        self.assertIn('⏰', _timeline_line(TimelineEvent('切号', 1, 2, 'timeout')))

    def runner(self, directory):
        cfg = normalize_config({'report_log_path': str(directory / 'reports'),
            'okww_log_dir': str(directory / 'logs'), 'okww_run_mode': 2,
            'okww_expected_accounts': ['1234', '5678', '9012'], 'process_start_wait': 0})
        runner = TaskRunner(cfg)
        runner.cfg, runner.control, runner.logger = cfg, Control(), Mock()
        runner.result = RunResult(expected_accounts=cfg['okww_expected_accounts'])
        runner.backend = FakeBackend(cfg, runner.logger)
        return runner

    def test_actual_runner_records_switch_loading_cleanup_and_first_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(Path(tmp))
            runner._game(GAMES[0], 1)
            tasks = runner.result.tasks
            self.assertEqual([task.account for task in tasks], ['5678', '9012', '1234'])
            self.assertTrue(all(task.status == Status.SUCCESS for task in tasks))
            first_names = [event.name for event in tasks[0].timeline]
            self.assertTrue(any('启动前清理' in name for name in first_names))
            self.assertTrue(any('返回登录界面并识别账号' in name for name in first_names))
            self.assertTrue(all('[当前账号]' not in name for name in first_names))
            text = format_report(runner.result)
            for label in ('切换账号并确认登录', '等待大世界加载', '执行游戏清理与结束', '3/3'):
                self.assertIn(label, text)
            self.assertNotIn('◻', text)
            self.assertEqual(runner.backend.calls, ['logout', '9012', 'logout', '1234'])
            self.assertEqual(runner.backend.ended, ['ww'])

    def test_failed_switch_keeps_its_timing_and_does_not_increase_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(Path(tmp))
            runner.backend.switcher = lambda control: SimpleNamespace(logout=lambda *args, **kwargs: '5678', login=lambda *args: False)
            runner._game(GAMES[0], 1)
            failure = runner.result.tasks[-1]
            self.assertEqual(failure.phase, 'account_switch')
            event = next(event for event in failure.timeline if '切换账号并确认登录' in event.name)
            self.assertEqual(event.status, 'failed')
            self.assertIsNotNone(event.ended)
            text = format_report(runner.result)
            self.assertIn('1/3', text)
            self.assertIn('切换账号并确认登录', text)
            self.assertIn('账号切换失败', text)

    def test_nte_companions_are_limited_to_the_configured_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'NTE'
            cfg = normalize_config({'nte_game_exe': str(install / 'Client/WindowsNoEditor/HT/Binaries/Win64/HTGame.exe'), 'ef_game_exe': ''})
            paths = GAMES[2].companion_paths(cfg)
            self.assertEqual(len(paths), 4)
            self.assertTrue(all(Path(path).parent == install / 'NTELauncher' for path in paths))
            self.assertEqual(GAMES[0].companion_paths(cfg), ())
            self.assertEqual(GAMES[1].companion_paths(cfg), ())
            cfg['nte_game_exe'] = ''
            self.assertEqual(GAMES[2].companion_paths(cfg), ())

    def test_preexisting_launcher_and_orphaned_browser_are_cleaned_by_exact_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'NTE'
            cfg = normalize_config({'nte_game_exe': str(install / 'Client/WindowsNoEditor/HT/Binaries/Win64/HTGame.exe')})
            official = GAMES[2].companion_paths(cfg)
            right = Mock(pid=10, info={'exe': official[0]})
            orphan = Mock(pid=11, info={'exe': official[2]})
            foreign = Mock(pid=12, info={'exe': str(Path(tmp) / 'other/NTELauncher/NTEGame.exe')})
            for process in (right, orphan, foreign):
                process.children.return_value = []
            backend = WindowsBackend.__new__(WindowsBackend)
            backend.config, backend.owned = cfg, {}  # Started before our tool.
            backend.psutil = SimpleNamespace(process_iter=lambda attrs: [right, orphan, foreign], NoSuchProcess=ProcessLookupError, AccessDenied=PermissionError)
            backend._terminate = Mock()
            backend.end_game(GAMES[2])
            targets = backend._terminate.call_args_list[0].args[0]
            self.assertEqual({process.pid for process in targets}, {10, 11})
            self.assertTrue(all(process.pid != 12 for call in backend._terminate.call_args_list for process in call.args[0]))

    def test_companions_do_not_close_between_nte_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'NTE'
            cfg = normalize_config({'nte_game_exe': str(install / 'Client/WindowsNoEditor/HT/Binaries/Win64/HTGame.exe'), 'cleanup_wait_first': 0})
            backend = WindowsBackend.__new__(WindowsBackend)
            backend.config = cfg
            backend.matching = Mock(return_value=[])
            backend._terminate = Mock()
            backend.begin_game(GAMES[2], Control())
            called = [call.args[0] for call in backend.matching.call_args_list]
            self.assertTrue(all(path not in called for path in GAMES[2].companion_paths(cfg)))

    def test_ef_launcher_paths_follow_current_and_old_versions_of_its_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'Hypergryph Launcher'
            for version in ('1.6.0', '1.7.0.1', 'Cache'):
                (install / version).mkdir(parents=True)
            # An old helper may remain after its Games.exe was removed.
            (install / '1.6.0/QtWebEngineProcess.exe').touch()
            cfg = normalize_config({'ef_game_exe': str(install / 'games/Arknights Endfield/Endfield.exe')})
            expected = {str(install / 'Launcher.exe')}
            for version in ('1.6.0', '1.7.0.1'):
                expected.update(str(install / version / name) for name in
                                ('Launcher.exe', 'Games.exe', 'QtWebEngineProcess.exe'))
            self.assertEqual(set(GAMES[1].companion_paths(cfg)), expected)
            cfg['ef_game_exe'] = str(Path(tmp) / 'standalone/Endfield.exe')
            self.assertEqual(GAMES[1].companion_paths(cfg), ())
            cfg['ef_game_exe'] = ''
            self.assertEqual(GAMES[1].companion_paths(cfg), ())

    def test_ef_cleanup_closes_its_launcher_tree_and_late_helper_by_exact_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'Hypergryph Launcher'
            version = install / '1.6.0'
            version.mkdir(parents=True)
            cfg = normalize_config({'ef_game_exe': str(install / 'games/Arknights Endfield/Endfield.exe')})
            launcher = Mock(pid=10, info={'exe': str(install / 'Launcher.exe')})
            runtime = Mock(pid=11, info={'exe': str(version / 'Games.exe')})
            orphan = Mock(pid=12, info={'exe': str(version / 'QtWebEngineProcess.exe')})
            game = Mock(pid=13, info={'exe': cfg['ef_game_exe']})
            child = Mock(pid=14)
            late = Mock(pid=15, info={'exe': str(version / 'QtWebEngineProcess.exe')})
            foreign = Mock(pid=20, info={'exe': str(Path(tmp) / 'other/1.6.0/Games.exe')})
            for process in (launcher, runtime, orphan, game, child, late, foreign):
                process.children.return_value = []
            runtime.children.return_value = [child]
            alive = [launcher, runtime, orphan, game, foreign]
            batches = []

            def terminate(processes):
                batches.append({process.pid for process in processes})
                alive[:] = [foreign, late] if len(batches) == 1 else [foreign]

            backend = WindowsBackend.__new__(WindowsBackend)
            backend.config, backend.owned = cfg, {(50, 100): ('ww', 'other.exe')}
            backend.psutil = SimpleNamespace(process_iter=lambda attrs: list(alive), NoSuchProcess=ProcessLookupError, AccessDenied=PermissionError)
            backend._terminate = Mock(side_effect=terminate)
            backend.logger = Mock()
            with patch('gameauto.windows.time.monotonic', side_effect=[0, 0, 26]), \
                    patch('gameauto.windows.time.sleep'), patch('gameauto.windows.process_exit_code', return_value=None):
                backend.end_game(GAMES[1])
            self.assertEqual(batches, [{10, 11, 12, 13, 14}, {15}])
            self.assertEqual(alive, [foreign])
            self.assertEqual(backend.owned, {(50, 100): ('ww', 'other.exe')})

    def test_ef_launcher_is_kept_until_the_end_of_the_game_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'Hypergryph Launcher'
            (install / '1.6.0').mkdir(parents=True)
            cfg = normalize_config({'ef_game_exe': str(install / 'games/Arknights Endfield/Endfield.exe'), 'cleanup_wait_first': 0})
            backend = WindowsBackend.__new__(WindowsBackend)
            backend.config = cfg
            backend.matching = Mock(return_value=[])
            backend._terminate = Mock()
            backend.begin_game(GAMES[1], Control())
            called = [call.args[0] for call in backend.matching.call_args_list]
            self.assertTrue(all(path not in called for path in GAMES[1].companion_paths(cfg)))
