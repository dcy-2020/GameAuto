"""Optional Windows boundary; importing the core never imports desktop libraries."""
import ctypes
import os
import socket
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from .ai import AIAssistant, interruptible_call
from .logs import LogTail
from .maa import MaaRestart


def no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def process_api():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel


def open_process_handle(pid):
    handle = process_api().OpenProcess(0x00100000 | 0x1000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: PID no longer exists.
            return None
        raise ctypes.WinError(error)
    return handle


def handle_exit_code(handle):
    kernel = process_api()
    state = kernel.WaitForSingleObject(handle, 0)
    if state == 258:  # WAIT_TIMEOUT: still running.
        return None
    code = wintypes.DWORD()
    if state != 0 or not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
        raise ctypes.WinError(ctypes.get_last_error())
    return code.value


def process_exit_code(process):
    """Check termination even when Windows retains a PID with open handles."""
    if os.name != "nt":
        try:
            return process.wait(timeout=0)
        except subprocess.TimeoutExpired:
            return None
    handle = open_process_handle(process.pid)
    if handle is None:
        return 0
    try:
        return handle_exit_code(handle)
    finally:
        process_api().CloseHandle(handle)


class Desktop:
    def __init__(self, config, allowed_pids=None, is_game_pid=None):
        self.config = config
        self.allowed_pids = allowed_pids or (lambda spec: set())
        self.is_game_pid = is_game_pid or (lambda spec, pid: False)
        # HWND is pointer-sized; ctypes' default int return is wrong on x64.
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.SetActiveWindow.argtypes = [wintypes.HWND]
        user32.SetActiveWindow.restype = wintypes.HWND
        user32.SetFocus.argtypes = [wintypes.HWND]
        user32.SetFocus.restype = wintypes.HWND
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, wintypes.WPARAM]
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]

    def windows(self, spec):
        user32 = ctypes.windll.user32
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        windows = []
        allowed = self.allowed_pids(spec)

        def visit(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                size = user32.GetWindowTextLengthW(hwnd)
                title = ctypes.create_unicode_buffer(size + 1)
                user32.GetWindowTextW(hwnd, title, size + 1)
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in allowed and any(word in title.value.lower() for word in spec.window_words):
                    windows.append(hwnd)
            return True

        callback = callback_type(visit)
        user32.EnumWindows(callback, 0)
        return windows

    def bounds(self, hwnd):
        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise RuntimeError("无法读取游戏窗口位置")
        if rect.right <= rect.left or rect.bottom <= rect.top:
            raise RuntimeError("游戏窗口尺寸无效")
        return rect.left, rect.top, rect.right, rect.bottom

    def ai_target(self, spec):
        # AI never raises another window, sends Alt or captures the desktop.
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not self.is_game_pid(spec, pid.value):
            return None
        rect, origin = wintypes.RECT(), wintypes.POINT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)) or not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None
        if rect.right < 64 or rect.bottom < 64 or user32.GetForegroundWindow() != hwnd:
            return None
        return hwnd, (origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom)

    @staticmethod
    def ai_point_matches(hwnd, x, y):
        user32 = ctypes.windll.user32
        # PyDirectInput maps absolute clicks to the primary display.
        if not (0 <= x < user32.GetSystemMetrics(0) and 0 <= y < user32.GetSystemMetrics(1)):
            return False
        hit = user32.WindowFromPoint(wintypes.POINT(x, y))
        return bool(hit and user32.GetAncestor(hit, 2) == hwnd and user32.GetForegroundWindow() == hwnd)

    def _wait_foreground(self, hwnd, seconds, control):
        until = time.monotonic() + seconds
        while True:
            if control:
                control.check()
            if ctypes.windll.user32.GetForegroundWindow() == hwnd:
                return True
            remaining = until - time.monotonic()
            if remaining <= 0:
                return False
            if control:
                control.wait(min(0.05, remaining))
            else:
                time.sleep(min(0.05, remaining))

    def _attach_and_activate(self, hwnd):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        current = kernel32.GetCurrentThreadId()
        foreground = user32.GetForegroundWindow()
        threads = {user32.GetWindowThreadProcessId(hwnd, None)}
        if foreground:
            threads.add(user32.GetWindowThreadProcessId(foreground, None))
        attached = []
        try:
            for thread in threads - {0, current}:
                if user32.AttachThreadInput(current, thread, True):
                    attached.append(thread)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetActiveWindow(hwnd)
            user32.SetFocus(hwnd)
        finally:
            # Do not leave the game's input queue attached, even on failure.
            for thread in reversed(attached):
                user32.AttachThreadInput(current, thread, False)

    def activate(self, spec, control=None):
        if control:
            control.check()
        windows = self.windows(spec)
        if not windows:
            raise RuntimeError("没有找到属于当前游戏的窗口；请配置游戏本体路径")
        user32 = ctypes.windll.user32
        hwnd = windows[0]
        if user32.GetForegroundWindow() == hwnd:
            return hwnd, self.bounds(hwnd)
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        wait = min(3, max(0, self.config.get("window_activate_wait", 2)))
        if self._wait_foreground(hwnd, min(0.15, wait), control):
            return hwnd, self.bounds(hwnd)
        if control:
            control.check()
        self._attach_and_activate(hwnd)
        if self._wait_foreground(hwnd, wait, control):
            return hwnd, self.bounds(hwnd)
        # Preserve the legacy launcher's foreground unlock fallback.
        # Keep Alt paired; never release an Alt key already held by the user.
        if not user32.GetAsyncKeyState(0x12) & 0x8000:
            try:
                user32.keybd_event(0x12, 0, 0, 0)
            finally:
                user32.keybd_event(0x12, 0, 2, 0)
        self._attach_and_activate(hwnd)
        if self._wait_foreground(hwnd, wait, control):
            return hwnd, self.bounds(hwnd)
        raise RuntimeError("Windows 拒绝切换前台窗口（已等待并重试；请检查桌面会话是否可交互）")

    def matches(self, hwnd, bounds):
        return ctypes.windll.user32.GetForegroundWindow() == hwnd and self.bounds(hwnd) == bounds

    def move_cursor_inside(self, hwnd, bounds):
        """One position-only move for an engine handoff, with no input click."""
        left, top, right, bottom = bounds
        if right - left < 3 or bottom - top < 3:
            raise RuntimeError("游戏窗口过小，无法安全接管鼠标")
        if not self.matches(hwnd, bounds):
            raise RuntimeError("游戏窗口状态已变化，停止接管鼠标")
        if not ctypes.windll.user32.SetCursorPos((left + right) // 2, (top + bottom) // 2):
            raise RuntimeError("无法将鼠标移至游戏窗口内")


class WindowsProcess:
    def __init__(self, popen, backend, spec, launched_at=None):
        self.popen, self.backend, self.spec = popen, backend, spec
        self.launched_at = time.time() if launched_at is None else launched_at
        self.members = {}
        self.engines = {}
        self.engine_handles = {}
        self.restart = None
        self.handoff_logged = False
        self.activated = False
        self.activate_until = time.monotonic() + 120
        self.activation_warned = False
        self.capture()

    def _runtime(self, process, exe):
        # PyAppify's GUI runtime survives its launcher. Limit adoption to this
        # tool's Python executing its main.py, never an unrelated Python/game.
        if self.spec.key not in ("ww", "nte"):
            return False
        tool_dir = Path(self.backend.config[self.spec.prefix + "_path"]).resolve()
        if Path(exe).name.lower() not in ("python.exe", "pythonw.exe") or not Path(exe).is_relative_to(tool_dir):
            return False
        for arg in process.cmdline()[1:]:
            path = Path(arg)
            if path.name.lower() == "main.py" and path.is_absolute() and path.is_relative_to(tool_dir):
                return True
        return False

    def _remember(self, process):
        try:
            identity = (process.pid, process.create_time())
            exe = process.exe()
            self.members[identity] = process
            self.backend.remember(process, self.spec)
            if identity not in self.engines and self._runtime(process, exe):
                self.engines[identity] = process
                if os.name == "nt":
                    handle = open_process_handle(process.pid)
                    if handle is not None:
                        self.engine_handles[identity] = handle
        except (self.backend.psutil.NoSuchProcess, self.backend.psutil.AccessDenied):
            pass

    def capture(self):
        psutil = self.backend.psutil
        if self.spec.key != 'ef' or not self.engines:
            try:
                root = psutil.Process(self.popen.pid)
                self._remember(root)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        for (pid, born), root in list(self.members.items()):
            try:
                if psutil.Process(pid).create_time() == born:
                    for child in root.children(recursive=True):
                        self._remember(child)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if self.spec.key in ("ww", "nte"):
            # A launcher can exit between watchdog polls. Its children may no
            # longer be returned by children(), so identify the newly started
            # runtime by exact tool directory, creation time and script path.
            for process in psutil.process_iter(["pid", "exe", "create_time"]):
                try:
                    exe = process.info["exe"]
                    born = process.info["create_time"]
                    if exe and born is not None and born >= self.launched_at and self._runtime(process, exe):
                        self._remember(process)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

    def _activate_game(self):
        if self.spec.key != "ww" or self.activated or time.monotonic() >= self.activate_until:
            return
        if not self.backend.desktop.windows(self.spec):
            return
        try:
            self.backend.desktop.activate(self.spec)
            self.activated = True
        except RuntimeError as exc:
            if not self.activation_warned:
                self.backend.logger.log(f"鸣潮启动时激活窗口未成功: {exc}", "WARN")
                self.activation_warned = True

    def follow_update(self, control):
        """Follow an updated MaaEnd only when this run's Tauri log identifies it."""
        if not self.restart or self.engines:
            return False
        restart, self.restart = self.restart, None
        try:
            restart.read()
        except OSError as exc:
            self.backend.logger.log(f"MaaEnd 重启日志读取失败 ({type(exc).__name__})", "WARN")
            return False
        if not restart.updated:
            return False
        until = time.monotonic() + 20
        psutil = self.backend.psutil
        exe, *args = self.spec.command(self.backend.config)
        while True:
            control.check()
            pid = restart.pid
            if pid and pid != self.popen.pid:
                try:
                    child = psutil.Process(pid)
                    born = child.create_time()
                    if (restart.restart_time <= born <= restart.restart_time + 20
                            and born >= self.launched_at
                            and Path(child.exe()).resolve() == Path(exe).resolve()
                            and child.cmdline()[1:] == args):
                        identity = (pid, born)
                        handle = open_process_handle(pid)
                        if handle is not None:
                            self.engine_handles[identity] = handle
                            self.engines[identity] = child
                            self.launched_at = born
                            self.members.clear()
                            self._remember(child)
                            self.handoff_logged = True
                            self.backend.logger.log(f"终末地 MaaEnd 更新重启，继续监控同一任务实例 PID {pid}")
                            return True
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    pass
            if time.monotonic() >= until:
                self.backend.logger.log("MaaEnd 更新后未能确认同一任务实例，结束本次等待", "WARN")
                return False
            control.wait(0.5)
            if not pid:
                restart.read()
                if not restart.updated:
                    return False

    def poll(self):
        self.capture()
        self._activate_game()
        launcher_code = self.popen.poll()
        codes = []
        for (pid, born), process in self.engines.items():
            try:
                handle = self.engine_handles.get((pid, born))
                if handle is not None:
                    code = handle_exit_code(handle)
                else:
                    if self.backend.psutil.Process(pid).create_time() != born:
                        continue
                    code = process_exit_code(process)
            except self.backend.psutil.NoSuchProcess:
                continue
            if code is None:
                if launcher_code is not None and not self.handoff_logged:
                    self.backend.logger.log(f"{self.spec.label} 启动器已退出（{launcher_code}），继续监控运行进程 PID {pid}")
                    self.handoff_logged = True
                return None
            codes.append(code)
        if self.engines:
            # Completion is still decided by task logs. An engine's exit alone
            # never manufactures a successful task result.
            return next((code for code in codes if code), 0)
        return launcher_code

    def close(self):
        for handle in self.engine_handles.values():
            process_api().CloseHandle(handle)
        self.engine_handles.clear()


class WindowsBackend:
    def __init__(self, config, logger):
        if os.name != "nt":
            raise RuntimeError("真实游戏运行仅支持 Windows 10/11；可使用 --simulate 验证流程")
        import psutil
        self.psutil = psutil
        self.config, self.logger = config, logger
        self.owned = {}  # (pid, creation time) guards against PID reuse.
        self.desktop = Desktop(config, self.allowed_pids, self.is_game_pid)
        self.ai = AIAssistant(config, self.desktop, logger)
        self.ai_usage = self.ai.usage
        self.ai_calls = self.ai.calls

    def remember(self, process, spec):
        try:
            self.owned[(process.pid, process.create_time())] = (spec.key, process.exe())
        except (self.psutil.NoSuchProcess, self.psutil.AccessDenied):
            pass

    def matching(self, path):
        if not path:
            return []
        target = os.path.normcase(os.path.realpath(path))
        found = []
        for process in self.psutil.process_iter(["pid", "exe"]):
            try:
                if process.info["exe"] and os.path.normcase(os.path.realpath(process.info["exe"])) == target:
                    found.append(process)
            except (self.psutil.NoSuchProcess, self.psutil.AccessDenied):
                continue
        return found

    def is_game_pid(self, spec, pid):
        path = self.config.get(spec.game_exe_key)
        if not path or not pid:
            return False
        try:
            exe = self.psutil.Process(pid).exe()
            return bool(exe and Path(exe).resolve() == Path(path).resolve())
        except (self.psutil.NoSuchProcess, self.psutil.AccessDenied, OSError):
            return False

    def allowed_pids(self, spec):
        pids = set()
        for (pid, born), (game, _) in list(self.owned.items()):
            if game == spec.key:
                try:
                    if self.psutil.Process(pid).create_time() == born:
                        pids.add(pid)
                except self.psutil.NoSuchProcess:
                    pass
        pids.update(p.pid for p in self.matching(self.config[spec.game_exe_key]))
        return pids

    def _terminate(self, processes):
        processes = list({p.pid: p for p in processes if p.pid != os.getpid()}.values())
        for process in reversed(processes):
            try:
                if process_exit_code(process) is None:
                    process.terminate()
            except self.psutil.NoSuchProcess:
                pass
        alive = self._wait_exit(processes, 3)
        for process in alive:
            try:
                process.kill()
            except self.psutil.NoSuchProcess:
                pass
        alive = self._wait_exit(alive, 5)
        if alive:
            detail = ", ".join(f"PID {p.pid}" for p in alive)
            raise RuntimeError(f"部分受管进程未能退出: {detail}")

    def _wait_exit(self, processes, seconds):
        until = time.monotonic() + seconds
        pending = list(processes)
        while pending:
            alive = []
            for process in pending:
                try:
                    if self.psutil.Process(process.pid).create_time() != process.create_time():
                        continue
                    if process_exit_code(process) is None:
                        alive.append(process)
                except self.psutil.NoSuchProcess:
                    continue
            if not alive or time.monotonic() >= until:
                return alive
            pending = alive
            time.sleep(min(0.05, max(0, until - time.monotonic())))
        return []

    def begin_game(self, spec, control):
        control.check()
        targets = self.matching(self.config[spec.prefix + "_exe"]) + self.matching(self.config[spec.game_exe_key])
        for root in list(targets):
            try:
                targets.extend(root.children(recursive=True))
            except self.psutil.NoSuchProcess:
                pass
        self._terminate(targets)
        control.wait(self.config["cleanup_wait_first"])

    def launch(self, spec, control):
        control.check()
        command = spec.command(self.config)
        events = None
        if spec.key == 'ww':
            self.logger.log('鸣潮任务启动参数: ' + ' '.join(command[1:]))
        if spec.key == 'ef':
            runtime_log = Path(self.config['maaend_log_dir']) / 'mxu-tauri.log'
            events = LogTail(lambda: [runtime_log])
            try:
                events.arm()
            except OSError as exc:
                self.logger.log(f"MaaEnd 重启日志无法读取 ({type(exc).__name__})", "WARN")
                events = None
        launched_at = time.time()
        child_env = {k: v for k, v in os.environ.items()
                     if k.upper() not in ("OPENAI_API_KEY", "GAMEAUTO_AI_API_KEY", "DASHSCOPE_API_KEY",
                                          "DEEPSEEK_API_KEY", "GAMEAUTO_DINGTALK_WEBHOOK", "GAMEAUTO_DINGTALK_SECRET")}
        process = subprocess.Popen(command, cwd=self.config[spec.prefix + "_path"], shell=False,
                                   creationflags=no_window(), env=child_env)
        monitored = WindowsProcess(process, self, spec, launched_at)
        if events is not None:
            monitored.restart = MaaRestart(events, launched_at)
        return monitored

    def restore_login_foreground(self, spec, control):
        """Restore only an owned game window; never click a login button."""
        control.check()
        if spec.key != 'ww':
            raise RuntimeError('登录前台恢复仅适用于鸣潮')
        windows = self.desktop.windows(spec)
        if not windows:
            raise RuntimeError('没有找到属于当前游戏的窗口')
        hwnd = windows[0]
        bounds = self.desktop.bounds(hwnd)
        if self.desktop.matches(hwnd, bounds):
            return False
        control.check()
        hwnd, bounds = self.desktop.activate(spec, control)
        control.check()
        if not self.desktop.matches(hwnd, bounds):
            raise RuntimeError('游戏窗口未稳定保持前台')
        return True

    def stop_process(self, process, keep_game=False):
        process.capture()
        # --quit-after-run writes its completion log before fully shutting
        # down. Give its owned runtime a short opportunity to finish normally.
        try:
            if not keep_game:
                until = time.monotonic() + min(3, self.config["cleanup_wait_check"])
                while process.poll() is None and time.monotonic() < until:
                    time.sleep(0.05)
        finally:
            if hasattr(process, "close"):
                process.close()
        targets = []
        tool_dir = Path(self.config[process.spec.prefix + "_path"]).resolve()
        game_path = self.config[process.spec.game_exe_key]
        for (pid, born), (game, exe) in list(self.owned.items()):
            if game != process.spec.key:
                continue
            # WW must retain its client between external account switches.
            is_tool = pid == process.popen.pid or (Path(exe).is_relative_to(tool_dir) and os.path.normcase(exe) != os.path.normcase(game_path))
            if keep_game and not is_tool:
                continue
            try:
                proc = self.psutil.Process(pid)
                if proc.create_time() == born:
                    targets.append(proc)
            except self.psutil.NoSuchProcess:
                pass
        self._terminate(targets)
        # Popen is an owned handle even if process inspection was denied.
        if process.popen.poll() is None:
            process.popen.terminate()
        try:
            process.popen.wait(timeout=2)
        except subprocess.TimeoutExpired:
            raise RuntimeError("自动化引擎未能停止")

    def _ef_remaining(self, spec):
        paths = (self.config[spec.game_exe_key], *spec.companion_paths(self.config))
        targets = {os.path.normcase(os.path.realpath(path)) for path in paths if path}
        names = {os.path.basename(path) for path in targets}
        remaining = []
        for proc in self.psutil.process_iter(["pid", "exe"]):
            try:
                path = proc.info["exe"]
                if not path or os.path.normcase(os.path.basename(path)) not in names:
                    continue
                if os.path.normcase(os.path.realpath(path)) not in targets:
                    continue
                try:
                    if process_exit_code(proc) is not None:
                        continue
                except PermissionError:
                    # Still report an exact-path process we cannot inspect.
                    pass
                remaining.append(proc)
            except self.psutil.NoSuchProcess:
                continue
        return remaining

    def _end_ef(self, spec, targets):
        # After a self-update the launcher and game have appeared 6 s and
        # 20 s AFTER the old MaaEnd exited. An empty first scan is insufficient.
        until = time.monotonic() + 25
        self.logger.log("终末地退出清理，持续复查游戏与鹰角启动器")
        denied = set()
        while True:
            if targets:
                try:
                    self._terminate(targets)
                except RuntimeError as exc:
                    self.logger.log(f"终末地进程退出超时，继续复查 {exc}", "WARN")
                except (self.psutil.AccessDenied, OSError):
                    # A denied sibling must not prevent cleanup of the others.
                    for proc in targets:
                        try:
                            self._terminate([proc])
                        except (self.psutil.AccessDenied, OSError, RuntimeError) as error:
                            if proc.pid not in denied:
                                self.logger.log(f"终末地无法关闭 PID {proc.pid} ({type(error).__name__})", "WARN")
                                denied.add(proc.pid)
            left = until - time.monotonic()
            if left <= 0:
                remaining = self._ef_remaining(spec)
                if remaining:
                    detail = ", ".join(f"{Path(p.info['exe']).name} PID {p.pid}" for p in remaining)
                    raise RuntimeError(f"游戏或鹰角启动器仍在运行: {detail}")
                self.logger.log("终末地退出复查完成，未发现游戏或鹰角启动器残留")
                return
            time.sleep(min(1, left))
            targets = self._ef_remaining(spec)
            if any(p.pid not in denied for p in targets):
                self.logger.log("终末地复查发现残留进程，继续关闭 " +
                                ", ".join(f"PID {p.pid}" for p in targets), "WARN")

    def end_game(self, spec):
        targets = self.matching(self.config[spec.game_exe_key])
        for path in spec.companion_paths(self.config):
            targets.extend(self.matching(path))
        for (pid, born), (game, _) in list(self.owned.items()):
            if game == spec.key:
                try:
                    proc = self.psutil.Process(pid)
                    if proc.create_time() == born:
                        targets.append(proc)
                except self.psutil.NoSuchProcess:
                    pass
        for root in list(targets):
            try:
                targets.extend(root.children(recursive=True))
            except self.psutil.NoSuchProcess:
                pass
            except self.psutil.AccessDenied:
                if spec.key != 'ef':
                    raise
                self.logger.log(f"终末地无法枚举 PID {root.pid} 的子进程，继续按路径清理", "WARN")
        if spec.key == 'ef':
            self._end_ef(spec, targets)
            self.owned = {k: v for k, v in self.owned.items() if v[0] != spec.key}
            return
        self._terminate(targets)
        # Catch launcher/browser helpers spawned while their parent was being
        # stopped. Exact installation paths also find already-orphaned helpers.
        remaining = []
        for path in spec.companion_paths(self.config):
            remaining.extend(self.matching(path))
        if remaining:
            self._terminate(remaining)
        self.owned = {k: v for k, v in self.owned.items() if v[0] != spec.key}

    def ready(self, control):
        if self.config["network_check_enabled"] and not self.network_ready(control):
            raise RuntimeError("网络检查失败，主/备用 WiFi 均未恢复连接")
        until = time.monotonic() + self.config["boot_max_wait"]
        self.psutil.cpu_percent(interval=None)
        while time.monotonic() < until:
            control.wait(1)
            if self.psutil.cpu_percent(interval=None) <= 30:
                return
            control.wait(5)
        self.logger.log("系统负载等待结束，继续执行", "WARN")

    def network_ready(self, control):
        def connect(host, timeout):
            try:
                with socket.create_connection((host, self.config["network_probe_port"]), timeout=timeout):
                    return True
            except OSError:
                return False

        def probe():
            for host in self.config["network_probe_hosts"]:
                control.check()
                timeout = control.remaining(self.config["network_probe_timeout"])
                if interruptible_call(lambda: connect(host, timeout), control):
                    return True
            return False

        if probe():
            return True
        for ssid in (self.config["wifi_primary"], self.config["wifi_backup"]):
            control.check()
            if ssid:
                self.logger.log("尝试连接已保存的 WiFi 配置")
                subprocess.run(["netsh", "wlan", "connect", "name=" + ssid], capture_output=True, shell=False, timeout=control.remaining(10), creationflags=no_window())
                control.wait(8)
                if probe():
                    return True
        return False

    def switcher(self, control):
        from .switcher import AccountSwitcher
        return AccountSwitcher(self.config, self.desktop, control, self.logger)

    def sample_scene(self, spec):
        return self.ai.sample_scene(spec)

    def recover(self, spec, context, control, *, review=None):
        return self.ai.recover(spec, context, control, review=review)

    def shutdown(self, control):
        seconds = self.config["shutdown_timeout_seconds"]
        self.logger.log(f"{seconds} 秒后关机；点击停止可取消")
        # The cancellable countdown precedes the OS command; no forced close (/f).
        control.wait(seconds)
        control.check()
        result = subprocess.run(["shutdown", "/s", "/t", "0"], capture_output=True, timeout=5, creationflags=no_window())
        if result.returncode:
            raise RuntimeError("Windows 拒绝关机请求")


class SimulatedBackend:
    """A deterministic demonstration: no processes, network, input or shutdown."""
    def __init__(self, config, logger):
        self.config, self.logger = config, logger

    def ready(self, control):
        control.check()
        self.logger.log("模拟模式：使用合成日志，无外部操作")

    def begin_game(self, spec, control):
        control.check()

    def launch(self, spec, control):
        control.check()
        return SimulatedProcess(spec)

    def stop_process(self, process, keep_game=False):
        pass

    def end_game(self, spec):
        pass

    def recover(self, spec, context, control):
        return False

    def shutdown(self, control):
        self.logger.log("模拟模式：跳过关机")

    def switcher(self, control):
        class Switcher:
            current = None

            def logout(inner, spec, accounts, ai=None):
                control.check()
                if inner.current is None:
                    inner.current = accounts[0]
                return inner.current

            def login(inner, spec, target, current):
                control.check()
                inner.current = target
                return True
        return Switcher()


class SimulatedProcess:
    def __init__(self, spec):
        self.spec = spec

    def poll(self):
        return 0

    def lines(self):
        if self.spec.key == "ef":
            return ['任务[0]: entry=SimulationTask', '开始执行任务, 数量: 1',
                    '[2026-10-18 00:00:00.000][INF][Px1][msg=Tasker.Task.Starting] [details={"entry":"SimulationTask","task_id":1,"uuid":"simulation"}]',
                    '[2026-10-18 00:00:01.000][INF][Px1][msg=Tasker.Task.Succeeded] [details={"entry":"SimulationTask","task_id":1,"uuid":"simulation"}]',
                    'kind: tasks-completed']
        if self.spec.key == "ww":
            return ["TaskExecutor:start execute", "DailyTask:Task completed", "all tasks completed"]
        return ["TaskExecutor:start execute", "Successfully Executed Task, Exiting Game and App!"]
