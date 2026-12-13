import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Cancelled
from gameauto.logs import LogTail
from gameauto.maa import MaaRestart
from gameauto.models import RunResult, Status, TaskResult
from gameauto.runner import TaskRunner
from gameauto.windows import WindowsBackend, WindowsProcess
from test_maa_evidence import event
from test_maa_monitoring_fix import Clock, FastControl


EF = GAMES[1]
UPDATE = ('[2026-10-18 16:59:56][INFO][mxu_lib::commands::update] apply_full_update success\n'
          '[2026-10-18 16:59:58][INFO][mxu_lib] [exit] Exit requested, code=Some(2147483647)\n')
START = '[2026-10-18 16:59:58][INFO][mxu::startup] [startup] 进程启动 elevated=true (pid=42)\n'


class EndfieldCleanupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.version = self.root / '1.6.0'
        self.version.mkdir()
        self.cfg = normalize_config({
            'ef_game_exe': str(self.root / 'games/Arknights Endfield/Endfield.exe'),
            'maaend_path': str(self.root), 'maaend_exe': str(self.root / 'MaaEnd.exe'),
            'maaend_log_dir': str(self.root), 'enable_ai_assist': False, 'process_start_wait': 0})
        self.clock = Clock()
        self.control = FastControl(clock=self.clock)
        self.backend = WindowsBackend.__new__(WindowsBackend)
        self.backend.config, self.backend.logger, self.backend.owned = self.cfg, Mock(), {}
        self.backend.psutil = SimpleNamespace(NoSuchProcess=ProcessLookupError, AccessDenied=PermissionError)
        self.runtime = self.root / 'mxu-tauri.log'
        self.born = datetime.fromisoformat('2026-10-18 16:59:58').timestamp()
        self.child = self.fake(42, self.cfg['maaend_exe'])
        self.child.cmdline.return_value = EF.command(self.cfg)
        self.backend.psutil.Process = lambda pid: self.child if pid == 42 else self.missing()
        self.parent = Mock(pid=17)
        self.parent.poll.return_value = 0

    @staticmethod
    def missing():
        raise ProcessLookupError()

    def fake(self, pid, path):
        proc = Mock(pid=pid, info={'exe': str(path)})
        proc.exe.return_value = str(path)
        proc.create_time.return_value = self.born + .4
        proc.children.return_value = []
        return proc

    def monitor(self):
        tail = LogTail(lambda: [self.runtime])
        tail.arm()
        process = WindowsProcess(self.parent, self.backend, EF, self.born - 10)
        process.restart = MaaRestart(tail, process.launched_at)
        return process

    def test_only_fresh_success_and_restart_are_eligible(self):
        self.runtime.write_text(UPDATE + START, encoding='utf8')
        process = self.monitor()
        with self.runtime.open('a', encoding='utf8') as stream:
            stream.write(START + UPDATE.replace('2147483647', '0') + START)
        with patch('gameauto.windows.time.monotonic', self.clock), patch('gameauto.windows.open_process_handle') as op:
            self.assertFalse(process.follow_update(self.control))
            op.assert_not_called()
        self.assertEqual(self.clock.now, 0)

    def test_missing_replacement_expires_once_and_never_reuses_old_log(self):
        process = self.monitor()
        self.runtime.write_text(UPDATE, encoding='utf8')
        with patch('gameauto.windows.time.monotonic', self.clock):
            self.assertFalse(process.follow_update(self.control))
            self.assertFalse(process.follow_update(self.control))
        self.assertEqual(self.clock.now, 20)

    def test_wrong_binary_instance_or_birth_never_adopted(self):
        for field, value in [('exe', str(self.root / 'other/MaaEnd.exe')),
                             ('cmdline', ['MaaEnd.exe', '--autostart']), ('create_time', self.born - 1)]:
            with self.subTest(field=field), patch('gameauto.windows.time.monotonic', self.clock), \
                    patch('gameauto.windows.open_process_handle') as op:
                process = self.monitor()
                with self.runtime.open('a', encoding='utf8') as f:
                    f.write(UPDATE + START)
                with patch.object(self.child, field, return_value=value):
                    self.assertFalse(process.follow_update(self.control))
                self.assertFalse(process.engines)
                op.assert_not_called()

    def test_restart_wait_honors_stop(self):
        process = self.monitor()
        self.runtime.write_text(UPDATE, encoding='utf8')
        self.control.stop.set()
        with self.assertRaises(Cancelled):
            process.follow_update(self.control)

    def test_runner_waits_for_new_process_and_uses_only_its_task_evidence(self):
        def poll(_):
            if self.clock.now < 1:
                return None
            prefix = '2026-10-18 17:00:01 '
            (self.root / '2026-10-18.log').write_text(
                prefix + '任务[0]: entry=DailyRewardStart\n' + prefix + '开始执行任务, 数量: 1\n'
                + prefix + 'kind: tasks-completed\n', encoding='utf8')
            (self.root / 'maafw.log').write_text('\n'.join([
                event('Failed', pid=17), event('Starting'), event('Succeeded', second=2)]) + '\n', encoding='utf8')
            return 0

        def spawn(*args, **kwargs):
            self.runtime.write_text(UPDATE, encoding='utf8')
            return self.parent

        def wait(seconds):
            if seconds == .5 and not self.clock.now:
                with self.runtime.open('a', encoding='utf8') as stream:
                    stream.write(START)
            self.clock.now += seconds

        runner = TaskRunner.__new__(TaskRunner)
        runner.cfg, runner.backend, runner.simulate = self.cfg, self.backend, False
        runner.control, runner.logger, runner._progress = self.control, Mock(), Mock()
        with patch('gameauto.windows.subprocess.Popen', side_effect=spawn), \
                patch('gameauto.windows.time.time', return_value=self.born - 10), \
                patch('gameauto.windows.time.monotonic', self.clock), \
                patch('gameauto.windows.open_process_handle', return_value=900), \
                patch('gameauto.windows.handle_exit_code', side_effect=poll), \
                patch.object(self.backend, 'stop_process') as stop, patch.object(FastControl, 'wait', side_effect=wait):
            result = runner._attempt(EF, '', 1, 2)
        self.assertEqual((result.status, result.progress, result.attempt), (Status.SUCCESS, 1, 2), result.error)
        self.assertGreaterEqual(self.clock.now, 1)
        self.assertIn((42, self.born + .4), self.backend.owned)
        self.assertEqual(stop.call_args.args[0].engine_handles, {(42, self.born + .4): 900})

    def test_late_game_launcher_and_orphan_but_not_other_installation(self):
        delayed = [(6, self.fake(10, self.version / 'Games.exe')),
                   (7, self.fake(11, self.version / 'QtWebEngineProcess.exe')),
                   (20, self.fake(12, self.cfg['ef_game_exe'])),
                   (24, self.fake(13, self.root / 'Launcher.exe')),
                   (0, self.fake(14, self.root / 'other/Endfield.exe')),
                   (0, self.fake(15, self.root / 'other/Games.exe')),
                   (1, self.fake(16, self.cfg['ef_game_exe']))]
        closed = []
        self.backend.psutil.process_iter = lambda attrs: [
            p for when, p in delayed if when <= self.clock.now and p.pid not in closed]
        self.backend._terminate = lambda procs: closed.extend(p.pid for p in procs)
        with patch('gameauto.windows.time.monotonic', self.clock), patch('gameauto.windows.time.sleep', self.control.wait), \
                patch('gameauto.windows.process_exit_code', side_effect=lambda p: 0 if p.pid == 16 else None):
            self.backend.end_game(EF)
        self.assertEqual(closed, [10, 11, 12, 13])
        self.assertEqual(self.clock.now, 25)

    def test_persistent_residue_reported_even_after_task_success(self):
        stuck = self.fake(101, self.cfg['ef_game_exe'])
        self.backend.psutil.process_iter = lambda attrs: [stuck]
        self.backend._terminate = Mock(side_effect=PermissionError())
        self.backend.begin_game = Mock()
        runner = TaskRunner.__new__(TaskRunner)
        runner.cfg, runner.backend, runner.simulate = self.cfg, self.backend, False
        task = TaskResult('ef', Status.SUCCESS, round=1)
        runner.result = RunResult(Status.RUNNING, tasks=[task])
        runner.control, runner.logger, runner._progress = self.control, Mock(), Mock()
        runner._retry = Mock(return_value=task)
        with patch('gameauto.windows.time.monotonic', self.clock), patch('gameauto.windows.time.sleep', self.control.wait), \
                patch('gameauto.windows.process_exit_code', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'PID 101'):
                runner._game(EF, 1)
        self.assertEqual(task.status, Status.FAILED)
        self.assertIn('PID 101', task.error)
        self.assertEqual(self.clock.now, 25)

    def test_denied_launcher_does_not_block_game_exit(self):
        game = self.fake(1, self.cfg['ef_game_exe'])
        launcher = self.fake(2, self.version / 'Games.exe')
        alive = [game, launcher]
        self.backend.psutil.process_iter = lambda attrs: list(alive)

        def terminate(batch):
            if launcher in batch:
                raise PermissionError()
            alive.remove(game)

        self.backend._terminate = terminate
        with patch('gameauto.windows.time.monotonic', self.clock), patch('gameauto.windows.time.sleep', self.control.wait), \
                patch('gameauto.windows.process_exit_code', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Games.exe PID 2'):
                self.backend.end_game(EF)
        self.assertEqual(alive, [launcher])
