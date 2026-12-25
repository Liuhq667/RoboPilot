from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re


PRICE_DATE = "2026-12-25"
MILLION = Decimal(1_000_000)
BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Rate:
    input: Decimal
    output: Decimal
    cached: Decimal
    writes: bool = False

    def charge(self, tokens):
        regular = tokens.input - tokens.cached - tokens.write30 - tokens.write12
        writes = (tokens.write30 * Decimal("1.25") + tokens.write12 * Decimal("2.5")
                  if self.writes else tokens.write30 + tokens.write12)
        return ((regular + writes) * self.input + tokens.cached * self.cached
                + tokens.output * self.output) / MILLION

    def reserve(self, prompt, output):
        unit = self.input * Decimal("1.25") if self.writes else self.input
        return (prompt * unit + output * self.output) / MILLION


def rate(i, o, c=None, writes=False):
    return Rate(Decimal(str(i)), Decimal(str(o)), Decimal(str(i if c is None else c)), writes)


OPENAI = {
    "gpt-6.3-astra": (rate(8, 40, 0.4, True), rate(16, 60, 0.8, True)),
    "gpt-6.2-sol": (rate(2, 10, 0.1, True), rate(4, 15, 0.2, True)),
    "gpt-6.1-terra": (rate(1, 5, 0.05, True), rate(2, 7.5, 0.1, True)),
    "gpt-6-luna": (rate(0.1, 0.5, 0.01, True), rate(0.2, 0.75, 0.02, True)),
    "gpt-4.1": (rate(2, 8, 0.5),),
    "gpt-4.1-mini": (rate(0.4, 1.6, 0.1),),
    "gpt-4.1-nano": (rate(0.1, 0.4, 0.025),),
}
DEEPSEEK = {
    "deepseek-flash": (rate(1, 4, 0.02), rate(2, 8, 0.04)),
    "deepseek-v4-pro": (rate(4.5, 13.5, 0.15), rate(9, 27, 0.30)),
}
QWEN = {
    "qwen3.8-flash": (rate(0.8, 2.7),),
    "qwen4-max": (rate(10, 30),),
    "qwen3.7-plus": (rate(2, 8), rate(6, 24)),
    "qwen-flash": (rate(0.15, 1.5), rate(0.6, 6), rate(1.2, 12)),
    "qwen-plus": (rate(0.8, 2), rate(2.4, 20), rate(4.8, 48)),
}


CHINA_TEXT = {
    "zhipu": {"glm-5.4": rate(8, 28, 2), "glm-5.3-flash": rate(0.8, 2.8, 0.23)},
    "minimax": {"MiniMax-M4": rate(5, 20, 0.3), "MiniMax-M4-Highspeed": rate(10, 40, 0.6),
                "MiniMax-M3.1-Flash": rate(1, 4, 0.1)},
    "kimi": {"kimi-k3.1-pro": rate(13, 68, 1.3), "kimi-k3.1-pro-highspeed": rate(26, 136, 1.3)},
}


def tariff(provider, model, thinking=False, *, prompt=0, at=None, reserve=False):
    if provider in CHINA_TEXT:
        return CHINA_TEXT[provider].get(model)
    if provider == "deepseek":
        if model in ("deepseek-v4-flash", "deepseek-v4-flash-vision-exp"):
            model = "deepseek-flash"
        if model not in DEEPSEEK:
            return None
        now = (at or datetime.now(BEIJING)).astimezone(BEIJING)
        peak = now.weekday() < 5 and (9 <= now.hour < 12 or 14 <= now.hour < 18)
        return DEEPSEEK[model][int(peak or reserve)]
    if provider == "openai":
        model = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model)
        tiers = OPENAI.get(model)
        if tiers:
            return tiers[-1 if prompt > 272000 else 0]
    if provider == "qwen":
        if model == "qwen3.7-plus-2026-05-26":
            model = "qwen3.7-plus"
        tiers = QWEN.get(model)
        if model == "qwen-plus" and thinking:
            tiers = (rate(0.8, 8), rate(2.4, 24), rate(4.8, 64))
        if tiers:
            if len(tiers) == 3 and prompt > 128 * 1024:
                return tiers[1] if prompt <= 256 * 1024 else tiers[-1]
            return tiers[-1 if prompt > 256 * 1024 else 0]
    return None


@dataclass(frozen=True)
class Tokens:
    input: int
    output: int
    cached: int = 0
    reasoning: int = 0
    write30: int = 0
    write12: int = 0

    @property
    def total(self):
        return self.input + self.output


def _count(n):
    return type(n) is int and 0 <= n <= 1_000_000_000


def _obj(value):
    return value if isinstance(value, dict) else {}


def tokens_from(usage):
    usage = _obj(usage)
    i = usage.get("prompt_tokens", usage.get("input_tokens"))
    o = usage.get("completion_tokens", usage.get("output_tokens"))
    if not _count(i) or not _count(o) or not i + o:
        return None
    total = usage.get("total_tokens")
    if total is not None and (not _count(total) or total != i + o):
        return None
    inp = _obj(usage.get("prompt_tokens_details") or usage.get("input_tokens_details"))
    out = _obj(usage.get("completion_tokens_details") or usage.get("output_tokens_details"))
    hit = usage.get("prompt_cache_hit_tokens", inp.get("cached_tokens", usage.get("cached_tokens")))
    miss = usage.get("prompt_cache_miss_tokens")
    if hit is None and _count(miss):
        hit = i - miss
    hit = hit if _count(hit) and hit <= i else 0
    thinking = out.get("reasoning_tokens", usage.get("reasoning_tokens", 0))
    thinking = thinking if _count(thinking) and thinking <= o else 0
    details = _obj(inp.get("cache_write_tokens_details"))
    w12 = details.get("ttl_12h_tokens", 0)
    w30 = details.get("ttl_30m_tokens", 0)
    written = inp.get("cache_write_tokens", 0)
    if not all(_count(x) for x in (w12, w30, written)):
        w30 = w12 = 0
    else:
        w30 = max(w30, written - w12)
    if hit + w30 + w12 > i:
        return None
    return Tokens(i, o, hit, thinking, w30, w12)
