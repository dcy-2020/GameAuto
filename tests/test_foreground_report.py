import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Cancelled, Control
from gameauto.logs import LogParser
from gameauto.models import RunResult, Status, TaskResult, TimelineEvent
from gameauto.notifications import format_report
from gameauto.runner import TaskRunner
from gameauto.windows import Desktop


class ForegroundTests(unittest.TestCase):
    def setUp(self):
        self.user = Mock()
        self.kernel = Mock()
        self.kernel.GetCurrentThreadId.return_value = 100
        self.user.GetWindowThreadProcessId.side_effect = lambda hwnd, _: 200 if hwnd == 123 else 300
        self.user.AttachThreadInput.return_value = True
        self.user.GetForegroundWindow.return_value = 456
        self.user.GetAsyncKeyState.return_value = 0
        patcher = patch('gameauto.windows.ctypes.windll', SimpleNamespace(user32=self.user, kernel32=self.kernel))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.desktop = Desktop.__new__(Desktop)
        self.desktop.config = {'window_activate_wait': 0}
        self.desktop.windows = Mock(return_value=[123])
        self.desktop.bounds = Mock(return_value=(0, 0, 100, 100))

    def test_already_foreground_avoids_keyboard_or_thread_operations(self):
        self.user.GetForegroundWindow.return_value = 123
        self.assertEqual(self.desktop.activate(GAMES[0])[0], 123)
        self.user.AttachThreadInput.assert_not_called()
        self.user.keybd_event.assert_not_called()

    def test_foreground_attachment_is_always_released_on_exception(self):
        self.user.SetFocus.side_effect = OSError('fixture failure')
        with self.assertRaises(OSError):
            self.desktop._attach_and_activate(123)
        calls = [call.args for call in self.user.AttachThreadInput.call_args_list]
        for thread in (200, 300):
            self.assertIn((100, thread, True), calls)
            self.assertIn((100, thread, False), calls)

    def test_unlock_fallback_pairs_alt_and_still_requires_foreground(self):
        self.desktop._wait_foreground = Mock(side_effect=[False, False, True])
        self.desktop._attach_and_activate = Mock()
        self.assertEqual(self.desktop.activate(GAMES[0])[0], 123)
        self.assertEqual([call.args for call in self.user.keybd_event.call_args_list], [(0x12, 0, 0, 0), (0x12, 0, 2, 0)])
        self.assertEqual(self.desktop._attach_and_activate.call_count, 2)

    def test_all_activation_attempts_refused_never_returns_click_target(self):
        self.desktop._wait_foreground = Mock(return_value=False)
        self.desktop._attach_and_activate = Mock()
        with self.assertRaisesRegex(RuntimeError, 'Windows 拒绝'):
            self.desktop.activate(GAMES[0])
        self.desktop.bounds.assert_not_called()

    def test_cancellation_prevents_activation_or_keyboard_input(self):
        control = Control()
        control.stop.set()
        with self.assertRaises(Cancelled):
            self.desktop.activate(GAMES[0], control)
        self.user.SetForegroundWindow.assert_not_called()
        self.user.keybd_event.assert_not_called()

    def test_existing_user_alt_key_is_not_released(self):
        self.user.GetAsyncKeyState.return_value = 0x8000
        self.desktop._wait_foreground = Mock(side_effect=[False, False, True])
        self.desktop._attach_and_activate = Mock()
        self.desktop.activate(GAMES[0])
        self.user.keybd_event.assert_not_called()


