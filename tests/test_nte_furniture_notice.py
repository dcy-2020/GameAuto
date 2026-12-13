import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from gameauto.adapters import GAMES
from gameauto.completion import NTECompletion
from gameauto.config import normalize_config
from gameauto.control import Control
from gameauto.logs import LogParser
from gameauto.models import RunResult, Status
from gameauto.notifications import format_report
from gameauto.runner import TaskRunner


class FurnitureNoticeTests(unittest.TestCase):
    def lines(self, reason='异象家具奖励未能全部领取成功', other_failure=False):
        lines = ['开始任务: 日常领取', '任务完成: 日常领取', '开始任务: 异象家具',
                 'ERROR TaskExecutor FurnitureTask:' + reason, '任务失败: 异象家具',
                 'INFO TaskExecutor DailyRoutineTask:info_set success [\'日常领取\']',
                 'INFO TaskExecutor DailyRoutineTask:info_set failed [\'异象家具\']',
                 'INFO TaskExecutor DailyRoutineTask:info_set skipped []']
        if other_failure:
            lines += ['开始任务: 喷泉签到', 'ERROR TaskExecutor FountainTask:路线失败', '任务失败: 喷泉签到']
        return lines + ['Successfully Executed Task, Exiting Game and App!']

    def parse(self, lines=None, enabled=True):
        parser = LogParser('nte', nte_furniture_not_fully_unlocked=enabled)
        parser.feed(self.lines() if lines is None else lines)
        return parser

    def trace(self):
        return ['2026-12-13 16:45:48,928 ERROR TaskExecutor FurnitureTask:领取异象家具失败: '
                'Labels.anomaly_mammon Traceback (most recent call last):',
                '  File "FurnitureTask.py", line 50, in claim_anomaly_furniture',
                '    raise WaitFailedException()', 'ok.task.exceptions.WaitFailedException',
                'INFO TaskExecutor FurnitureTask:异象家具 Labels.anomaly_mammon 领取失败']

    def test_caught_wait_across_polls_needs_both_markers(self):
        parser = self.parse(self.lines()[:3])
        for line in self.trace() + self.lines()[3:-1]:
            parser.feed([line])
            self.assertFalse(parser.terminal)
        self.assertEqual(parser.result.subtask_status['异象家具'], 'skipped')
        parser.feed(self.lines()[-1:])
        self.assertEqual(parser.result.status, Status.SUCCESS)
        self.assertEqual(parser.result.timeline[-1].status, 'skipped')

    def test_trace_exemption_is_narrow(self):
        lines, trace = self.lines(), self.trace()
        for seq in (trace[:3] + ['ValueError: invalid'], trace[:2], trace + ['Unhandled exception'],
                    trace + ['ERROR TaskExecutor Device:连接异常'], trace + ['开始任务: 日常领取'],
                    [trace[0].replace('FurnitureTask:', 'OtherTask:')]):
            with self.subTest(seq=seq):
                self.assertEqual(self.parse(lines[:3] + seq + lines[3:]).result.status, Status.FAILED)
        for suffix in (lines[4:], lines[3:4] + lines[5:], lines[3:-1], [lines[-1]]):
            parser = self.parse(lines[:3] + trace + suffix)
            self.assertEqual(parser.process_exited(0).status, Status.FAILED)
        parser = self.parse(lines[:3] + trace + lines[3:], enabled=False)
        self.assertEqual(parser.result.status, Status.FAILED)
        result = self.parse(lines[:3] + trace + self.lines(other_failure=True)[3:]).result
        self.assertEqual(result.status, Status.FAILED)
        self.assertEqual(list(result.subtask_failures), ['喷泉签到'])

    def test_known_locked_reward_failure_is_a_notice_and_not_completion(self):
        result = self.parse().result
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual((result.progress, result.total), (1, 1))
        self.assertEqual(result.subtask_status['异象家具'], 'skipped')
        self.assertEqual(result.subtask_failures, {})
        event = next(e for e in result.timeline if e.name == '异象家具')
        self.assertEqual(event.status, 'skipped')
        self.assertTrue(any('未完全解锁' in warning for warning in result.warnings))

    def test_default_policy_keeps_the_failure(self):
        result = self.parse(enabled=False).result
        self.assertEqual(result.status, Status.FAILED)
        self.assertIn('异象家具', result.subtask_failures)

    def test_unknown_furniture_error_remains_a_failure(self):
        result = self.parse(self.lines(reason='截图设备异常')).result
        self.assertEqual(result.status, Status.FAILED)
        self.assertIn('异象家具', result.subtask_failures)

    def test_other_task_failure_is_never_hidden(self):
        result = self.parse(self.lines(other_failure=True)).result
        self.assertEqual(result.status, Status.FAILED)
        self.assertEqual(set(result.subtask_failures), {'喷泉签到'})

    def test_summary_failure_without_known_reward_reason_remains_failure(self):
        result = self.parse(['开始任务: 异象家具',
                             'INFO TaskExecutor DailyRoutineTask:info_set failed [\'异象家具\']',
                             'Successfully Executed Task, Exiting Game and App!']).result
        self.assertEqual(result.status, Status.FAILED)

    def test_missing_engine_completion_marker_is_still_failure(self):
        parser = self.parse(self.lines()[:-1])
        self.assertEqual(parser.process_exited(0).status, Status.FAILED)

    def test_abnormal_engine_exit_is_still_failure(self):
        parser = self.parse()
        self.assertEqual(parser.process_exited(15).status, Status.FAILED)

    def test_only_locked_furniture_does_not_invent_a_successful_task(self):
        parser = self.parse(['开始任务: 异象家具',
                             'ERROR TaskExecutor FurnitureTask:异象家具奖励未能全部领取成功',
                             '任务失败: 异象家具', 'Successfully Executed Task, Exiting Game and App!'])
        self.assertEqual((parser.result.progress, parser.result.total), (0, 0))

    def test_later_explicit_completion_overrides_the_optional_failure(self):
        lines = self.lines()[:-1] + ['开始任务: 异象家具', '任务完成: 异象家具',
                                   'INFO TaskExecutor DailyRoutineTask:info_set success [\'日常领取\', \'异象家具\']',
                                   'Successfully Executed Task, Exiting Game and App!']
        result = self.parse(lines).result
        self.assertEqual(result.subtask_status['异象家具'], 'success')
        self.assertEqual((result.progress, result.total), (2, 2))

    def test_later_unknown_failure_cannot_reuse_the_old_exemption(self):
        lines = self.lines()[:-1] + ['开始任务: 异象家具', 'ERROR TaskExecutor FurnitureTask:设备失联',
                                   '任务失败: 异象家具', 'Successfully Executed Task, Exiting Game and App!']
        self.assertEqual(self.parse(lines).result.status, Status.FAILED)

    def test_report_labels_the_furniture_as_a_notice(self):
        text = format_report(RunResult(Status.SUCCESS, tasks=[self.parse().result]))
        line = next(line for line in text.splitlines() if '**异象家具**' in line)
        self.assertIn('⚠️', line)
        self.assertIn('未完全解锁，仅提示', line)
        self.assertNotIn('执行异常', line)
        self.assertNotIn('需要检查的任务', text)

    def test_day_record_excludes_furniture_and_expires_when_policy_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = normalize_config({'report_log_path': tmp, 'nte_furniture_not_fully_unlocked': True})
            journal = NTECompletion(cfg)
            self.assertTrue(journal.record(self.parse().result))
            self.assertEqual(journal.read()['completed'], ['日常领取'])
            cfg['nte_furniture_not_fully_unlocked'] = False
            self.assertIsNone(journal.read())

    def test_runner_passes_policy_and_does_not_retry_for_known_locked_reward(self):
        cfg = normalize_config({'nte_furniture_not_fully_unlocked': True,
                                'process_start_wait': 0, 'retry_wait': 0})
        runner = TaskRunner(cfg, simulate=True)
        runner.cfg, runner.control, runner.logger = runner.config, Control(), Mock()
        process = SimpleNamespace(poll=lambda: 0, lines=self.lines)
        runner.backend = SimpleNamespace(launch=Mock(return_value=process), stop_process=Mock())
        result = runner._retry(GAMES[2], '', 1)
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual(result.attempt, 1)
        runner.backend.launch.assert_called_once()


if __name__ == '__main__':
    unittest.main()
