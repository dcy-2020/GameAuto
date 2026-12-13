"""DingTalk signed requests. A successful HTTP response may still be rejected."""
import base64
import hashlib
import hmac
import time
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .ai_providers import EFFORTS
from .ai_usage import usage_text
from .models import Status
from .reporting import redact


def signed_url(url, secret, timestamp=None):
    if not secret:
        return url
    stamp = str(timestamp if timestamp is not None else int(time.time() * 1000))
    digest = hmac.new(secret.encode(), f"{stamp}\n{secret}".encode(), hashlib.sha256).digest()
    signature = base64.b64encode(digest).decode()
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("timestamp", "sign")]
    query.extend((("timestamp", stamp), ("sign", signature)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def truncate_utf8(text, limit):
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    suffix = "\n…（内容截断，完整结果见本地日志）"
    return raw[:max(0, limit - len(suffix.encode()))].decode("utf-8", errors="ignore") + suffix


def account_progress(tasks, expected_accounts):
    """Count completed runs while separately preserving account identity.

    One external first account can finish before logout identifies it. That is
    real completion evidence, but it is not evidence of its configured ID.
    """
    expected = set(expected_accounts)
    runs = [task for task in tasks if task.phase != "account_switch"]
    if len(runs) == 1 and runs[0].total == len(expected) and len(expected) > 1:
        return min(runs[0].progress, len(expected)), 0
    known = {task.account for task in runs if task.status == Status.SUCCESS and task.account in expected}
    anonymous = any(task.status == Status.SUCCESS and task.account in ("", "当前账号") for task in runs)
    return min(len(expected), len(known) + int(anonymous)), int(anonymous)


def _brief(text):
    text = str(text).split("Traceback", 1)[0].strip()
    # Detailed diagnostics remain in result.json and the attempt archives.
    import re
    text = re.sub(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}[.,]?\d*\s+(?:ERROR|WARNING|INFO)\s+\S+\s+\S+:", "", text)
    return text[:240]


def _timeline_line(event):
    symbols = {"success": "✅", "failed": "❌", "observed": "🔹", "running": "⏳", "skipped": "⏸️", "cancelled": "⏹️", "timeout": "⏰", "interrupted": "⏹️"}
    states = {"success": "完成", "failed": "执行异常", "observed": "阶段记录", "running": "进行中", "skipped": "未启用", "cancelled": "已停止", "timeout": "超时", "interrupted": "已中断"}
    symbol, state = symbols.get(event.status, '🔹'), states.get(event.status, event.status)
    if event.status == 'skipped' and event.name == '异象家具' and event.detail.startswith('未完全解锁'):
        symbol, state = '⚠️', '未完全解锁，仅提示'
    if event.status == 'skipped' and event.name == '转交委托':
        symbol, state = '⚠️', '转交失败，仅提示'
    start = datetime.fromtimestamp(event.started).strftime("%H:%M:%S")
    finish = datetime.fromtimestamp(event.ended).strftime("%H:%M:%S") if event.ended is not None else "进行中"
    cost = f"{max(0, event.ended - event.started):.1f}s" if event.ended is not None else "未结束"
    return f"- {symbol} `[{start} → {finish}]` **{event.name}** · {state} · {cost}"


def format_report(report, alarms=()):
    labels = {"ww": "鸣潮 (ok-ww)", "ef": "终末地 (MaaEnd)", "nte": "异环 (ok-nte)"}
    status = {"success": "🟢 成功", "failed": "🔴 失败", "timeout": "⏰ 超时", "cancelled": "⏹️ 已停止", "skipped": "⏸️ 未启用", "running": "⏳ 运行中"}
    try:
        started = datetime.fromisoformat(report.started).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        started = report.started or "未记录"
    paragraphs = ["# 🎮 游戏自动化执行报告", f"**执行时间**: {started}", f"**执行结果**: {status[report.status.value]} · 总耗时 {report.duration / 60:.1f} 分钟"]
    usage = report.ai_usage
    if usage:
        counts = " / ".join(f"{level} {usage['effort_' + level]}" for level in EFFORTS
                            if usage.get("effort_" + level))
        levels = f"（{counts}）" if counts else ""
        paragraphs.append(f"**AI 辅助** · {usage.get('provider', '兼容接口')} / {usage.get('model', '视觉模型')} · 请求 {usage['requests']} 次{levels} · "
                          f"其中只观察 {usage.get('observations', 0)} 次 · 执行 {usage['actions']} 次 · 跳过 {usage['skips']} 次 · "
                          f"丢弃 {usage['discarded']} 次 · 无有效判断 {usage.get('errors', 0)} 次")
        paragraphs.append(f"**API 用量** · {usage_text(usage, summary=True)}")
        reasons = sorted(usage.get("evidence", {}).items(), key=lambda pair: -pair[1])
        if reasons:
            top = " · ".join(f"{reason} ×{count}" for reason, count in reasons[:3])
            paragraphs.append(f"**常见判断依据** · {top}")
    if report.error:
        paragraphs.append(f"> **❌ 错误原因**: {_brief(report.error)}")
    if alarms:
        paragraphs.append("## 🚨 运行告警")
        translated = []
        for alarm in alarms:
            for key, label in labels.items():
                alarm = str(alarm).replace(key + ":", label.split(' ')[0] + ":")
            translated.append(f"- {alarm}")
        paragraphs.append("\n".join(translated))
    for number, (game, label) in enumerate(labels.items(), 1):
        tasks = [task for task in report.tasks if task.game == game]
        if not tasks:
            continue
        game_success = all(task.status in (Status.SUCCESS, Status.SKIPPED) for task in tasks)
        game_skipped = all(task.status == Status.SKIPPED for task in tasks)
        mixed = any(task.status == Status.SUCCESS or task.progress > 0 for task in tasks) and not game_success
        completed_today = all(task.phase == "already_completed_today" for task in tasks)
        badge = "✅ 今日已完成" if completed_today else "🟠 部分完成" if mixed else "⏸️ 未启用" if game_skipped else "🟢 成功" if game_success else "🔴 执行异常"
        paragraphs.extend(["---", f"### {number}. {label} — **{badge}**"])
        for round_number in sorted({task.round for task in tasks}):
            group = [task for task in tasks if task.round == round_number]
            if report.expected_accounts and game == "ww":
                completed, anonymous = account_progress(group, report.expected_accounts)
                paragraphs.append(f"**多账号进度**: {completed}/{len(set(report.expected_accounts))} · 第 {round_number} 轮")
                if anonymous:
                    paragraphs.append("> 首个账号的日常已完成，账号身份尚未识别。")
            for task in group:
                if task.phase == "already_completed_today":
                    paragraphs.append(f"**节点进度**: {task.progress}/{task.total} · 已记录完成，本次跳过重复执行。")
                    paragraphs.extend(f"> {warning}" for warning in task.warnings)
                    continue
                # Older archived results have no phase field.
                switching = task.phase == "account_switch" or (game == "ww" and not task.account and task.error and not task.timeline and any(t.status == Status.SUCCESS for t in group))
                if switching:
                    paragraphs.append(f"> **❌ 账号切换失败**: {_brief(task.error)}")
                    if task.timeline:
                        paragraphs.append("\n".join(_timeline_line(event) for event in task.timeline))
                    continue
                if task.status == Status.SKIPPED:
                    paragraphs.append("该功能已在配置中关闭。")
                    continue
                account = f"账号 {task.account}" if task.account and task.account != "当前账号" else task.account
                summary = f"**{account}** · " if account else ""
                summary += f"{status[task.status.value]} · 进度 {task.progress}/{task.total} · 耗时 {task.duration:.1f}s · 尝试 {task.attempt} 次"
                paragraphs.append(summary)
                if game == 'ef' and len(task.attempt_results) > 1:
                    paragraphs.append('进度为同一任务计划下累计确认的完成项；执行结果保留末次尝试状态。')
                    paragraphs.append('**逐次尝试**\n' + '\n'.join(
                        f"- 尝试 {item['attempt']}：{status.get(item['status'], item['status'])} · 进度 {item['progress']}/{item['total']}"
                        + (f" · {_brief(item['error'])}" if item['error'] else '') for item in task.attempt_results))
                if task.error and not task.subtask_failures:
                    paragraphs.append(f"> **❌ 错误原因**: {_brief(task.error)}")
                if task.timeline:
                    paragraphs.append("\n".join(_timeline_line(event) for event in task.timeline))
                if task.subtask_failures:
                    paragraphs.append("**需要检查的任务**")
                    paragraphs.append("\n".join(f"- 子任务失败：{name} · {_brief(reason)}" for name, reason in task.subtask_failures.items()))
                preserved = [w for w in task.warnings if "保留已完成记录" in w]
                if preserved:
                    paragraphs.append("\n".join(f"> ✅ {_brief(w)}" for w in preserved))
                verified = [w for w in task.warnings if w.startswith("MaaEnd 本轮历史核实")]
                paragraphs.extend(f"> 🔎 {_brief(w)}" for w in verified)
                notices = [w for w in task.warnings if w not in preserved and w not in verified
                           and not w.startswith("子任务 ")]
                if notices:
                    last = _brief(notices[-1])
                    if task.status == Status.SUCCESS and all("capture" in w.lower() or "window" in w.lower() or "截图" in w or "connected" in w.lower() for w in notices):
                        last = "窗口或截图提示已恢复，任务最终完成。"
                    paragraphs.append(f"> **⚠️ 运行提示**: {len(notices)} 条 · {last}")
    paragraphs.extend(["---", "🔹 表示流程记录；✅ 表示操作或任务有明确完成依据。"])
    return "\n\n".join(paragraphs)


def send_message(content, cfg, urgent=False, post=None, logger=None):
    if not cfg["dingtalk_webhook"]:
        return False
    if post is None:
        import requests
        post = requests.post
    text = redact(content, cfg)
    data = {"msgtype": "markdown", "markdown": {"title": "游戏日常执行报告", "text": text}}
    if urgent and cfg["dingtalk_at_mobiles"]:
        data["markdown"]["text"] = " ".join("@" + x for x in cfg["dingtalk_at_mobiles"]) + "\n\n" + text
        data["at"] = {"atMobiles": cfg["dingtalk_at_mobiles"], "isAtAll": False}
    data["markdown"]["text"] = truncate_utf8(data["markdown"]["text"], min(cfg["dingtalk_max_message_length"], 18000))
    try:
        response = post(signed_url(cfg["dingtalk_webhook"], cfg["dingtalk_secret"]), json=data, timeout=(3, 10))
        response.raise_for_status()
        result = response.json()
        success = result.get("errcode") == 0
        if logger:
            logger.log("钉钉发送成功" if success else f"钉钉拒绝消息，errcode={result.get('errcode')}", "INFO" if success else "WARN")
        return success
    except Exception as exc:
        if logger:
            logger.log(f"钉钉发送失败 ({type(exc).__name__})", "WARN")
        return False
