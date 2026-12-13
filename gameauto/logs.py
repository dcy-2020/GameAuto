"""Incremental binary tails and pure log parsers (no desktop imports)."""
import ast
import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime

from .models import Status, TaskResult, TimelineEvent
from .maa import task_event, timestamp_key
from .maa_history import MaaHistory


@dataclass
class Cursor:
    identity: tuple
    position: int = 0
    pending: bytes = b""
    anchor: bytes = b""


class LogTail:
    """Snapshot before launch; read new files from byte zero. Never delete logs.

    Partial UTF-8 lines survive polling boundaries. An identity/size/anchor check
    handles rename rotation and copy-truncate, including same-size rewrites.
    """
    def __init__(self, paths, chunk_size=262144):
        self.paths = paths
        self.chunk_size = chunk_size
        self.cursors = {}
        self.changed = False
        self.more = False

    def arm(self):
        self.cursors.clear()
        for path in self.paths():
            try:
                with path.open("rb") as stream:
                    st = path.stat()
                    stream.seek(max(0, st.st_size - 64))
                    self.cursors[str(path)] = Cursor((st.st_dev, st.st_ino), st.st_size, anchor=stream.read(64))
            except FileNotFoundError:
                continue

    def read(self, final=False):
        lines = []
        self.changed = self.more = False
        current = set()
        for path in self.paths():
            key = str(path)
            current.add(key)
            try:
                with path.open("rb") as stream:
                    st = path.stat()
                    identity = (st.st_dev, st.st_ino)
                    cursor = self.cursors.get(key)
                    if cursor and cursor.position:
                        stream.seek(max(0, cursor.position - 64))
                        anchor = stream.read(min(64, cursor.position))
                    else:
                        anchor = b""
                    if cursor is None or cursor.identity != identity or st.st_size < cursor.position or anchor != cursor.anchor:
                        cursor = self.cursors[key] = Cursor(identity)
                    stream.seek(cursor.position)
                    data = stream.read(self.chunk_size)
                    cursor.position += len(data)
                    stream.seek(max(0, cursor.position - 64))
                    cursor.anchor = stream.read(min(64, cursor.position))
                self.changed |= bool(data)
                remaining = cursor.position < st.st_size
                self.more |= remaining
                chunks = (cursor.pending + data).split(b"\n")
                cursor.pending = chunks.pop()
                if final and not remaining and cursor.pending:
                    chunks.append(cursor.pending)
                    cursor.pending = b""
                # Avoid unbounded memory growth for malformed logs with no newline.
                if len(cursor.pending) > 1048576:
                    cursor.pending = cursor.pending[-65536:]
                lines.extend(c.decode("utf-8", errors="replace").strip() for c in chunks if c.strip())
            except FileNotFoundError:
                continue
        for key in set(self.cursors) - current:
            del self.cursors[key]
        return lines


