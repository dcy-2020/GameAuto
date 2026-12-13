"""Mock all desktop IO; keep the installed PyDirectInput fail-safe check real."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameauto.adapters import GAMES
from gameauto.control import Cancelled
from gameauto.switcher import AccountSwitcher
from gameauto.windows import Desktop


class HandoffTests(unittest.TestCase):
    def setUp(self):
        import pydirectinput
        self.input = pydirectinput
        self.original_flags = (pydirectinput.FAILSAFE, list(pydirectinput.FAILSAFE_POINTS))
        self.assertTrue(pydirectinput.FAILSAFE)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.accounts = ['1234', '5678', '9012']
        self.names = ['power_btn', 'return_login_btn', 'login_btn', 'dropdown_arrow'] + ['acc_' + a for a in self.accounts]
        for name in self.names:
            (self.directory / (name + '.png')).touch()
        self.state = {'position': (0, 0), 'screen': 'world', 'account': '1234'}
        self.events = []
        self.points = {name: (200 + index * 50, 300) for index, name in enumerate(self.names)}
        self.control, self.logger = Mock(), Mock()
        self.desktop = Mock()
        self.desktop.activate.return_value = (42, (100, 100, 1380, 820))
        self.desktop.matches.return_value = True
        self.desktop.move_cursor_inside.side_effect = self.move_inside
        self.switcher = AccountSwitcher({'switcher_template_dir': str(self.directory)}, self.desktop, self.control, self.logger)
        self.gui = SimpleNamespace(ImageNotFoundException=type('ImageNotFoundException', (Exception,), {}),
                                   locateCenterOnScreen=Mock(side_effect=self.locate))
        for patcher in (patch.dict(sys.modules, {'pyautogui': self.gui}),
                        patch.object(pydirectinput, 'position', side_effect=lambda: self.state['position']),
                        patch.object(pydirectinput, 'press', side_effect=self.press),
                        patch.object(pydirectinput, 'click', side_effect=self.click)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.assert_flags_unchanged)

    def assert_flags_unchanged(self):
        self.assertEqual((self.input.FAILSAFE, list(self.input.FAILSAFE_POINTS)), self.original_flags)

    def move_inside(self, hwnd, bounds):
        # Exercise the production position-only Win32 boundary through a fake
        # SetCursorPos so the test cannot move the user's actual cursor.
        user32 = SimpleNamespace(SetCursorPos=Mock(side_effect=self.set_position))
        with patch('gameauto.windows.ctypes.windll', SimpleNamespace(user32=user32), create=True):
            Desktop.move_cursor_inside(self.desktop, hwnd, bounds)

    def set_position(self, x, y):
        self.state['position'] = (x, y)
        self.events.append(('move', (x, y)))
        return True

    def locate(self, path, **kwargs):
        name = Path(path).stem
        visible = {'world': [], 'menu': ['power_btn'], 'confirm': ['return_login_btn'],
                   'login': ['login_btn', 'dropdown_arrow', 'acc_' + self.state['account']],
                   'accounts': ['acc_' + account for account in self.accounts]}[self.state['screen']]
        if name in visible:
            x, y = self.points[name]
            return SimpleNamespace(x=x, y=y)
        return None

    def press(self, key):
        self.input.failSafeCheck()
        self.events.append(('press', key))
        if key == 'esc':
            self.state['screen'] = 'menu'

    def click(self, x, y):
        self.input.failSafeCheck()
        self.state['position'] = (x, y)
        self.events.append(('click', (x, y)))
        name = next(name for name, point in self.points.items() if point == (x, y))
        if name == 'power_btn':
            self.state['screen'] = 'confirm'
        elif name == 'return_login_btn':
            self.state['screen'] = 'login'
        elif name == 'dropdown_arrow':
            self.state['screen'] = 'accounts'
        elif name.startswith('acc_'):
            self.state.update(account=name[4:], screen='login')
        elif name == 'login_btn':
            self.state['screen'] = 'world'

    def test_corner_handoff_completes_logout_and_next_login(self):
        current = self.switcher.logout(GAMES[0], self.accounts)
        self.assertEqual(current, '1234')
        self.assertTrue(self.switcher.login(GAMES[0], '5678', current))
        self.assertEqual(self.state['account'], '5678')
        self.assertEqual(self.state['screen'], 'world')
        self.assertEqual(self.events[0], ('move', (740, 460)))
        self.desktop.move_cursor_inside.assert_called_once()
        self.logger.log.assert_called_once()

    def test_three_accounts_allow_one_handoff_after_each_engine_run(self):
        for current, target in zip(self.accounts, self.accounts[1:]):
            self.state.update(position=(0, 0), screen='world', account=current)
            self.assertEqual(self.switcher.logout(GAMES[0], self.accounts), current)
            self.assertTrue(self.switcher.login(GAMES[0], target, current))
        self.assertEqual(self.desktop.move_cursor_inside.call_count, 2)
        self.assertEqual(self.state['account'], '9012')

    def test_cursor_already_inside_does_not_move_at_handoff(self):
        self.state['position'] = (800, 500)
        self.assertEqual(self.switcher.logout(GAMES[0], self.accounts), '1234')
        self.desktop.move_cursor_inside.assert_not_called()
        self.logger.log.assert_not_called()

    def test_corner_reached_during_logout_still_aborts(self):
        # This happens after the one permitted handoff normalization.
        self.control.wait.side_effect = lambda seconds: self.state.update(position=(0, 0))
        with self.assertRaises(self.input.FailSafeException):
            self.switcher.logout(GAMES[0], self.accounts)
        self.desktop.move_cursor_inside.assert_called_once()
        self.assertEqual([event for event in self.events if event[0] == 'click'], [])

    def test_corner_reached_during_login_is_not_normalized(self):
        self.state.update(position=(0, 0), screen='login')
        with self.assertRaises(self.input.FailSafeException):
            self.switcher.login(GAMES[0], '5678', '1234')
        self.desktop.move_cursor_inside.assert_not_called()
        self.assertEqual(self.events, [])

    def test_new_corner_during_activation_is_an_emergency_stop(self):
        self.state['position'] = (800, 500)
        def activate(*args):
            self.state['position'] = (0, 0)
            return 42, (100, 100, 1380, 820)
        self.desktop.activate.side_effect = activate
        with self.assertRaises(self.input.FailSafeException):
            self.switcher.logout(GAMES[0], self.accounts)
        self.desktop.move_cursor_inside.assert_not_called()
        self.assertEqual(self.events, [])

    def test_user_moved_away_from_inherited_corner_is_not_repositioned(self):
        def activate(*args):
            self.state['position'] = (500, 400)
            return 42, (100, 100, 1380, 820)
        self.desktop.activate.side_effect = activate
        self.switcher._prepare_input_handoff(GAMES[0])
        self.desktop.move_cursor_inside.assert_not_called()

    def test_cancellation_before_handoff_prevents_all_desktop_actions(self):
        self.control.check.side_effect = Cancelled('用户停止')
        with self.assertRaises(Cancelled):
            self.switcher.logout(GAMES[0], self.accounts)
        self.desktop.activate.assert_not_called()
        self.assertEqual(self.events, [])

    def test_cancellation_after_activation_prevents_reposition(self):
        self.control.check.side_effect = [None, Cancelled('用户停止')]
        with self.assertRaises(Cancelled):
            self.switcher.logout(GAMES[0], self.accounts)
        self.desktop.move_cursor_inside.assert_not_called()
        self.assertEqual(self.events, [])

    def test_lost_or_moved_window_prevents_reposition_and_input(self):
        self.desktop.matches.return_value = False
        with self.assertRaisesRegex(RuntimeError, '窗口状态已变化'):
            self.switcher.logout(GAMES[0], self.accounts)
        self.assertEqual(self.events, [])

    def test_missing_game_window_prevents_all_cursor_and_key_actions(self):
        self.desktop.activate.side_effect = RuntimeError('没有找到属于当前游戏的窗口')
        with self.assertRaisesRegex(RuntimeError, '没有找到'):
            self.switcher.logout(GAMES[0], self.accounts)
        self.desktop.move_cursor_inside.assert_not_called()
        self.assertEqual(self.events, [])

    def test_cursor_still_at_corner_after_move_is_not_retried(self):
        self.desktop.move_cursor_inside.side_effect = lambda *args: None
        with self.assertRaises(self.input.FailSafeException):
            self.switcher.logout(GAMES[0], self.accounts)
        self.desktop.move_cursor_inside.assert_called_once()
        self.assertEqual(self.events, [])


class CursorBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.desktop = Desktop.__new__(Desktop)
        self.desktop.matches = Mock(return_value=True)
        self.api = SimpleNamespace(SetCursorPos=Mock(return_value=True))
        patcher = patch('gameauto.windows.ctypes.windll', SimpleNamespace(user32=self.api), create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_negative_monitor_coordinates_move_to_window_interior(self):
        self.desktop.move_cursor_inside(42, (-1920, 0, 0, 1080))
        self.api.SetCursorPos.assert_called_once_with(-960, 540)

    def test_invalid_or_tiny_bounds_prevent_cursor_motion(self):
        for bounds in ((0, 0, 0, 1080), (10, 10, 5, 5), (0, 0, 2, 100)):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(RuntimeError, '窗口过小'):
                self.desktop.move_cursor_inside(42, bounds)
        self.api.SetCursorPos.assert_not_called()

    def test_rejected_native_cursor_move_is_not_silently_accepted(self):
        self.api.SetCursorPos.return_value = False
        with self.assertRaisesRegex(RuntimeError, '无法将鼠标'):
            self.desktop.move_cursor_inside(42, (100, 100, 1380, 820))

    def test_foreground_or_bounds_change_prevents_native_move(self):
        self.desktop.matches.return_value = False
        with self.assertRaisesRegex(RuntimeError, '窗口状态已变化'):
            self.desktop.move_cursor_inside(42, (100, 100, 1380, 820))
        self.api.SetCursorPos.assert_not_called()
