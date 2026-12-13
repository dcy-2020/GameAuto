"""Separate MaaFramework task lifecycle evidence from activity and diagnostic signals."""
import json
import os
import re
from collections import deque
from datetime import datetime
from pathlib import Path


EVENT = re.compile(r'^\[\d{4}-\d{2}-\d{2} [\d:.]+\].*?\[Px(\d+)\].*?\[msg=Tasker\.Task\.(Starting|Succeeded|Failed)\]\s*\[details=')
HEADER = re.compile(r'^\[\d{4}-\d{2}-\d{2} [\d:.]+\].*?\[Px(\d+)\]')
ACTIVITY = re.compile(r'\[msg=Node\.(?:Action|Recognition|PipelineNode|NextList|ActionNode|RecognitionNode|WaitFreezes)\.(?:Starting|Succeeded|Failed)\]\s*\[details=')


def task_event(line):
    match = EVENT.search(line)
    if not match:
        return None
    try:
        details, _ = json.JSONDecoder().raw_decode(line[match.end():match.end() + 8192])
        if not isinstance(details, dict):
            return None
        if not isinstance(details.get('entry'), str) or not details['entry']:
            return None
        task_id = details.get('task_id')
        if type(task_id) is not int or task_id <= 0:
            return None
        return {'pid': int(match[1]), 'state': match[2], 'entry': details['entry'],
                'id': task_id, 'uuid': str(details.get('uuid', ''))}
    except (ValueError, TypeError):
        return None


def timestamp_key(line):
    match = re.search(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:[.,](\d+))?', line)
    return (match[1] + (match[2] or '').ljust(6, '0')) if match else ''


