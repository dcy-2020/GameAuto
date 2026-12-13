import base64
import hashlib
import hmac
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from gameauto.ai import interruptible_call, parse_action
from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Cancelled, Control, DeadlineExceeded
from gameauto.models import RunResult, Status, TaskResult
from gameauto.notifications import format_report, send_message, signed_url, truncate_utf8
from gameauto.reporting import History, ReportLogger, redact
from gameauto.scheduler import create_daily_task, task_command


class AIAndControlTests(unittest.TestCase):
    def test_action_validation_and_coordinate_bounds(self):
        self.assertEqual(parse_action('{"action":"click","x":0,"y":49,"confidence":0.9}', 100, 50, 0.7)['y'], 49)
        for obj in [dict(action='click', x=100, y=1, confidence=0.9), dict(action='click', x=-1, y=1, confidence=0.9), dict(action='click', x=True, y=1, confidence=0.9), dict(action='click', x=1, y=1, confidence=0.5), dict(action='click', x=1, y=1), dict(action='key', key='win', confidence=1), dict(action='shell', command='anything', confidence=1), dict(action='key', key='enter', confidence=float('nan'))]:
            with self.subTest(obj=obj), self.assertRaises(ValueError):
                parse_action(json.dumps(obj), 100, 50, 0.7)
        with self.assertRaises(ValueError):
            parse_action('please click {"action":"skip"}', 100, 50, 0.7)
        self.assertEqual(parse_action('```json\n{"action":"skip"}\n```', 100, 50, 0.7), {'action': 'skip'})

    def test_deadline_uses_monotonic_and_caps_child(self):
        control = Control(deadline=20, clock=lambda: 10)
        self.assertEqual(control.child(50).deadline, 20)
        self.assertEqual(control.remaining(50), 10)
        control.clock = lambda: 20
        with self.assertRaises(DeadlineExceeded):
            control.check()

    def test_cancel_discards_late_network_response(self):
        started, release = threading.Event(), threading.Event()
        control = Control()
        outcomes = []
        def network():
            started.set()
            release.wait(2)
            return {'action': 'click'}
        def call():
            try:
                outcomes.append(interruptible_call(network, control))
            except Cancelled:
                outcomes.append('cancelled')
        thread = threading.Thread(target=call)
        thread.start()
        self.assertTrue(started.wait(1))
        control.stop.set()
        thread.join(1)
        release.set()
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes, ['cancelled'])


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = normalize_config({'report_log_path': self.temp.name})

    def test_dingtalk_signature_preserves_token(self):
        url = signed_url('https://example.test/robot?access_token=abc&sign=old', 'secret', 12345)
        query = parse_qs(urlsplit(url).query)
        expected = base64.b64encode(hmac.new(b'secret', b'12345\nsecret', hashlib.sha256).digest()).decode()
        self.assertEqual(query['access_token'], ['abc'])
        self.assertEqual(query['timestamp'], ['12345'])
        self.assertEqual(query['sign'], [expected])

    def test_http_ok_is_not_application_success(self):
        self.cfg['dingtalk_webhook'] = 'https://example.test/robot'
        response = Mock()
        response.json.return_value = {'errcode': 310000}
        post = Mock(return_value=response)
        self.assertFalse(send_message('test', self.cfg, post=post))
        response.json.return_value = {'errcode': 0}
        self.assertTrue(send_message('test', self.cfg, post=post))
        response.raise_for_status.side_effect = OSError('connection failed')
        self.assertFalse(send_message('test', self.cfg, post=post))

    def test_utf8_limit_and_secret_redaction(self):
        message = truncate_utf8('中文' * 10000, 200)
        self.assertLessEqual(len(message.encode()), 200)
        self.cfg['dashscope_api_key'] = 'private-test-key'
        self.assertNotIn('private-test-key', redact('private-test-key', self.cfg))
        self.assertNotIn('private-token', redact('access_token=private-token&other=ok', self.cfg))

    def test_report_includes_all_games_and_skipped_status(self):
        report = RunResult(Status.SUCCESS, tasks=[TaskResult('ww', Status.SKIPPED), TaskResult('ef', Status.SKIPPED), TaskResult('nte', Status.SUCCESS)])
        text = format_report(report)
        self.assertIn('异环', text)
        self.assertEqual(text.count('未启用'), 2)

    def test_history_independent_stats_and_retention(self):
        self.cfg['history_retention_runs'] = 2
        history = History(self.cfg)
        for _ in range(3):
            history.record(RunResult(Status.SUCCESS, tasks=[TaskResult('nte', Status.SUCCESS, duration=10), TaskResult('ww', Status.SKIPPED)]))
        data = json.loads(history.path.read_text())
        self.assertEqual(len(data['runs']), 2)
        self.assertEqual(data['games']['nte']['successes'], 3)
        self.assertNotIn('ww', data['games'])
        for _ in range(2):
            alarms = history.record(RunResult(Status.FAILED, tasks=[TaskResult('nte', Status.FAILED)]))
        self.assertTrue(alarms)

    def test_corrupt_history_is_preserved(self):
        history = History(self.cfg)
        history.path.write_text('not json')
        history.record(RunResult(Status.SUCCESS))
        self.assertTrue(list(Path(self.temp.name).glob('run_history.corrupt-*.json')))

    def test_first_attempt_evidence_survives_engine_log_rotation(self):
        logs = Path(self.temp.name) / 'engine'
        logs.mkdir()
        self.cfg['maaend_log_dir'] = str(logs)
        first = logs / '2026-10-13-1.log'
        first.write_text('first attempt completed before cleanup failed', encoding='utf-8')
        logger = ReportLogger(self.cfg)
        self.addCleanup(logger.close)
        logger.archive_attempt(GAMES[1], TaskResult('ef', Status.FAILED, round=1, attempt=1))
        first.unlink()
        second = logs / '2026-10-13-2.log'
        second.write_text('second attempt', encoding='utf-8')
        logger.archive_attempt(GAMES[1], TaskResult('ef', Status.SUCCESS, round=1, attempt=2))
        saved = logger.directory / 'attempts/ef-r1-a1-default/2026-10-13-1.log'
        self.assertEqual(saved.read_text(encoding='utf-8'), 'first attempt completed before cleanup failed')
        self.assertEqual((logger.directory / 'attempts/ef-r1-a2-default/2026-10-13-2.log').read_text(encoding='utf-8'), 'second attempt')

    def test_invalid_schedule_does_not_delete_existing_task(self):
        self.cfg.update(schedule_enabled=True, schedule_time='99:99')
        with patch('gameauto.scheduler._run') as run:
            self.assertFalse(create_daily_task(self.cfg))
            run.assert_not_called()

    def test_valid_schedule_is_interactive_and_does_not_delete_first(self):
        self.cfg.update(schedule_enabled=True)
        with patch('gameauto.scheduler.validate_config', return_value=[]), patch('gameauto.scheduler._run', return_value=Mock(returncode=0)) as run:
            self.assertTrue(create_daily_task(self.cfg))
            args = run.call_args.args[0]
            self.assertIn('/it', args)
            self.assertIn('/f', args)
            self.assertNotIn('/delete', args)

    def test_schedule_uses_explicit_config_and_quotes_spaces(self):
        command = task_command('C:\\With Space\\config.json')
        self.assertIn('--auto --config', command)
        self.assertIn('"C:\\With Space\\config.json"', command)
