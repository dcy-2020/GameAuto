"""Chat Completions token usage. Optional prices are CNY per million tokens."""
from decimal import Decimal


def _count(value):
    return type(value) is int and 0 <= value <= 10**9


def response_usage(data, config):
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    total = usage.get("total_tokens")
    stats = {"tokens": total} if _count(total) else {}
    inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not (_count(inp) and _count(out)) or (total is not None and stats.get("tokens") != inp + out):
        return stats
    stats.update(tokens=inp + out, input_tokens=inp, output_tokens=out)
    output = usage.get("completion_tokens_details")
    reasoning = output.get("reasoning_tokens") if isinstance(output, dict) else None
    if _count(reasoning) and reasoning <= out:
        stats["reasoning_tokens"] = reasoning
    details = usage.get("prompt_tokens_details") or {}
    if not isinstance(details, dict):
        return stats
    cached = details.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))
    if cached is not None:
        if not _count(cached) or cached > inp:
            return stats
        stats["cached_tokens"] = cached
    regular, hit, generated = (Decimal(str(config.get(k, 0))) for k in
                               ("ai_input_price", "ai_cached_price", "ai_output_price"))
    if regular > 0 and generated > 0:
        hit = hit or regular
        cached = cached or 0
        cost = (regular * (inp - cached) + hit * cached + generated * out) / 1_000_000
        stats["estimated_cost_cny"] = float(round(cost, 9))
    return stats


def add_usage(usage, stats):
    for name in ("tokens", "input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"):
        if name in stats:
            usage[name] = usage.get(name, 0) + stats[name]
    if "estimated_cost_cny" in stats:
        usage["estimated_cost_cny"] = round(usage.get("estimated_cost_cny", 0) + stats["estimated_cost_cny"], 9)
        usage["priced_requests"] = usage.get("priced_requests", 0) + 1
    usage["unpriced_requests"] = usage["requests"] - usage.get("priced_requests", 0)


def usage_text(stats, *, summary=False):
    parts = [f"{stats['tokens']:,} tokens" if "tokens" in stats else "用量未知"]
    if "input_tokens" in stats:
        parts.extend([f"输入 {stats['input_tokens']:,}", f"输出 {stats['output_tokens']:,}"])
    if "reasoning_tokens" in stats:
        parts.append(f"含推理 {stats['reasoning_tokens']:,}")
    if "cached_tokens" in stats:
        parts.append(f"缓存命中 {stats['cached_tokens']:,}")
    if "estimated_cost_cny" in stats:
        label = "已知部分估算" if stats.get("unpriced_requests") else "预估"
        parts.append(f"{label} ¥{stats['estimated_cost_cny']:.7f}")
    elif not summary:
        parts.append("费用未知")
    if summary:
        missing = stats.get("unpriced_requests", stats["requests"])
        if missing:
            parts.append(f"{missing} 次费用未知")
    return " · ".join(parts)
