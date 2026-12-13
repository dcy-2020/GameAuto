"""Template account switching with cancellable waits and target-window checks."""
import time
from pathlib import Path


class AccountSwitcher:
    def __init__(self, config, desktop, control, logger):
        self.config, self.desktop, self.control, self.logger = config, desktop, control, logger
        self.directory = Path(config["switcher_template_dir"])

    def _prepare_input_handoff(self, spec):
        import pydirectinput
        self.control.check()
        initial = tuple(pydirectinput.position())
        hwnd, bounds = self.desktop.activate(spec, self.control)
        self.control.check()
        # ok-ww can leave its cursor at (0, 0). Normalize that inherited state
        # once at the engine handoff; never disable or retry a later fail-safe.
        if (pydirectinput.FAILSAFE and initial in pydirectinput.FAILSAFE_POINTS
                and tuple(pydirectinput.position()) == initial):
            self.desktop.move_cursor_inside(hwnd, bounds)
            self.logger.log("鸣潮接管切号：已将保护角落中的鼠标移至游戏窗口内，紧急停止保护保持启用")
        self.control.check()
        pydirectinput.failSafeCheck()

    def locate(self, spec, name):
        import pyautogui
        self.control.check()
        image = self.directory / (name + ".png")
        if not image.is_file():
            raise RuntimeError(f"缺少模板 {name}.png")
        hwnd, bounds = self.desktop.activate(spec, self.control)
        left, top, right, bottom = bounds
        try:
            point = pyautogui.locateCenterOnScreen(str(image), confidence=0.85, region=(left, top, right - left, bottom - top))
            return (point, hwnd, bounds) if point else None
        except pyautogui.ImageNotFoundException:
            return None

    def wait_image(self, spec, name, timeout=30, click=False):
        import pydirectinput
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            self.control.check()
            found = self.locate(spec, name)
            if found:
                point, hwnd, bounds = found
                if not click:
                    return True
                self.control.check()
                if self.desktop.matches(hwnd, bounds):
                    pydirectinput.click(int(point.x), int(point.y))
                    self.control.wait(1)
                    return True
            self.control.wait(0.25)
        return False

    def logout(self, spec, accounts, ai=None):
        import pydirectinput
        self._prepare_input_handoff(spec)
        assisted = False
        for _ in range(6):
            self.control.check()
            if self.locate(spec, "power_btn"):
                break
            hwnd, bounds = self.desktop.activate(spec, self.control)
            self.control.check()
            if self.desktop.matches(hwnd, bounds):
                pydirectinput.press("esc")
            self.control.wait(2)
            if ai and not assisted and not self.locate(spec, "power_btn"):
                assisted = True
                ai(spec, "鸣潮大世界菜单被遮挡时只可关闭无风险公告。看见退出、登录或账号选择时必须 skip", self.control)
            if self.locate(spec, "power_btn"):
                break
        else:
            raise RuntimeError("无法定位鸣潮 ESC 菜单")
        for name in ("power_btn", "return_login_btn"):
            if not self.wait_image(spec, name, 8, click=True):
                raise RuntimeError(f"账号登出失败: {name}")
        if not self.wait_image(spec, "login_btn", 45):
            raise RuntimeError("返回登录界面超时")
        matches = [acc for acc in accounts if self.locate(spec, "acc_" + acc)]
        if len(matches) != 1:
            raise RuntimeError("无法唯一识别当前账号，请检查账号截图模板")
        return matches[0]

    def login(self, spec, target, current):
        if target != current:
            if not self.wait_image(spec, "dropdown_arrow", 8, click=True):
                return False
            if not self.wait_image(spec, "acc_" + target, 8, click=True):
                return False
        # Verify the selected account before committing the login click.
        if not self.locate(spec, "acc_" + target):
            return False
        return self.wait_image(spec, "login_btn", 8, click=True)
