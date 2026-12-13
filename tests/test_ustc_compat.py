"""Regressions for the six locally reproduced v3 compatibility defects."""
import copy
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import load_config, normalize_config, validate_config
from gameauto.control import Control
from gameauto.logs import LogParser, LogTail
from gameauto.models import RunResult, Status, TaskResult
from gameauto.notifications import format_report
from gameauto.reporting import ReportLogger
from gameauto.runner import TaskRunner
from test_runner import FakeBackend, FakeProcess


class MigrationRegressions(unittest.TestCase):
    def test_account_upgrade_does_not_hide_an_invalid_boolean_mode(self):
        cfg = normalize_config({'okww_run_mode': True, 'okww_expected_accounts': ['1234', '5678']})
        self.assertIs(cfg['okww_run_mode'], True)
        self.assertTrue(any('okww_run_mode' in error for error in validate_config(cfg, False)))

    def test_v2_single_engine_mode_retains_external_three_account_workflow(self):
        raw = {'okww_run_mode': 1, 'okww_expected_accounts': ['1234', '5678', '9012'],
               'auto_exit_on_finish': True, '_theme': '深海蓝', 'extension': {'keep': True}}
        original = copy.deepcopy(raw)
        cfg = normalize_config(raw)
        self.assertEqual((cfg['config_version'], cfg['okww_run_mode'], cfg['ww_account_strategy']), (3, 2, 'external'))
        self.assertEqual(GAMES[0].command(cfg)[1:], ['-t', '1'])
        self.assertTrue(cfg['auto_exit_on_finish'])
        self.assertEqual(cfg['extension'], raw['extension'])
        self.assertEqual(raw, original)

    def test_explicit_v3_single_account_and_strategy_are_preserved(self):
        cfg = normalize_config({'config_version': 3, 'okww_run_mode': 1, 'okww_expected_accounts': ['1234', '5678']})
        self.assertEqual(cfg['okww_run_mode'], 1)
        cfg = normalize_config({'config_version': 2, 'okww_run_mode': 1, 'ww_account_strategy': 'engine',
                                'okww_expected_accounts': ['1234', '5678']})
        self.assertEqual((cfg['okww_run_mode'], cfg['ww_account_strategy']), (1, 'engine'))

    def test_cli_migration_preserves_source_and_reports_account_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new = root / 'old.json', root / 'new.json'
            old.write_text(json.dumps({'okww_expected_accounts': ['1234', '5678', '9012'], 'okww_run_mode': 1,
                                       'auto_exit_on_finish': True, 'report_log_path': 'old-logs'}), encoding='utf-8')
            before = old.read_bytes()
            cli = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'main.py'),
                                  '--config', str(new), '--migrate', str(old)], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertIn('外部切号', cli.stdout)
            self.assertEqual(old.read_bytes(), before)
            self.assertEqual(load_config(new)['okww_run_mode'], 2)


