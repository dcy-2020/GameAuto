import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gameauto.logs import LogParser, LogTail
from gameauto.maa import MaaEvidenceTail, task_event
from gameauto.models import RunResult, Status
from gameauto.notifications import format_report


def event(state, entry='DailyRewardStart', task_id=1, pid=42, uuid='window', second=1):
    details = json.dumps({'entry': entry, 'task_id': task_id, 'uuid': uuid}, ensure_ascii=False)
    return f'[2026-10-18 17:00:{second:02d}.000][INF][Px{pid}][msg=Tasker.Task.{state}] [details={details}]'


class MaaResultTests(unittest.TestCase):
    def parser(self, entries=('DailyRewardStart',)):
        parser = LogParser('ef')
        parser.feed([f'任务[{i}]: entry={entry}' for i, entry in enumerate(entries)])
        parser.feed([f'开始执行任务, 数量: {len(entries)}'])
        return parser

    def test_queue_progress_and_normal_exit_never_prove_success(self):
        parser = self.parser()
        parser.feed(['kind: task-progress'] * 10 + ['kind: tasks-completed'])
        self.assertEqual(parser.result.progress, 0)
        self.assertEqual(parser.process_exited(0).status, Status.FAILED)
        self.assertIn('逐项成功记录', parser.result.error)
        self.assertFalse(any(e.status == 'success' for e in parser.result.timeline))

    def test_actual_failure_cannot_be_overridden_by_queue_completion(self):
        parser = self.parser()
        parser.feed([event('Starting'), event('Failed'), 'kind: task-progress', '自动执行任务完成，关闭自身'])
        self.assertEqual(parser.process_exited(0).status, Status.FAILED)
        self.assertEqual(parser.result.progress, 0)
        self.assertEqual(parser.result.subtask_status['领取邮件及日常奖励'], 'failed')
        report = format_report(RunResult(Status.FAILED, tasks=[parser.result]))
        self.assertIn('子任务失败', report)
        self.assertNotIn('🟢 成功', report)

    def test_success_requires_every_planned_task_and_queue_completion(self):
        parser = self.parser(('VisitFriendsMain', 'DailyRewardStart'))
        parser.feed([event('Starting', 'VisitFriendsMain', 1), event('Succeeded', 'VisitFriendsMain', 1)])
        self.assertEqual(parser.result.progress, 1)
        self.assertEqual(parser.result.status, Status.RUNNING)
        parser.feed(['kind: tasks-completed'])
        self.assertEqual(parser.result.status, Status.RUNNING)
        parser.feed([event('Starting', task_id=2), event('Succeeded', task_id=2)])
        self.assertEqual(parser.result.status, Status.SUCCESS)
        self.assertEqual(parser.result.progress, 2)
        self.assertEqual(len(parser.result.timeline), 2)

    def test_duplicate_parent_and_agent_events_count_once(self):
        parser = self.parser()
        parser.feed([event('Starting'), event('Starting', pid=43), event('Succeeded'), event('Succeeded', pid=43), 'kind: tasks-completed'])
        self.assertEqual(parser.result.progress, 1)
        self.assertEqual(len(parser.result.timeline), 1)

    def test_success_without_start_or_plan_is_unconfirmed(self):
        for parser in (self.parser(), LogParser('ef')):
            parser.feed([event('Succeeded'), 'kind: tasks-completed'])
            self.assertEqual(parser.process_exited(0).status, Status.FAILED)

    def test_old_success_cannot_confirm_a_later_start(self):
        parser = self.parser()
        parser.feed([event('Succeeded', second=1), event('Starting', second=2), 'kind: tasks-completed'])
        self.assertEqual(parser.process_exited(0).status, Status.FAILED)
        self.assertEqual(parser.result.progress, 0)

    def test_node_failure_with_successful_fallback_is_not_task_failure(self):
        parser = self.parser()
        parser.feed([event('Starting'), event('Failed').replace('Tasker.Task.', 'Node.PipelineNode.'), event('Succeeded'), 'kind: tasks-completed'])
        self.assertEqual(parser.result.status, Status.SUCCESS)

    def test_partial_success_is_preserved_and_unknown_task_is_not_success(self):
        parser = self.parser(('VisitFriendsMain', 'DailyRewardStart'))
        parser.feed([event('Starting', 'VisitFriendsMain'), event('Succeeded', 'VisitFriendsMain'), 'kind: tasks-completed'])
        self.assertEqual(parser.process_exited(0).status, Status.FAILED)
        self.assertEqual(parser.result.progress, 1)
        self.assertEqual(parser.result.subtask_status['领取邮件及日常奖励'], 'pending')

    def test_explicit_failure_without_start_is_still_failure(self):
        parser = self.parser()
        parser.feed([event('Failed')])
        self.assertEqual(parser.result.status, Status.FAILED)

    def test_failed_task_is_not_replaced_by_conflicting_success(self):
        parser = self.parser()
        parser.feed([event('Starting'), event('Failed'), event('Succeeded'), 'kind: tasks-completed'])
        self.assertEqual(parser.result.status, Status.FAILED)
        self.assertEqual(parser.result.progress, 0)

    def test_unconfirmed_queue_has_bounded_wait(self):
        parser = self.parser()
        with patch('gameauto.logs.time.monotonic', return_value=100):
            parser.feed(['kind: tasks-completed'])
        with patch('gameauto.logs.time.monotonic', return_value=111):
            parser.check_completion()
        self.assertEqual(parser.result.status, Status.FAILED)

    def test_malformed_or_embedded_task_events_are_not_evidence(self):
        self.assertIsNone(task_event('2026-10-18 INFO pipeline=' + event('Succeeded')))
        self.assertIsNone(task_event(event('Succeeded').replace('"task_id": 1', '"task_id": true')))


class MaaTailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.session = self.root / '2026-10-18.log'
        self.session.touch()
        self.framework = self.root / 'maafw.log'
        self.framework.touch()
        self.tail = MaaEvidenceTail(LogTail(lambda: [self.session]), self.root, byte_budget=128)
        self.tail.set_process(SimpleNamespace(popen=SimpleNamespace(pid=42), members={(43, 1): None}))

    def append(self, path, text):
        with path.open('ab') as stream:
            stream.write(text.encode('utf-8'))

    def drain(self, final=False):
        result = self.tail.read(final=final)
        for _ in range(1000):
            if not self.tail.more:
                break
            result += self.tail.read(final=final)
        self.assertFalse(self.tail.more)
        return result

    def test_old_success_not_replayed_after_rotation_and_new_events_retained(self):
        old = event('Succeeded', entry='OldTask') + '\n'
        self.framework.write_text(old, encoding='utf-8')
        self.tail.arm()
        self.append(self.framework, event('Starting') + '\n')
        self.framework.rename(self.root / 'maafw.bak.2026.10.18-17.00.00.log')
        self.framework.write_text(event('Failed') + '\n', encoding='utf-8')
        lines = self.drain()
        self.assertEqual(len(lines), 2)
        self.assertFalse(any('OldTask' in line for line in lines))

    def test_filters_foreign_process_gpu_and_node_events(self):
        self.tail.arm()
        self.append(self.framework, '\n'.join([event('Succeeded', pid=99), 'ERROR DXGI_ERROR_NOT_FOUND', event('Failed').replace('Tasker.Task.', 'Node.PipelineNode.'), event('Starting'), event('Succeeded', pid=43)]) + '\n')
        self.assertEqual(len(self.drain()), 2)

    def test_partial_utf8_and_final_line_survive_chunks(self):
        self.tail.arm()
        data = event('Starting', entry='任务').encode('utf-8')
        split = data.index('任务'.encode('utf-8')) + 1
        with self.framework.open('ab') as stream:
            stream.write(data[:split])
        self.assertEqual(self.drain(), [])
        with self.framework.open('ab') as stream:
            stream.write(data[split:])
        self.assertEqual(len(self.drain(final=True)), 1)

    def test_framework_only_noise_is_not_activity_or_failure(self):
        self.tail.arm()
        self.append(self.framework, ('ERROR recognition debug only\n' * 200))
        self.assertEqual(self.drain(), [])
        self.assertFalse(self.tail.changed)
