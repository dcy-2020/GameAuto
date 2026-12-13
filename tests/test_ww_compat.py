"""Real parser/file-tail/runner tests; all launches, time and input are fake."""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import DEFAULT_CONFIG, normalize_config, validate_config
from gameauto.control import Control
from gameauto.logs import LogParser, LogTail
from gameauto.models import RunResult, Status, TaskResult
from gameauto.reporting import ReportLogger
from gameauto.runner import TaskRunner
from gameauto.ww import WWLogTail
from test_maa_monitoring_fix import Clock, FastControl
from test_runner import FakeBackend, FakeProcess


class BilingualWWTests(unittest.TestCase):
    def test_final_daily_messages_accept_legacy_english_and_both_chinese_forms(self):
        for text in ('Daily Task Completed', 'Task completed', '每日任务已完成', '每日任務已完成'):
            with self.subTest(text=text):
                parser = LogParser('ww', '当前账号', finish_on_daily=True)
                parser.feed(['2026-11-05 09:59:09,477 INFO TaskExecutor DailyTask:' + text])
                self.assertEqual((parser.result.status, parser.result.progress), (Status.SUCCESS, 1))

    def test_intermediate_messages_and_other_loggers_cannot_finish_daily(self):
        for text in ('DailyTask:每日任务已完成，开始传送并刷取4C声骸',
                     'DailyTask:Daily Task Completed, start teleport to farm 4C echo',
                     'DailyTask:Daily task completed, start teleport to farm 4C echo',
                     'GardenTask:每日任务已完成', 'OtherTask:DailyTask:每日任务已完成',
                     '每日任务已完成', 'DailyTask:每日任务已完成，稍后继续',
                     '2026-11-05 09:59:09 ERROR TaskExecutor DailyTask:每日任务已完成'):
            with self.subTest(text=text):
                parser = LogParser('ww', finish_on_daily=True)
                parser.feed([text])
                self.assertFalse(parser.terminal)
                self.assertEqual(parser.result.progress, 0)

    def test_english_and_chinese_battle_pass_stage_have_the_same_timeline(self):
        for text in LogParser.WW_BATTLE_PASS:
            with self.subTest(text=text):
                parser = LogParser('ww', finish_on_daily=True)
                parser.feed(['2026-11-05 09:56:00 INFO TaskExecutor TaskExecutor:start execute',
                             '2026-11-05 09:57:00 INFO TaskExecutor TacetTask:info_set Teleport to Tacet Suppression 6',
                             '2026-11-05 09:58:09 INFO TaskExecutor DailyTask:info_set current task claim daily',
                             '2026-11-05 09:58:36 INFO TaskExecutor DailyTask:' + text,
                             '2026-11-05 09:59:09 INFO TaskExecutor DailyTask:每日任务已完成'])
                self.assertEqual([e.name for e in parser.result.timeline], ['启动引擎与环境初始化', '清理体力', '领取日常奖励', '领取电台奖励'])
                self.assertEqual(parser.result.timeline[-1].status, 'success')
                self.assertEqual(parser.result.timeline[-1].ended - parser.result.timeline[-1].started, 33)

    def test_battle_pass_error_is_not_a_new_stage(self):
        parser = LogParser('ww')
        parser.feed(['2026-11-05 09:58:36 ERROR TaskExecutor DailyTask:无法领取先约电台奖励，可能已结束'])
        self.assertEqual(parser.result.timeline, [])

    def test_engine_multi_account_coverage_still_requires_all_accounts(self):
        parser = LogParser('ww', expected_accounts=['1234', '5678'], finish_on_daily=True)
        parser.feed(['登录成功：1234', 'DailyTask:每日任务已完成', 'DailyTask:每日任務已完成'])
        self.assertEqual(parser.result.progress, 1)
        parser.feed(['all tasks completed'])
        self.assertEqual(parser.result.status, Status.FAILED)

    def test_abnormal_exit_still_overrides_a_daily_marker(self):
        parser = LogParser('ww', finish_on_daily=True)
        parser.feed(['DailyTask:每日任务已完成'])
        self.assertEqual(parser.process_exited(7).status, Status.FAILED)

    def test_three_account_runner_reaches_switching_after_each_chinese_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = normalize_config({'okww_path': tmp, 'okww_log_dir': tmp,
                'okww_run_mode': 2, 'okww_expected_accounts': ['1234', '5678', '9012'],
                'process_start_wait': 0, 'retry_wait': 0})
            runner = TaskRunner(cfg)
            runner.cfg, runner.control, runner.logger = runner.config, Control(), Mock()
            runner.result = RunResult(expected_accounts=cfg['okww_expected_accounts'])
            backend = FakeBackend(cfg, runner.logger)
            backend.current_account = '1234'
            def launch(spec, control):
                with (Path(tmp) / 'ok-script.log').open('a', encoding='utf-8') as stream:
                    stream.write('DailyTask:领取先约电台奖励\nDailyTask:每日任务已完成\n')
                return FakeProcess(0)
            backend.launch = launch
            runner.backend = backend
            runner._game(GAMES[0], 1)
            self.assertEqual([t.account for t in runner.result.tasks], cfg['okww_expected_accounts'])
            self.assertTrue(all(t.status == Status.SUCCESS for t in runner.result.tasks))
            self.assertEqual(backend.calls, ['logout', '5678', 'logout', '9012'])


class UpdateMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'logs').mkdir()
        (self.root / 'tasklogs').mkdir()
        self.task = self.root / 'tasklogs/ok-script.log'
        self.launcher = self.root / 'logs/app.2026-11-05'
        self.task.touch()
        self.launcher.touch()
        self.epoch = datetime(2026, 11, 5, 12)

    def append(self, channel, message, seconds, *, old=False):
        dt = self.epoch + timedelta(seconds=seconds) - (timedelta(days=1) if old else timedelta())
        stamp = dt.strftime('%Y-%m-%d %H:%M:%S.000')
        if channel == 'launcher':
            line = stamp + ' INFO main ThreadId(01) pyappify_lib::app_service: ' + message
        elif channel == 'emitter':
            line = stamp + ' INFO main ThreadId(01) pyappify_lib::emitter: INFO [ok-ww]: ' + message
        else:
            line = stamp + ' INFO TaskExecutor ' + message
        with (self.task if channel == 'task' else self.launcher).open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')

    def exercise(self, events, *, deadline=3600, exit_at=None, cancel_at=None, progress=False, stale=False):
        clock, pending = Clock(), list(events)
        runner = TaskRunner(normalize_config({'okww_path': str(self.root), 'okww_log_dir': str(self.task.parent),
            'okww_run_mode': 2, 'okww_expected_accounts': ['1234', '5678'], 'process_start_wait': 0,
            'enable_ai_assist': True, 'ai_max_attempts': 1, 'ai_trigger_timeout': 30,
            'watchdog_interval': 5, 'global_task_timeout': deadline}))
        runner.cfg, runner.control, runner.logger = runner.config, FastControl(clock=clock), Mock()
        def poll():
            while pending and pending[0][0] <= clock.now:
                seconds, channel, message = pending.pop(0)
                self.append(channel, message, seconds, old=stale)
            if progress:
                self.append('emitter', 'Downloading sample.whl (19.2 MB)', clock.now)
            if cancel_at is not None and clock.now >= cancel_at:
                runner._stop.set()
                runner.control.stop.set()
            return 7 if exit_at is not None and clock.now >= exit_at else None
        process = SimpleNamespace(launched_at=self.epoch.timestamp(), poll=poll)
        runner.backend = SimpleNamespace(launch=Mock(return_value=process), stop_process=Mock(), recover=Mock())
        with patch('gameauto.runner.time.monotonic', clock), \
                patch('gameauto.runner.time.time', lambda: self.epoch.timestamp() + clock.now):
            result = runner._attempt(GAMES[0], '当前账号', 1, 1)
        return result, clock.now, runner

    def test_update_taking_25_minutes_then_game_completion_is_not_cut_off_at_ten(self):
        result, seconds, runner = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19'),
            (1500, 'launcher', "Starting app 'ok-ww' (profile 'China')"),
            (1510, 'task', 'ok:ok-script init v3.7.19'), (1520, 'task', 'DailyTask:每日任务已完成')])
        self.assertEqual((result.status, seconds), (Status.SUCCESS, 1520))
        runner.backend.recover.assert_not_called()
        self.assertTrue(any(e.name.endswith('启动器更新与依赖安装') for e in result.timeline))

    def test_update_hard_limit_is_not_reset_by_download_progress(self):
        result, seconds, runner = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19')], progress=True)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 1800))
        self.assertIn('更新等待上限', result.error)
        self.assertLessEqual(len(runner.logger.archive_attempt.call_args.kwargs['launcher_evidence']), 256)
        runner.backend.recover.assert_not_called()

    def test_update_to_game_transition_restarts_normal_inactivity_timer(self):
        result, seconds, _ = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19'),
                                          (900, 'launcher', 'Attempting to start app: ok-ww')])
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 1500))
        self.assertIn('日志长时间', result.error)

    def test_missing_update_evidence_keeps_the_normal_timeout(self):
        result, seconds, runner = self.exercise([])
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 600))
        runner.backend.recover.assert_called_once()
        self.assertEqual(runner.backend.recover.call_args.args[2].deadline, 600)
        self.assertNotIn('当前账号', runner.backend.recover.call_args.args[1])

    def test_old_update_and_completion_records_cannot_extend_or_finish_this_launch(self):
        result, seconds, _ = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19'),
                                          (5, 'task', 'DailyTask:每日任务已完成')], stale=True)
        self.assertEqual((result.status, result.progress, seconds), (Status.TIMEOUT, 0, 600))

    def test_unrelated_launcher_noise_cannot_extend_this_launch(self):
        result, seconds, _ = self.exercise([(0, 'launcher', 'Updating another-app to version v1'),
                                          (5, 'emitter', 'Checking for updates')], progress=True)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 600))

    def test_launcher_quoted_daily_completion_is_not_task_completion(self):
        result, seconds, _ = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19'),
                                          (5, 'emitter', 'DailyTask:每日任务已完成')])
        self.assertEqual((result.status, result.progress, seconds), (Status.TIMEOUT, 0, 1800))

    def test_launcher_logs_after_engine_start_cannot_keep_a_stalled_game_alive(self):
        result, seconds, _ = self.exercise([(0, 'task', 'ok:ok-script init v3.7.19'),
                                          (5, 'launcher', 'Updating ok-ww to version v3.7.19')], progress=True)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 600))

    def test_existing_attempt_deadline_still_limits_updates(self):
        result, seconds, _ = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19')], deadline=300)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 300))
        self.assertIn('运行时间超限', result.error)

    def test_user_stop_and_abnormal_exit_remain_terminal_during_update(self):
        for kwargs, expected in (({'cancel_at': 50}, Status.CANCELLED), ({'exit_at': 50}, Status.FAILED)):
            with self.subTest(kwargs=kwargs):
                result, seconds, runner = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19')], **kwargs)
                self.assertEqual((result.status, seconds), (expected, 50))
                runner.backend.stop_process.assert_called_once()

    def test_explicit_dependency_install_failure_is_reported_without_waiting(self):
        result, seconds, _ = self.exercise([(0, 'launcher', 'Updating ok-ww to version v3.7.19'),
                                          (20, 'emitter', 'Failed to install requirements from requirements.txt')])
        self.assertEqual((result.status, seconds), (Status.FAILED, 20))
        self.assertIn('启动器更新失败', result.error)

    def test_preexisting_update_log_is_armed_at_eof(self):
        self.append('launcher', 'Updating ok-ww to version v3.7.19', 0)
        result, seconds, _ = self.exercise([])
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 600))

    def test_copy_truncate_with_new_start_and_complete_is_read(self):
        self.task.write_text('old log data\n', encoding='utf-8')
        tail = WWLogTail(LogTail(lambda: [self.task]), self.launcher.parent)
        tail.arm()
        tail.set_process(SimpleNamespace(launched_at=self.epoch.timestamp()))
        self.task.write_text('', encoding='utf-8')
        self.append('task', 'ok:ok-script init v3.7.19', 1)
        self.append('task', 'DailyTask:每日任务已完成', 2)
        parser = LogParser('ww', finish_on_daily=True)
        parser.feed(tail.read())
        self.assertEqual(parser.result.status, Status.SUCCESS)

    def test_launcher_backlog_does_not_defer_watchdog_checks(self):
        tail = WWLogTail(LogTail(lambda: [self.task]), self.launcher.parent)
        tail.arm()
        tail.set_process(SimpleNamespace(launched_at=self.epoch.timestamp()))
        self.append('launcher', 'Updating ok-ww to version v3.7.19', 0)
        with self.launcher.open('a', encoding='utf-8') as stream:
            stream.write('x' * 300000 + '\n')
        self.assertEqual(tail.read(), [])
        self.assertTrue(tail.update_active)
        self.assertTrue(tail.launcher.more)
        self.assertFalse(tail.more)

    def test_update_timeout_configuration_rejects_invalid_values(self):
        for value in (0, -1, '1800', True):
            with self.subTest(value=value):
                self.assertTrue(validate_config({**DEFAULT_CONFIG, 'ww_update_timeout': value}, check_runtime=False))

    def test_update_diagnostics_are_archived_with_secrets_redacted(self):
        cfg = normalize_config({'report_log_path': str(self.root / 'reports'), 'dingtalk_secret': 'fixture-secret'})
        logger = ReportLogger(cfg)
        self.addCleanup(logger.close)
        logger.archive_attempt(GAMES[0], TaskResult('ww', Status.TIMEOUT, round=1, attempt=1),
                               launcher_evidence=['Updating ok-ww fixture-secret'])
        path = logger.directory / 'attempts/ww-r1-a1-default/ww-launcher-update.log'
        self.assertIn('Updating ok-ww [REDACTED]', path.read_text(encoding='utf-8'))
