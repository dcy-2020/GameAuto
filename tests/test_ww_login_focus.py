"""Offline login-wait recovery: fake log writes, clocks and all desktop IO."""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config, validate_config
from gameauto.control import Cancelled, Control
from gameauto.models import Status
from gameauto.runner import TaskRunner
from gameauto.windows import Desktop, WindowsBackend
from gameauto.ww import WWLoginWait
from test_maa_monitoring_fix import Clock, FastControl


WAIT = "DailyTask:等待登录：Box(name='Labels.switch_account', x=1796, y=533, width=43, height=42, confidence=91) [点击连接_1.00]"
FAIL = 'TaskExecutor:📅 Daily Task exception stopped Traceback (most recent call last):'
REPEATED = [(seconds, WAIT) for seconds in range(0, 181, 5)]


class LoginWaitTests(unittest.TestCase):
    def test_repeated_evidence_has_delay_cooldown_and_per_attempt_budget(self):
        monitor = WWLoginWait()
        times = [second for second in range(0, 301, 5) if monitor.observe([WAIT], second)]
        self.assertEqual(times, [30, 90])

    def test_single_record_or_silence_does_not_trigger_later(self):
        monitor = WWLoginWait()
        self.assertFalse(monitor.observe([WAIT], 0))
        self.assertFalse(monitor.observe([], 100))
        self.assertFalse(monitor.observe(['DailyTask:other message'], 200))
        self.assertEqual(monitor.attempts, 0)

    def test_only_primary_daily_info_with_switch_account_template_qualifies(self):
        for line in (WAIT.replace('DailyTask:', 'AutoLoginTask:'),
                     WAIT.replace('DailyTask:', 'OtherTask:'),
                     WAIT.replace('Labels.switch_account', 'Labels.other'),
                     'DailyTask:等待登录：登录中',
                     '2026-11-07 09:42:27,860 DEBUG TaskExecutor ' + WAIT,
                     '2026-11-07 09:42:27,860 WARNING TaskExecutor ' + WAIT):
            with self.subTest(line=line):
                monitor = WWLoginWait()
                self.assertFalse(monitor.observe([line], 0))
                self.assertFalse(monitor.observe([line], 90))

    def test_logged_in_or_completed_phase_clears_pending_wait(self):
        for phase in ('info_set current task in main', 'info_set current task claim daily reward',
                      '每日任务已完成', 'Daily Task Completed', '领取先约电台奖励'):
            with self.subTest(phase=phase):
                monitor = WWLoginWait()
                monitor.observe([WAIT], 0)
                self.assertFalse(monitor.observe([WAIT, 'DailyTask:' + phase], 35))
                self.assertFalse(monitor.observe([WAIT], 36))
                self.assertIsNotNone(monitor.since)
                self.assertEqual(monitor.since, 36)

    def test_returning_to_login_does_not_reset_the_attempt_budget(self):
        monitor = WWLoginWait()
        monitor.observe([WAIT], 0)
        self.assertTrue(monitor.observe([WAIT], 30))
        monitor.observe(['DailyTask:info_set current task in main'], 35)
        self.assertFalse(monitor.observe([WAIT], 40))
        self.assertFalse(monitor.observe([WAIT], 70))
        self.assertTrue(monitor.observe([WAIT], 90))
        self.assertFalse(monitor.observe([WAIT], 200))


