"""OpenAI-compatible vision endpoints with origin-bound credentials."""
import os
import re
from urllib.parse import urlsplit

# Presets contain no credentials. Never reuse a vendor key at another host.
PRESETS = {
    "aliyun": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3-vl-plus", "DASHSCOPE_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-flash", "DEEPSEEK_API_KEY"),
    "custom": ("", "", "GAMEAUTO_AI_API_KEY"),
}
BASE_URL, MODEL, _ = PRESETS["aliyun"]
ENDPOINT = BASE_URL + "/chat/completions"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT_DEFAULTS = {
    "ai_patrol_effort": "low",
    "ai_reasoning_effort": "medium",
    "ai_escalation_effort": "high",
}


def check_effort(config, *, observe_only=False, unresolved_actions=0):
    """Select one request's effort without changing the shared configuration."""
    if observe_only:
        return config.get("ai_patrol_effort", EFFORT_DEFAULTS["ai_patrol_effort"])
    normal = config.get("ai_reasoning_effort", EFFORT_DEFAULTS["ai_reasoning_effort"])
    if unresolved_actions < 2:
        return normal
    raised = config.get("ai_escalation_effort", EFFORT_DEFAULTS["ai_escalation_effort"])
    return max(normal, raised, key=EFFORTS.index)



def _environment(name):
    value = os.environ.get(name, "").strip()
    if value or os.name != "nt":
        return value
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
            value, _ = winreg.QueryValueEx(env, name)
            return value.strip() if isinstance(value, str) else ""
    except OSError:
        return ""


def provider_options(config):
    provider = config.get("ai_provider", "aliyun")
    if not isinstance(provider, str) or provider not in PRESETS:
        raise ValueError("请选择 aliyun、deepseek 或 custom")
    base, default_model, _ = PRESETS[provider]
    url = config.get("ai_base_url", base).strip().rstrip("/")
    model = config.get("ai_model", default_model).strip()
    if base and url != base:
        raise ValueError("预设平台与地址不匹配，请重新选择平台或使用 custom")
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?(?:/[\w.-]+)*", url)
            or parts.port == 0 or url.endswith("/chat/completions")):
        raise ValueError("请填写可信 HTTPS API 根地址，不能包含密钥、参数或 /chat/completions")
    if not re.fullmatch(r"[\w./:-]{1,128}", model) or model.lower().startswith("sk-"):
        raise ValueError("请填写支持图片输入的视觉模型名称")
    for key, default in EFFORT_DEFAULTS.items():
        if config.get(key, default) not in EFFORTS:
            raise ValueError(key + " 应为 " + " / ".join(EFFORTS))
    return url + "/chat/completions", model, check_effort(config)


def api_key(config):
    endpoint, _, _ = provider_options(config)
    provider = config.get("ai_provider", "aliyun")
    if provider == "custom":
        trusted = _environment("GAMEAUTO_AI_BASE_URL").rstrip("/")
        if not trusted or endpoint != trusted + "/chat/completions":
            return ""
    return _environment(PRESETS[provider][2])


def request_options(provider, model, effort):
    if provider == "deepseek":
        return {"reasoning_effort": {"medium": "high", "xhigh": "high"}.get(effort, effort)}
    if provider == "aliyun" and model.startswith("qwen3-vl"):
        return {"enable_thinking": effort in ("high", "xhigh", "max")}
    return {}
