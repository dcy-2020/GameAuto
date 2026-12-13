import os
import tempfile
import unittest
from pathlib import Path
from gameauto.logs import LogParser, LogTail
from gameauto.models import Status


class TailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / 'ok-script.log'
        self.tail = LogTail(lambda: list(self.directory.glob('*.log')))

    def test_existing_history_ignored_but_new_file_read_from_start(self):
        self.path.write_text('all tasks completed\n')
        self.tail.arm()
        self.assertEqual(self.tail.read(), [])
        with self.path.open('a') as stream:
            stream.write('new\n')
        self.assertEqual(self.tail.read(), ['new'])
        other = self.directory / 'new-session.log'
        other.write_text('kind: tasks-completed\n')
        self.assertEqual(self.tail.read(), ['kind: tasks-completed'])
        self.assertEqual(self.path.read_text(), 'all tasks completed\nnew\n')

    def test_partial_utf8_and_partial_line(self):
        self.tail.arm()
        data = '鸣潮任务完成\n'.encode()
        self.path.write_bytes(data[:2])
        self.assertEqual(self.tail.read(), [])
        with self.path.open('ab') as stream:
            stream.write(data[2:-1])
        self.assertEqual(self.tail.read(), [])
        with self.path.open('ab') as stream:
            stream.write(b'\n')
        self.assertEqual(self.tail.read(), ['鸣潮任务完成'])

    def test_truncate_rotation_and_same_size_rewrite(self):
        self.path.write_bytes(b'old-line\n')
        self.tail.arm()
        self.path.write_bytes(b'new-line\n')
        self.assertEqual(self.tail.read(), ['new-line'])
        self.path.write_bytes(b'x\n')
        self.assertEqual(self.tail.read(), ['x'])
        self.path.rename(self.path.with_suffix('.old'))
        self.path.write_text('replacement\n')
        self.assertEqual(self.tail.read(), ['replacement'])

    def test_final_line_and_bounded_chunk_drain(self):
        tail = LogTail(lambda: [self.path], chunk_size=4)
        tail.arm()
        self.path.write_bytes(b'one\ntwo\nlast')
        lines = tail.read(final=True)
        self.assertTrue(tail.more)
        while tail.more:
            lines.extend(tail.read(final=True))
        self.assertEqual(lines, ['one', 'two', 'last'])
        self.assertEqual(tail.read(final=True), [])


class ParserTests(unittest.TestCase):
    def test_ww_exit_signal_is_not_success(self):
        p = LogParser('ww')
        p.feed(['TaskExecutor:start execute', 'Exit event set'])
        self.assertEqual(p.process_exited(0).status, Status.FAILED)

    def test_maa_partial_progress_and_zero_exit_is_not_success(self):
        p = LogParser('ef')
        p.feed(['开始执行任务, 数量: 8', 'kind: task-started', 'kind: task-progress', 'Successfully connected to server'])
        self.assertEqual(p.result.progress, 0)
        self.assertEqual(p.process_exited(0).status, Status.FAILED)

    def test_maa_failure_cannot_be_overwritten_by_completion(self):
        p = LogParser('ef')
        p.feed(['开始执行任务, 数量: 2', 'ERROR task exploded', 'kind: tasks-completed'])
        self.assertEqual(p.process_exited(0).status, Status.FAILED)

    def test_maa_task_mapping_and_whitespace(self):
        p = LogParser('ef')
        p.feed(['任务[0]: entry=VisitFriendsMain', '开始执行任务, 数量:   1',
                '[2026-10-18 00:00:00.000][INF][Px1][msg=Tasker.Task.Starting] [details={"entry":"VisitFriendsMain","task_id":1,"uuid":"test"}]',
                '[2026-10-18 00:00:01.000][INF][Px1][msg=Tasker.Task.Succeeded] [details={"entry":"VisitFriendsMain","task_id":1,"uuid":"test"}]',
                'kind: tasks-completed'])
        self.assertEqual(p.process_exited(0).status, Status.SUCCESS)
        self.assertEqual(p.result.timeline[0].name, '拜访好友')

    def test_nonzero_exit_overrides_success_marker(self):
        p = LogParser('nte')
        p.feed(['Successfully Executed Task, Exiting Game and App!'])
        self.assertEqual(p.process_exited(9).status, Status.FAILED)

    def test_engine_account_coverage_requires_every_account(self):
        p = LogParser('ww', expected_accounts=['1234', '5678'])
        p.feed(['正在选择账号：1234', 'DailyTask:Task completed', 'all tasks completed'])
        self.assertEqual(p.result.status, Status.FAILED)
        self.assertIn('5678', p.result.error)
        p = LogParser('ww', expected_accounts=['1234', '5678'])
        p.feed(['检测到已完成账号：1234', '正在选择账号：5678', 'DailyTask:Task completed', '所有账号任务完成'])
        self.assertEqual(p.result.status, Status.SUCCESS)

    def test_warnings_are_deduplicated_and_bounded(self):
        p = LogParser('nte')
        p.feed(['ERROR repeated'] * 1000)
        self.assertEqual(len(p.result.warnings), 1)
        p.feed([f'ERROR event {i}' for i in range(500)])
        self.assertEqual(len(p.result.warnings), 100)