class LogParser:
    ENTRY_MAPPING = {
        "VisitFriendsMain": "拜访好友", "DijiangRewards": "基建任务",
        "DeliveryJobsMain": "转交委托", "AutoStockpileMain": "自动囤货",
        "SellProductMain": "售卖产品", "SellProductSchedule": "售卖产品",
        "AutoStockStapleMain": "购买稳定物资", "AutoStockStapleSchedule": "购买稳定物资",
        "CreditShoppingMain": "信用点购物", "DailyRewardStart": "领取邮件及日常奖励",
        "ProtocolSpaceEntry": "协议空间", "ProtocolSpaceSchedule": "协议空间",
        "AutoSellMain": "自动出售", "MXU_KILLPROC": "执行结束与游戏清理",
        "OutpostTradingSchedule": "据点交易",
        "GiftOperatorMain": "干员赠礼", "SeizeDeliveryJobsCheckOngoingJob": "抢接委托",
    }
    WW_STAGES = {"TaskExecutor:start execute": "启动引擎与环境初始化", "Teleport to Tacet Suppression": "清理体力", "current task claim daily": "领取日常奖励", "登录成功": "登录成功", "正在返回登录界面": "返回登录界面"}
    WW_RECORD = re.compile(r"^(?:(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+)?(?P<level>INFO|DEBUG|WARNING|WARN|ERROR|FATAL)\s+\S+\s+)?(?P<source>[\w.]+):\s*(?P<message>.*)$")
    WW_DAILY_DONE = {"Daily Task Completed", "Task completed", "每日任务已完成", "每日任務已完成"}
    WW_BATTLE_PASS = {"battle pass", "领取先约电台奖励", "領取先約電臺獎勵"}
    WW_START_CANCELLED = re.compile(r"<[^<>\s]+\.(?:DailyTask|MultiAccountDailyTask) object at 0x[0-9a-fA-F]+> was cancelled while the game was starting")
    IGNORED = ("combat check not in combat", "target_enemy failed", "ocr translations error", "got no frame!", "PostMessage error", "clicked liberation but no effect")
    ERROR_LEVEL = re.compile(r"^(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+)?(?:\[(?:ERROR|ERR|FATAL)\]|(?:ERROR|FATAL)\b)")

    def __init__(self, game, account="", expected_accounts=(), *, finish_on_daily=False,
                 nte_furniture_not_fully_unlocked=False, ef_delivery_failure_notice=False):
        self.result = TaskResult(game=game, account=account)
        self.expected = set(expected_accounts)
        # Only a single-account invocation under external orchestration may
        # finish at DailyTask's final marker; engine-managed coverage still
        # requires its aggregate marker and all configured accounts.
        self.finish_on_daily = finish_on_daily and game == "ww" and not self.expected
        self.completed = set()
        self.current_account = account
        self.task_names = {}
        self.started = False
        self._terminal = False
        self._ww_start_cancelled = False
        self._nte_caught_traceback = False
        self._nte_current = ""
        self._nte_reason = ""
        self._nte_summary_seen = set()
        self._nte_furniture_not_fully_unlocked = game == 'nte' and nte_furniture_not_fully_unlocked
        self._nte_optional_failures = set()
        self._furniture_trace = None
        self._delivery_notice = game == "ef" and ef_delivery_failure_notice
        self._maa_history = MaaHistory()
        self._maa_entries = {}
        self._maa_plan_tokens = {}
        self._maa_unresolved_failure = False
        self._maa_count = 0
        self._maa_records = {}
        self._maa_queue_done = False
        self._maa_queue_time = None
        self._maa_defer_finish = False
        if self.expected:
            self.result.total = len(self.expected)

    def _time(self, line):
        match = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
        if match:
            try:
                return datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                pass
        return time.time()

    def _finish_event(self, status, timestamp, detail=""):
        if self.result.timeline and self.result.timeline[-1].ended is None:
            event = self.result.timeline[-1]
            event.ended = max(timestamp, event.started)
            event.status = status
            event.detail = detail

    def _event(self, name, ts):
        if self.current_account:
            name = f"[{self.current_account}] {name}"
        if self.result.timeline and self.result.timeline[-1].name == name and self.result.timeline[-1].ended is None:
            return
        # A new stage alone is not evidence that the preceding stage succeeded.
        self._finish_event("observed", ts)
        self.result.timeline.append(TimelineEvent(name, ts))
        if len(self.result.timeline) > 500:
            self.result.timeline.pop(0)

    def warn(self, message):
        if message not in self.result.warnings:
            self.result.warnings.append(message[:500])
            self.result.warnings = self.result.warnings[-100:]

    @property
    def terminal(self):
        return self._terminal

    def fail(self, reason, *, event_status=None):
        self._terminal = True
        self.result.status = Status.FAILED
        self.result.error = reason
        interrupted = event_status or ('interrupted' if self.result.game == 'ef' else 'failed')
        if self.result.game == 'ef':
            for event in self.result.timeline:
                if event.ended is None:
                    event.ended, event.status, event.detail = max(time.time(), event.started), interrupted, reason
            self.result.subtask_status = {name: interrupted if state == 'running' else state
                                         for name, state in self.result.subtask_status.items()}
        else:
            self._finish_event(interrupted, time.time(), reason)

    def _success(self, ts):
        if self.result.status == Status.FAILED:
            return
        if self.result.subtask_failures:
            self.fail("子任务失败: " + "、".join(self.result.subtask_failures))
            return
        if self.result.game == "nte":
            unfinished = [name for name, state in self.result.subtask_status.items() if state not in ("success", "skipped")]
            if unfinished:
                self.fail("缺少日常子任务完成标记: " + "、".join(unfinished))
                return
        if self.expected - self.completed:
            self.fail("缺少账号完成记录: " + ", ".join(sorted(self.expected - self.completed)))
            return
        self._terminal = True
        self.result.status = Status.SUCCESS
        self.result.progress = self.result.total
        self._finish_event("success", ts)

    def feed(self, lines, *, more=False):
        # A rotated file or a second writer can put the terminal event before
        # its matching start, or a failure after the queue marker in this batch.
        self._maa_defer_finish = self.result.game == 'ef' and not self.terminal
        for line in lines:
            ts = self._time(line)
            if self.result.game == "ef":
                self._maa(line, ts)
            else:
                self._ok(line, ts)
        if self._maa_defer_finish and not more:
            self._maa_defer_finish = False
            if self._maa_queue_done and not self.terminal:
                self._maa_sync(self._maa_history.end or time.time())
        return self.result

    def _maa(self, line, ts):
        if self._terminal:
            return
        self._maa_history.observe(line, ts)
        if re.search(r'任务启动(?:异常|失败)', line) and 'pipelineOverride=' not in line:
            if '检测到电脑处于锁屏状态' in line:
                self.result.phase = 'desktop_locked'
            self.fail(line[-500:])
            return
        match = re.search(r"任务\[(\d+)\]:\s*entry=(\w+)", line)
        if match:
            self.task_names[int(match[1])] = self.ENTRY_MAPPING.get(match[2], match[2])
            self._maa_entries[int(match[1])] = match[2]
            payload = line.partition('pipelineOverride=')[2].strip()
            if payload:
                try:
                    payload = json.dumps(json.loads(payload), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                except (ValueError, TypeError):
                    pass
            self._maa_plan_tokens[int(match[1])] = match[2] + (':' + hashlib.sha256(payload.encode()).hexdigest() if payload else '')
        count = re.search(r"开始执行任务,\s*数量:\s*(\d+)", line)
        if count:
            self.started = True
            self.result.total = int(count[1])
            self._maa_count = int(count[1])
        event = task_event(line)
        if event:
            key = (event['uuid'], event['id'])
            record = self._maa_records.setdefault(key, {'entry': event['entry'], 'started': None, 'ended': None, 'state': 'pending'})
            if record['entry'] != event['entry']:
                self.fail('MaaEnd 任务结果身份不一致，无法确认完成')
                return
            if event['state'] == 'Starting' and record['started'] is None and record['state'] == 'pending':
                record['started'] = ts
                record['start_stamp'] = timestamp_key(line)
                if record.get('early_stamp') and record['early_stamp'] >= record['start_stamp']:
                    record.update(state='success', ended=record['early_success'])
                else:
                    record['state'] = 'running'
            elif event['state'] in ('Succeeded', 'Failed'):
                if event['state'] == 'Succeeded' and record['started'] is None:
                    record['early_success'] = max(ts, record.get('early_success', -1))
                    record['early_stamp'] = max(timestamp_key(line), record.get('early_stamp', ''))
                    return
                if event['state'] == 'Succeeded' and timestamp_key(line) < record['start_stamp']:
                    return  # A stale terminal record cannot prove a later start succeeded.
                state = 'success' if event['state'] == 'Succeeded' else 'failed'
                if record['state'] != 'failed':
                    record['state'] = state
                    record['ended'] = ts
        if 'kind: task-failed' in line:
            self._maa_unresolved_failure = True
            self.result.status = Status.FAILED
            self.result.error = 'MaaEnd 报告子任务失败，等待逐项结果'
            self.warn(line[-500:])
        if re.search(r'\bFATAL\b|Unhandled exception|unhandled exception', line) and 'pipelineOverride=' not in line:
            self.fail(line[-500:])
            return
        if self.ERROR_LEVEL.match(line):
            self.warn(line[-500:])
        if "kind: tasks-completed" in line or "自动执行任务完成" in line:
            self._maa_queue_done = True
            if self._maa_queue_time is None:
                self._maa_queue_time = time.monotonic()
        self._maa_sync(ts)

    def _maa_sync(self, ts):
        if not self._maa_count or self._terminal:
            return
        self.result.subtask_plan_confirmed = set(self._maa_entries) == set(range(self._maa_count))
        self.result.task_plan = [self._maa_plan_tokens[index] for index in sorted(self._maa_entries)]
        available = list(self._maa_records.values())
        states, failures, timeline = {}, {}, []
        for index in sorted(self._maa_entries):
            entry = self._maa_entries[index]
            name = self.task_names[index]
            if name in states:
                name += f' [{index + 1}]'
            record = next((record for record in available if record['entry'] == entry), None)
            state = 'pending'
            if record is not None:
                available.remove(record)
                # A terminal success alone cannot establish this task ran.
                state = record['state'] if record['started'] is not None or record['state'] == 'failed' else 'pending'
                if record['started'] is not None:
                    timeline.append(TimelineEvent(name, record['started'], record['ended'], state,
                                                  'MaaEnd 明确报告任务失败' if state == 'failed' else ''))
                if state == 'failed':
                    failures[name] = 'MaaEnd 明确报告任务失败；请检查游戏更新提示或当前游戏画面'
            states[name] = state
        # Do not change the framework record. History validation must still
        # compare its actual failed state before applying the user's policy.
        if (self._delivery_notice and self._maa_queue_done and self.result.subtask_plan_confirmed
                and not self._maa_unresolved_failure and "转交委托" in failures
                and list(self._maa_entries.values()).count("DeliveryJobsMain") == 1
                and any(e.name == "转交委托" and e.status == "failed" for e in timeline)):
            states["转交委托"] = "skipped"
            failures.pop("转交委托")
            for event in timeline:
                if event.name == "转交委托":
                    event.status, event.detail = "skipped", "转交委托失败，仅提示"
            self.warn("转交委托失败，按设置仅提示，不计入完成进度")
            if not failures and self.result.error.startswith("MaaEnd 子任务失败:"):
                self.result.status, self.result.error = Status.RUNNING, ""
        self.result.total = self._maa_count - list(states.values()).count("skipped")
        self.result.subtask_status = states
        self.result.subtask_failures = failures
        self.result.timeline = timeline
        self.result.progress = sum(state == 'success' for state in states.values())
        if failures:
            self.result.status = Status.FAILED
            self.result.error = 'MaaEnd 子任务失败: ' + '、'.join(failures)
        if (not self._maa_defer_finish and self._maa_queue_done and self.result.subtask_plan_confirmed
                and all(s in ('success', 'failed', 'skipped') for s in states.values())):
            if failures or self._maa_unresolved_failure:
                self.fail(self.result.error or 'MaaEnd 报告子任务失败，但缺少对应逐项失败记录')
            else:
                self._success(ts)

    @property
    def maa_awaiting_evidence(self):
        return self._maa_queue_done and not self.terminal and self.result.subtask_plan_confirmed

    def reconcile_maa(self, directory, instance, launched_at):
        if not self.maa_awaiting_evidence:
            return ""
        plan = {self._maa_entries[i]: self.task_names[i] for i in range(self._maa_count)}
        if len(plan) != self._maa_count:
            return ""
        patch = self._maa_history.match(directory, instance, plan, self._maa_records, launched_at)
        if not patch:
            return ""
        for key, (state, ended, _) in patch.items():
            self._maa_records[key].update(state=state, ended=ended)
        note = "MaaEnd 本轮历史核实：" + "、".join(
            label + ("已完成" if state == "success" else "失败") for state, _, label in patch.values())
        self.warn(note)
        self._maa_sync(self._maa_history.end)
        return note

    def mark_unverified_queue(self):
        if (self.maa_awaiting_evidence and not self._maa_unresolved_failure
                and not self.result.subtask_failures and self.result.progress > 0):
            self.result.phase = 'maa_unverified'
            missing = [name for name, state in self.result.subtask_status.items() if state not in ('success', 'skipped')]
            self.fail("MaaEnd 队列已结束，但缺少逐项成功记录，未确认：" + "、".join(missing))

    def check_completion(self):
        if self.result.game == 'ef' and self._maa_queue_time is not None and not self._terminal:
            if time.monotonic() - self._maa_queue_time >= 10:
                self.mark_unverified_queue()
                if not self.terminal:
                    self.fail(self.result.error or 'MaaEnd 队列已结束，但缺少逐项成功记录，不能确认任务完成')

    def _furniture_notice(self, line, boundary):
        """Defer only ok-nte's per-item wait traceback, even across log polls."""
        if not self._nte_furniture_not_fully_unlocked or self._nte_current != '异象家具':
            return False
        if self.result.subtask_status.get('异象家具') != 'running':
            return False
        text = line.strip()
        if re.fullmatch(r'(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:[,.]\d+)? )?ERROR (?:TaskExecutor )?'
                        r'FurnitureTask:领取异象家具失败[:：]\s*Labels\.anomaly_\w+ '
                        r'Traceback \(most recent call last\):', text):
            if self._furniture_trace in ('pending', 'reward_failure'):
                return False  # A second traceback cannot absolve an unconfirmed one.
            self._furniture_trace = 'pending'
            self._nte_reason = ''
            return True
        if self._furniture_trace:
            if text == 'ok.task.exceptions.WaitFailedException' and self._furniture_trace == 'pending':
                self._furniture_trace = 'wait_failed'
            elif boundary or 'Successfully Executed Task' in text:
                self.fail('异象家具领取异常，未确认异常类型或引擎处理结果')
                return True
            elif 'ERROR' in text:
                if self._furniture_trace != 'wait_failed' or not re.search(
                        r'\bFurnitureTask:\s*异象家具奖励未能全部领取成功$', text):
                    self.fail('异象家具领取出现其他异常')
                    return True
                self._furniture_trace = 'reward_failure'
        return False

    def _ok(self, line, ts):
        if self._ww_start_cancelled:
            return
        if self.result.game == "nte":
            start = re.search(r"(?:DailyRoutineTask:\s*|^)开始任务[:：]\s*(.+)", line)
            done = re.search(r"(?:DailyRoutineTask:\s*|^)任务完成[:：]\s*(.+)", line)
            summary = re.search(r"DailyRoutineTask:\s*info_set (success|failed|skipped) (\[.*\])\s*$", line)
            if self._furniture_notice(line, start or done or summary):
                return
            if start:
                self._nte_current = start[1].strip()
                self._nte_reason = ""
                self.result.subtask_status[self._nte_current] = "running"
                self._event(self._nte_current, ts)
            if done:
                name = done[1].strip()
                self._nte_optional_failures.discard(name)
                self.result.subtask_status[name] = "success"
                self.result.subtask_failures.pop(name, None)
                self._finish_event("success", ts)
            if summary:
                try:
                    names = ast.literal_eval(summary[2])
                    if isinstance(names, list) and len(names) <= 256 and all(isinstance(n, str) for n in names):
                        self._nte_summary_seen.add(summary[1])
                        self.result.subtask_plan_confirmed = self._nte_summary_seen == {"success", "failed", "skipped"}
                        for name in names:
                            if summary[1] == 'failed' and name in self._nte_optional_failures:
                                self.result.subtask_status[name] = 'skipped'
                                self.result.subtask_failures.pop(name, None)
                                continue
                            self.result.subtask_status[name] = summary[1]
                            if summary[1] == "success":
                                self.result.subtask_failures.pop(name, None)
                            elif summary[1] == "failed":
                                self.result.subtask_failures.setdefault(name, "引擎日常汇总标记此任务失败")
                except (ValueError, SyntaxError):
                    pass
            if "wait_until timeout" in line and self._nte_current:
                if "find_traval_button" in line:
                    self._nte_reason = "等待传送按钮超时"
                elif "run_to_fountain" in line:
                    self._nte_reason = "喷泉路线到达检查超时"
            if "ERROR" in line and "DailyRoutineTask:" not in line and self._nte_current:
                self._nte_reason = line.rsplit(":", 1)[-1].strip()[:300]
            # DailyRoutineTask catches an individual task failure and continues
            # its remaining plan. Preserve it for the final aggregate result.
            caught = re.search(r"(?:DailyRoutineTask:\s*|^)(?:任务运行失败|任务失败)[:：]\s*(.+?)(?:\s+Traceback\b|$)", line)
            if caught:
                name = caught[1].strip()[:200]
                reason = self._nte_reason or line[-500:]
                if (self._nte_furniture_not_fully_unlocked and name == '异象家具'
                        and self._nte_current == name and self._furniture_trace in (None, 'reward_failure')
                        and reason == '异象家具奖励未能全部领取成功'):
                    self._furniture_trace = None
                    self._nte_optional_failures.add(name)
                    self.result.subtask_failures.pop(name, None)
                    self.result.subtask_status[name] = 'skipped'
                    self._finish_event('skipped', ts, '未完全解锁，奖励未能全部领取，仅提示')
                    self.warn('异象家具未完全解锁：按用户设置将奖励未能全部领取降为提示，不计为完成或失败')
                else:
                    if self._furniture_trace:
                        self.fail('异象家具领取异常未确认为奖励未领全')
                        return
                    self._nte_optional_failures.discard(name)
                    self.result.subtask_failures[name] = reason
                    self.result.subtask_status[name] = "failed"
                    self._finish_event("failed", ts, reason)
                    self.warn(f"子任务 {name} 失败，继续执行后续日常")
                self._nte_caught_traceback = True
                self._nte_progress()
                return
            self._nte_progress()
            if self._nte_caught_traceback:
                record = re.match(r"^(?:\d{4}-\d{2}-\d{2}|INFO\b|ERROR\b|WARN\b|DEBUG\b|TaskExecutor\b|DailyRoutineTask\b)", line)
                if not record and not any(word in line for word in ("开始任务: ", "任务完成: ", "Successfully Executed Task")):
                    return  # Continuation of a traceback already caught by the tool.
                self._nte_caught_traceback = False
        if any(word in line.lower() for word in ("traceback (most recent call last)", "unhandled exception", "task failed", "任务失败")):
            self.fail(line[-500:])
            return
        if "ERROR" in line and not any(word in line for word in self.IGNORED):
            self.warn(line)
        if self.result.game == "ww":
            record = self.WW_RECORD.fullmatch(line)
            if (record is not None and record['source'] == 'start_controller'
                    and self.WW_START_CANCELLED.fullmatch(record['message'].strip())):
                self._ww_start_cancelled = True
                self.fail('ok-ww 在启动游戏时取消了日常启动请求，未开始日常；请检查任务启动参数兼容性')
                return
            daily_info = (record is not None and record['source'] == 'DailyTask'
                          and record['level'] in (None, 'INFO'))
            acc = re.search(r"(?:正在选择账号：|登录成功：|检测到已完成账号：).*?(\d{4})\s*$", line)
            if acc:
                self.current_account = acc[1]
                if "已完成账号" in line:
                    self.completed.add(acc[1])
            if daily_info and record['message'].strip() in self.WW_BATTLE_PASS:
                self._event('领取电台奖励', ts)
            else:
                for marker, stage in self.WW_STAGES.items():
                    if marker in line:
                        self._event(stage, ts)
                        break
            if daily_info and record['message'].strip() in self.WW_DAILY_DONE:
                self.completed.add(self.current_account or "当前账号")
                completed = self.completed & self.expected if self.expected else self.completed
                self.result.progress = min(len(completed), self.result.total)
                self._finish_event("success", ts)
                if self.finish_on_daily:
                    self._success(ts)
            skipped = re.search(r"跳过 .*?(\d{4})\s*（已完成）", line)
            if skipped:
                self.completed.add(skipped[1])
            # Exit event set only means an exit signal, not successful completion.
            if any(marker in line for marker in ("all tasks completed", "所有账号任务完成", "Successfully Executed Task")):
                self._success(ts)
        else:
            if "TaskExecutor:start execute" in line:
                self._event("启动异环引擎", ts)
            if "Successfully Executed Task, Exiting Game and App!" in line:
                self._success(ts)

    def _nte_progress(self):
        active = [status for status in self.result.subtask_status.values() if status != "skipped"]
        if self.result.subtask_status:
            self.result.total = len(active)
            self.result.progress = active.count("success")

    def process_exited(self, code):
        if code != 0:
            self.fail(f"子进程异常退出，退出码 {code}")
        elif self.result.game == 'ef' and not self._terminal:
            self.mark_unverified_queue()
            if self.terminal:
                return self.result
            reason = self.result.error or 'MaaEnd 已退出，但缺少完整的逐项成功记录，不能确认任务完成'
            self.fail(reason)
        elif self.result.status not in (Status.SUCCESS, Status.FAILED):
            # A zero exit code and partial progress are insufficient completion evidence.
            self.fail("进程已退出，但缺少完整任务完成标记")
        return self.result