class MaaRestart:
    """Only an update-triggered relaunch can outlive the original MaaEnd handle."""
    def __init__(self, tail, launched_at):
        self.tail = tail
        self.launched_at = launched_at
        self.updated = False
        self.pid = None
        self.restart_time = None

    def read(self):
        # Tauri's startup record can precede the original process's exit by
        # milliseconds. Only consume records appended after arming this run.
        for _ in range(8):
            for line in self.tail.read():
                match = re.match(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\[INFO\](.*)$', line)
                if not match:
                    continue
                try:
                    stamp = datetime.fromisoformat(match[1]).timestamp()
                except ValueError:
                    continue
                if stamp < int(self.launched_at):
                    continue
                message = match[2]
                if re.fullmatch(r'\[mxu_lib::commands::update\] apply_(?:full|incremental)_update success', message):
                    self.updated = True
                elif self.updated and message.startswith('[mxu_lib] [exit] Exit requested,'):
                    if message != '[mxu_lib] [exit] Exit requested, code=Some(2147483647)':
                        self.updated = False
                        self.restart_time = None
                        continue
                    self.restart_time = stamp
                elif self.restart_time is not None and self.pid is None:
                    startup = re.fullmatch(r'\[mxu::startup\] \[startup\] 进程启动 .* \(pid=(\d+)\)', message)
                    if startup and self.restart_time <= stamp <= self.restart_time + 20:
                        self.pid = int(startup[1])
                        return
            if not self.tail.more:
                break


class MaaEvidenceTail:
    """Follow rotation by file identity, with bounded reads and no held handles.

    Existing files start at EOF. Renaming an existing file must not replay its
    old successes, and newly rotated files must retain any unread task events.
    Only events emitted by this launch's process family reach the parser.
    """
    def __init__(self, session_tail, directory, *, byte_budget=8 * 1024 * 1024):
        self.node_signals = deque(maxlen=64)
        self.session = session_tail
        self.directory = Path(directory)
        self.byte_budget = byte_budget
        self.cursors = {}
        self.process = None
        self.changed = self.more = False
        self.evidence = []
        self.agent_events = 0
        self.diagnostics = deque()
        self.diagnostic_bytes = self.dropped_bytes = 0
        self.read_errors = []
        self.not_before = ''

    @staticmethod
    def anchor(stream, position):
        stream.seek(max(0, position - 64))
        return stream.read(min(64, position))

    def paths(self):
        # A separate agent records the same task lifecycle, even when the
        # primary writer rotates between polls. Never scan unrelated log trees.
        agent = self.directory / 'cpp-algo' / 'debug'
        return sorted([*self.directory.glob('maafw*.log'), *agent.glob('maafw*.log')],
                      key=lambda path: (path.parent != self.directory, path.name))

    @staticmethod
    def identity(stat):
        return stat.st_dev, stat.st_ino

    def arm(self):
        self.session.arm()
        self.cursors.clear()
        for path in self.paths():
            try:
                with path.open('rb') as stream:
                    stat = os.fstat(stream.fileno())
                    self.cursors[self.identity(stat)] = [stat.st_size, b'', self.anchor(stream, stat.st_size), str(path)]
            except OSError:
                pass

    def set_process(self, process):
        self.process = process
        self.evidence.clear()
        self.agent_events = 0
        launched = getattr(process, 'launched_at', None)
        if isinstance(launched, (int, float)):
            self.not_before = datetime.fromtimestamp(launched - .001).strftime('%Y-%m-%d %H:%M:%S%f')

    def current(self, line):
        key = timestamp_key(line)
        # Session logs only have second precision; framework logs have millis.
        return not self.not_before or (key >= self.not_before if line.startswith('[') else key[:19] >= self.not_before[:19])

    def remember_diagnostic(self, raw):
        self.dropped_bytes += max(0, len(raw) - 65536)
        raw = raw[:65536]
        self.diagnostics.append(raw)
        self.diagnostic_bytes += len(raw)
        while self.diagnostic_bytes > 4 * 1024 * 1024:
            removed = self.diagnostics.popleft()
            self.diagnostic_bytes -= len(removed)
            self.dropped_bytes += len(removed)

    def snapshot(self):
        return {'framework_log': b'\n'.join(self.diagnostics).decode('utf-8', errors='replace'),
                'metadata': {'allowed_pids': sorted(self.allowed_pids()), 'not_before': self.not_before,
                             'members': [{'pid': pid, 'created': born}
                                         for pid, born in getattr(self.process, 'members', {})],
                             'cursors': [{'file': value[3], 'identity': list(key), 'position': value[0]}
                                         for key, value in self.cursors.items()],
                             'agent_events': self.agent_events,
                             'dropped_bytes': self.dropped_bytes, 'read_errors': self.read_errors[-10:]}}

    def allowed_pids(self):
        if getattr(self.process, 'engines', None):
            return {key[0] for key in self.process.members}
        root = getattr(getattr(self.process, 'popen', None), 'pid', None)
        return ({root} if root else set()) | {key[0] for key in getattr(self.process, 'members', {})}

    def read(self, final=False):
        self.node_signals.clear()
        lines = [line for line in self.session.read(final=final) if self.current(line)]
        self.changed, self.more = self.session.changed, self.session.more
        allowed = self.allowed_pids()
        budget = self.byte_budget
        seen = set()
        for path in self.paths():
            try:
                with path.open('rb') as stream:
                    stat = os.fstat(stream.fileno())
                    identity = self.identity(stat)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    cursor = self.cursors.setdefault(identity, [0, b'', b'', str(path)])
                    if stat.st_size < cursor[0] or self.anchor(stream, cursor[0]) != cursor[2]:
                        cursor[:] = [0, b'', b'', str(path)]
                    cursor[3] = str(path)
                    if budget <= 0:
                        self.more |= stat.st_size > cursor[0]
                        continue
                    stream.seek(cursor[0])
                    data = stream.read(min(2 * 1024 * 1024, budget))
                    cursor[0] += len(data)
                    cursor[2] = self.anchor(stream, cursor[0])
                    budget -= len(data)
                    remaining = cursor[0] < stat.st_size
                    self.more |= remaining
                    chunks = (cursor[1] + data).split(b'\n')
                    cursor[1] = chunks.pop()
                    if final and not remaining and cursor[1]:
                        chunks.append(cursor[1])
                        cursor[1] = b''
                    cursor[1] = cursor[1][-16384:]
                agent = path.parent != self.directory
                for raw in chunks:
                    # Agent nodes must not renew the watchdog or affect AI checks.
                    if agent and b'[msg=Tasker.Task.' not in raw:
                        continue
                    line = raw.decode('utf-8', errors='replace').strip()
                    header = HEADER.search(line)
                    if not header or int(header[1]) not in allowed or not self.current(line):
                        continue
                    self.remember_diagnostic(raw)
                    activity = None if agent else ACTIVITY.search(line)
                    if activity:
                        try:
                            details, _ = json.JSONDecoder().raw_decode(line[activity.end():activity.end() + 16384])
                            if isinstance(details, dict) and type(details.get('task_id')) is int and details['task_id'] > 0:
                                self.changed = True
                                name = details.get("name")
                                if isinstance(name, str) and name:
                                    # Signal only. Never counted as task completion.
                                    kind = activity[0].partition("]")[0]
                                    self.node_signals.append(kind + ":" + name[:160])
                        except (ValueError, TypeError):
                            pass
                    event = task_event(line)
                    if event and event['pid'] in allowed:
                        if agent:
                            self.agent_events += 1
                        lines.append(line)
                        self.evidence.append(line)
                        self.evidence = self.evidence[-2000:]
                        self.changed = True
            except OSError as exc:
                self.read_errors.append({'file': str(path), 'errno': exc.errno})
                self.read_errors = self.read_errors[-10:]
                continue
        return sorted(lines, key=timestamp_key)
