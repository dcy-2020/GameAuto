"""One schema, v2 migration, strict validation and atomic persistence."""
import copy
import json
import math
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .storage import atomic_json
from .ai_providers import PRESETS, api_key, provider_options


def resource_dir():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def app_dir():
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


DEFAULT_CONFIG = json.loads((resource_dir() / "resources/default_config.json").read_text(encoding="utf-8"))
AI_SECRET_KEYS = ("api_key", "deepseek_api_key", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY", "dashscope_api_key", "openai_api_key", "ai_api_key", "OPENAI_API_KEY", "GAMEAUTO_AI_API_KEY")
SECRET_KEYS = (*AI_SECRET_KEYS, "dingtalk_secret", "dingtalk_webhook")
ENV_KEYS = {"dingtalk_secret": "GAMEAUTO_DINGTALK_SECRET", "dingtalk_webhook": "GAMEAUTO_DINGTALK_WEBHOOK"}


class ConfigError(ValueError):
    pass


def get_config_path():
    override = os.environ.get("GAMEAUTO_CONFIG")
    if override:
        return str(Path(override).resolve())
    directory = app_dir()
    # Installed source/EXE launchers share the project profile. The legacy
    # dist-ustc shortcut must not keep editing an independent stale profile.
    if (getattr(sys, "frozen", False) and directory.name.lower() in ("dist", "dist-ustc")
            and (directory.parent / "main.py").is_file()
            and (directory.parent / "gameauto/__init__.py").is_file()):
        directory = directory.parent
    return str((directory / "config.json").resolve())


def normalize_config(data, base=None):
    if not isinstance(data, dict):
        raise ConfigError("配置根节点必须是 JSON 对象")
    version = data.get("config_version", 2)
    if type(version) is not int or version not in (2, 3):
        raise ConfigError("不支持此配置版本，请使用 v2 或 v3 配置")
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg.update(copy.deepcopy(data))
    # Never forward old credentials or silently enable uploads to a new vendor.
    for name in AI_SECRET_KEYS:
        cfg.pop(name, None)
    provider = data.get("ai_provider")
    old_profile = (data.get("config_version") == 2 or "dashscope_api_key" in data)
    if provider in ("ustc", "openai") or old_profile:
        for key in ("ai_provider", "ai_base_url", "ai_model"):
            cfg[key] = DEFAULT_CONFIG[key]
        cfg["enable_ai_assist"] = False
    elif isinstance(provider, str) and provider in PRESETS:
        for key, value in zip(("ai_base_url", "ai_model"), PRESETS[provider]):
            if key not in data:
                cfg[key] = value
    elif provider is None and ("ai_model" in data or "ai_base_url" in data):
        cfg["enable_ai_assist"] = False
    # v2's controller switches the whole account list even when the engine is
    # invoked with -t 1. Preserve that workflow on migration, while respecting
    # an explicitly single-account v3 configuration.
    accounts = cfg.get("okww_expected_accounts")
    if (version == 2 and "ww_account_strategy" not in data
            and type(cfg.get("okww_run_mode")) is int and cfg["okww_run_mode"] == 1
            and isinstance(accounts, list) and len(accounts) > 1):
        cfg["okww_run_mode"] = 2
        cfg["ww_account_strategy"] = "external"
    cfg["config_version"] = 3
    base = Path(base or app_dir()).resolve()
    path_keys = [k for k in cfg if k.endswith(("_exe", "_path", "_dir"))]
    for key in path_keys:
        value = cfg[key]
        if isinstance(value, str) and value.strip():
            path = Path(os.path.expandvars(value.strip())).expanduser()
            cfg[key] = str(path if path.is_absolute() else base / path)
    for prefix in ("okww", "maaend", "oknte"):
        exe = cfg.get(prefix + "_exe")
        if isinstance(exe, str) and exe:
            cfg[prefix + "_path"] = cfg.get(prefix + "_path") or str(Path(exe).parent)
        directory = cfg.get(prefix + "_path")
        if isinstance(directory, str) and directory:
            cfg[prefix + "_log_dir"] = cfg.get(prefix + "_log_dir") or str(Path(directory) / "logs")
    cfg["report_log_path"] = cfg.get("report_log_path") or str(base / "DailyLogs")
    cfg["switcher_template_dir"] = cfg.get("switcher_template_dir") or str(resource_dir() / "Switcher/imgs")
    if isinstance(cfg.get("okww_expected_accounts"), list):
        cfg["okww_total_accounts"] = len(cfg["okww_expected_accounts"]) or 1
    return cfg


def effective_config(cfg):
    result = copy.deepcopy(cfg)
    for key, env in ENV_KEYS.items():
        if os.environ.get(env):
            result[key] = os.environ[env]
    return result


def validate_config(config, check_runtime=True):
    errors = []
    for key, default in DEFAULT_CONFIG.items():
        value = config.get(key, default)
        if type(default) is bool and type(value) is not bool:
            errors.append(f"{key}: 必须是布尔值")
        elif type(default) is int and (type(value) is not int):
            errors.append(f"{key}: 必须是整数")
        elif type(default) is float and (type(value) not in (int, float) or not math.isfinite(value)):
            errors.append(f"{key}: 必须是有限数值")
        elif isinstance(default, str) and not isinstance(value, str):
            errors.append(f"{key}: 必须是字符串")
        elif isinstance(default, list) and (not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value)):
            errors.append(f"{key}: 必须是非空字符串组成的列表")
    if errors:
        return errors
    c = {**DEFAULT_CONFIG, **config}
    positive = (
        "ai_scene_interval", "watchdog_interval", "log_timeout", "maaend_log_timeout", "ww_update_timeout",
        "global_task_timeout", "max_program_runtime", "total_rounds", "ww_max_retries", "ef_max_retries",
        "nte_max_retries", "ai_api_timeout", "ai_trigger_timeout", "network_probe_timeout", "log_history_limit",
        "log_retention_days", "history_retention_runs", "ai_max_image_width",
    )
    nonnegative = (
        "ai_repeat_timeout", "ai_scene_timeout", "ai_progress_timeout", "ai_patrol_interval",
        "retry_wait", "round_interval", "boot_max_wait", "process_start_wait", "cleanup_wait_first",
        "cleanup_wait_check", "window_activate_wait", "shutdown_timeout_seconds", "ai_max_attempts",
        "ai_action_cooldown",
    )
    for key in positive:
        if c[key] <= 0:
            errors.append(f"{key}: 必须大于 0")
    for key in nonnegative:
        if c[key] < 0:
            errors.append(f"{key}: 不能小于 0")
    if any(not 0 <= c[k] <= 1_000_000 for k in ("ai_input_price", "ai_cached_price", "ai_output_price")):
        errors.append("AI 单价须在 0 到 1000000 之间")
    if not 0 <= c["ai_click_confidence"] <= 1:
        errors.append("ai_click_confidence: 必须在 0 到 1 之间")
    if not 1 <= c["network_probe_port"] <= 65535:
        errors.append("network_probe_port: 端口必须在 1 到 65535 之间")
    if c["dingtalk_max_message_length"] < 200:
        errors.append("dingtalk_max_message_length: 至少 200 字节")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", c["schedule_time"]):
        errors.append("schedule_time: 必须是 HH:MM，例如 09:40")
    if not c["schedule_task_name"].strip() or any(x in c["schedule_task_name"] for x in '\\/:*?"<>|\r\n'):
        errors.append("schedule_task_name: 任务名称为空或包含无效字符")
    if c["okww_run_mode"] not in (1, 2):
        errors.append("okww_run_mode: 仅支持 1 或 2")
    if c["ww_account_strategy"] not in ("external", "engine"):
        errors.append("ww_account_strategy: 仅支持 external 或 engine")
    accounts = c["okww_expected_accounts"]
    if len(accounts) != len(set(accounts)) or any(not re.fullmatch(r"\d{4}", x) for x in accounts):
        errors.append("okww_expected_accounts: 使用唯一的四位账号尾号")
    try:
        provider_options(c)
    except ValueError as exc:
        errors.append(str(exc))
    if c["dingtalk_webhook"]:
        url = urlsplit(c["dingtalk_webhook"])
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            errors.append("dingtalk_webhook 请使用不含用户名密码的 HTTPS URL")
    if not check_runtime:
        return errors
    if not any(c["enable_" + name] for name in ("okww", "maaend", "oknte")):
        errors.append("至少启用一个游戏模块")
    for prefix in ("okww", "maaend", "oknte"):
        if not c["enable_" + prefix]:
            continue
        if not c[prefix + "_exe"] or not Path(c[prefix + "_exe"]).is_file():
            errors.append(f"{prefix}_exe: 可执行文件不存在")
        if not c[prefix + "_path"] or not Path(c[prefix + "_path"]).is_dir():
            errors.append(f"{prefix}_path: 工作目录不存在")
        if not c[prefix + "_log_dir"]:
            errors.append(f"{prefix}_log_dir: 请指定日志目录")
    if c["enable_okww"] and c["okww_run_mode"] == 2:
        if len(accounts) < 2:
            errors.append("鸣潮多账号模式至少需要两个账号")
        if c["ww_account_strategy"] == "external":
            for name in ["power_btn", "return_login_btn", "login_btn", "dropdown_arrow", *("acc_" + a for a in accounts)]:
                if not (Path(c["switcher_template_dir"]) / (name + ".png")).is_file():
                    errors.append(f"缺少账号切换模板: {name}.png")
    if c["enable_ai_assist"] and not errors and not api_key(c):
        name = PRESETS[c["ai_provider"]][2]
        extra = " 并核实 GAMEAUTO_AI_BASE_URL" if c["ai_provider"] == "custom" else ""
        errors.append(f"AI 已启用，请设置 {name}{extra}")
    if c["network_check_enabled"] and not c["network_probe_hosts"]:
        errors.append("请配置至少一个网络探测主机")
    return errors


def load_config(path=None):
    path = Path(path or get_config_path())
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        cfg = normalize_config(data, path.parent)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"无法读取配置 {path}；原文件已保留，请修复 JSON 或恢复备份") from exc
    errors = validate_config(cfg, check_runtime=False)
    if errors:
        raise ConfigError("\n".join(errors))
    return cfg


def save_config(config, path=None):
    path = Path(path or get_config_path())
    cfg = normalize_config(config, path.parent)
    errors = validate_config(cfg, check_runtime=False)
    if errors:
        raise ConfigError("\n".join(errors))
    # A frozen one-file app extracts assets to a different _MEIPASS on each run.
    # Persist the default as an empty sentinel, never as that temporary path.
    if cfg["switcher_template_dir"] == str(resource_dir() / "Switcher/imgs"):
        cfg["switcher_template_dir"] = ""
    if path.exists():
        # Validate the prior file before replacing it; never overwrite damaged input.
        previous = json.loads(path.read_text(encoding="utf-8-sig"))
        for name in AI_SECRET_KEYS:
            previous.pop(name, None)
        atomic_json(path.with_suffix(".json.bak"), previous)
    atomic_json(path, cfg)
    return True
