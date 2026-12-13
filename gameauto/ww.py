"""Keep launcher update evidence separate from game task completion logs."""
import ast
import re
from collections import deque
from datetime import datetime
from pathlib import Path

from .logs import LogParser, LogTail


def supports_named_tasks(config):
    """Inspect the installed CLI capability without importing third-party code."""
    root = Path(config['okww_path'])
    app = root / 'data/apps' / Path(config['okww_exe']).stem
    for base in (app / 'working', root, app / 'python/Lib/site-packages', root / 'python/Lib/site-packages'):
        try:
            parser = ast.parse((base / 'ok/util/process.py').read_text(encoding='utf-8-sig'))
            runtime = ast.parse((base / 'ok/__init__.py').read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, SyntaxError):
            continue
        # A numeric-only argparse entry cannot accept a class name. Also
        # require the runtime's named-task route, not merely a string parser.
        cli = any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == 'add_argument'
                  and any(isinstance(arg, ast.Constant) and arg.value == '--task' for arg in node.args)
                  and any(kw.arg == 'type' and isinstance(kw.value, ast.Name) and kw.value.id == 'str'
                          for kw in node.keywords) for node in ast.walk(parser))
        for function in ast.walk(runtime):
            if not isinstance(function, ast.FunctionDef) or function.name != 'start_runtime':
                continue
            calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
            resolves = any(isinstance(n.func, ast.Attribute) and n.func.attr == 'get_onetime_task' for n in calls)
            strings = any(isinstance(n.func, ast.Name) and n.func.id == 'isinstance'
                          and len(n.args) == 2 and isinstance(n.args[1], ast.Name) and n.args[1].id == 'str' for n in calls)
            if cli and resolves and strings:
                return True
    return False


class WWLoginWait:
    """Offer at most two foreground checks for repeated fresh login evidence."""
    def __init__(self):
        self.since = None
        self.count = self.attempts = 0
        self.next_check = 0

    def observe(self, lines, now):
        fresh_wait = False
        for line in lines:
            record = LogParser.WW_RECORD.fullmatch(line)
            if not record or record['source'] != 'DailyTask' or record['level'] not in (None, 'INFO'):
                continue
            message = record['message'].strip()
            if (message.startswith(('等待登录：', '等待登录:', 'wait_login '))
                    and 'Labels.switch_account' in message):
                if self.since is None:
                    self.since = now
                self.count += 1
                fresh_wait = True
            elif (message.startswith('info_set current task in main')
                  or message.startswith('info_set current task claim ')
                  or message in LogParser.WW_DAILY_DONE or message in LogParser.WW_BATTLE_PASS):
                self.since, self.count, fresh_wait = None, 0, False
        if (fresh_wait and self.since is not None and self.count >= 2
                and now - self.since >= 30 and now >= self.next_check and self.attempts < 2):
            self.attempts += 1
            self.next_check = now + 60
            return True
        return False


class WWLogTail:
    RECORD = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\s+(?:INFO|WARN|ERROR)\s+\S+\s+ThreadId\(\d+\)\s+pyappify_lib::(app_service|emitter):\s*(.*)$")
    UPDATE = re.compile(r"^(?:Updating ok-ww to version\b|发现新版本\s+\S+,\s*开始自动更新|Found unfinished pip dependency sync from a previous update\.)")
    ERROR = re.compile(r"^(?:Failed to install requirements\b|Failed to update ok-ww\b|Auto Update to version\s+\S+\s+failed\b)", re.I)
    START = re.compile(r"^(?:Starting app 'ok-ww'(?:\s|$)|Attempting to start app: ok-ww\s*$)")

    def __init__(self, task_tail, directory):
        self.tasks = task_tail
        self.directory = Path(directory)
        self.launcher = LogTail(self.paths)
        self.changed = self.more = False
        self.update_active = self.engine_started = False
        self.update_error = ''
        self.update_evidence = deque(maxlen=256)
        self.not_before = None
        self._task_current = True

    def paths(self):
        return sorted(p for p in self.directory.glob('app.*')
                      if re.fullmatch(r'app\.\d{4}-\d{2}-\d{2}(?:\.log)?', p.name))

    def arm(self):
        self.tasks.arm()
        self.launcher.arm()

    def set_process(self, process):
        launched = getattr(process, 'launched_at', None)
        if isinstance(launched, (int, float)):
            self.not_before = datetime.fromtimestamp(launched - .001)
            self._task_current = False

    def _fresh(self, text):
        if self.not_before is None:
            return True
        try:
            return datetime.fromisoformat(text.replace(',', '.')) >= self.not_before
        except ValueError:
            return False

    def _update(self, line):
        record = self.RECORD.fullmatch(line)
        if not record or not self._fresh(record[1]) or self.engine_started:
            return
        message = record[3]
        if record[2] == 'emitter':
            # The same launcher can mention other apps or quote task logs.
            prefix = re.match(r'^(?:INFO|ERROR|WARN) \[ok-ww\]:\s*(.*)$', message)
            if not prefix:
                return
            message = prefix[1]
        if self.UPDATE.match(message):
            self.update_active = True
            self.update_evidence.append(line[:2048])
        elif self.update_active:
            if self.START.match(message):
                self.update_active = False
                self.update_evidence.append(line[:2048])
            elif self.ERROR.match(message):
                self.update_error = message[:500]
                self.update_evidence.append(line[:2048])
            elif re.match(r'^(?:Downloading |Using cached |Collecting |Installing |Successfully installed |Updated ok-ww |Auto Update to version |executing command:|Command spawned|\s*-{5,})', message):
                self.update_evidence.append(line[:2048])

    def read(self, final=False):
        lines = []
        for line in self.tasks.read(final=final):
            stamp = re.match(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:[.,]\d+)?)', line)
            if stamp:
                self._task_current = self._fresh(stamp[1])
            if self._task_current:
                lines.append(line)
                record = LogParser.WW_RECORD.fullmatch(line)
                if record and record['level'] == 'INFO' and (
                        (record['source'] == 'ok' and record['message'].startswith('ok-script init '))
                        or (record['source'] == 'TaskExecutor' and record['message'] == 'start execute')):
                    self.engine_started = True
                    self.update_active = False
        self.changed, self.more = bool(lines), self.tasks.more
        try:
            for line in self.launcher.read(final=final):
                self._update(line)
            # Launcher backlog cannot contain task completion evidence. Read it
            # on subsequent polls rather than delaying watchdog/cancel checks.
        except OSError:
            # Missing/unreadable launcher diagnostics grant no extra time.
            pass
        return lines
