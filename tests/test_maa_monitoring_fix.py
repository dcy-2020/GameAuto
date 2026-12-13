import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Control
from gameauto.logs import LogParser, LogTail
from gameauto.maa import MaaEvidenceTail, task_event
from gameauto.models import RunResult, Status
from gameauto.notifications import format_report
from gameauto.reporting import ReportLogger
from gameauto.runner import TaskRunner
from test_maa_evidence import event


class Clock:
    now = 0

    def __call__(self):
        return self.now


class FastControl(Control):
    def wait(self, seconds):
        self.check()
        self.clock.now += max(0, seconds)
        self.check()

    def child(self, seconds):
        end = self.clock() + seconds
        return FastControl(self.stop, min(end, self.deadline) if self.deadline is not None else end, self.clock)


class MonitoringFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def exercise(self, *, foreign=False, deadline=1800, fail_first=False, fatal_start=False, exit_code=0,
                 idle_timeout=600, finish_at=900, game='ef'):
        framework, session = self.root / 'maafw.log', self.root / '2026-10-23.log'
        framework.write_text('', encoding='utf-8')
        session.write_text('', encoding='utf-8')
        clock = Clock()
        process = SimpleNamespace(popen=SimpleNamespace(pid=42), members={})
        polls = []

        def append(path, text):
            with path.open('a', encoding='utf-8') as stream:
                stream.write(text + '\n')

        def poll():
            polls.append(clock.now)
            pid = 99 if foreign else 42
            append(framework, f'[2026-10-18 00:00:01.000][INF][Px{pid}][msg=Node.Action.Succeeded] [details={{"task_id":1}}]')
            if fail_first and len(polls) == 1:
                append(framework, event('Failed', 'VisitFriendsMain', 1))
                append(framework, event('Starting', 'DailyRewardStart', 2))
            if clock.now >= (10 if fail_first else finish_at):
                append(framework, event('Succeeded', 'DailyRewardStart', 2 if fail_first else 1))
                append(session, 'kind: tasks-completed')
                return exit_code
            return None

        process.poll = poll

        def launch(spec, control):
            if fatal_start:
                append(session, '2026-10-23 11:00:00 WARN [Task] 任务启动失败: 检测到电脑处于锁屏状态')
            elif fail_first:
                append(session, '任务[0]: entry=VisitFriendsMain\n任务[1]: entry=DailyRewardStart\n开始执行任务, 数量: 2')
                append(framework, event('Starting', 'VisitFriendsMain', 1))
            else:
                append(session, '任务[0]: entry=DailyRewardStart\n开始执行任务, 数量: 1')
                append(framework, event('Starting'))
            return process

        runner = TaskRunner.__new__(TaskRunner)
        runner.cfg = normalize_config({'maaend_log_dir': str(self.root), 'enable_ai_assist': False,
                                       'process_start_wait': 0, 'watchdog_interval': 5,
                                       'log_timeout': 600, 'global_task_timeout': deadline})
        if idle_timeout is not None:
            runner.cfg['maaend_log_timeout'] = idle_timeout
        runner.control, runner.logger, runner._progress = FastControl(clock=clock), Mock(), Mock()
        runner.simulate = False
        runner.backend = SimpleNamespace(launch=launch, stop_process=Mock())
        with patch('gameauto.runner.time.monotonic', clock):
            result = runner._attempt(next(spec for spec in GAMES if spec.key == game), '', 1, 1)
        return result, clock.now, polls, runner

    def test_default_maa_timeout_allows_15_minutes_without_activity(self):
        result, seconds, _, runner = self.exercise(foreign=True, idle_timeout=None, deadline=3600)
        self.assertEqual(runner.cfg['maaend_log_timeout'], 1800)
        self.assertEqual((result.status, result.progress, seconds), (Status.SUCCESS, 1, 900))

    def test_default_maa_timeout_stops_after_30_minutes_without_activity(self):
        result, seconds, _, _ = self.exercise(foreign=True, idle_timeout=None, deadline=3600, finish_at=2400)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 1800))

    def test_default_maa_timeout_still_obeys_shorter_attempt_deadline(self):
        result, seconds, _, _ = self.exercise(foreign=True, idle_timeout=None, deadline=720)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 720))

    def test_other_games_keep_the_shared_ten_minute_timeout(self):
        for game in ('ww', 'nte'):
            with self.subTest(game=game):
                result, seconds, _, _ = self.exercise(foreign=True, idle_timeout=None, deadline=3600, game=game)
                self.assertEqual((result.status, seconds), (Status.TIMEOUT, 600))

    def test_15_minute_task_with_owned_node_activity_finishes_without_increasing_timeout(self):
        result, seconds, _, _ = self.exercise()
        self.assertEqual((result.status, result.progress, seconds), (Status.SUCCESS, 1, 900))

    def test_foreign_activity_cannot_keep_a_stalled_task_alive(self):
        result, seconds, _, _ = self.exercise(foreign=True)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 600))
        self.assertEqual(result.timeline[0].status, 'timeout')

    def test_total_task_deadline_still_applies_to_active_task(self):
        result, seconds, _, _ = self.exercise(deadline=300)
        self.assertEqual((result.status, seconds), (Status.TIMEOUT, 300))

    def test_node_failure_keeps_queue_running_and_does_not_fail_the_next_node(self):
        result, seconds, _, _ = self.exercise(fail_first=True)
        self.assertEqual((result.status, result.progress, seconds), (Status.FAILED, 1, 10))
        self.assertEqual([e.status for e in result.timeline], ['failed', 'success'])

    def test_lock_screen_is_terminal_without_ten_minute_wait(self):
        result, seconds, _, _ = self.exercise(fatal_start=True)
        self.assertEqual((result.status, seconds), (Status.FAILED, 0))
        self.assertIn('锁屏', result.error)

    def test_nonzero_exit_after_task_proof_is_not_success(self):
        result, _, _, _ = self.exercise(exit_code=7)
        self.assertEqual(result.status, Status.FAILED)

    def test_update_check_error_does_not_block_later_task_success(self):
        parser = LogParser('ef')
        parser.feed(['ERROR [App] 获取 GitHub Release 失败', 'INFO [App] 尝试直接下载链接',
                     '任务[0]: entry=DailyRewardStart', '开始执行任务, 数量: 1',
                     event('Starting'), event('Succeeded'), 'kind: tasks-completed'])
        self.assertEqual(parser.result.status, Status.SUCCESS)
        self.assertTrue(parser.result.warnings)

    def test_running_next_node_is_not_marked_failed_by_the_previous_failure(self):
        parser = LogParser('ef')
        parser.feed(['任务[0]: entry=VisitFriendsMain', '任务[1]: entry=DailyRewardStart', '开始执行任务, 数量: 2',
                     event('Starting', 'VisitFriendsMain', 1), event('Failed', 'VisitFriendsMain', 1),
                     event('Starting', 'DailyRewardStart', 2)])
        self.assertFalse(parser.terminal)
        self.assertEqual(parser.result.timeline[-1].status, 'running')
        parser.fail('用户停止', event_status='cancelled')
        self.assertEqual(parser.result.timeline[-1].status, 'cancelled')
        self.assertEqual(parser.result.timeline[0].status, 'failed')

    def test_copy_truncate_that_grows_retains_start_and_end(self):
        path = self.root / 'maafw.log'
        path.write_text('old\n', encoding='utf-8')
        tail = MaaEvidenceTail(LogTail(lambda: []), self.root)
        tail.set_process(SimpleNamespace(popen=SimpleNamespace(pid=42), members={}))
        tail.arm()
        path.write_text(event('Starting') + '\n' + event('Succeeded') + '\n', encoding='utf-8')
        self.assertEqual([task_event(line)['state'] for line in tail.read()], ['Starting', 'Succeeded'])

    def test_current_process_does_not_accept_its_old_timestamped_events(self):
        path = self.root / 'maafw.log'
        path.touch()
        tail = MaaEvidenceTail(LogTail(lambda: []), self.root)
        from datetime import datetime
        tail.set_process(SimpleNamespace(popen=SimpleNamespace(pid=42), members={}, launched_at=datetime(2026, 10, 23).timestamp()))
        tail.arm()
        path.write_text(event('Starting') + '\n' + event('Succeeded') + '\n', encoding='utf-8')
        self.assertEqual(tail.read(), [])
        self.assertFalse(tail.changed)

    def test_attempt_diagnostics_survive_the_next_framework_log_clear(self):
        result, _, _, runner = self.exercise()
        snapshot = runner.logger.archive_attempt.call_args.kwargs['diagnostics']
        self.assertIn('Node.Action.Succeeded', snapshot['framework_log'])
        cfg = normalize_config({'report_log_path': str(self.root / 'reports'), 'maaend_log_dir': str(self.root)})
        logger = ReportLogger(cfg)
        self.addCleanup(logger.close)
        logger.archive_attempt(GAMES[1], result, evidence=[], diagnostics=snapshot)
        (self.root / 'maafw.log').write_text('new run', encoding='utf-8')
        target = logger.directory / 'attempts/ef-r1-a1-default'
        self.assertIn('Node.Action.Succeeded', (target / 'maa-framework-tail.log').read_text(encoding='utf-8'))
        self.assertIn('cursors', json.loads((target / 'maa-reader-state.json').read_text(encoding='utf-8')))
        self.assertEqual(json.loads((target / 'attempt-result.json').read_text(encoding='utf-8'))['status'], 'success')

    def test_diagnostic_buffer_is_bounded(self):
        tail = MaaEvidenceTail(LogTail(lambda: []), self.root)
        for _ in range(600):
            tail.remember_diagnostic(b'x' * 8192)
        self.assertLessEqual(tail.diagnostic_bytes, 4 * 1024 * 1024)
        self.assertGreater(tail.snapshot()['metadata']['dropped_bytes'], 0)

    def merged(self, first, second):
        history = []
        TaskRunner._merge_maa_attempts(history, first)
        TaskRunner._merge_maa_attempts(history, second)
        return second

    def results(self):
        from gameauto.models import TaskResult, TimelineEvent
        first = TaskResult('ef', Status.TIMEOUT, attempt=1, progress=1, total=2,
                           task_plan=['A', 'B'], subtask_plan_confirmed=True,
                           subtask_status={'A': 'success', 'B': 'timeout'}, timeline=[TimelineEvent('A', 1, 2, 'success')])
        second = TaskResult('ef', Status.FAILED, attempt=2, total=2, task_plan=['A', 'B'], subtask_plan_confirmed=True,
                            error='MaaEnd 子任务失败: A', subtask_status={'A': 'failed', 'B': 'pending'}, subtask_failures={'A': 'failed'})
        return first, second

    def test_retry_preserves_previous_proof_and_displays_each_attempt(self):
        first, second = self.results()
        result = self.merged(first, second)
        self.assertEqual((result.status, result.progress, result.total), (Status.FAILED, 1, 2))
        self.assertEqual([item['progress'] for item in result.attempt_results], [1, 0])
        report = format_report(RunResult(Status.FAILED, tasks=[result]))
        self.assertIn('逐次尝试', report)
        self.assertIn('进度 1/2', report)
        self.assertIn('进度 0/2', report)

    def test_changed_plan_is_not_merged(self):
        first, second = self.results()
        second.task_plan = ['A:different-options', 'B']
        self.assertEqual(self.merged(first, second).progress, 0)

    def test_union_of_completed_nodes_does_not_hide_latest_failure(self):
        first, second = self.results()
        second.subtask_status['B'] = 'success'
        result = self.merged(first, second)
        self.assertEqual(result.progress, 2)
        self.assertEqual(result.status, Status.FAILED)

    def test_failed_start_keeps_prior_progress_without_claiming_current_success(self):
        first, second = self.results()
        second.task_plan, second.subtask_status, second.subtask_plan_confirmed = [], {}, False
        result = self.merged(first, second)
        self.assertEqual((result.status, result.progress), (Status.FAILED, 1))