class ParserRegressions(unittest.TestCase):
    def test_maa_task_stream_excludes_framework_service_and_backup_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = ['2026-10-12.log', '2026-10-12-3.log', 'maafw.log',
                     'maafw.bak.2026.10.12-11.08.46.743.log', 'go-service.log',
                     'go-service.stderr.log', '2026-10-12-3.log.bak', 'launcher.log']
            for name in names:
                (root / name).touch()
            self.assertEqual([p.name for p in GAMES[1].log_files({'maaend_log_dir': directory})], sorted(names[:2]))

    def test_maa_framework_rotation_does_not_replay_debug_as_failure(self):
        debug = '[2026-10-12 11:05:00.866][DBG][GpuOptionWin32.cpp] EnumAdapters1 DXGI_ERROR_NOT_FOUND'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            framework, task = root / 'maafw.log', root / '2026-10-12-1.log'
            framework.write_text(debug + '\n', encoding='utf-8')
            task.touch()
            tail = LogTail(lambda: GAMES[1].log_files({'maaend_log_dir': directory}))
            tail.arm()
            framework.rename(root / 'maafw.bak.2026.10.12-11.08.46.743.log')
            task.write_text('开始执行任务, 数量: 1\nkind: task-started\nkind: task-progress\nkind: tasks-completed\n', encoding='utf-8')
            lines = tail.read(final=True)
            self.assertFalse(any('DXGI_ERROR' in line for line in lines))
            parser = LogParser('ef')
            self.assertEqual(parser.feed(lines).status, Status.RUNNING)
            self.assertEqual(parser.process_exited(0).status, Status.FAILED)
        parser = LogParser('ef')
        self.assertEqual(parser.feed([debug, '2026-10-12 11:00:00 INFO value=ERROR_CODE', 'kind: tasks-completed']).status, Status.RUNNING)
        self.assertEqual(parser.result.error, '')

    def test_maa_actual_error_level_and_task_failure_still_fail(self):
        for line in ['2026-10-12 11:00:00 FATAL [Task] task exploded', 'FATAL task exploded',
                     'kind: task-failed 网络异常', '任务启动异常']:
            parser = LogParser('ef')
            self.assertEqual(parser.feed([line, 'kind: tasks-completed']).status, Status.FAILED)

    def test_nte_caught_failure_continues_and_final_report_is_partial_failure(self):
        parser = LogParser('nte')
        parser.feed(['开始任务: 影院约会',
                     '2026-10-12 10:21:24,859 ERROR TaskExecutor DailyRoutineTask:任务运行失败: 影院约会 Traceback (most recent call last):',
                     'Traceback (most recent call last):', '  File "CinemaDateTask.py", line 1', 'WaitFailedException'])
        self.assertEqual(parser.result.status, Status.RUNNING)
        parser.feed(['2026-10-12 10:21:24 INFO TaskExecutor DailyRoutineTask:任务失败: 影院约会',
                     '开始任务: 羁遇赠礼', '任务完成: 羁遇赠礼'])
        self.assertEqual(parser.result.status, Status.RUNNING)
        self.assertTrue(any(event.name == '羁遇赠礼' and event.status == 'success' for event in parser.result.timeline))
        parser.feed(['Successfully Executed Task, Exiting Game and App!'])
        self.assertEqual(parser.result.status, Status.FAILED)
        self.assertIn('影院约会', parser.result.subtask_failures)
        self.assertIn('子任务失败：影院约会', format_report(RunResult(Status.FAILED, tasks=[parser.result])))

    def test_nte_engine_failure_is_not_hidden_by_caught_traceback(self):
        parser = LogParser('nte')
        parser.feed(['任务失败: 影院约会',
                     '2026-10-12 11:00:00 ERROR TaskExecutor TaskExecutor:exception stopped Traceback (most recent call last):'])
        self.assertEqual(parser.result.status, Status.FAILED)
        self.assertIn('TaskExecutor:exception', parser.result.error)

    def test_nte_subtask_that_eventually_completes_is_not_permanently_failed(self):
        parser = LogParser('nte')
        parser.feed(['任务失败: 一咖舍', '开始任务: 一咖舍', '任务完成: 一咖舍',
                     'Successfully Executed Task, Exiting Game and App!'])
        self.assertEqual(parser.result.status, Status.SUCCESS)
        self.assertEqual(parser.result.subtask_failures, {})

    def test_ww_engine_coverage_accepts_old_and_new_daily_markers(self):
        for marker in ['DailyTask:Task completed', 'DailyTask:Daily Task Completed']:
            parser = LogParser('ww', expected_accounts=['1234', '5678'])
            parser.feed(['登录成功：1234', marker, '登录成功：5678', marker, '所有账号任务完成'])
            self.assertEqual(parser.result.status, Status.SUCCESS)
            self.assertEqual((parser.result.progress, parser.result.total), (2, 2))

    def test_ww_repeated_or_unexpected_accounts_cannot_replace_missing_account(self):
        parser = LogParser('ww', expected_accounts=['1234', '5678'])
        parser.feed(['登录成功：1234', 'DailyTask:Daily Task Completed', 'DailyTask:Daily Task Completed',
                     '登录成功：9012', 'DailyTask:Daily Task Completed', '所有账号任务完成'])
        self.assertEqual(parser.result.progress, 1)
        self.assertEqual(parser.result.status, Status.FAILED)
        self.assertIn('5678', parser.result.error)


