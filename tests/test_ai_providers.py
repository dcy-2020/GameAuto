"""Offline checks. No real credentials, screen grabs, input or requests."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from PIL import Image

from gameauto.adapters import GAMES
from gameauto.ai import AIAssistant, AIServiceError, Frame
from gameauto.ai_providers import BASE_URL, ENDPOINT, MODEL, check_effort, api_key, provider_options
from gameauto.ai_usage import response_usage
from gameauto.patrol import Review
from gameauto.config import effective_config, load_config, normalize_config, save_config, validate_config
from gameauto.control import Cancelled, Control, DeadlineExceeded
from gameauto.models import RunResult
from gameauto.notifications import format_report
from gameauto.reporting import redact
from gameauto.runner import TaskRunner
from gameauto.windows import Desktop, WindowsBackend


class ProviderConfigTests(unittest.TestCase):
    def test_new_profile_and_explicit_migrations(self):
        for fields in [{}, {'ai_provider': 'ustc', 'ai_model': 'deepseek-flash'},
                       {'config_version': 2, 'ai_provider': 'aliyun', 'ai_model': 'qwen3-vl-flash'},
                       {'dashscope_api_key': 'old-secret', 'enable_ai_assist': True}]:
            cfg = normalize_config(fields)
            self.assertFalse(cfg['enable_ai_assist'])
            self.assertNotIn('dashscope_api_key', cfg)
            self.assertEqual(cfg['ai_provider'], 'aliyun')
            self.assertEqual(provider_options(cfg), (ENDPOINT, MODEL, 'medium'))
            self.assertFalse(validate_config(cfg, False))

    def test_legacy_effort_and_independent_overrides(self):
        cfg = normalize_config(dict(ai_reasoning_effort='xhigh'))
        self.assertEqual(check_effort(cfg, observe_only=True), 'low')
        self.assertEqual(check_effort(cfg), 'xhigh')
        self.assertEqual(check_effort(cfg, unresolved_actions=2), 'xhigh')
        cfg.update(ai_reasoning_effort='high', ai_patrol_effort='medium', ai_escalation_effort='max')
        self.assertEqual(check_effort(cfg, observe_only=True, unresolved_actions=2), 'medium')
        self.assertEqual(check_effort(cfg, unresolved_actions=1), 'high')
        self.assertEqual(check_effort(cfg, unresolved_actions=2), 'max')
        self.assertFalse(validate_config(cfg, False))

    def test_legacy_profiles_do_not_leak_keys_in_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps({'ai_provider': 'ustc', 'dashscope_api_key': 'secret1',
                                        'openai_api_key': 'secret2', 'user_setting': 9}))
            with patch.dict(os.environ, {'OPENAI_API_KEY': 'secret3'}):
                cfg = load_config(path)
                self.assertNotIn('secret3', str(effective_config(cfg)))
                cfg['enable_ai_assist'] = True
                save_config(cfg, path)
            for p in (path, path.with_suffix('.json.bak')):
                text = p.read_text(encoding='utf8')
                self.assertNotRegex(text, 'secret[123]')
                self.assertEqual(json.loads(text)['user_setting'], 9)
            self.assertTrue(load_config(path)['enable_ai_assist'])

    def test_provider_url_model_effort_validation(self):
        for changes in [dict(ai_provider='external'), dict(ai_base_url='http://invalid.example/v1'),
                        dict(ai_base_url=BASE_URL + '/other'), dict(ai_base_url=BASE_URL + '.evil.test'),
                        dict(ai_model=''), dict(ai_reasoning_effort='unlimited'),
                        dict(ai_patrol_effort='none'), dict(ai_escalation_effort='HIGH')]:
            cfg = normalize_config({'config_version': 3, 'ai_provider': 'aliyun', **changes})
            self.assertTrue(validate_config(cfg, False))
        for url in ['http://example.org', 'https://name@example.org', 'https://example.org/?key=a',
                    'https://example.org/#x', 'https://example.org/chat/completions']:
            with self.assertRaises(ValueError):
                provider_options(dict(ai_provider='custom', ai_base_url=url, ai_model='vl'))

    def test_keys_are_isolated_by_provider_and_custom_origin(self):
        with patch.dict(os.environ, {'DASHSCOPE_API_KEY': 'aliyun-token', 'DEEPSEEK_API_KEY': 'ds-token',
                                     'GAMEAUTO_AI_API_KEY': 'other', 'GAMEAUTO_AI_BASE_URL': 'https://example.org/v1'}):
            self.assertEqual(api_key({}), 'aliyun-token')
            self.assertEqual(api_key({'ai_provider': 'deepseek'}), 'ds-token')
            self.assertEqual(normalize_config({'ai_provider': 'deepseek'})['ai_model'], 'deepseek-flash')
            cfg = dict(ai_provider='custom', ai_base_url='https://example.org/v1', ai_model='vision')
            self.assertEqual(api_key(cfg), 'other')
            self.assertFalse(api_key(dict(cfg, ai_base_url='https://another.example/v1')))

    def test_runtime_secret_only_required_if_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / 'test.exe'
            exe.touch()
            cfg = normalize_config(dict(enable_ai_assist=True, okww_exe=str(exe), enable_maaend=False,
                                        enable_oknte=False), directory)
            with patch('gameauto.config.api_key', return_value=''):
                self.assertIn('DASHSCOPE_API_KEY', ' '.join(validate_config(cfg)))
                self.assertFalse(validate_config(dict(cfg, enable_ai_assist=False)))
            with patch('gameauto.config.api_key', return_value='token'):
                self.assertFalse(validate_config(cfg))

    def test_keys_removed_from_spawned_processes(self):
        backend = WindowsBackend.__new__(WindowsBackend)
        backend.config, backend.logger = normalize_config({}), Mock()
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'secret', 'GAMEAUTO_AI_API_KEY': 'legacy', 'TEST': 'ok',
                                     'DASHSCOPE_API_KEY': 'a', 'DEEPSEEK_API_KEY': 'b'}), \
                patch('gameauto.windows.subprocess.Popen') as launch, patch('gameauto.windows.WindowsProcess'):
            for spec in GAMES:
                backend.launch(spec, Control())
                env = launch.call_args.kwargs['env']
                self.assertNotIn('OPENAI_API_KEY', env)
                self.assertNotIn('GAMEAUTO_AI_API_KEY', env)
                self.assertNotIn('DEEPSEEK_API_KEY', env)
                self.assertNotIn('DASHSCOPE_API_KEY', env)
                self.assertEqual(env['TEST'], 'ok')
                self.assertEqual(os.environ['OPENAI_API_KEY'], 'secret')

    def test_redacts_key_and_authorization(self):
        self.assertNotIn('sk-proj-', redact('token ' + 'sk-proj-' + 'x' * 16, {}))
        self.assertNotIn('private', redact('Authorization: Bearer private', {}))


CLICK = dict(evidence='连接中断并显示重连按钮', purpose='reconnect', action='click', x=20, y=30, key=None, confidence=.97)
SKIP = dict(evidence='登录或账号操作界面', purpose='blocked', action='skip', x=None, y=None, key=None, confidence=1)
KEY = dict(evidence='公告弹窗有关闭入口', purpose='notice', action='key', x=None, y=None, key='esc', confidence=.97)


def reply(obj):
    return {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': json.dumps(obj)}}],
            'usage': {'total_tokens': 991}}


def sample_usage():
    return dict(prompt_tokens=12000, completion_tokens=200, total_tokens=12200,
                prompt_tokens_details=dict(cached_tokens=4000),
                completion_tokens_details=dict(reasoning_tokens=150))


PRICES = dict(ai_input_price=2, ai_cached_price=1, ai_output_price=10)


class UsageTests(unittest.TestCase):
    def test_cache_and_reasoning_are_not_double_counted(self):
        stats = response_usage(dict(usage=sample_usage()), PRICES)
        self.assertEqual(stats['estimated_cost_cny'], .022)
        self.assertEqual(stats['reasoning_tokens'], 150)
        usage = sample_usage()
        del usage['prompt_tokens_details']
        usage['prompt_cache_hit_tokens'] = 4000
        self.assertEqual(response_usage(dict(usage=usage), PRICES)['estimated_cost_cny'], .022)
        self.assertNotIn('estimated_cost_cny', response_usage(dict(usage=usage), {}))

    def test_incomplete_usage_is_unpriced(self):
        for usage in [None, {}, {'total_tokens': 99}, dict(sample_usage(), total_tokens=300),
                      dict(sample_usage(), prompt_tokens=True),
                      dict(sample_usage(), prompt_tokens_details={'cached_tokens': -1})]:
            self.assertNotIn('estimated_cost_cny', response_usage(dict(usage=usage), PRICES))
        old = dict(requests=2, tokens=123, actions=0, skips=2, discarded=0)
        self.assertIn('2 次费用未知', format_report(RunResult(ai_usage=old)))


class ProviderRequestTests(unittest.TestCase):
    def setUp(self):
        self.cfg = normalize_config({'enable_ai_assist': True, **PRICES})
        self.frame = Frame('test-jpeg-base64', 100, 50, (100, 200), (1, 1), 1, (100, 200, 200, 250))
        self.assistant = AIAssistant(self.cfg, Mock(), Mock())
        session = self.enterContext(patch('requests.Session'))
        self.session = session.return_value.__enter__.return_value
        self.post = self.session.post
        self.response = self.post.return_value
        self.response.status_code = 200
        self.key = self.enterContext(patch('gameauto.ai.api_key', return_value='test-key'))

    def ask(self, data):
        self.response.json.return_value = data
        return self.assistant.ask(self.frame, 'test-context', 12)

    def test_official_request_with_image_and_schema(self):
        with patch.dict(os.environ, {'OPENAI_BASE_URL': 'https://wrong.invalid'}):
            result = self.ask(reply(CLICK))
        self.assertEqual(result, ({'action': 'click', 'x': 20, 'y': 30}, '断线重连', '连接中断并显示重连按钮', {'tokens': 991}))
        self.assertFalse(self.session.trust_env)
        self.assertEqual(self.post.call_args.args, (ENDPOINT,))
        args = self.post.call_args.kwargs
        self.assertEqual(args['headers']['Authorization'], 'Bearer test-key')
        self.assertEqual(args['timeout'], (5, 12))
        self.assertFalse(args['allow_redirects'])
        body = args['json']
        self.assertNotIn('test-key', str(body))
        self.assertEqual(body['model'], MODEL)
        self.assertFalse(body['enable_thinking'])
        text, image = body['messages'][1]['content']
        self.assertIn('test-context', text['text'])
        self.assertEqual(image['image_url']['url'], 'data:image/jpeg;base64,test-jpeg-base64')

    def test_deepseek_and_generic_chat_payloads(self):
        for name, base, model in [('deepseek', 'https://api.deepseek.com/v1', 'deepseek-flash'),
                                  ('custom', 'https://example.org/v1', 'vision')]:
            self.cfg.update(ai_provider=name, ai_base_url=base, ai_model=model)
            self.ask(reply(SKIP))
            self.assertEqual(self.post.call_args.args[0], base + '/chat/completions')
            payload = self.post.call_args.kwargs['json']
            self.assertEqual(payload['model'], model)
            self.assertNotIn('enable_thinking', payload)
            if name == 'deepseek':
                self.assertEqual(payload['reasoning_effort'], 'high')
            else:
                self.assertEqual(set(payload), {'messages', 'model', 'stream'})

    def check_decision(self, data):
        self.response.json.return_value = data
        review = Review('协议空间保护', '观察', True, frozenset(), None, 'low')
        with patch.object(self.assistant, 'capture', return_value=self.frame):
            return self.assistant.recover(GAMES[1], '观察', Control(), review=review)

    def test_skip_protected_action_and_error_usage_in_saved_report(self):
        waiting = dict(SKIP, purpose='waiting', evidence='战斗界面可见，无阻挡弹窗')
        for obj in [waiting, CLICK]:
            self.assertFalse(self.check_decision(dict(reply(obj), usage=sample_usage())))
        with self.assertRaises(AIServiceError):
            self.check_decision(dict(reply(dict(CLICK, evidence='secret-from-image')), usage=sample_usage()))
        with patch('gameauto.ai.interruptible_call', side_effect=DeadlineExceeded()):
            with self.assertRaises(AIServiceError):
                self.check_decision({})
        totals = self.assistant.usage
        self.assertEqual([totals[k] for k in ('requests', 'priced_requests', 'unpriced_requests',
                                               'skips', 'discarded', 'errors', 'tokens')],
                         [4, 3, 1, 1, 1, 2, 36600])
        self.assertEqual(totals['estimated_cost_cny'], .066)
        self.assertEqual(self.post.call_count, 3)
        runner = TaskRunner(self.cfg)
        runner.cfg = self.cfg
        runner.result = RunResult(ai_usage=totals)
        runner.backend = SimpleNamespace(ai_calls=self.assistant.calls)
        with tempfile.TemporaryDirectory() as tmp:
            runner.report_path = Path(tmp) / 'result.json'
            runner._write_result()
            text = runner.report_path.read_text(encoding='utf8')
        saved = json.loads(text)
        self.assertEqual(saved['ai_usage'], totals)
        calls = saved['ai_calls']
        self.assertEqual([c['outcome'] for c in calls], ['skip', 'discarded', 'error', 'timeout'])
        self.assertEqual(calls[0]['evidence'], waiting['evidence'])
        self.assertEqual(calls[1]['blocked_by'], '只观察')
        self.assertEqual(calls[2]['estimated_cost_cny'], .022)
        self.assertNotIn('estimated_cost_cny', calls[3])
        report = format_report(runner.result)
        self.assertIn('已知部分估算 ¥0.066', report)
        self.assertIn('1 次费用未知', report)
        self.assertIn(waiting['evidence'], report)
        log = str(self.assistant.logger.log.call_args_list)
        self.assertIn(waiting['evidence'], log)
        self.assertIn('¥0.022', log)
        self.assertNotRegex(text + log + report, 'test-key|test-jpeg-base64|secret-from-image')

    def test_missing_or_inconsistent_evidence_disallows_action(self):
        for obj in (dict(CLICK, evidence=SKIP['evidence']), dict(CLICK, evidence=None),
                    {key: value for key, value in CLICK.items() if key != 'evidence'}):
            with self.assertRaises(AIServiceError):
                self.ask(reply(obj))

    def test_different_effort_skip_and_key(self):
        self.cfg['ai_reasoning_effort'] = 'xhigh'
        self.assertEqual(self.ask(reply(SKIP))[0], {'action': 'skip'})
        self.assertTrue(self.post.call_args.kwargs['json']['enable_thinking'])
        for key in ('esc', 'enter', 'space'):
            self.assertEqual(self.ask(reply(dict(KEY, key=key)))[0], {'action': 'key', 'key': key})

    def test_rejects_alternate_endpoints_and_missing_key_before_post(self):
        self.key.return_value = ''
        with self.assertRaisesRegex(AIServiceError, '环境变量'):
            self.ask({})
        self.cfg['ai_base_url'] = 'https://api.openai.com@evil.invalid/'
        with self.assertRaises(ValueError):
            self.ask({})
        self.post.assert_not_called()

    def test_refusal_incomplete_tools_and_ambiguous_results(self):
        choice = reply(CLICK)['choices'][0]
        tool = dict(choice, message=dict(choice['message'], tool_calls=[{}]))
        for data in [None, {}, {'choices': []}, dict(reply(CLICK), error={'code': 'unavailable'}),
                     {'choices': [choice, choice]}, {'choices': [tool]},
                     {'choices': [dict(choice, finish_reason='length')]},
                     {'choices': [dict(choice, message={'role': 'assistant', 'content': None})]}]:
            with self.assertRaises(AIServiceError):
                self.ask(data)

    def test_local_policy_rejects_bad_actions_even_on_completed_response(self):
        for change in [dict(x=100), dict(y=-1), dict(x=False), dict(confidence=.89),
                       dict(action='shell'), dict(key='esc'), dict(purpose='purchase'),
                       dict(purpose='blocked'), dict(purpose='waiting'), dict(purpose='uncertain'),
                       dict(command='other'), dict(confidence=float('nan')), dict(purpose=[])]:
            with self.subTest(change=change), self.assertRaises(AIServiceError):
                self.ask(reply(dict(CLICK, **change)))
        with self.assertRaises(AIServiceError):
            self.ask(reply(dict(KEY, key='win')))

    def test_failures_never_expose_server_body_or_credentials(self):
        for status in (302, 400, 401, 403, 404, 429, 500):
            self.response.status_code = status
            with self.assertRaisesRegex(AIServiceError, str(status)) as err:
                self.ask({'error': 'secret data'})
            self.assertNotIn('secret', str(err.exception))
        self.response.json.assert_not_called()
        self.response.status_code = 200
        self.response.json.side_effect = ValueError('private')
        with self.assertRaisesRegex(AIServiceError, '有效的 JSON'):
            self.ask({})
        self.post.side_effect = requests.Timeout('private')
        with self.assertRaisesRegex(AIServiceError, '网络连接失败或超时'):
            self.ask({})


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = normalize_config({'enable_ai_assist': True, 'ai_max_image_width': 160,
                                     **{g.prefix + '_log_dir': str(self.tmp) for g in GAMES}})
        self.desktop, self.logger = Mock(), Mock()
        self.desktop.ai_target.return_value = (12, (100, 200, 420, 360))
        self.assistant = AIAssistant(self.cfg, self.desktop, self.logger)
        self.spec, self.control = GAMES[0], Control()
        self.input = Mock(FailSafeException=type('FailSafeException', (Exception,), {}))
        self.enterContext(patch.dict(sys.modules, {'pydirectinput': self.input}))
        self.grab = self.enterContext(patch('PIL.ImageGrab.grab', side_effect=lambda **kw: self.image()))
        self.ask = self.enterContext(patch.object(self.assistant, 'ask',
            return_value=({'action': 'click', 'x': 20, 'y': 30}, '断线重连', '连接中断并显示重连按钮', {'tokens': 991})))

    def image(self, color='white'):
        image = Image.new('RGB', (320, 160), color)
        image.paste('blue', (10, 20, 40, 70))
        return image

    def run_ai(self):
        return self.assistant.recover(self.spec, '日常', self.control)

    def test_click_mapping_and_duplicate_block(self):
        self.assertTrue(self.run_ai())
        self.assertEqual(self.assistant.calls[0]['outcome'], 'applied')
        self.input.click.assert_called_once_with(140, 260)
        self.assertEqual(self.grab.call_args.kwargs, {'window': 12})
        self.assertFalse(self.run_ai())
        self.ask.assert_called_once()
        self.assertEqual(self.input.click.call_count, 1)
        self.desktop.activate.assert_not_called()
        self.assertIn('991 tokens', format_report(RunResult(ai_usage=self.assistant.usage)))

    def test_all_games_allow_original_limited_recovery(self):
        for spec in GAMES:
            with self.subTest(game=spec.key):
                self.spec = spec
                self.assistant = AIAssistant(self.cfg, self.desktop, self.logger)
                with patch.object(self.assistant, 'ask', return_value=({'action': 'key', 'key': 'esc'}, '关闭公告', '公告弹窗有关闭入口', {'tokens': 200})):
                    self.assertTrue(self.run_ai())
        self.assertEqual(self.input.press.call_count, 3)

    def test_background_blank_or_invalid_size_not_sent(self):
        self.desktop.ai_target.return_value = None
        self.assertFalse(self.run_ai())
        self.grab.assert_not_called()
        self.desktop.ai_target.return_value = (12, (100, 200, 420, 360))
        self.grab.side_effect = [Image.new('RGB', (320, 160)), self.image().resize((150, 70))]
        self.assertFalse(self.run_ai())
        self.assertFalse(self.run_ai())
        self.ask.assert_not_called()

    def test_skip_does_not_recapture_or_send_input(self):
        self.ask.return_value = ({'action': 'skip'}, '需要人工处理', '登录或账号操作界面', {'tokens': 300})
        self.assertFalse(self.run_ai())
        self.assertEqual(self.grab.call_count, 1)
        self.assertEqual(self.assistant.usage['skips'], 1)
        self.input.click.assert_not_called()
        self.input.press.assert_not_called()

    def test_stale_content_or_hidden_button_discarded(self):
        changed = self.image()
        changed.paste('red', (15, 30, 69, 85))
        self.grab.side_effect = [self.image(), self.image('grey'), self.image(), changed,
                                 self.image(), self.image()]
        self.assertFalse(self.run_ai())
        self.assertFalse(self.run_ai())
        self.desktop.ai_point_matches.return_value = False
        self.assertFalse(self.run_ai())
        self.input.click.assert_not_called()
        self.assertEqual(self.assistant.usage['discarded'], 3)

    def test_focus_changed_or_stop_during_inference(self):
        def focus(*args):
            self.desktop.ai_target.return_value = None
            return {'action': 'key', 'key': 'esc'}, '关闭公告', '公告弹窗有关闭入口', {'tokens': 321}
        self.ask.side_effect = focus
        self.assertFalse(self.run_ai())
        self.input.press.assert_not_called()
        self.control.stop.set()
        with self.assertRaises(Cancelled):
            self.run_ai()

    def test_log_progress_during_inference_prevents_click(self):
        def progress(*args):
            (self.tmp / 'ok-script.log').write_text('new evidence', encoding='utf8')
            return {'action': 'click', 'x': 20, 'y': 30}, '断线重连', '连接中断并显示重连按钮', {'tokens': 251}
        self.ask.side_effect = progress
        self.assertFalse(self.run_ai())
        self.input.click.assert_not_called()
        self.assertEqual(self.assistant.usage['discarded'], 1)

    def test_foreground_path_must_be_game_binary(self):
        backend = WindowsBackend.__new__(WindowsBackend)
        backend.psutil = Mock(NoSuchProcess=ProcessLookupError, AccessDenied=PermissionError)
        backend.config = {'ef_game_exe': str(self.tmp / 'game/Endfield.exe')}
        process = backend.psutil.Process.return_value
        for name in ('other/Endfield.exe', 'game/Games.exe', 'game/MaaEnd.exe'):
            process.exe.return_value = str(self.tmp / name)
            self.assertFalse(backend.is_game_pid(GAMES[1], 42))
        process.exe.return_value = backend.config['ef_game_exe']
        self.assertTrue(backend.is_game_pid(GAMES[1], 42))
        process.exe.side_effect = PermissionError()
        self.assertFalse(backend.is_game_pid(GAMES[1], 42))

    def test_emergency_stop_not_swallowed(self):
        self.input.click.side_effect = self.input.FailSafeException()
        with self.assertRaises(Cancelled):
            self.run_ai()
        self.assertTrue(self.control.stop.is_set())

    def test_api_timeout_not_mistaken_for_task_deadline(self):
        with patch('gameauto.ai.interruptible_call', side_effect=DeadlineExceeded()):
            with self.assertRaises(AIServiceError):
                self.run_ai()
        self.input.click.assert_not_called()

    def test_ai_failure_during_menu_recovery_does_not_abort_switch(self):
        runner = TaskRunner(self.cfg)
        runner.backend, runner.logger = Mock(), self.logger
        runner.backend.recover.side_effect = AIServiceError('429')
        self.assertFalse(runner._menu_recovery(self.spec, '', self.control))
        runner.backend.recover.side_effect = Cancelled()
        with self.assertRaises(Cancelled):
            runner._menu_recovery(self.spec, '', self.control)

    def test_win32_foreground_client_geometry_and_pid(self):
        user32 = Mock()
        user32.GetForegroundWindow.return_value = 7
        user32.GetWindowThreadProcessId.side_effect = lambda hwnd, pid: setattr(pid._obj, 'value', 102)
        def rect(hwnd, target):
            target._obj.right, target._obj.bottom = 1366, 768
            return True
        def origin(hwnd, target):
            target._obj.x, target._obj.y = 11, 35
            return True
        user32.GetClientRect.side_effect, user32.ClientToScreen.side_effect = rect, origin
        desktop = Desktop.__new__(Desktop)
        desktop.is_game_pid = lambda spec, pid: pid == 101
        with patch('gameauto.windows.ctypes.windll', SimpleNamespace(user32=user32), create=True):
            self.assertIsNone(desktop.ai_target(self.spec))
            desktop.is_game_pid = lambda spec, pid: pid == 102
            self.assertEqual(desktop.ai_target(self.spec), (7, (11, 35, 1377, 803)))
            user32.GetSystemMetrics.return_value = 1920
            user32.GetAncestor.return_value = 7
            self.assertTrue(desktop.ai_point_matches(7, 90, 200))
            self.assertFalse(desktop.ai_point_matches(7, -1, 200))
            user32.GetAncestor.return_value = 8
            self.assertFalse(desktop.ai_point_matches(7, 90, 200))
