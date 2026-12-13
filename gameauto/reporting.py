"""Bounded local logs, durable run history and credential redaction."""
import json
import re
import shutil
import threading
import time
from collections import deque
from datetime import datetime
from enum import Enum
from pathlib import Path

from .config import SECRET_KEYS
from .models import Status
from .storage import atomic_json


def redact(text, config):
    text = str(text)
    for key in SECRET_KEYS:
        value = config.get(key)
        if value:
            text = text.replace(value, "[REDACTED]")
    text = re.sub(r"(?i)\bsk-[a-z0-9_-]{12,}", "[REDACTED]", text)
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", text)
    return re.sub(r"(?i)(access_token|api_key|authorization|sign)=([^\s&]+)", r"\1=[REDACTED]", text)


class ReportLogger:
    def __init__(self, config, callback=None):
        self.config = config
        self.callback = callback
        self.lock = threading.Lock()
        self.lines = deque(maxlen=config["log_history_limit"])
        self.run_id = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        self.directory = Path(config["report_log_path"]) / self.run_id
        self.directory.mkdir(parents=True, exist_ok=True)
        self.stream = (self.directory / "report.log").open("a", encoding="utf-8", buffering=1)

    def log(self, message, level="INFO"):
        line = f"[{datetime.now():%H:%M:%S}] [{level}] {redact(message, self.config)}"
        with self.lock:
            self.lines.append(line)
            if not self.stream.closed:
                self.stream.write(line + "\n")
        if self.callback:
            try:
                self.callback(line, level)
            except Exception:
                pass  # A closed/failed view must not strand an active task.

    def archive(self, specs):
        for spec in specs:
            for source in spec.log_files(self.config):
                if source.is_file():
                    try:
                        shutil.copy2(source, self.directory / (spec.key + "_" + source.name))
                    except OSError:
                        self.log(f"无法归档 {spec.label} 的原始日志", "WARN")
        cutoff = time.time() - self.config["log_retention_days"] * 86400
        for directory in self.directory.parent.iterdir():
            if directory != self.directory and re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}_\d{6}", directory.name) and directory.is_dir() and not directory.is_symlink():
                try:
                    if directory.stat().st_mtime < cutoff:
                        shutil.rmtree(directory)
                except OSError:
                    self.log("无法清理一份过期归档", "WARN")

    def archive_attempt(self, spec, result, *, evidence=(), diagnostics=None, launcher_evidence=()):
        account = re.sub(r"[^\w-]", "_", result.account)[:80] or "default"
        target = self.directory / "attempts" / f"{spec.key}-r{result.round}-a{result.attempt}-{account}"
        target.mkdir(parents=True, exist_ok=True)
        atomic_json(target / 'attempt-result.json', redact_data(result.to_dict(), self.config))
        if launcher_evidence:
            (target / 'ww-launcher-update.log').write_text(redact('\n'.join(launcher_evidence) + '\n', self.config), encoding='utf-8')
        if diagnostics is not None:
            (target / 'maa-framework-tail.log').write_text(redact(diagnostics['framework_log'], self.config), encoding='utf-8')
            atomic_json(target / 'maa-reader-state.json', diagnostics['metadata'])
            directory = Path(self.config['maaend_log_dir'])
            for source in (directory / 'go-service.log', directory / 'go-service.stderr.log', directory / 'mxu-tauri.log'):
                try:
                    with source.open('rb') as stream:
                        stream.seek(0, 2)
                        stream.seek(max(0, stream.tell() - 256 * 1024))
                        text = stream.read(256 * 1024).decode('utf-8', errors='replace')
                    (target / ('tail-' + source.name)).write_text(redact(text, self.config), encoding='utf-8')
                except OSError:
                    continue
        if evidence:
            target.mkdir(parents=True, exist_ok=True)
            (target / 'maa-task-evidence.log').write_text('\n'.join(evidence) + '\n', encoding='utf-8')
        for source in spec.log_files(self.config):
            if source.is_file():
                try:
                    target.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target / source.name)
                except OSError:
                    self.log(f"无法保存 {spec.label} 本次尝试的原始日志", "WARN")

    def close(self):
        with self.lock:
            self.stream.close()


class History:
    def __init__(self, config):
        self.config = config
        self.path = Path(config["report_log_path"]) / "run_history.json"
        self.limit = config["history_retention_runs"]

    def record(self, report):
        history = {"version": 3, "runs": [], "games": {}}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(loaded.get("runs"), list) or not isinstance(loaded.get("games"), dict):
                    raise ValueError("Invalid history")
                history = loaded
            except (ValueError, AttributeError):
                shutil.copy2(self.path, self.path.with_suffix(f".corrupt-{time.time_ns()}.json"))
        alarms = []
        for game in ("ww", "ef", "nte"):
            tasks = [t for t in report.tasks if t.game == game and t.status != Status.SKIPPED]
            if not tasks or report.status == Status.CANCELLED:
                continue
            stats = history["games"].setdefault(game, {"failures": 0, "successes": 0, "avg_seconds": 0})
            success = all(t.status == Status.SUCCESS for t in tasks)
            duration = sum(t.duration for t in tasks)
            if success:
                if stats["successes"] and duration > stats["avg_seconds"] * 3:
                    alarms.append(f"{game}: 耗时超过历史平均值的 3 倍")
                n = stats["successes"]
                stats["avg_seconds"] = (stats["avg_seconds"] * n + duration) / (n + 1)
                stats["successes"] += 1
                stats["failures"] = 0
            else:
                stats["failures"] += 1
                if stats["failures"] >= 2:
                    alarms.append(f"{game}: 连续 {stats['failures']} 次运行失败")
        history["runs"] = (history["runs"] + [redact_data(report.to_dict(), self.config)])[-self.limit:]
        atomic_json(self.path, history)
        return alarms

    def update_run(self, report):
        """Update final run state without counting game statistics twice."""
        history = json.loads(self.path.read_text(encoding="utf-8"))
        for index in range(len(history["runs"]) - 1, -1, -1):
            if history["runs"][index].get("started") == report.started:
                history["runs"][index] = redact_data(report.to_dict(), self.config)
                atomic_json(self.path, history)
                return
        raise ValueError("无法定位需要更新的运行历史")


def redact_data(value, config):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return redact(value, config)
    if isinstance(value, list):
        return [redact_data(item, config) for item in value]
    if isinstance(value, dict):
        return {key: redact_data(item, config) for key, item in value.items()}
    return value
