"""Offline MXU history and secondary log tests. Never start any programs."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.logs import LogParser, LogTail
from gameauto.maa import MaaEvidenceTail
from gameauto.models import Status
from gameauto.notifications import format_report
from gameauto.runner import TaskRunner
from test_maa_evidence import event
from test_maa_monitoring_fix import Clock, FastControl

EF = GAMES[1]
STAMP = datetime.fromisoformat('2026-10-18 17:00:00').astimezone()
SESSION = [
    '2026-10-18 17:00:00 INFO  [MAA] 启动任务, 实例: abc , 任务数: 2 , cwd: Test',
    '2026-10-18 17:00:00 INFO  [Task] 实例 全套日常: 开始执行任务, 数量: 2',
    '2026-10-18 17:00:00 DEBUG [MAA] 任务[1]: entry=ProtocolSpaceSchedule',
    '2026-10-18 17:00:00 DEBUG [MAA] 任务[0]: entry=VisitFriendsMain',
    '2026-10-18 17:00:10 DEBUG [App] kind: tasks-completed',
]
EVENTS = [
    event('Starting', 'VisitFriendsMain', 1),
    event('Succeeded', 'VisitFriendsMain', 1, second=3),
    event('Starting', 'ProtocolSpaceSchedule', 2, second=4),
]
END = event('Succeeded', 'ProtocolSpaceSchedule', 2, second=9)


def iso(seconds):
    return (STAMP + timedelta(seconds=seconds)).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def history():
    return dict(startedAt=iso(0), endedAt=iso(10), result='succeeded',
                tasks=[dict(maaTaskId=1, name='🤝拜访好友', status='succeeded'),
                       dict(maaTaskId=2, name='⚔️协议空间', status='succeeded')],
                logs=[dict(timestamp=iso(1), taskId=1, message='任务开始: 🤝拜访好友'),
                      dict(timestamp=iso(3), taskId=1, message='任务完成: 🤝拜访好友'),
                      dict(timestamp=iso(4), taskId=2, message='任务开始: ⚔️协议空间'),
                      dict(timestamp=iso(9), taskId=2, message='任务完成: ⚔️协议空间')])


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'history/abc.json'
        self.path.parent.mkdir()
        self.debug = self.root / 'debug'
        self.debug.mkdir()

    def match(self, runs, events=EVENTS, session=SESSION, instance='全套日常'):
        self.path.write_text(json.dumps(runs), encoding='utf8')
        parser = LogParser('ef')
        parser.feed(session[:-1] + events + session[-1:])
        parser.reconcile_maa(self.root, instance, STAMP.timestamp() - 1)
        return parser.process_exited(0)

    def test_fill_only_missing_end_ignore_launcher_and_prior_attempt(self):
        prev = dict(history(), startedAt=iso(-500), endedAt=iso(-20))
        result = self.match([prev, history()], [event('Starting', 'GameLauncherMain', 1, uuid='other')] + EVENTS)
        self.assertEqual((result.status, result.progress), (Status.SUCCESS, 2))
        self.assertEqual(result.timeline[-1].ended, STAMP.timestamp() + 9)
        self.assertIn('协议空间已完成', result.warnings[-1])

    def test_fail_closed_on_ambiguous_old_incomplete_or_unrelated_history(self):
        cases = [[], [history(), history()], [dict(history(), startedAt=iso(-2))],
                 [dict(history(), endedAt=iso(22))], [dict(history(), tasks=[])],
                 [dict(history(), logs=history()['logs'][:-1])], [dict(history(), result='failed')],
                 [dict(history(), tasks=list(reversed(history()['tasks'])))], [dict(history(), logs=[{}])],
                 [None], [dict(history(), startedAt='yesterday')]]
        for key, value in [('maaTaskId', 3), ('name', '别的任务'), ('status', 'failed')]:
            other = history()
            other['tasks'][-1][key] = value
            cases.append([other])
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(self.match(case).status, Status.FAILED)
        for kwargs in (dict(instance='快速日常'), dict(events=EVENTS[:-1]),
                       dict(events=EVENTS + [event('Starting', 'ProtocolSpaceSchedule', 2, uuid='other')]),
                       dict(session=SESSION[:-1]), dict(session=SESSION[:1] + SESSION),
                       dict(session=[SESSION[0].replace('abc', '../abc')] + SESSION[1:]),
                       dict(events=EVENTS + ['kind: task-failed'])):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.match([history()], **kwargs).status, Status.FAILED)

    def test_history_can_fail_but_cannot_erase_failure(self):
        failed = history()
        failed['result'] = failed['tasks'][1]['status'] = 'failed'
        failed['logs'][-1]['message'] = '任务失败: ⚔️协议空间'
        result = self.match([failed])
        self.assertEqual(result.status, Status.FAILED)
        self.assertIn('协议空间', result.subtask_failures)
        result = self.match([history()], EVENTS + [END.replace('Succeeded', 'Failed')])
        self.assertEqual(result.status, Status.FAILED)
        self.assertIn('协议空间', result.subtask_failures)

    def test_earlier_start_drained_later_and_failure_in_final_chunk_wins(self):
        parser = LogParser('ef')
        parser.feed(SESSION + EVENTS[:-1] + [END], more=True)
        parser.feed(EVENTS[-1:], more=True)
        self.assertFalse(parser.terminal)
        parser.feed([END.replace('Succeeded', 'Failed')])
        self.assertEqual(parser.result.status, Status.FAILED)
        parser = LogParser('ef')
        parser.feed(SESSION + EVENTS[:-1] + [END], more=True)
        parser.feed(EVENTS[-1:])
        self.assertEqual(parser.result.status, Status.SUCCESS)

    def test_delivery_failure_is_optional_only_with_explicit_evidence(self):
        plan = [line.replace('VisitFriendsMain', 'DeliveryJobsMain') for line in SESSION]
        events = [line.replace('VisitFriendsMain', 'DeliveryJobsMain') for line in EVENTS]
        events[1] = events[1].replace('Succeeded', 'Failed')
        for extra, enabled, code, expected in (
                ([END], True, 0, Status.SUCCESS), ([END], False, 0, Status.FAILED),
                ([END], True, 15, Status.FAILED), ([], True, 0, Status.FAILED),
                ([END, 'kind: task-failed'], True, 0, Status.FAILED),
                ([END.replace('Succeeded', 'Failed')], True, 0, Status.FAILED)):
            parser = LogParser('ef', ef_delivery_failure_notice=enabled)
            parser.feed(plan[:-1] + events)
            self.assertFalse(parser.terminal)
            parser.feed(extra + plan[-1:])
            result = parser.process_exited(code)
            self.assertEqual(result.status, expected)
            if expected == Status.SUCCESS:
                self.assertEqual((result.progress, result.total), (1, 1))
                self.assertEqual(result.subtask_status['转交委托'], 'skipped')
                self.assertEqual(result.timeline[0].status, 'skipped')
                TaskRunner._merge_maa_attempts([], result)
                self.assertEqual((result.progress, result.total), (1, 1))
        parser = LogParser('ef', ef_delivery_failure_notice=True)
        parser.feed(plan + events[1:] + [END])
        self.assertEqual(parser.process_exited(0).status, Status.FAILED)

    def test_millisecond_order_and_same_batch_conflict(self):
        for lines in (EVENTS + [END, END.replace('Succeeded', 'Failed')],
                      EVENTS[:-1] + [EVENTS[-1].replace('.000', '.951'), END.replace('09.000', '04.950')]):
            parser = LogParser('ef')
            parser.feed(SESSION + lines)
            self.assertEqual(parser.process_exited(0).status, Status.FAILED)

    def test_agent_rotation_filters_old_foreign_and_node_noise(self):
        agent = self.debug / 'cpp-algo/debug/maafw.log'
        agent.parent.mkdir(parents=True)
        agent.write_text(END + '\n', encoding='utf8')
        tail = MaaEvidenceTail(LogTail(lambda: []), self.debug, byte_budget=127)
        tail.arm()
        tail.set_process(SimpleNamespace(popen=SimpleNamespace(pid=42), members={},
                                         launched_at=STAMP.timestamp()))
        with agent.open('a', encoding='utf8') as stream:
            stream.write(END.replace('Px42', 'Px99') + '\n')
            stream.write(END.replace('Tasker.Task.', 'Node.Action.') + '\n')
            stream.write(END + '\n')
        agent.rename(agent.with_name('maafw.bak.2026.10.18-17.00.09.log'))
        agent.touch()
        rows = []
        for _ in range(30):
            rows += tail.read()
            if not tail.more:
                break
        self.assertEqual(rows, [END])
        self.assertEqual(tail.agent_events, 1)
        self.assertFalse(tail.node_signals)
        self.assertFalse(tail.read())

    def run_queue(self, *, history_delay=None, code=0, fail=False, locked=False, agent=False):
        clock = Clock()
        cfg = normalize_config(dict(maaend_path=str(self.root), maaend_log_dir=str(self.debug),
                                    maaend_instance='全套日常', process_start_wait=0, ef_max_retries=2,
                                    enable_ai_assist=False))
        runner = TaskRunner(cfg)
        runner.cfg, runner.logger, runner.control = cfg, Mock(), FastControl(clock=clock)
        session = self.debug / '2026-10-18.log'
        framework = self.debug / 'maafw.log'
        polls = []

        def poll():
            polls.append(clock.now)
            if history_delay is not None and clock.now >= history_delay:
                self.path.write_text(json.dumps([history()]), encoding='utf8')
            return code

        def launch(spec, control):
            with session.open('a', encoding='utf8') as stream:
                if locked:
                    stream.write('2026-10-18 17:00:00 WARN [Task] 任务启动失败: 检测到电脑处于锁屏状态\n')
                else:
                    stream.write('\n'.join(SESSION) + '\n')
            if not locked:
                with framework.open('a', encoding='utf8') as stream:
                    stream.write('\n'.join(EVENTS) + '\n')
                    if fail:
                        stream.write(END.replace('Succeeded', 'Failed') + '\n')
                if agent:
                    other = self.debug / 'cpp-algo/debug/maafw.log'
                    other.parent.mkdir(parents=True, exist_ok=True)
                    other.write_text(END + '\n', encoding='utf8')
            return SimpleNamespace(popen=SimpleNamespace(pid=42), members={}, poll=poll,
                                   launched_at=STAMP.timestamp() - 1)

        runner.backend = SimpleNamespace(launch=Mock(side_effect=launch), stop_process=Mock())
        with patch('gameauto.runner.time.monotonic', clock):
            result = runner._retry(EF, '', 1)
        self.assertEqual(runner.backend.launch.call_count, result.attempt)
        self.assertEqual(runner.backend.stop_process.call_count, result.attempt)
        return result, format_report(runner.result), polls

    def test_delayed_file_prevents_second_launch(self):
        self.path.write_text('[{', encoding='utf8')
        result, text, polls = self.run_queue(history_delay=1.5)
        self.assertEqual((result.status, result.attempt, result.progress), (Status.SUCCESS, 1, 2))
        self.assertIn('协议空间已完成', text)
        self.assertEqual(polls[-1], 1.5)

    def test_agent_fills_lost_terminal_even_without_history(self):
        result, _, _ = self.run_queue(agent=True)
        self.assertEqual((result.status, result.attempt), (Status.SUCCESS, 1))

    def test_unconfirmed_queue_never_claims_success_or_repeats_whole_plan(self):
        result, text, polls = self.run_queue()
        self.assertEqual((result.status, result.attempt, result.progress), (Status.FAILED, 1, 1))
        self.assertIn('未确认：协议空间', text)
        self.assertLessEqual(polls[-1], 3)

    def test_nonzero_exit_cannot_be_erased_by_history(self):
        result, _, _ = self.run_queue(code=15, history_delay=0)
        self.assertEqual((result.status, result.attempt), (Status.FAILED, 2))

    def test_real_failure_still_retries(self):
        result, _, _ = self.run_queue(fail=True)
        self.assertEqual((result.status, result.attempt), (Status.FAILED, 2))
        self.assertIn('协议空间', result.subtask_failures)

    def test_locked_desktop_does_not_relaunch(self):
        result, _, _ = self.run_queue(locked=True)
        self.assertEqual((result.status, result.attempt), (Status.FAILED, 1))
        self.assertIn('锁屏', result.error)
