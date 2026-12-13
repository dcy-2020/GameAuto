"""Serial orchestration shared by GUI, scheduled CLI and simulation."""
import copy
import threading
import time
from datetime import datetime
from pathlib import Path

from .adapters import GAMES
from .ai import AIServiceError, interruptible_call
from .ai_providers import check_effort
from .ai_usage import usage_text
from .config import ConfigError, effective_config, normalize_config, validate_config
from .completion import NTECompletion
from .control import Cancelled, Control, DeadlineExceeded
from .locking import InstanceLock
from .logs import LogParser, LogTail
from .maa import MaaEvidenceTail
from .models import RunResult, Status, TaskResult, TimelineEvent
from .notifications import format_report, send_message
from .patrol import Patrol
from .reporting import History, ReportLogger, redact, redact_data
from .storage import atomic_json
from .ww import WWLogTail, WWLoginWait


class TaskRunner:
    def __init__(self, config, log_callback=None, progress_callback=None, status_callback=None,
                 *, backend_factory=None, simulate=False, lock_factory=InstanceLock):
        self.config = normalize_config(copy.deepcopy(config))
        self.log_callback, self.progress_callback, self.status_callback = log_callback, progress_callback, status_callback
        self.backend_factory, self.lock_factory = backend_factory, lock_factory
        self.simulate = simulate
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._running = False
        self.result = RunResult()
        self.report_path = None

    @staticmethod
    def _callback(callback, *args):
        if callback:
            try:
                callback(*args)
            except Exception:
                pass

    def start(self):
        with self._lock:
            if self._running:
                return False
            self._stop.clear()
            self._running = True
            self.result = RunResult(
                started=datetime.now().astimezone().isoformat(timespec="microseconds"),
                expected_accounts=list(self.config["okww_expected_accounts"]) if self.config["okww_run_mode"] == 2 else [],
            )
            self.report_path = None
            self._thread = threading.Thread(target=self._run, name="gameauto-runner", daemon=False)
            self._thread.start()
        return True

    def stop(self):
        self._stop.set()

    def is_running(self):
        with self._lock:
            return self._running

    def join(self, timeout=None):
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout)
        return not (thread and thread.is_alive())

    def _progress(self, result):
        self._callback(self.progress_callback, result.to_dict())

    def _phase(self, events, name, action, *, completed_status="success", failure_message=""):
        event = TimelineEvent(name, time.time())
        events.append(event)
        try:
            value = action()
            if failure_message and not value:
                raise RuntimeError(failure_message)
            event.status = completed_status
            return value
        except Exception as exc:
            event.status = "cancelled" if isinstance(exc, Cancelled) else "timeout" if isinstance(exc, DeadlineExceeded) else "failed"
            event.detail = redact(str(exc), self.cfg)
            raise
        finally:
            event.ended = time.time()

    @staticmethod
    def _identify_account(task, account):
        task.account = account
        for event in task.timeline:
            if event.name.startswith("[当前账号]"):
                event.name = f"[{account}]" + event.name[len("[当前账号]"):]

    def _check_ai(self, patrol, spec, result, control, last_activity, log_timeout):
        control.check()
        now = time.monotonic()
        if patrol.wants_sample(now):
            try:
                sample = getattr(self.backend, "sample_scene", None)
                scene = sample(spec) if sample else None
            except (Cancelled, DeadlineExceeded):
                raise
            except Exception as exc:
                scene = None
                self.logger.log(f"AI 画面采样失败 ({type(exc).__name__})", "WARN")
            note = patrol.sample(now, scene)
            if note:
                self.logger.log(f"{spec.label} AI 复查 · {note}")
        now = time.monotonic()
        idle = now - last_activity
        review = patrol.decide(now, idle, result)
        if not review or idle >= log_timeout:
            return
        context = f"{spec.label}日常。{review.context}"
        mode = "只观察" if review.observe_only else "检查弹窗"
        self.logger.log(f"{spec.label} AI 检查 · {review.reason} · {mode} · {review.effort}")
        acted = False
        try:
            limit = control.child(log_timeout - idle)
            acted = self.backend.recover(spec, context, limit, review=review)
        except DeadlineExceeded:
            control.check()  # Only propagate the real attempt deadline.
        except Cancelled:
            raise
        except AIServiceError as exc:
            self.logger.log(f"AI 恢复失败 · {exc}", "WARN")
        except Exception as exc:
            self.logger.log(f"AI 恢复失败 ({type(exc).__name__})", "WARN")
        finally:
            patrol.checked(time.monotonic(), review, acted)

    def _attempt(self, spec, account, round_number, attempt):
        cfg = self.cfg
        log_timeout = cfg["maaend_log_timeout"] if spec.key == "ef" else cfg["log_timeout"]
        control = self.control.child(cfg["global_task_timeout"])
        expected = cfg["okww_expected_accounts"] if spec.key == "ww" and cfg["okww_run_mode"] == 2 and cfg["ww_account_strategy"] == "engine" else ()
        parser = LogParser(spec.key, account, expected, finish_on_daily=spec.external_accounts(cfg),
                           nte_furniture_not_fully_unlocked=cfg['nte_furniture_not_fully_unlocked'],
                           ef_delivery_failure_notice=cfg['ef_delivery_failure_notice'])
        result = parser.result
        result.round, result.attempt = round_number, attempt
        process = None
        began = time.monotonic()
        last_activity = began
        ai_enabled = not self.simulate and cfg["enable_ai_assist"] and cfg["ai_max_attempts"] > 0
        patrol = Patrol(cfg, began) if ai_enabled else None
        tail = None
        history_until = None
        update_started = None
        was_updating = False
        login_wait = WWLoginWait() if spec.key == 'ww' and cfg['ww_login_focus_recovery'] and not self.simulate else None
        self.logger.log(f"{spec.label} {account} · 第 {round_number} 轮 · 尝试 {attempt}/{cfg[spec.attempts_key]}")
        try:
            control.check()
            tail = LogTail(lambda: spec.log_files(cfg))
            if spec.key == 'ef' and not self.simulate:
                tail = MaaEvidenceTail(tail, cfg['maaend_log_dir'])
            elif spec.key == 'ww' and not self.simulate:
                tail = WWLogTail(tail, Path(cfg['okww_path']) / 'logs')
            if not self.simulate:
                tail.arm()
            if spec.key == "ww":
                parser._event("启动引擎与环境初始化", time.time())
            process = self.backend.launch(spec, control)
            if isinstance(tail, (MaaEvidenceTail, WWLogTail)):
                tail.set_process(process)
            control.wait(0 if self.simulate else cfg["process_start_wait"])
            while True:
                control.check()
                code = process.poll()
                if (spec.key == 'ef' and code is not None and not self.simulate
                        and hasattr(process, 'follow_update') and process.follow_update(control)):
                    # Check the replacement before reading framework events so
                    # its PID and agent children are in the evidence allowlist.
                    code = process.poll()
                    tail.set_process(process)
                    history_until = None
                    parser = LogParser('ef', account)
                    result = parser.result
                    result.round, result.attempt = round_number, attempt
                    last_activity = time.monotonic()
                    if patrol:
                        # New evidence epoch, same attempt limits and cooldown.
                        patrol.reset(last_activity)
                if self.simulate:
                    lines = process.lines()
                    if expected:
                        lines = [f"检测到已完成账号：{a}" for a in expected] + lines
                else:
                    lines = tail.read(final=code is not None)
                    if tail.changed:
                        last_activity = time.monotonic()
                updating = isinstance(tail, WWLogTail) and tail.update_active
                if updating and not was_updating:
                    if update_started is None:
                        update_started = time.monotonic()
                    parser._event('启动器更新与依赖安装', time.time())
                    self.logger.log(f"鸣潮检测到启动器更新，更新阶段最多等待 {cfg['ww_update_timeout']} 秒")
                elif was_updating and not updating:
                    last_activity = time.monotonic()
                    parser._event('启动引擎与环境初始化', time.time())
                    if patrol:
                        patrol.reset(last_activity)
                    self.logger.log('鸣潮更新阶段结束，恢复游戏日志超时监控')
                was_updating = updating
                if isinstance(tail, WWLogTail) and tail.update_error:
                    parser.fail('ok-ww 启动器更新失败: ' + tail.update_error)
                parser.feed(lines, more=not self.simulate and tail.more)
                if patrol and not updating:
                    patrol.observe(time.monotonic(), result, lines, getattr(tail, "node_signals", ()))
                self._progress(result)
                if updating and not parser.terminal and time.monotonic() - update_started >= cfg['ww_update_timeout']:
                    parser.fail('ok-ww 启动器更新未完成，已达到更新等待上限', event_status='timeout')
                    result.status = Status.TIMEOUT
                    break
                if spec.key == 'ef' and parser.terminal and result.status == Status.FAILED:
                    break
                if not self.simulate and tail.more:
                    continue  # Drain buffered writes before deciding an exited process failed.
                if isinstance(tail, MaaEvidenceTail) and parser.maa_awaiting_evidence and code in (None, 0):
                    note = parser.reconcile_maa(cfg["maaend_path"], cfg["maaend_instance"],
                                               getattr(process, "launched_at", None))
                    if note:
                        self.logger.log(note)
                        self._progress(result)
                    if not parser.terminal:
                        # The webview may flush its history after the queue marker.
                        # Do not run AI or renew inactivity while waiting for that file.
                        if history_until is None:
                            history_until = time.monotonic() + 3
                        remaining = history_until - time.monotonic()
                        if remaining > 0:
                            control.wait(min(0.5, remaining))
                            continue
                        parser.check_completion()
                        if code is None and not parser.terminal:
                            control.wait(1)
                            continue
                else:
                    parser.check_completion()
                if code is not None:
                    parser.process_exited(code)
                if parser.terminal:
                    break
                now = time.monotonic()
                if login_wait is not None and not updating and login_wait.observe(lines, now):
                    restore = getattr(self.backend, 'restore_login_foreground', None)
                    if callable(restore):
                        control.check()
                        try:
                            restored = restore(spec, control)
                            note = ('已恢复游戏前台，继续等待引擎确认登录' if restored
                                    else '游戏已在前台，仍需由引擎确认登录')
                            warning = f'登录连接持续等待，{note}（检查 {login_wait.attempts}/2）'
                        except (RuntimeError, OSError) as exc:
                            warning = f'登录等待时无法恢复游戏前台（检查 {login_wait.attempts}/2）: {redact(str(exc), cfg)}'
                        parser.warn(warning)
                        self.logger.log(warning, 'WARN')
                if not updating and now - last_activity >= log_timeout:
                    parser.fail("日志长时间无新增内容", event_status='timeout' if spec.key == 'ef' else None)
                    result.status = Status.TIMEOUT
                    break
                if patrol and not updating and (patrol.checks < cfg["ai_max_attempts"] or patrol.verify):
                    self._check_ai(patrol, spec, result, control, last_activity, log_timeout)
                    # If inference occupied a polling cycle, drain new evidence
                    # immediately, including completion at the idle deadline.
                    after = time.monotonic()
                    if after - now >= cfg["watchdog_interval"] or after - last_activity >= log_timeout:
                        continue
                control.wait(cfg["watchdog_interval"])
        except Cancelled as exc:
            parser.fail(str(exc), event_status='cancelled' if spec.key == 'ef' else None)
            result.status = Status.CANCELLED
        except DeadlineExceeded as exc:
            parser.fail(str(exc), event_status='timeout' if spec.key == 'ef' else None)
            result.status = Status.TIMEOUT
        except Exception as exc:
            parser.fail(redact(str(exc), cfg))
        finally:
            if process is not None:
                try:
                    self.backend.stop_process(process, keep_game=spec.external_accounts(cfg))
                except Exception as exc:
                    parser.fail(f"进程清理失败: {redact(str(exc), cfg)}")
            result.duration = time.monotonic() - began
            if not self.simulate:
                if isinstance(tail, MaaEvidenceTail):
                    # Bounded final drain captures shutdown diagnostics before a
                    # retry lets MaaEnd clear its logs. It cannot change results.
                    try:
                        for _ in range(4):
                            tail.read(final=True)
                            if not tail.more:
                                break
                    except OSError as exc:
                        result.warnings.append(f'MaaEnd 结束日志读取失败 ({type(exc).__name__})')
                    self.logger.archive_attempt(spec, result, evidence=tail.evidence, diagnostics=tail.snapshot())
                elif isinstance(tail, WWLogTail):
                    self.logger.archive_attempt(spec, result, launcher_evidence=tail.update_evidence)
                else:
                    self.logger.archive_attempt(spec, result, evidence=getattr(tail, 'evidence', ()))
        self.logger.log(f"{spec.label} {account}: {result.status.value}" + (f" · {result.error}" if result.error else ""), "INFO" if result.status == Status.SUCCESS else "WARN")
        return result

    @staticmethod
    def _merge_maa_attempts(history, result):
        snapshot = copy.deepcopy(result.to_dict())
        snapshot.pop('attempt_results', None)
        snapshot['status'] = result.status.value
        history.append(snapshot)
        result.attempt_results = copy.deepcopy(history)
        confirmed = [item for item in history if item['subtask_plan_confirmed'] and item['task_plan']]
        if not confirmed:
            return
        plan = confirmed[-1]['task_plan']
        compatible = [item for item in confirmed if item['task_plan'] == plan]
        if len(compatible) != len(confirmed):
            result.warnings.append('终末地任务计划已变化，未合并不同计划的已完成记录')
        states, events, attempts, errors = {}, {}, {}, {}
        for item in compatible:
            for name, state in item['subtask_status'].items():
                if states.get(name) == 'success':
                    if state == 'failed':
                        result.warnings.append(f'{name}已在尝试 {attempts[name]} 完成，保留已完成记录')
                    continue
                states[name], attempts[name] = state, item['attempt']
                event = next((e for e in reversed(item['timeline']) if e['name'] == name), None)
                if event:
                    events[name] = TimelineEvent(**copy.deepcopy(event))
                if state == 'failed':
                    errors[name] = item['subtask_failures'].get(name, '引擎明确报告失败')
                else:
                    errors.pop(name, None)
        result.task_plan, result.subtask_plan_confirmed = list(plan), True
        result.subtask_status, result.subtask_attempts = states, attempts
        result.subtask_failures = errors
        result.total = sum(s != 'skipped' for s in states.values())
        result.progress = sum(s == 'success' for s in states.values())
        result.timeline = [events[name] for name in states if name in events]
        # Preserve the latest attempt's failure/timeout/cancellation even if the
        # union contains successes. Only a complete successful run is success.

    def _retry(self, spec, account, round_number):
        elapsed = 0
        failures = []
        nte_states, nte_errors, nte_events, nte_attempts = {}, {}, {}, {}
        nte_plan_confirmed = False
        maa_history = []
        for attempt in range(1, self.cfg[spec.attempts_key] + 1):
            self.control.check()
            result = self._attempt(spec, account, round_number, attempt)
            if spec.key == 'ef':
                self._merge_maa_attempts(maa_history, result)
            if spec.key == "nte" and result.subtask_status:
                nte_plan_confirmed |= result.subtask_plan_confirmed
                for name, state in result.subtask_status.items():
                    if nte_states.get(name) == "success":
                        if state == "failed":
                            result.warnings.append(f"{name}已在尝试 {nte_attempts[name]} 完成，保留已完成记录")
                        continue
                    nte_states[name] = state
                    nte_attempts[name] = attempt
                    event = next((e for e in reversed(result.timeline) if e.name == name), None)
                    if event:
                        nte_events[name] = copy.deepcopy(event)
                    if state == "failed":
                        nte_errors[name] = result.subtask_failures.get(name, "引擎未确认完成")
                    else:
                        nte_errors.pop(name, None)
                result.subtask_status = dict(nte_states)
                result.subtask_plan_confirmed = nte_plan_confirmed
                result.subtask_attempts = dict(nte_attempts)
                result.subtask_failures = dict(nte_errors)
                result.timeline = [nte_events[name] for name in nte_states if name in nte_events]
                active = [state for state in nte_states.values() if state != "skipped"]
                result.total, result.progress = len(active), active.count("success")
                # Merge explicit completions across retries, but never conceal
                # a runtime crash, cancellation, timeout or incomplete log.
                if result.error.startswith("子任务失败:"):
                    result.error = "子任务失败: " + "、".join(nte_errors) if nte_errors else ""
                    if not nte_errors and all(s in ("success", "skipped") for s in nte_states.values()):
                        result.status = Status.SUCCESS
            elapsed += result.duration
            result.duration = elapsed
            if result.status in (Status.SUCCESS, Status.CANCELLED) or attempt == self.cfg[spec.attempts_key]:
                break
            if (spec.key == 'ef' and result.phase in ('desktop_locked', 'maa_unverified')
                    and not result.subtask_failures):
                reason = ('电脑锁屏，停止本轮重试，请解锁后再运行' if result.phase == 'desktop_locked'
                          else '队列已结束但完成证据不足，保留异常并停止整套重试，避免重复执行')
                result.warnings.append(reason)
                self.logger.log(result.warnings[-1], "WARN")
                break
            if self.control.deadline is not None and self.control.deadline <= time.monotonic():
                break
            failures.append(f"尝试 {attempt}: {result.error}")
            self.logger.log(f"{spec.label} 准备重试", "WARN")
            try:
                self.control.wait(self.cfg["retry_wait"])
            except (Cancelled, DeadlineExceeded) as exc:
                result.status = Status.CANCELLED if isinstance(exc, Cancelled) else Status.TIMEOUT
                result.error = str(exc)
                break
        result.warnings = (failures + result.warnings)[-100:]
        self.result.tasks.append(result)
        self._progress(result)
        self.control.check()
        return result

    def _menu_recovery(self, spec, context, control):
        try:
            return self.backend.recover(spec, context, control)
        except (Cancelled, DeadlineExceeded):
            raise
        except AIServiceError as exc:
            self.logger.log(f"AI 辅助不可用，继续原有菜单识别 · {exc}", "WARN")
        except Exception as exc:
            self.logger.log(f"AI 辅助跳过 ({type(exc).__name__})", "WARN")
        return False

    def _game(self, spec, round_number):
        cfg = self.cfg
        journal = None
        if spec.key == "nte" and not self.simulate and cfg["nte_cache_completed_today"]:
            journal = NTECompletion(cfg)
            try:
                completed = journal.read()
            except (OSError, ValueError):
                completed = None
                self.logger.log("异环今日完成记录不可用，将正常执行", "WARN")
            if completed:
                count = len(completed['completed'])
                task = TaskResult('nte', Status.SKIPPED, round=round_number,
                    phase='already_completed_today', progress=count, total=count, attempt=0,
                    subtask_status={name: 'success' for name in completed['completed']},
                    warnings=['完成来源：用户确认' if completed.get('source') == 'user' else '完成来源：引擎明确完成记录'])
                self.result.tasks.append(task)
                self.logger.log("异环今日已完成，跳过重复执行")
                self._progress(task)
                return  # Do not launch or clean up another already-running game.
        first = None
        multi = spec.external_accounts(cfg)
        switch_started = None
        pending = []
        active = None
        try:
            if multi:
                self._phase(pending, "[当前账号] 启动前清理", lambda: self.backend.begin_game(spec, self.control))
            else:
                self.backend.begin_game(spec, self.control)
            first = self._retry(spec, "当前账号" if spec.key == "ww" else "", round_number)
            active = first
            first.timeline[:0] = pending
            pending = []
            if journal is not None:
                try:
                    journal.record(first)
                except (OSError, ValueError):
                    self.logger.log("无法保存异环今日完成记录", "WARN")
            if not multi or first.status != Status.SUCCESS:
                return
            accounts = list(cfg["okww_expected_accounts"])
            switch_started = time.monotonic()
            self.logger.log("鸣潮当前账号日常完成，已停止引擎并保留游戏，开始登出识别账号")
            switcher = self.backend.switcher(self.control)
            recover = None
            if not self.simulate and cfg["enable_ai_assist"] and cfg["ai_max_attempts"]:
                recover = self._menu_recovery
            current = self._phase(first.timeline, "[当前账号] 结算、返回登录界面并识别账号",
                                  lambda: switcher.logout(spec, accounts, ai=recover))
            if current not in accounts:
                raise RuntimeError("首发账号不在预期列表中，无法确认多账号覆盖范围")
            self._identify_account(first, current)
            index = accounts.index(current)
            remaining = accounts[index + 1:] + accounts[:index]
            self.logger.log(f"鸣潮已完成账号 [{current}]，后续顺序：" + " → ".join(remaining))
            for offset, target in enumerate(remaining):
                self.control.check()
                self.logger.log(f"鸣潮切换至账号 [{target}]")
                self._phase(pending, f"[{target}] 切换账号并确认登录",
                    lambda: switcher.login(spec, target, current), failure_message=f"切换至账号 {target} 失败")
                self._phase(pending, f"[{target}] 等待大世界加载",
                    lambda: self.control.wait(0 if self.simulate else cfg["process_start_wait"]), completed_status="observed")
                task = self._retry(spec, target, round_number)
                active = task
                task.timeline[:0] = pending
                pending = []
                if task.status != Status.SUCCESS:
                    break
                if offset < len(remaining) - 1:
                    current = self._phase(task.timeline, f"[{target}] 结算、返回登录界面并识别账号",
                        lambda: switcher.logout(spec, accounts, ai=recover))
                    if current != target:
                        raise RuntimeError(f"实际账号 {current} 与目标 {target} 不一致")
        except (Cancelled, DeadlineExceeded):
            raise
        except Exception as exc:
            error = redact(str(exc), cfg)
            switching = multi and first is not None and first.status == Status.SUCCESS
            self.result.tasks.append(TaskResult(
                spec.key, Status.FAILED, round=round_number, error=error,
                phase="account_switch" if switching else "",
                duration=time.monotonic() - switch_started if switch_started is not None else 0,
                total=0 if switching else 1, attempt=0 if switching else 1,
                timeline=pending,
            ))
            pending = []
            self.logger.log(f"{spec.label}: {error}", "ERROR")
        finally:
            try:
                if multi:
                    self.logger.log("鸣潮多账号流程结束，清理游戏客户端")
            finally:
                if multi:
                    # _retry may propagate cancellation after appending its
                    # result. Keep the preceding login/setup records attached.
                    latest = next((task for task in reversed(self.result.tasks) if task.game == spec.key and task.round == round_number), active)
                    if latest is not None:
                        latest.timeline[:0] = pending
                        account = latest.account or "当前账号"
                        self._phase(latest.timeline, f"[{account}] 执行游戏清理与结束", lambda: self.backend.end_game(spec))
                        self._progress(latest)
                    else:
                        self.backend.end_game(spec)
                else:
                    try:
                        self.backend.end_game(spec)
                    except Exception as exc:
                        if spec.key != 'ef':
                            raise
                        detail = '终末地退出清理失败：' + redact(str(exc), cfg)
                        self.logger.log(detail, 'ERROR')
                        latest = next((task for task in reversed(self.result.tasks)
                                       if task.game == 'ef' and task.round == round_number), None)
                        if latest is None:
                            raise
                        if latest.status == Status.SUCCESS:
                            latest.status = Status.FAILED
                        latest.error = '；'.join(filter(None, (latest.error, detail)))
                        latest.warnings.append(detail)
                        self._progress(latest)
                        self.control.check()
                        raise RuntimeError(detail) from exc

    def _run(self):
        started = time.monotonic()
        self.control = Control(self._stop)
        self.logger = self.backend = None
        lock = None
        locked = False
        history = None
        history_saved = False
        persisted_result = None
        self.cfg = effective_config(self.config)
        if self.simulate:
            self.cfg["report_log_path"] = str(Path(self.cfg["report_log_path"]) / "simulation")
        enabled = [g for g in GAMES if self.cfg["enable_" + g.prefix]]
        try:
            lock = self.lock_factory()
            errors = validate_config(self.cfg, check_runtime=not self.simulate)
            if errors:
                raise ConfigError("\n".join(errors))
            if not enabled:
                raise ConfigError("至少启用一个游戏模块")
            self.control.deadline = started + self.cfg["max_program_runtime"]
            self.control.check()
            lock.acquire()
            locked = True
            self.logger = ReportLogger(self.cfg, self.log_callback)
            self._callback(self.status_callback, "running")
            factory = self.backend_factory
            if factory is None:
                from .windows import SimulatedBackend, WindowsBackend
                factory = SimulatedBackend if self.simulate else WindowsBackend
            self.backend = factory(self.cfg, self.logger)
            if self.cfg["enable_ai_assist"] and self.cfg["ai_max_attempts"] and not self.simulate:
                self.logger.log(f"AI 巡检与弹窗恢复已启用 · {self.cfg['ai_provider']} / {self.cfg['ai_model']} · "
                                f"巡检 {check_effort(self.cfg, observe_only=True)} · 恢复 {check_effort(self.cfg)} · "
                                f"多次未恢复 {check_effort(self.cfg, unresolved_actions=2)} · "
                                f"每次尝试上限 {self.cfg['ai_max_attempts']} 次")
            self.backend.ready(self.control)
            for round_number in range(1, self.cfg["total_rounds"] + 1):
                for spec in GAMES:
                    self.control.check()
                    if spec not in enabled:
                        self.result.tasks.append(TaskResult(spec.key, Status.SKIPPED, round=round_number))
                        continue
                    self._game(spec, round_number)
                if round_number < self.cfg["total_rounds"]:
                    self.logger.log("本轮结束，等待下一轮")
                    self.control.wait(0 if self.simulate else self.cfg["round_interval"])
            self.control.check()
            self.result.status = Status.SUCCESS if all(t.status in (Status.SUCCESS, Status.SKIPPED) for t in self.result.tasks) else Status.FAILED
        except Cancelled as exc:
            self.result.status, self.result.error = Status.CANCELLED, str(exc)
        except DeadlineExceeded as exc:
            self.result.status, self.result.error = Status.TIMEOUT, str(exc)
        except Exception as exc:
            self.result.status, self.result.error = Status.FAILED, redact(str(exc), self.cfg)
        finally:
            usage = getattr(self.backend, "ai_usage", None)
            if isinstance(usage, dict) and usage.get("requests"):
                self.result.ai_usage = dict(usage)
            self.result.duration = time.monotonic() - started
            try:
                if self.logger:
                    if self.result.ai_usage:
                        self.logger.log(f"AI 用量汇总 · {usage_text(self.result.ai_usage, summary=True)}")
                    self.logger.log(f"运行结束: {self.result.status.value} {self.result.error}")
                    self.report_path = self.logger.directory / "result.json"
                    history = History(self.cfg)
                    alarms = history.record(self.result)
                    history_saved = True
                    self._write_result()
                    persisted_result = self.result.to_dict()
                    if not self.simulate:
                        self.logger.archive(enabled)
                    if not self.simulate and not self._stop.is_set() and self.cfg["dingtalk_webhook"] and (self.cfg["send_detailed_dingtalk"] or self.result.status != Status.SUCCESS or alarms):
                        try:
                            interruptible_call(lambda: send_message(format_report(self.result, alarms), self.cfg, self.result.status != Status.SUCCESS or bool(alarms), logger=self.logger), Control(self._stop, time.monotonic() + 15))
                        except (Cancelled, DeadlineExceeded, RuntimeError):
                            self.logger.log("通知已取消或超时", "WARN")
                    shutdown_ok = self.result.status == Status.SUCCESS or (self.cfg["shutdown_on_failure"] and self.result.status == Status.FAILED)
                    if self.backend and not self.simulate and self.cfg["auto_shutdown"] and shutdown_ok and not self._stop.is_set():
                        try:
                            self._callback(self.status_callback, "shutdown_pending")
                            self.backend.shutdown(Control(self._stop))
                        except Cancelled:
                            self.result.status, self.result.error = Status.CANCELLED, "用户取消关机"
                            self.logger.log("已取消关机")
                elif self.result.error:
                    self._callback(self.log_callback, self.result.error, "ERROR")
            except Exception as exc:
                message = f"保存报告或结束处理失败 ({type(exc).__name__}): {redact(str(exc), self.cfg)}"
                self.result.error = (self.result.error + "\n" + message).strip()
                if self.result.status == Status.SUCCESS:
                    self.result.status = Status.FAILED
                self._callback(self.log_callback, message, "ERROR")
            finally:
                try:
                    if self.logger:
                        self.logger.close()
                except Exception as exc:
                    self.result.error = (self.result.error + f"\n日志关闭失败 ({type(exc).__name__})").strip()
                    if self.result.status == Status.SUCCESS:
                        self.result.status = Status.FAILED
                finally:
                    try:
                        # Keep the durable report and history aligned with any
                        # later archive, shutdown or log-close error. Updating
                        # an existing history entry must not double-count games.
                        if self.report_path and self.result.to_dict() != persisted_result:
                            if history_saved:
                                try:
                                    history.update_run(self.result)
                                except Exception as exc:
                                    message = f"更新最终历史失败 ({type(exc).__name__})"
                                    self.result.error = (self.result.error + "\n" + message).strip()
                                    if self.result.status == Status.SUCCESS:
                                        self.result.status = Status.FAILED
                                    self._callback(self.log_callback, message, "ERROR")
                            try:
                                self._write_result()
                            except Exception as exc:
                                message = f"保存最终结果失败 ({type(exc).__name__})"
                                self.result.error = (self.result.error + "\n" + message).strip()
                                if self.result.status == Status.SUCCESS:
                                    self.result.status = Status.FAILED
                                self._callback(self.log_callback, message, "ERROR")
                    finally:
                        try:
                            if locked:
                                lock.release()
                        finally:
                            with self._lock:
                                self._running = False
                            self._callback(self.status_callback, self.result.status.value)

    def _write_result(self):
        data = {"mode": "simulation" if self.simulate else "live", **self.result.to_dict()}
        # Keep individual checks in this run's file, out of the rolling history.
        calls = getattr(self.backend, "ai_calls", None)
        if isinstance(calls, list) and calls:
            data["ai_calls"] = calls
        atomic_json(self.report_path, redact_data(data, self.cfg))
