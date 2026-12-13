"""Per-attempt observations for AI checks. Never changes completion or watchdog clocks."""
import hashlib
import re
from collections import Counter, deque
from dataclasses import dataclass

from .ai_providers import check_effort
from .maa import task_event, timestamp_key


_PREFIX = re.compile(r"^\[?\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?\]?\s*")
_VOLATILE = re.compile(
    r"\b0x[0-9a-f]+\b|(?<!\w)\d+(?:\.\d+)?\s*(?:ms|seconds?|s|秒)\b"
    r"|(?:\b(?:x|y|confidence|pid|tid|retry|attempt|elapsed|thread)\s*[=:# ]\s*|第\s*)\d+(?:\.\d+)?"
    r"|\b\d\d:\d\d:\d\d(?:[.,]\d+)?\b", re.I)
# Even identical task/transition records are never safe to ignore before input.
_TRANSITION = re.compile(
    r"Tasker\.Task\.|kind: task|pipelineOverride|开始执行任务|(?:开始|完成|停止|启动|结束|失败)任务"
    r"|任务(?:完成|成功|失败|结束|异常)|登录成功|正在选择账号|已完成|退出|领取|进入|切换"
    r"|completed|succeed|start execute|current task|task failed|exception|traceback|fatal|exit|cancel"
    r"|(?:Base|Auto)?CombatTask:|GardenTask:|switch_next_char|left_click|right_click|launcher_button"
    r"|windows_graphics:|task:find_one:found|click_liberation|game update|更新中|下载中|战斗中|剩余体力|识别成功|进度", re.I)
_PLAYING = re.compile(r"(?:Base|Auto)?CombatTask:|GardenTask:|switch_next_char|click_liberation|战斗中|当前乐园进度", re.I)
_SAFE_STAGES = frozenset((
    "启动引擎与环境初始化", "清理体力", "领取日常奖励", "领取电台奖励", "登录成功", "返回登录界面",
    "异象界域", "一咖舍", "日常领取", "影院约会", "喷泉签到", "异象家具", "羁遇赠礼", "启动异环引擎",
    "拜访好友", "基建任务", "转交委托", "自动囤货", "售卖产品", "购买稳定物资", "信用点购物", "领取邮件及日常奖励",
    "协议空间", "自动出售", "据点交易", "干员赠礼", "抢接委托",
))


def fingerprint(line):
    """Local-only signature. Keep counts like 3/12 so a progressing loop is distinct."""
    if len(line) > 2048 or _TRANSITION.search(line):
        return None
    body = _PREFIX.sub("", line).strip()
    if not body:
        return None
    return hashlib.blake2s(_VOLATILE.sub("#", body).encode("utf8"), digest_size=16).digest()


def category(line):
    if "等待登录" in line or "wait_login" in line:
        return "等待登录"
    if "连接" in line or "connect" in line.lower():
        return "连接提示"
    if "timeout" in line.lower() or "超时" in line:
        return "等待超时"
    if "ERROR" in line or "失败" in line:
        return "引擎报错"
    return "其他日志"


@dataclass(frozen=True)
class Scene:
    hwnd: int
    bounds: tuple
    pixels: bytes
    preview: str


def similar(a, b):
    if (a.hwnd, a.bounds) != (b.hwnd, b.bounds) or len(a.pixels) != len(b.pixels) or not a.pixels:
        return False
    delta = [abs(x - y) for x, y in zip(a.pixels, b.pixels)]
    return sum(delta) <= 3 * len(delta) and sum(d > 16 for d in delta) <= .025 * len(delta)


@dataclass(frozen=True)
class Review:
    reason: str
    context: str
    observe_only: bool
    repeats: frozenset
    previous: Scene | None
    effort: str


