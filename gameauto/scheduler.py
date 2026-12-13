"""Windows Task Scheduler: validate first, then replace with /F."""
import locale
import os
import subprocess
import sys
from .config import app_dir, get_config_path, normalize_config, validate_config


def _run(args):
    if os.name != 'nt':
        raise OSError('Windows 计划任务仅支持 Windows')
    return subprocess.run(['schtasks', *args], capture_output=True, text=True, encoding=locale.getpreferredencoding(False), errors='replace', timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), shell=False)


def task_command(config_path=None):
    argv = [sys.executable]
    if not getattr(sys, 'frozen', False):
        argv.append(str(app_dir() / 'main.py'))
    argv += ['--auto', '--config', str(config_path or get_config_path())]
    return subprocess.list2cmdline(argv)


def create_daily_task(config, logger=None):
    cfg = normalize_config(config)
    errors = validate_config(cfg)
    if not cfg['schedule_enabled'] or errors:
        if logger:
            logger.log('计划任务未创建: ' + '; '.join(errors), 'ERROR')
        return False
    try:
        # /IT keeps the task in the signed-in user's interactive desktop.
        result = _run(['/create', '/tn', cfg['schedule_task_name'], '/tr', task_command(), '/sc', 'daily', '/st', cfg['schedule_time'], '/rl', 'highest', '/it', '/f'])
        if logger:
            logger.log('计划任务已创建' if result.returncode == 0 else '计划任务创建失败: ' + result.stderr.strip())
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired) as exc:
        if logger:
            logger.log(f'计划任务创建失败 ({type(exc).__name__})', 'ERROR')
        return False


def task_exists(task_name='GameAutoDaily'):
    try:
        return _run(['/query', '/tn', task_name]).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def get_task_info(task_name='GameAutoDaily'):
    try:
        result = _run(['/query', '/tn', task_name, '/fo', 'LIST', '/v'])
        if result.returncode:
            return None
        info = dict((k.strip(), v.strip()) for k, sep, v in (line.partition(':') for line in result.stdout.splitlines()) if sep)
        return {'next_run': info.get('Next Run Time', info.get('下次运行时间', '请在任务计划程序查看')), 'status': info.get('Status', info.get('状态', '')), 'raw': info}
    except (OSError, subprocess.TimeoutExpired):
        return None


def delete_task(task_name='GameAutoDaily', logger=None):
    try:
        success = _run(['/delete', '/tn', task_name, '/f']).returncode == 0
        if logger:
            logger.log('计划任务已删除' if success else '计划任务删除失败')
        return success
    except (OSError, subprocess.TimeoutExpired):
        return False
