"""Read-only reconciliation of the current MXU queue with its local history."""
import json
import re
from datetime import datetime
from pathlib import Path


# Localized names differ between the MXU task list and GameAuto reports.
_ALIASES = {
    "AutoSellMain": "售卖弹性物资", "GiftOperatorMain": "赠送干员礼物",
    "DailyRewardStart": "日常奖励领取", "SeizeDeliveryJobsCheckOngoingJob": "抢委托送货",
}
_LAUNCH = re.compile(r"^20[\d-]+ [\d:]+ INFO\s+\[MAA\]\s+启动任务, 实例:\s*([A-Za-z0-9_-]{1,80})\s*, 任务数:\s*(\d+)\b")
_QUEUE = re.compile(r"^20[\d-]+ [\d:]+ INFO\s+\[Task\]\s+实例 (.+?): 开始执行任务, 数量:\s*(\d+)\s*$")
_LIMIT = 16 * 1024 * 1024


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError
    return stamp.timestamp()


def _name(text):
    return re.sub(r"^[^\w]+", "", text).strip()


class MaaHistory:
    """Require one fresh, uniquely attributable run. Never search other profiles."""

    def __init__(self):
        self.launch = self.queue = self.end = None
        self.ambiguous = False
        self._checked = None

    def observe(self, line, ts):
        if not line.startswith("20") or "pipelineOverride=" in line:
            return
        launch = _LAUNCH.match(line)
        queue = _QUEUE.match(line)
        if launch:
            self.ambiguous |= self.launch is not None
            self.launch = (launch[1], int(launch[2]), ts)
        if queue:
            self.ambiguous |= self.queue is not None
            self.queue = (queue[1], int(queue[2]), ts)
        if "[App]" in line and ("kind: tasks-completed" in line or "自动执行任务完成" in line):
            self.end = ts

    def match(self, directory, instance, plan, records, launched_at):
        """Return a fully validated patch, without changing live task state."""
        if self.ambiguous or not (directory and self.launch and self.queue and self.end and launched_at):
            return {}
        ident, count, launch = self.launch
        name, size, start = self.queue
        if (instance not in (name, ident) or size != count or size != len(plan)
                or abs(launch - start) > 3 or start < int(launched_at) or self.end < start):
            return {}
        path = Path(directory) / "history" / (ident + ".json")
        try:
            stat = path.stat()
            signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if stat.st_size > _LIMIT or signature == self._checked:
                return {}
            with path.open("rb") as stream:
                raw = stream.read(_LIMIT + 1)
            if len(raw) > _LIMIT:
                return {}
            runs = json.loads(raw)
            if not isinstance(runs, list):
                return {}
            matches = [run for run in runs if isinstance(run, dict)
                       and abs(_timestamp(run.get("startedAt")) - start) <= 3
                       and _timestamp(run["startedAt"]) >= launched_at
                       and abs(_timestamp(run.get("endedAt")) - self.end) <= 3]
            if not matches:
                self._checked = signature
            if len(matches) != 1:
                return {}
            return self._validate(matches[0], plan, records)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return {}

    @staticmethod
    def _validate(run, plan, records):
        tasks, logs = run["tasks"], run["logs"]
        if not isinstance(tasks, list) or len(tasks) != len(plan) or not isinstance(logs, list):
            return {}
        start, end = _timestamp(run["startedAt"]), _timestamp(run["endedAt"])
        markers = {}
        for line in logs:
            if not isinstance(line, dict):
                return {}
            msg = line.get("message", "")
            if isinstance(msg, str) and msg.startswith(("任务开始:", "任务完成:", "任务失败:")):
                key = line["taskId"]
                if type(key) is not int:
                    return {}
                markers.setdefault(key, []).append((_timestamp(line["timestamp"]), msg))

        # Launcher tasks reuse the same numeric IDs with a different UUID.
        owned = {key: rec for key, rec in records.items() if rec["entry"] in plan}
        if (len(owned) != len(plan) or len(markers) != len(plan)
                or len({key[0] for key in owned}) != 1 or not all(key[0] for key in owned)):
            return {}
        by_id = {key[1]: (key, rec) for key, rec in owned.items()}
        patch = {}
        failed = False
        previous = start
        seen = set()
        for (entry, label), task in zip(plan.items(), tasks):
            if not isinstance(task, dict) or task["status"] not in ("succeeded", "failed"):
                return {}
            tid, title = task["maaTaskId"], task["name"]
            if (type(tid) is not int or tid in seen or not isinstance(title, str)
                    or _name(title) not in (label, _ALIASES.get(entry))):
                return {}
            seen.add(tid)
            key, rec = by_id[tid]
            if rec["entry"] != entry or rec["started"] is None or len(markers[tid]) != 2:
                return {}
            (began, first), (ended, last) = markers[tid]
            state = "success" if task["status"] == "succeeded" else "failed"
            failed |= state == "failed"
            terminal = "任务完成: " if state == "success" else "任务失败: "
            if (first != "任务开始: " + title or last != terminal + title
                    or not previous <= began <= ended <= end or abs(began - rec["started"]) > 4
                    or (rec["ended"] is not None and abs(ended - rec["ended"]) > 4)):
                return {}
            previous = ended
            if rec["state"] == "running":
                patch[key] = (state, int(ended), label)
            elif rec["state"] != state:
                return {}  # Never overwrite a failure or accept contradictory evidence.
        if run["result"] != ("failed" if failed else "succeeded"):
            return {}
        return patch