class Patrol:
    def __init__(self, config, now):
        self.cfg = config
        self.checks = 0
        self.next_check = now
        self.samples = deque(maxlen=3)
        capacity = max(128, 2 * config["ai_repeat_timeout"] // config["watchdog_interval"] + 2)
        self.batches = deque(maxlen=min(capacity, 2048))
        self.reset(now)

    def reset(self, now):
        self.task_stamp = ""
        self.task_identity = None
        self.protocol = False
        self.last_action = "无"
        self.unresolved_actions = 0
        self.progress_at = self.patrol_at = now
        self.progress = None
        self.sample_at = now
        self.batches.clear()
        self.samples.clear()
        self.anchor = self.verify = None
        self.since = now
        self.stage = "未确认阶段"
        self.last_check = None
        self.playing_at = None
        self.launcher_update = False

    def observe(self, now, result, lines, nodes=()):
        # Only live framework task events reach this point. Plans also name
        # ProtocolSpace before it starts and must not activate this guard.
        if result.game == "ef":
            for line in lines:
                event = task_event(line)
                if not event:
                    continue
                stamp = timestamp_key(line)
                identity = event['uuid'], event['id'], event['entry']
                if stamp < self.task_stamp:
                    continue
                if event['state'] == 'Starting':
                    self.task_identity = identity
                    self.protocol = event['entry'].startswith("ProtocolSpace") or "协议空间" in event['entry']
                elif identity == self.task_identity:
                    self.task_identity = None
                    self.protocol = False
                self.task_stamp = stamp
        latest = result.timeline[-1] if result.timeline else None
        state = (result.progress, result.total, self.task_identity, latest.name if latest else "",
                 latest.status if latest else "", len(result.timeline))
        if self.progress != state:
            self.progress = state
            self.progress_at = now
            self.sample_at = now
            self.batches.clear()
            # Sparse Maa sessions can span several normal tasks in one
            # patrol interval. Do not spend the budget on each quiet gap.
            if result.game != "ef":
                self.last_check = None
            self.anchor = None
            self.samples.clear()
            self.since = now
            if self.unresolved_actions:
                self.last_action = "操作后引擎有新进展"
                self.unresolved_actions = 0
                self.verify = None
            label = re.sub(r"^\[[^\]]*\]\s*", "", latest.name) if latest else ""
            self.stage = label if label in _SAFE_STAGES else "未确认阶段"
        if self.protocol:
            return
        if result.game in ("ww", "nte"):
            for line in lines:
                if _PLAYING.search(line[:512]):
                    self.playing_at = now
                if result.game == "nte":
                    if "LauncherTask:Game update is in progress" in line:
                        self.launcher_update = True
                    elif "LauncherTask:Game process found" in line or "DailyRoutineTask:开始任务" in line:
                        self.launcher_update = False
        if not self.cfg["ai_repeat_timeout"]:
            return
        signatures, tags = set(), set()
        for line in lines[-128:]:
            sig = fingerprint(line)
            if sig:
                signatures.add(sig)
                tags.add(category(line))
        for node in nodes:
            sig = fingerprint(node)
            if sig:
                signatures.add(sig)
                tags.add("框架节点")
        if signatures:
            if self.batches and now - self.batches[-1][0] < 1:
                return  # A burst drained across reads is one observation.
            self.batches.append((now, signatures, tags))

    def repeated(self, now):
        window = self.cfg["ai_repeat_timeout"]
        if not window:
            return frozenset()
        gap = max(3 * self.cfg["watchdog_interval"], window / 2)
        while self.batches and now - self.batches[0][0] > window + gap:
            self.batches.popleft()
        if len(self.batches) < 4 or now - self.batches[-1][0] > gap:
            return frozenset()
        counts = Counter(sig for _, batch, _ in self.batches for sig in batch)
        found = set()
        for sig, count in counts.most_common(6):
            if count < max(4, len(self.batches) * .6):
                continue
            times = [t for t, batch, _ in self.batches if sig in batch]
            if (times[-1] - times[0] >= window and now - times[-1] <= gap
                    and all(b - a <= gap for a, b in zip(times, times[1:]))):
                found.add(sig)
        return frozenset(found)

    def wants_sample(self, now):
        return self.cfg["ai_scene_timeout"] > 0 and now >= self.sample_at

    def sample(self, now, scene):
        interval = self.cfg["ai_scene_interval"]
        self.sample_at = now + interval
        note = None
        if self.verify and scene:
            unchanged = similar(self.verify, scene)
            self.last_action = "操作后画面未变" if unchanged else "操作后画面有变化"
            if not unchanged:
                self.unresolved_actions = 0
            note = self.last_action
            self.verify = None
        changed = scene and self.anchor and not similar(self.anchor, scene)
        if changed and self.unresolved_actions:
            self.unresolved_actions = 0
            self.last_action = "操作后画面有变化"
        if not scene or not self.anchor or now - self.samples[-1][0] > 2 * interval or changed:
            self.samples.clear()
            self.anchor = scene
            self.since = now
        if scene:
            self.samples.append((now, scene))
        return note

    def decide(self, now, idle, result):
        cfg = self.cfg
        if self.checks >= cfg["ai_max_attempts"] or now < self.next_check:
            return None
        interval = cfg["ai_patrol_interval"]
        periodic = interval and now - self.patrol_at >= interval
        reasons = []
        repeats = frozenset()
        # If the task-start event was lost, a plan is not evidence that the
        # client has left Protocol Space. Require a known live task for input.
        guard = ""
        if self.protocol or (result.game == "ef" and any(
                name.startswith("协议空间") and state == "running"
                for name, state in result.subtask_status.items())):
            guard = "协议空间保护"
        elif result.game == "ef" and self.task_identity is None:
            guard = "等待任务身份确认"
        elif self.launcher_update:
            guard = "启动器更新保护"
        elif self.playing_at is not None and now - self.playing_at < cfg["ai_trigger_timeout"]:
            guard = "战斗或乐园运行中"
        if not guard:
            repeats = self.repeated(now)
            if repeats:
                reasons.append("日志重复")
            if idle >= cfg["ai_trigger_timeout"]:
                reasons.append("日志静默")
            if (cfg["ai_scene_timeout"] and len(self.samples) >= 3
                    and now - self.samples[-1][0] <= self.cfg["ai_scene_interval"]
                    and self.samples[-1][0] - self.since >= cfg["ai_scene_timeout"]):
                reasons.append("画面停滞")
        passive = not reasons
        if (not guard and cfg["ai_progress_timeout"]
                and now - self.progress_at >= cfg["ai_progress_timeout"]):
            reasons.append("阶段未推进")
        if periodic:
            reasons.append("定期巡检")
        if not reasons:
            return None
        reason = "、".join(reasons)
        if guard:
            reason = guard + " · 定期巡检"
        # Coalesce silence, stillness and stage age on one wait. A new
        # positive signal (e.g. repeated login) can preempt a quiet check.
        if self.last_check and interval and not periodic:
            was_passive, was_repeating = self.last_check
            if passive or (not was_passive and (was_repeating or not repeats)):
                return None
        # Keep one intervention in reserve on long, healthy missions.
        if passive and cfg["ai_max_attempts"] > 1 and self.checks + 1 >= cfg["ai_max_attempts"]:
            return None
        tags = Counter(tag for _, _, batch in self.batches for tag in batch)
        summary = "、".join(f"{key} {n} 次" for key, n in tags.most_common(3)) or "无"
        stage = "协议空间" if guard == "协议空间保护" else self.stage
        context = (f"{reason}。阶段 {stage}，进度 {result.progress}/{result.total}，"
                   f"{int(now-self.progress_at)} 秒无阶段变化。最近日志分类 {summary}。"
                   f"上次干预 {self.last_action}。")
        if passive:
            context += "本次只观察，必须 skip。正常战斗、自动刷取、过场和加载均无需干预。"
        previous = next((scene for t, scene in self.samples if 0 < now - t <= 3 * cfg["ai_scene_interval"]), None)
        effort = check_effort(cfg, observe_only=passive, unresolved_actions=self.unresolved_actions)
        return Review(reason, context, passive, repeats, previous, effort)

    def checked(self, now, review, acted):
        self.next_check = now + max(1, self.cfg["ai_action_cooldown"])
        if acted is None:  # No usable foreground frame, no request spent.
            return
        self.checks += 1
        self.patrol_at = now
        self.last_check = (review.observe_only, bool(review.repeats))
        if acted is True and not review.observe_only:
            self.unresolved_actions += 1
            self.last_check = None
            self.last_action = "已执行一次受限恢复，待确认"
            self.verify = self.samples[-1][1] if self.samples else None
            self.anchor = None
            self.samples.clear()
            self.batches.clear()