class ReportAndRetryTests(unittest.TestCase):
    def test_completed_first_account_survives_logout_identification_failure(self):
        result = RunResult(Status.FAILED, expected_accounts=['1234', '5678', '9012'], tasks=[
            TaskResult('ww', Status.SUCCESS, account='当前账号', progress=1),
            TaskResult('ww', Status.FAILED, phase='account_switch', error='Windows 拒绝切换前台窗口', total=0, attempt=0),
        ])
        report = format_report(result)
        self.assertIn('**多账号进度**: 1/3', report)
        self.assertIn('账号身份尚未识别', report)
        self.assertIn('账号切换失败', report)
        self.assertIn('部分完成', report)
        self.assertNotIn('进度 0/0', report)

    def test_nested_domain_subtask_does_not_replace_routine_node(self):
        parser = LogParser('nte')
        parser.feed(['DailyRoutineTask:开始任务: 异象界域', 'AnomalyTask:开始任务: 经验与甲硬币',
                     'DailyRoutineTask:任务完成: 异象界域',
                     "DailyRoutineTask:info_set success ['异象界域']",
                     "DailyRoutineTask:info_set skipped ['异象追猎']",
                     'Successfully Executed Task, Exiting Game and App!'])
        self.assertEqual((parser.result.progress, parser.result.total), (1, 1))
        self.assertEqual(parser.result.status, Status.SUCCESS)
        self.assertNotIn('经验与甲硬币', parser.result.subtask_status)
        self.assertEqual(parser.result.timeline[0].status, 'success')

    def test_zero_exit_preserves_specific_subtask_failure(self):
        parser = LogParser('nte')
        parser.feed(['开始任务: 喷泉签到', '任务失败: 喷泉签到',
                     'Successfully Executed Task, Exiting Game and App!'])
        parser.process_exited(0)
        self.assertEqual(parser.result.status, Status.FAILED)
        self.assertIn('子任务失败:', parser.result.error)

    def test_repeated_claim_failure_does_not_erase_confirmed_completion(self):
        first = TaskResult('nte', Status.FAILED, error='子任务失败: 喷泉签到',
            subtask_status={'日常领取': 'success', '喷泉签到': 'failed'},
            subtask_failures={'喷泉签到': '路线检查超时'},
            timeline=[TimelineEvent('日常领取', 1, 2, 'success'), TimelineEvent('喷泉签到', 2, 3, 'failed')])
        second = TaskResult('nte', Status.FAILED, error='子任务失败: 日常领取、喷泉签到',
            subtask_status={'日常领取': 'failed', '喷泉签到': 'failed'},
            subtask_failures={'日常领取': '奖励已不存在', '喷泉签到': '路线检查超时'},
            timeline=[TimelineEvent('日常领取', 3, 4, 'failed'), TimelineEvent('喷泉签到', 4, 5, 'failed')])
        runner = TaskRunner(normalize_config({'retry_wait': 0}))
        runner.cfg, runner.control, runner.logger = runner.config, Control(), Mock()
        runner._attempt = Mock(side_effect=[first, second])
        result = runner._retry(GAMES[2], '', 1)
        self.assertEqual((result.progress, result.total), (1, 2))
        self.assertNotIn('日常领取', result.subtask_failures)
        self.assertEqual(result.timeline[0].status, 'success')
        self.assertEqual(result.subtask_attempts['日常领取'], 1)
        self.assertEqual(result.status, Status.FAILED)

    def test_mixed_attempt_completions_can_finish_all_daily_nodes(self):
        first = TaskResult('nte', Status.FAILED, error='子任务失败: 喷泉签到',
            subtask_status={'日常领取': 'success', '喷泉签到': 'failed'}, subtask_failures={'喷泉签到': 'timeout'})
        second = TaskResult('nte', Status.FAILED, error='子任务失败: 日常领取',
            subtask_status={'日常领取': 'failed', '喷泉签到': 'success'}, subtask_failures={'日常领取': 'already claimed'})
        runner = TaskRunner(normalize_config({'retry_wait': 0}))
        runner.cfg, runner.control, runner.logger = runner.config, Control(), Mock()
        runner._attempt = Mock(side_effect=[first, second])
        result = runner._retry(GAMES[2], '', 1)
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual((result.progress, result.total), (2, 2))

    def test_completed_nodes_do_not_conceal_runtime_crash(self):
        result = TaskResult('nte', Status.FAILED, error='子进程异常退出，退出码 7', subtask_status={'日常领取': 'success'})
        runner = TaskRunner(normalize_config({'nte_max_retries': 1}))
        runner.cfg, runner.control, runner.logger = runner.config, Control(), Mock()
        runner._attempt = Mock(return_value=result)
        self.assertEqual(runner._retry(GAMES[2], '', 1).status, Status.FAILED)

    def test_report_restores_icons_times_spacing_and_chinese_states(self):
        result = RunResult(Status.SUCCESS, started='2026-10-13T21:38:21+08:00', tasks=[
            TaskResult('nte', Status.SUCCESS, timeline=[TimelineEvent('日常领取', 1, 2, 'success')]),
        ])
        text = format_report(result)
        self.assertIn('# 🎮', text)
        self.assertIn('✅', text)
        self.assertIn('\n\n---\n\n', text)
        self.assertNotIn('[success]', text)
        self.assertIn('`[', text)