class ForegroundBackendTests(unittest.TestCase):
    def setUp(self):
        self.backend = WindowsBackend.__new__(WindowsBackend)
        self.desktop = self.backend.desktop = Mock(spec=Desktop)
        self.desktop.windows.return_value = [42]
        self.desktop.bounds.return_value = (0, 0, 1920, 1080)
        self.desktop.activate.return_value = (43, (10, 10, 1930, 1090))
        self.control = Control()

    def test_foreground_window_does_not_receive_input_or_activation(self):
        self.desktop.matches.return_value = True
        self.assertFalse(self.backend.restore_login_foreground(GAMES[0], self.control))
        self.desktop.activate.assert_not_called()
        self.desktop.move_cursor_inside.assert_not_called()

    def test_recreated_window_is_acquired_and_checked_again(self):
        self.desktop.matches.side_effect = [False, True]
        self.assertTrue(self.backend.restore_login_foreground(GAMES[0], self.control))
        self.desktop.activate.assert_called_once_with(GAMES[0], self.control)
        self.assertEqual(self.desktop.matches.call_args_list[-1].args, (43, (10, 10, 1930, 1090)))
        self.desktop.move_cursor_inside.assert_not_called()

    def test_missing_owned_window_never_activates_anything_else(self):
        self.desktop.windows.return_value = []
        with self.assertRaisesRegex(RuntimeError, '没有找到属于当前游戏'):
            self.backend.restore_login_foreground(GAMES[0], self.control)
        self.desktop.activate.assert_not_called()

    def test_other_games_are_not_eligible(self):
        with self.assertRaisesRegex(RuntimeError, '仅适用于鸣潮'):
            self.backend.restore_login_foreground(GAMES[1], self.control)
        self.desktop.windows.assert_not_called()

    def test_lost_foreground_after_activation_is_not_reported_as_restored(self):
        self.desktop.matches.return_value = False
        with self.assertRaisesRegex(RuntimeError, '未稳定保持前台'):
            self.backend.restore_login_foreground(GAMES[0], self.control)

    def test_stop_before_or_during_activation_propagates(self):
        self.control.stop.set()
        with self.assertRaises(Cancelled):
            self.backend.restore_login_foreground(GAMES[0], self.control)
        self.desktop.windows.assert_not_called()
        self.control.stop.clear()
        self.desktop.matches.return_value = False
        self.desktop.activate.side_effect = lambda *_: (self.control.stop.set() or (43, (0, 0, 1920, 1080)))
        with self.assertRaises(Cancelled):
            self.backend.restore_login_foreground(GAMES[0], self.control)


class LoginRecoveryRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'logs').mkdir()
        (self.root / 'tasklogs').mkdir()
        self.task = self.root / 'tasklogs/ok-script.log'
        self.task.touch()
        self.epoch = datetime(2026, 11, 7, 9, 40, 8)

    def append(self, message, seconds, *, stale=False):
        stamp = self.epoch + timedelta(seconds=seconds) - (timedelta(days=1) if stale else timedelta())
        with self.task.open('a', encoding='utf-8') as stream:
            level = 'ERROR' if message == FAIL else 'INFO'
            stream.write(stamp.strftime('%Y-%m-%d %H:%M:%S,000') + f' {level} TaskExecutor ' + message + '\n')

    def exercise(self, events, *, enabled=True, finish_after_restore=False, restore_error=None,
                 restore_action=None, stale=False, deadline=900, parent_deadline=None,
                 log_timeout=600, exit_at=None):
        clock, pending, calls = Clock(), list(events), []
        runner = TaskRunner(normalize_config({'okww_path': str(self.root), 'okww_log_dir': str(self.task.parent),
            'okww_run_mode': 2, 'ww_account_strategy': 'external', 'okww_expected_accounts': ['1234', '5678'],
            'process_start_wait': 0, 'enable_ai_assist': False, 'watchdog_interval': 5,
            'ww_login_focus_recovery': enabled, 'global_task_timeout': deadline, 'log_timeout': log_timeout}))
        runner.cfg, runner.control, runner.logger = runner.config, FastControl(clock=clock, deadline=parent_deadline), Mock()
        def poll():
            while pending and pending[0][0] <= clock.now:
                seconds, message = pending.pop(0)
                self.append(message, seconds, stale=stale)
            if finish_after_restore and calls and clock.now >= calls[0] + 5:
                self.append('DailyTask:info_set current task in main', clock.now)
                self.append('DailyTask:每日任务已完成', clock.now)
                return 0
            return 7 if exit_at is not None and clock.now >= exit_at else None
        def restore(spec, control):
            calls.append(clock.now)
            self.assertEqual(spec.key, 'ww')
            if restore_action:
                restore_action(control, clock)
            if restore_error:
                raise restore_error
            return True
        process = SimpleNamespace(launched_at=self.epoch.timestamp(), poll=poll)
        runner.backend = SimpleNamespace(launch=Mock(return_value=process), stop_process=Mock(),
                                         restore_login_foreground=Mock(side_effect=restore))
        with patch('gameauto.runner.time.monotonic', clock), \
                patch('gameauto.runner.time.time', lambda: self.epoch.timestamp() + clock.now):
            result = runner._attempt(GAMES[0], '当前账号', 1, 1)
        runner.backend.stop_process.assert_called_once()
        return result, clock.now, calls, runner

    def test_normal_short_login_needs_no_extra_foreground_handling(self):
        result, _, calls, _ = self.exercise([(0, WAIT), (5, 'DailyTask:info_set current task in main'),
                                             (10, 'DailyTask:每日任务已完成')])
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual(calls, [])

    def test_success_requires_explicit_engine_completion_after_restoration(self):
        result, seconds, calls, _ = self.exercise(REPEATED, finish_after_restore=True)
        self.assertEqual((result.status, result.progress, seconds, calls), (Status.SUCCESS, 1, 35, [30]))
        self.assertTrue(any('继续等待引擎确认登录' in warning for warning in result.warnings))

    def test_unresolved_login_remains_failure_after_two_checks(self):
        events = REPEATED + [(185, FAIL)]
        result, seconds, calls, _ = self.exercise(events)
        self.assertEqual((result.status, result.progress, seconds, calls), (Status.FAILED, 0, 185, [30, 90]))

    def test_focus_restore_failure_warns_and_does_not_override_native_failure(self):
        result, _, calls, _ = self.exercise(REPEATED + [(185, FAIL)],
                                            restore_error=RuntimeError('Windows 拒绝切换前台窗口'))
        self.assertEqual((result.status, result.progress, calls), (Status.FAILED, 0, [30, 90]))
        self.assertIn('Daily Task exception', result.error)
        self.assertTrue(any('无法恢复游戏前台' in warning for warning in result.warnings))

    def test_disabled_policy_has_no_side_effect(self):
        result, _, calls, _ = self.exercise(REPEATED, enabled=False)
        self.assertEqual((result.status, calls), (Status.TIMEOUT, []))

    def test_stale_or_preexisting_waits_never_trigger(self):
        self.append(WAIT, 0)
        result, seconds, calls, _ = self.exercise(REPEATED, stale=True)
        self.assertEqual((result.status, result.progress, seconds, calls), (Status.TIMEOUT, 0, 600, []))

    def test_same_batch_terminal_result_takes_precedence_over_focus_recovery(self):
        for final, expected in (('DailyTask:每日任务已完成', Status.SUCCESS),
                                (FAIL, Status.FAILED),
                                ('start_controller:<src.task.DailyTask.DailyTask object at 0x123> was cancelled while the game was starting', Status.FAILED)):
            with self.subTest(final=final):
                result, seconds, calls, _ = self.exercise([(0, WAIT), (30, WAIT), (30, final)])
                self.assertEqual((result.status, seconds, calls), (expected, 30, []))

    def test_process_exit_prevents_foreground_recovery(self):
        result, seconds, calls, _ = self.exercise([(0, WAIT), (30, WAIT)], exit_at=30)
        self.assertEqual((result.status, seconds, calls), (Status.FAILED, 30, []))

    def test_inactivity_timeout_is_not_extended_by_restoration(self):
        result, seconds, calls, _ = self.exercise([(0, WAIT), (30, WAIT)], log_timeout=60)
        self.assertEqual((result.status, seconds, calls), (Status.TIMEOUT, 90, [30]))

    def test_attempt_and_parent_deadlines_are_preserved(self):
        for kwargs in ({'deadline': 90}, {'parent_deadline': 90}):
            with self.subTest(kwargs=kwargs):
                result, seconds, calls, _ = self.exercise(REPEATED, **kwargs)
                self.assertEqual((result.status, seconds, calls), (Status.TIMEOUT, 90, [30]))

    def test_user_stop_during_restore_is_not_swallowed(self):
        def stop(control, clock):
            control.stop.set()
            control.check()
        result, seconds, calls, _ = self.exercise(REPEATED, restore_action=stop)
        self.assertEqual((result.status, seconds, calls), (Status.CANCELLED, 30, [30]))

    def test_deadline_during_restore_is_not_swallowed(self):
        def expire(control, clock):
            clock.now = control.deadline
            control.check()
        result, seconds, calls, _ = self.exercise(REPEATED, restore_action=expire, deadline=45)
        self.assertEqual((result.status, seconds, calls), (Status.TIMEOUT, 45, [30]))

    def test_policy_default_and_validation(self):
        self.assertTrue(normalize_config({})['ww_login_focus_recovery'])
        for bad in (1, 'true', None):
            self.assertTrue(validate_config({'ww_login_focus_recovery': bad}, check_runtime=False))
