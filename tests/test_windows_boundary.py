import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.config import normalize_config
from gameauto.control import Control
from gameauto.windows import WindowsBackend, WindowsProcess


class WindowsBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.backend = WindowsBackend.__new__(WindowsBackend)
        self.backend.config = normalize_config({'okww_path': str(self.root / 'tools'), 'okww_exe': str(self.root / 'tools/ok-ww.exe'), 'ww_game_exe': str(self.root / 'game/Game.exe')})
        self.backend.logger = Mock()
        self.backend.owned = {}
        self.backend.psutil = SimpleNamespace(Process=Mock(), process_iter=Mock(return_value=[]), NoSuchProcess=ProcessLookupError, AccessDenied=PermissionError)
        self.backend.desktop = Mock()
        self.backend.desktop.windows.return_value = []
        handle_patch = patch('gameauto.windows.open_process_handle', return_value=None)
        handle_patch.start()
        self.addCleanup(handle_patch.stop)

    def test_spawn_uses_local_cwd_and_argument_vector(self):
        child = Mock()
        child.pid = 123
        child.create_time.return_value = 100
        child.exe.return_value = self.backend.config['okww_exe']
        child.children.return_value = []
        self.backend.psutil.Process.return_value = child
        popen = Mock(pid=123)
        before = Path.cwd()
        with patch('gameauto.windows.subprocess.Popen', return_value=popen) as spawn:
            self.backend.launch(GAMES[0], Control())
        self.assertEqual(Path.cwd(), before)
        self.assertEqual(spawn.call_args.args[0], [self.backend.config['okww_exe'], '-t', '1', '-e'])
        self.assertFalse(spawn.call_args.kwargs['shell'])
        self.assertEqual(spawn.call_args.kwargs['cwd'], self.backend.config['okww_path'])

    def test_cleanup_matches_exact_executable_not_name_or_title(self):
        right = SimpleNamespace(info={'exe': str(self.root / 'tools/ok-ww.exe')}, pid=1)
        wrong = SimpleNamespace(info={'exe': str(self.root / 'other/ok-ww.exe')}, pid=2)
        self.backend.psutil.process_iter.return_value = [right, wrong]
        self.assertEqual(self.backend.matching(self.backend.config['okww_exe']), [right])
        self.assertEqual(self.backend.matching(''), [])

    def test_keep_game_preserves_client_during_account_switch(self):
        self.backend.owned = {(11, 100): ('ww', str(self.root / 'tools/ok-ww.exe')), (12, 101): ('ww', str(self.root / 'game/Game.exe'))}
        procs = {}
        for pid, born in ((11, 100), (12, 101)):
            p = Mock(pid=pid)
            p.create_time.return_value = born
            procs[pid] = p
        self.backend.psutil.Process.side_effect = lambda pid: procs[pid]
        process = SimpleNamespace(spec=GAMES[0], capture=Mock(), poll=Mock(return_value=0), popen=Mock(pid=11))
        process.popen.poll.return_value = 0
        self.backend._terminate = Mock()
        self.backend.stop_process(process, keep_game=True)
        self.assertEqual([p.pid for p in self.backend._terminate.call_args.args[0]], [11])

    def test_pid_reuse_is_not_terminated(self):
        self.backend.owned = {(11, 100): ('ww', str(self.root / 'tools/ok-ww.exe'))}
        replacement = Mock(pid=11)
        replacement.create_time.return_value = 999
        self.backend.psutil.Process.return_value = replacement
        process = SimpleNamespace(spec=GAMES[0], capture=Mock(), poll=Mock(return_value=0), popen=Mock(pid=11))
        process.popen.poll.return_value = 0
        self.backend._terminate = Mock()
        self.backend.stop_process(process)
        self.assertEqual(self.backend._terminate.call_args.args[0], [])

    def runtime(self, pid=124, born=101, main=True):
        child = Mock(pid=pid)
        child.create_time.return_value = born
        child.exe.return_value = str(self.root / 'tools/data/apps/ok-ww/python/python.exe')
        child.cmdline.return_value = [child.exe(), str(self.root / 'tools/data/apps/ok-ww/working/main.py' if main else self.root / 'tools/helper.py')]
        child.children.return_value = []
        child.info = {'pid': pid, 'exe': child.exe(), 'create_time': born}
        return child

    def launcher(self, children=(), code=15):
        root = Mock(pid=123)
        root.create_time.return_value = 100
        root.exe.return_value = self.backend.config['okww_exe']
        root.children.return_value = list(children)
        popen = Mock(pid=123)
        popen.poll.return_value = code
        procs = {123: root, **{p.pid: p for p in children}}
        self.backend.psutil.Process.side_effect = lambda pid: procs[pid]
        return root, popen, procs

    def test_normal_launcher_exit_15_does_not_abort_live_engine(self):
        child = self.runtime()
        _, popen, _ = self.launcher([child])
        process = WindowsProcess(popen, self.backend, GAMES[0], 100)
        with patch('gameauto.windows.process_exit_code', return_value=None):
            self.assertIsNone(process.poll())
            self.assertIsNone(process.poll())
        self.assertEqual(self.backend.logger.log.call_count, 1)

    def test_runtime_found_after_launcher_exited_between_polls(self):
        child = self.runtime()
        _, popen, procs = self.launcher()
        procs[child.pid] = child
        self.backend.psutil.process_iter.return_value = [child]
        process = WindowsProcess(popen, self.backend, GAMES[0], 100)
        with patch('gameauto.windows.process_exit_code', return_value=None):
            self.assertIsNone(process.poll())
        self.assertIn((child.pid, 101), process.engines)

    def test_old_runtime_and_helper_are_not_adopted(self):
        old, helper = self.runtime(born=99), self.runtime(pid=125, main=False)
        _, popen, procs = self.launcher()
        procs.update({old.pid: old, helper.pid: helper})
        self.backend.psutil.process_iter.return_value = [old, helper]
        process = WindowsProcess(popen, self.backend, GAMES[0], 100)
        self.assertEqual(process.poll(), 15)
        self.assertEqual(process.engines, {})

    def test_real_runtime_crash_preserves_its_exit_code(self):
        child = self.runtime()
        _, popen, _ = self.launcher([child])
        process = WindowsProcess(popen, self.backend, GAMES[0], 100)
        with patch('gameauto.windows.process_exit_code', return_value=7):
            self.assertEqual(process.poll(), 7)

    def test_maaend_does_not_use_launcher_handoff(self):
        child = self.runtime()
        _, popen, _ = self.launcher([child])
        process = WindowsProcess(popen, self.backend, GAMES[1], 100)
        self.assertEqual(process.poll(), 15)

    def test_terminated_pid_retained_by_handle_is_not_cleanup_failure(self):
        process = Mock(pid=123)
        process.create_time.return_value = 100
        self.backend.psutil.Process.return_value = process
        with patch('gameauto.windows.process_exit_code', return_value=15):
            self.backend._terminate([process])
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_cleanup_does_not_wait_for_reused_pid(self):
        original = Mock(pid=123)
        original.create_time.return_value = 100
        replacement = Mock(pid=123)
        replacement.create_time.return_value = 200
        self.backend.psutil.Process.return_value = replacement
        with patch('gameauto.windows.process_exit_code', return_value=None):
            self.assertEqual(self.backend._wait_exit([original], 0), [])

    def test_ww_restores_game_window_when_it_appears(self):
        _, popen, _ = self.launcher(code=None)
        process = WindowsProcess(popen, self.backend, GAMES[0], 100)
        self.backend.desktop.windows.side_effect = [[], [456], [456]]
        process.poll()
        self.backend.desktop.activate.assert_not_called()
        process.poll()
        process.poll()
        self.backend.desktop.activate.assert_called_once_with(GAMES[0])