class RunnerRegressions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        exe = self.root / 'engine.exe'
        exe.touch()
        self.cfg = normalize_config({'config_version': 3, 'okww_exe': str(exe), 'okww_log_dir': str(self.root / 'ww'),
                                    'oknte_exe': str(exe), 'oknte_log_dir': str(self.root / 'nte'),
                                    'report_log_path': str(self.root / 'reports'), 'enable_maaend': False,
                                    'enable_oknte': False, 'process_start_wait': 0, 'retry_wait': 0,
                                    'network_check_enabled': False}, self.root)
        self.backend = None

    def runner(self, setup=None, **kwargs):
        def factory(cfg, logger):
            self.backend = FakeBackend(cfg, logger)
            if setup:
                setup(self.backend)
            return self.backend
        return TaskRunner(self.cfg, backend_factory=factory, **kwargs)

    def finish(self, runner):
        self.assertTrue(runner.start())
        self.assertTrue(runner.join(5))
        self.assertFalse(runner.is_running())

    def assert_final_reports_agree(self, runner):
        durable = json.loads(runner.report_path.read_text(encoding='utf-8'))
        history = json.loads((self.root / 'reports/run_history.json').read_text(encoding='utf-8'))
        self.assertEqual(durable['status'], runner.result.status.value)
        self.assertEqual(durable['error'], runner.result.error)
        self.assertEqual(history['runs'][-1]['status'], runner.result.status.value)
        self.assertEqual(len(history['runs']), 1)
        self.assertEqual(history['games']['ww']['successes'], 1)

    def test_shutdown_rejection_updates_json_and_history_once(self):
        self.cfg['auto_shutdown'] = True
        runner = self.runner(lambda backend: setattr(backend, 'shutdown', Mock(side_effect=RuntimeError('synthetic rejection'))))
        self.finish(runner)
        self.assertEqual(runner.result.status, Status.FAILED)
        self.assert_final_reports_agree(runner)

    def test_archive_failure_updates_durable_result(self):
        runner = self.runner()
        with patch.object(ReportLogger, 'archive', side_effect=OSError('synthetic archive failure')):
            self.finish(runner)
        self.assertEqual(runner.result.status, Status.FAILED)
        self.assert_final_reports_agree(runner)

    def test_log_close_failure_updates_durable_result(self):
        original_close = ReportLogger.close
        def failing_close(logger):
            original_close(logger)
            raise OSError('synthetic close failure')
        runner = self.runner()
        with patch.object(ReportLogger, 'close', failing_close):
            self.finish(runner)
        self.assertEqual(runner.result.status, Status.FAILED)
        self.assert_final_reports_agree(runner)

    def test_stop_during_shutdown_countdown_is_cancelled_and_persisted(self):
        self.cfg['auto_shutdown'] = True
        pending = threading.Event()
        def setup(backend):
            def countdown(control):
                pending.set()
                control.wait(10)
            backend.shutdown = countdown
        runner = self.runner(setup)
        runner.start()
        self.assertTrue(pending.wait(2))
        runner.stop()
        self.assertTrue(runner.join(3))
        self.assertEqual(runner.result.status, Status.CANCELLED)
        self.assert_final_reports_agree(runner)

    def test_nte_watchdog_waits_for_remaining_tasks_before_stopping_engine(self):
        self.cfg.update(enable_okww=False, enable_oknte=True, nte_max_retries=1, watchdog_interval=1)
        remaining_wrote = threading.Event()
        def setup(backend):
            def launch(spec, control):
                path = self.root / 'nte/ok-script.log'
                path.parent.mkdir()
                path.write_text('开始任务: 影院约会\n任务失败: 影院约会\n', encoding='utf-8')
                class Process(FakeProcess):
                    polls = 0
                    def poll(self):
                        self.polls += 1
                        if self.polls == 1:
                            return None
                        with path.open('a', encoding='utf-8') as stream:
                            stream.write('开始任务: 羁遇赠礼\n任务完成: 羁遇赠礼\nSuccessfully Executed Task, Exiting Game and App!\n')
                        remaining_wrote.set()
                        return 0
                return Process()
            backend.launch = launch
        runner = self.runner(setup)
        self.finish(runner)
        self.assertTrue(remaining_wrote.is_set())
        self.assertEqual(runner.result.status, Status.FAILED)
        nte = next(task for task in runner.result.tasks if task.game == 'nte')
        self.assertIn('影院约会', nte.subtask_failures)
        self.assertEqual(self.backend.stopped, 1)

    def test_migrated_three_account_run_reports_three_of_three(self):
        raw = {**self.cfg, 'okww_expected_accounts': ['1234', '5678', '9012'], 'okww_run_mode': 1}
        raw.pop('config_version')
        raw.pop('ww_account_strategy')
        self.cfg = normalize_config(raw, self.root)
        directory = self.root / 'templates'
        directory.mkdir()
        for name in ['power_btn', 'return_login_btn', 'login_btn', 'dropdown_arrow', 'acc_1234', 'acc_5678', 'acc_9012']:
            (directory / (name + '.png')).touch()
        self.cfg['switcher_template_dir'] = str(directory)
        runner = self.runner()
        self.finish(runner)
        self.assertEqual(runner.result.status, Status.SUCCESS)
        self.assertEqual(len([task for task in runner.result.tasks if task.game == 'ww']), 3)
        self.assertIn('**多账号进度**: 3/3', format_report(runner.result))

    def test_engine_report_keeps_expected_total_on_partial_coverage(self):
        result = RunResult(Status.FAILED, expected_accounts=['1234', '5678', '9012'],
                           tasks=[TaskResult('ww', Status.FAILED, progress=2, total=3)])
        self.assertIn('**多账号进度**: 2/3', format_report(result))

    def test_migrated_three_account_simulation_finishes_all_accounts(self):
        raw = {**self.cfg, 'okww_expected_accounts': ['1234', '5678', '9012'], 'okww_run_mode': 1}
        raw.pop('config_version')
        raw.pop('ww_account_strategy')
        runner = TaskRunner(raw, simulate=True)
        self.finish(runner)
        self.assertEqual(runner.result.status, Status.SUCCESS)
        self.assertEqual([task.account for task in runner.result.tasks if task.game == 'ww'], ['1234', '5678', '9012'])
        self.assertIn('**多账号进度**: 3/3', format_report(runner.result))
