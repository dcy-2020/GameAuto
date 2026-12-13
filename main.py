"""Desktop entry point and script-friendly validation/simulation commands."""
import argparse
import ctypes
import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def project_runtime(argv):
    """Keep Windows file associations from choosing a different environment."""
    if os.name != 'nt' or getattr(sys, 'frozen', False):
        return None
    project = Path(__file__).resolve().parent
    environment = project / '.venv'
    if Path(sys.prefix).resolve() == environment.resolve():
        return None
    name = 'pythonw.exe' if Path(sys.executable).name.lower() == 'pythonw.exe' else 'python.exe'
    interpreter = environment / 'Scripts' / name
    if not interpreter.is_file():
        return None
    return subprocess.call([str(interpreter), str(project / 'main.py'), *argv], shell=False)


def setup_tk():
    """Use the Tcl/Tk scripts belonging to this source environment."""
    if getattr(sys, 'frozen', False):
        return
    library = Path(sys.prefix) / 'tcl'
    for key, directory, marker in (('TCL_LIBRARY', 'tcl8.6', 'init.tcl'),
                                   ('TK_LIBRARY', 'tk8.6', 'tk.tcl')):
        path = library / directory
        if (path / marker).is_file():
            os.environ[key] = str(path)


def setup_dpi():
    if os.name == 'nt':
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (OSError, AttributeError):
            ctypes.windll.user32.SetProcessDPIAware()


def elevate(config_path):
    if ctypes.windll.shell32.IsUserAnAdmin():
        return False
    # GUI is the only branch requiring elevation. Pass an absolute config path,
    # since ShellExecute may start from a different working directory.
    args = ['--config', str(config_path)]
    if not getattr(sys, 'frozen', False):
        args.insert(0, str(Path(__file__).resolve()))
    result = ctypes.windll.shell32.ShellExecuteW(None, 'runas', sys.executable, subprocess.list2cmdline(args), str(Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).parent), 1)
    if result <= 32:
        raise RuntimeError('管理员权限请求被取消或失败')
    return True


def main(argv=None):
    # PyInstaller --windowed has no stdout/stderr, including CLI invocations.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w')
    parser = argparse.ArgumentParser(description='GameAuto Daily v3')
    parser.add_argument('--config', type=Path, help='使用指定配置文件（相对路径以该文件目录为基准）')
    parser.add_argument('--auto', action='store_true', help='无界面运行已启用的游戏')
    parser.add_argument('--simulate', action='store_true', help='合成日志演示，无进程/网络/输入/关机操作')
    parser.add_argument('--validate', action='store_true', help='检查配置、路径和账号模板后退出')
    parser.add_argument('--init-config', action='store_true', help='仅在目标不存在时生成配置模板')
    parser.add_argument('--migrate', type=Path, help='从旧配置迁移到 --config 指定的新文件')
    parser.add_argument('--schedule', choices=('create', 'delete', 'status'), help='管理 Windows 计划任务')
    args = parser.parse_args(argv)
    if args.config:
        os.environ['GAMEAUTO_CONFIG'] = str(args.config.resolve())
    from gameauto.config import ConfigError, get_config_path, load_config, save_config, validate_config
    try:
        target = Path(get_config_path())
        if args.init_config or args.migrate:
            if target.exists():
                raise ConfigError('目标配置已存在；请选择新的 --config 路径')
            cfg = load_config(args.migrate) if args.migrate else load_config(target)
            save_config(cfg, target)
            print(f'配置已保存: {target}')
            if args.migrate:
                prior = json.loads(args.migrate.read_text(encoding='utf-8-sig'))
                if prior.get('okww_run_mode', 1) == 1 and cfg['okww_run_mode'] == 2:
                    print('已保留旧版多账号流水线：本程序外部切号，逐号调用 ok-ww 单账号任务。')
            return 0
        cfg = load_config(target)
        if args.validate:
            errors = validate_config(cfg)
            print('\n'.join(errors) if errors else '配置检查通过')
            return 2 if errors else 0
        if args.schedule:
            from gameauto.scheduler import create_daily_task, delete_task, get_task_info
            if args.schedule == 'status':
                print(json.dumps(get_task_info(cfg['schedule_task_name']), ensure_ascii=False, indent=2))
                return 0
            if args.schedule == 'create':
                cfg['schedule_enabled'] = True
                errors = validate_config(cfg)
                if errors:
                    raise ConfigError('\n'.join(errors))
                save_config(cfg)
                return 0 if create_daily_task(cfg) else 1
            return 0 if delete_task(cfg['schedule_task_name']) else 1
        if args.auto or args.simulate:
            from gameauto.runner import TaskRunner
            from gameauto.models import Status
            setup_dpi()
            runner = TaskRunner(cfg, log_callback=lambda message, level: print(message, flush=True), simulate=args.simulate)
            signal.signal(signal.SIGINT, lambda *_: runner.stop())
            signal.signal(signal.SIGTERM, lambda *_: runner.stop())
            runner.start()
            while not runner.join(0.2):
                pass
            if runner.report_path:
                print(f'结果文件: {runner.report_path}')
            return {Status.SUCCESS: 0, Status.FAILED: 1, Status.CANCELLED: 130, Status.TIMEOUT: 124}.get(runner.result.status, 1)
        if os.name != 'nt':
            raise RuntimeError('桌面模式仅支持 Windows。请使用 --simulate 或 --validate')
        setup_dpi()
        if elevate(target):
            return 0
        setup_tk()
        from gui import launch_gui
        launch_gui(cfg)
        return 0
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        message = f'GameAuto: {exc}'
        if sys.stderr:
            print(message, file=sys.stderr)
        if os.name == 'nt' and not (args.auto or args.simulate or args.validate or args.init_config or args.migrate or args.schedule):
            ctypes.windll.user32.MessageBoxW(None, message, 'GameAuto 启动失败', 0x10)
        return 2


def entrypoint(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    code = project_runtime(argv)
    return main(argv) if code is None else code


if __name__ == '__main__':
    raise SystemExit(entrypoint())
