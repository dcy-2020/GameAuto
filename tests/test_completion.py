import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gameauto.adapters import GAMES
from gameauto.completion import NTECompletion
from gameauto.config import normalize_config
from gameauto.control import Control
from gameauto.models import RunResult, Status, TaskResult
from gameauto.notifications import format_report
from gameauto.runner import TaskRunner


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = normalize_config({'report_log_path': str(self.root / 'reports'),
            'oknte_path': str(self.root / 'tool'), 'oknte_exe': str(self.root / 'tool/ok-nte.exe')}, self.root)
        self.date = '2026-10-13'
        self.journal = NTECompletion(self.cfg, today=lambda: self.date)

    def test_partial_completion_never_marks_whole_day_done(self):
        result = TaskResult('nte', Status.FAILED, subtask_status={'日常领取': 'success', '喷泉签到': 'failed'})
        self.assertFalse(self.journal.record(result))
        self.assertIsNone(self.journal.read())

    def test_global_engine_success_without_node_evidence_is_not_cached(self):
        self.assertFalse(self.journal.record(TaskResult('nte', Status.SUCCESS)))
        self.assertIsNone(self.journal.read())

    def test_full_confirmed_completion_expires_next_calendar_day(self):
        result = TaskResult('nte', Status.SUCCESS, subtask_plan_confirmed=True, subtask_status={'日常领取': 'success', '喷泉签到': 'success', '异象追猎': 'skipped'})
        self.assertTrue(self.journal.record(result))
        self.assertEqual(len(self.journal.read()['completed']), 2)
        self.date = '2026-10-14'
        self.assertIsNone(self.journal.read())

    def test_changed_account_profile_invalidates_old_record(self):
        self.journal.confirm(['日常领取'])
        self.cfg['nte_account_profile'] = 'another-local-account'
        self.assertIsNone(self.journal.read())

    def test_changed_engine_selection_invalidates_record(self):
        config = self.root / 'tool/data/apps/ok-nte/working/configs/DailyRoutineTask.json'
        config.parent.mkdir(parents=True)
        config.write_text('{"selected": ["daily_claim"]}', encoding='utf-8')
        self.journal.confirm(['日常领取'])
        config.write_text('{"selected": ["daily_claim", "fountain"]}', encoding='utf-8')
        self.assertIsNone(self.journal.read())

    def test_skip_does_not_launch_or_cleanup_real_game(self):
        self.journal = NTECompletion(self.cfg)
        self.journal.confirm(['日常领取', '喷泉签到'], source='user')
        runner = TaskRunner(self.cfg)
        runner.cfg, runner.backend, runner.logger, runner.control = runner.config, Mock(), Mock(), Control()
        runner._game(GAMES[2], 1)
        runner.backend.begin_game.assert_not_called()
        runner.backend.launch.assert_not_called()
        runner.backend.end_game.assert_not_called()
        task = runner.result.tasks[0]
        self.assertEqual(task.phase, 'already_completed_today')
        text = format_report(RunResult(Status.SUCCESS, tasks=[task]))
        self.assertIn('今日已完成', text)
        self.assertIn('用户确认', text)
        self.assertNotIn('未启用', text)

    def test_simulation_does_not_read_or_write_real_day_record(self):
        self.journal = NTECompletion(self.cfg)
        self.journal.confirm(['日常领取'], source='user')
        before = self.journal.path.read_bytes()
        runner = TaskRunner(self.cfg, simulate=True)
        runner.cfg, runner.backend, runner.logger, runner.control = runner.config, Mock(), Mock(), Control()
        runner._retry = Mock(return_value=TaskResult('nte', Status.SUCCESS))
        runner._game(GAMES[2], 1)
        runner.backend.begin_game.assert_called_once()
        self.assertEqual(self.journal.path.read_bytes(), before)

    def test_corrupt_record_falls_back_to_normal_execution(self):
        self.journal.path.parent.mkdir(parents=True)
        self.journal.path.write_text('not json', encoding='utf-8')
        runner = TaskRunner(self.cfg)
        runner.cfg, runner.backend, runner.logger, runner.control = runner.config, Mock(), Mock(), Control()
        runner._retry = Mock(return_value=TaskResult('nte', Status.FAILED))
        runner._game(GAMES[2], 1)
        runner.backend.begin_game.assert_called_once()
