import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from gameauto.config import normalize_config
from gameauto.locking import InstanceLock
from gameauto.models import Status
from gameauto.runner import TaskRunner

MARKERS = {'ww': 'DailyTask:Task completed\nall tasks completed\n',
           'ef': '任务[0]: entry=FixtureTask\n开始执行任务, 数量: 1\n'
                 '[2026-10-18 00:00:00.000][INF][Px1][msg=Tasker.Task.Starting] [details={"entry":"FixtureTask","task_id":1,"uuid":"test"}]\n'
                 '[2026-10-18 00:00:01.000][INF][Px1][msg=Tasker.Task.Succeeded] [details={"entry":"FixtureTask","task_id":1,"uuid":"test"}]\n'
                 'kind: tasks-completed\n',
           'nte': 'Successfully Executed Task, Exiting Game and App!\n'}


class FakeProcess:
    def __init__(self, code=0):
        self.code = code

    def poll(self):
        return self.code


class FakeBackend:
    def __init__(self, cfg, logger):
        self.cfg = cfg
        self.logger = logger
        self.launches = []
        self.stopped = 0
        self.ended = []
        self.shutdowns = 0
        self.ready_event = threading.Event()
        self.launched = threading.Event()
        self.block_ready = False
        self.expire = False
        self.codes = [0]
        self.write_logs = True
        self.launch_error = False
        self.calls = []
        self.control = None

    def ready(self, control):
        self.control = control
        self.ready_event.set()
        if self.expire:
            control.deadline = time.monotonic() - 1
            control.check()
        if self.block_ready:
            control.wait(30)

    def begin_game(self, spec, control):
        control.check()

    def launch(self, spec, control):
        if self.launch_error:
            raise OSError('cannot launch')
        self.launches.append(spec.key)
        if self.write_logs:
            path = Path(self.cfg[spec.prefix + '_log_dir']) / ('2026-10-12-1.log' if spec.key == 'ef' else 'ok-script.log')
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('a', encoding='utf-8') as stream:
                stream.write(MARKERS[spec.key])
        self.launched.set()
        return FakeProcess(self.codes[min(len(self.launches) - 1, len(self.codes) - 1)])

    def stop_process(self, process, keep_game=False):
        self.stopped += 1

    def end_game(self, spec):
        self.ended.append(spec.key)

    def shutdown(self, control):
        self.shutdowns += 1

    def recover(self, spec, context, control):
        return False

    def switcher(self, control):
        owner = self
        class Switcher:
            def logout(self, spec, accounts, ai=None):
                owner.calls.append('logout')
                return getattr(owner, 'current_account', accounts[1])

            def login(self, spec, target, current):
                owner.calls.append(target)
                owner.current_account = target
                return True
        return Switcher()


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.exe = self.root / 'engine.exe'
        self.exe.touch()
        cfg = {'report_log_path': str(self.root / 'reports'), 'network_check_enabled': False, 'process_start_wait': 0, 'retry_wait': 0, 'cleanup_wait_first': 0, 'cleanup_wait_check': 0, 'enable_maaend': False, 'enable_oknte': False}
        for prefix in ('okww', 'maaend', 'oknte'):
            cfg[prefix + '_exe'] = str(self.exe)
            cfg[prefix + '_log_dir'] = str(self.root / prefix)
        self.cfg = normalize_config(cfg, self.root)
        self.backends = []

    def make_runner(self, setup=None, **kwargs):
        def factory(cfg, logger):
            backend = FakeBackend(cfg, logger)
            self.backends.append(backend)
            if setup:
                setup(backend)
            return backend
        return TaskRunner(self.cfg, backend_factory=factory, lock_factory=lambda: InstanceLock(self.root / 'desktop.lock'), **kwargs)

    def finish(self, runner):
        self.assertTrue(runner.start())
        self.assertTrue(runner.join(3), 'Runner did not finish')
        self.assertFalse(runner.is_running())
        return runner.result

    def test_three_games_skipped_status_and_local_results(self):
        self.cfg['enable_maaend'] = self.cfg['enable_oknte'] = True
        runner = self.make_runner()
        self.assertEqual(self.finish(runner).status, Status.SUCCESS)
        self.assertEqual(self.backends[0].launches, ['ww', 'ef', 'nte'])
        self.assertEqual(self.backends[0].stopped, 3)
        self.assertEqual(json.loads(runner.report_path.read_text())['status'], 'success')

    def test_single_account_never_logs_out(self):
        runner = self.make_runner()
        result = self.finish(runner)
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual(self.backends[0].calls, [])
        self.assertEqual([t.status for t in result.tasks], [Status.SUCCESS, Status.SKIPPED, Status.SKIPPED])

    def test_stale_success_log_cannot_complete_new_run(self):
        directory = Path(self.cfg['okww_log_dir'])
        directory.mkdir()
        (directory / 'ok-script.log').write_text(MARKERS['ww'])
        runner = self.make_runner(lambda b: setattr(b, 'write_logs', False))
        self.assertEqual(self.finish(runner).status, Status.FAILED)
        self.assertIn('缺少完整任务完成标记', runner.result.tasks[0].error)

    def test_retry_counts_total_attempts_and_does_not_mark_run_failed(self):
        runner = self.make_runner(lambda b: setattr(b, 'codes', [9, 0]))
        result = self.finish(runner)
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual(result.tasks[0].attempt, 2)
        self.assertEqual(len(self.backends[0].launches), 2)
        self.assertTrue(result.tasks[0].warnings)

    def test_launch_exception_releases_running_state_and_lock(self):
        runner = self.make_runner(lambda b: setattr(b, 'launch_error', True))
        self.assertEqual(self.finish(runner).status, Status.FAILED)
        self.assertEqual(self.backends[0].ended, ['ww'])
        next_runner = self.make_runner()
        self.assertEqual(self.finish(next_runner).status, Status.SUCCESS)

    def test_callbacks_cannot_break_cleanup(self):
        def bad(*args):
            raise RuntimeError('view already closed')
        runner = self.make_runner(status_callback=bad, log_callback=bad, progress_callback=bad)
        self.assertEqual(self.finish(runner).status, Status.SUCCESS)
        self.assertEqual(self.backends[0].stopped, 1)

    def test_stop_interrupts_boot_wait_and_never_shuts_down(self):
        self.cfg['auto_shutdown'] = self.cfg['shutdown_on_failure'] = True
        ready = threading.Event()
        def setup(backend):
            backend.block_ready = True
            backend.ready_event = ready
        runner = self.make_runner(setup)
        runner.start()
        self.assertTrue(ready.wait(2))
        began = time.monotonic()
        runner.stop()
        self.assertTrue(runner.join(2))
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(runner.result.status, Status.CANCELLED)
        self.assertEqual(self.backends[0].shutdowns, 0)

    def test_stop_interrupts_watchdog_and_cleans_process(self):
        launched = threading.Event()
        def setup(backend):
            backend.codes = [None]
            backend.write_logs = False
            backend.launched = launched
        runner = self.make_runner(setup)
        runner.start()
        self.assertTrue(launched.wait(2))
        runner.stop()
        self.assertTrue(runner.join(2))
        self.assertEqual(runner.result.status, Status.CANCELLED)
        self.assertEqual(self.backends[0].stopped, 1)

    def test_global_timeout_never_shuts_down_even_when_failure_shutdown_enabled(self):
        self.cfg['auto_shutdown'] = self.cfg['shutdown_on_failure'] = True
        runner = self.make_runner(lambda b: setattr(b, 'expire', True))
        self.assertEqual(self.finish(runner).status, Status.TIMEOUT)
        self.assertEqual(self.backends[0].shutdowns, 0)

    def test_shutdown_requires_switch_and_success_policy(self):
        runner = self.make_runner()
        self.finish(runner)
        self.assertEqual(self.backends[0].shutdowns, 0)
        self.cfg['auto_shutdown'] = True
        runner = self.make_runner()
        self.finish(runner)
        self.assertEqual(self.backends[-1].shutdowns, 1)
        runner = self.make_runner(lambda b: setattr(b, 'launch_error', True))
        self.finish(runner)
        self.assertEqual(self.backends[-1].shutdowns, 0)

    def test_running_config_is_a_snapshot(self):
        runner = self.make_runner()
        self.cfg['enable_okww'] = False
        self.assertEqual(self.finish(runner).status, Status.SUCCESS)
        self.assertEqual(self.backends[0].launches, ['ww'])

    def test_duplicate_runners_cannot_control_same_desktop(self):
        ready = threading.Event()
        def setup(backend):
            backend.block_ready = True
            backend.ready_event = ready
        first = self.make_runner(setup)
        first.start()
        try:
            self.assertTrue(ready.wait(2))
            self.assertFalse(first.start())
            second = self.make_runner()
            self.assertEqual(self.finish(second).status, Status.FAILED)
            self.assertIn('占用桌面', second.result.error)
        finally:
            first.stop()
            self.assertTrue(first.join(2))

    def test_external_accounts_rotated_once_and_order_is_verified(self):
        self.cfg['okww_run_mode'] = 2
        self.cfg['okww_expected_accounts'] = ['1234', '5678', '9012']
        templates = self.root / 'templates'
        templates.mkdir()
        for name in ['power_btn', 'return_login_btn', 'login_btn', 'dropdown_arrow', 'acc_1234', 'acc_5678', 'acc_9012']:
            (templates / (name + '.png')).touch()
        self.cfg['switcher_template_dir'] = str(templates)
        runner = self.make_runner()
        result = self.finish(runner)
        self.assertEqual(result.status, Status.SUCCESS)
        self.assertEqual([t.account for t in result.tasks if t.game == 'ww'], ['5678', '9012', '1234'])
        self.assertEqual(self.backends[0].calls, ['logout', '9012', 'logout', '1234'])

    def test_ai_usage_summary_saved_to_report_and_history(self):
        usage = dict(requests=3, actions=1, skips=1, discarded=1, tokens=2176)
        runner = self.make_runner(lambda backend: setattr(backend, 'ai_usage', usage))
        result = self.finish(runner)
        self.assertEqual(result.ai_usage, usage)
        self.assertEqual(json.loads(runner.report_path.read_text(encoding='utf8'))['ai_usage'], usage)
        history = json.loads((self.root / 'reports/run_history.json').read_text(encoding='utf8'))
        self.assertEqual(history['runs'][-1]['ai_usage'], usage)

    def test_simulation_never_calls_external_integrations(self):
        self.cfg.update(auto_shutdown=True, enable_ai_assist=True, dingtalk_webhook='https://example.test/robot', send_detailed_dingtalk=True)
        runner = TaskRunner(self.cfg, simulate=True, lock_factory=lambda: InstanceLock(self.root / 'desktop.lock'))
        with patch('gameauto.runner.send_message', side_effect=AssertionError('unexpected notification')):
            self.assertEqual(self.finish(runner).status, Status.SUCCESS)
        self.assertIn('simulation', str(runner.report_path))
