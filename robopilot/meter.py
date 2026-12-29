from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
import json
import re

from .transport import ChatError, RequestNotSent, serialize_request
from .pricing import PRICE_DATE, rate, tariff, tokens_from


DEFAULTS = {"rounds": 0, "calls": 0, "output": 4096, "budget": "0",
            "thinking": False, "price_in": "", "price_out": ""}
GLOBAL = ("rounds", "calls", "output")
ZERO = Decimal(0)


def month():
    return datetime.now().strftime("%Y-%m")


def _number(v):
    if isinstance(v, bool) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", str(v)):
        raise ChatError("金额需为非负数字，整数最多 12 位，小数最多 8 位。")
    return format(Decimal(str(v)), "f")


def _validate(name, value):
    if name in GLOBAL:
        if not re.fullmatch(r"[0-9]{1,9}", str(value)):
            raise ChatError("轮次、工具次数和输出上限需为非负整数，最多 9 位。")
        if name == "output" and not 1 <= int(value) <= 131072:
            raise ChatError("每次输出上限需为 1 到 131072，模型还可能有自身限制。")
        return int(value)
    if name == "thinking":
        if type(value) is not bool:
            raise ChatError("深度思考请使用 on 或 off。")
        return value
    if name in ("price_in", "price_out") and value == "":
        return ""
    return _number(value)


def _amount(number):
    if not number:
        return "0"
    if number < Decimal("0.00000001"):
        return "<0.00000001"
    return f"{number:.8f}".rstrip("0").rstrip(".")


@dataclass
class Totals:
    count: int = 0
    input: int = 0
    output: int = 0
    cached: int = 0
    reasoning: int = 0
    cost: Decimal = ZERO
    held: Decimal = ZERO
    unknown: int = 0
    unpriced: int = 0

    def add(self, inp, out, cached, reasoning, cost, held):
        self.count += 1
        self.input += inp or 0
        self.output += out or 0
        self.cached += cached or 0
        self.reasoning += reasoning or 0
        self.cost += Decimal(cost or "0")
        self.held += Decimal(held or "0")
        self.unknown += int(inp is None)
        self.unpriced += int(inp is not None and cost is None)

    def short(self, sign):
        if not self.count:
            return "暂无请求"
        text = (f"{self.input + self.output:,} Token" if self.count > self.unknown
                else f"{self.unknown} 次用量未知")
        if self.count > self.unknown + self.unpriced:
            text += f" · ≈{sign}{_amount(self.cost)}"
        if 0 < self.unknown < self.count:
            text += f" · {self.unknown} 次用量未知"
        if self.unpriced:
            text += f" · {self.unpriced} 次价格未知"
        if self.held:
            text += f" · 预留 {sign}{_amount(self.held)}"
        return text

    def detail(self, sign):
        if self.unknown == self.count:
            return self.short(sign)
        return (f"{self.count} 次请求 · {self.short(sign)}  \n"
                f"输入 {self.input:,}（含缓存命中 {self.cached:,}） · 输出 {self.output:,}"
                f"（其中已报告推理 {self.reasoning:,}）")


class Meter:
    def __init__(self, memory, client):
        self.db, self.scope, self.client = memory.db, memory.scope, client
        domestic = ("deepseek", "qwen", "tencent_plan", "tencent_cn", "kimi", "minimax", "zhipu")
        self.currency = "CNY" if client and client.provider in domestic else "USD"
        self.sign = "¥" if self.currency == "CNY" else "$"
        self._snapshot = None
        self.turn = Totals()
        self.session = Totals()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runtime_options(
                scope TEXT, model TEXT, name TEXT, value TEXT NOT NULL,
                PRIMARY KEY(scope, model, name)
            );
            CREATE TABLE IF NOT EXISTS api_usage(
                id INTEGER PRIMARY KEY, scope TEXT NOT NULL, month TEXT NOT NULL, model TEXT NOT NULL,
                inp INTEGER, out INTEGER, cached INTEGER, reasoning INTEGER, cost TEXT, held TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS monthly_usage ON api_usage(scope,month);
        """)
        self.reload()

    def _key(self, name):
        if name in GLOBAL:
            return "*", "", name
        return self.scope, "" if name == "budget" else self.client.model, name

    def reload(self):
        settings = DEFAULTS.copy()
        for name in settings:
            if not self.client and name not in GLOBAL:
                continue
            row = self.db.execute("SELECT value FROM runtime_options WHERE scope=? AND model=? AND name=?",
                                  self._key(name)).fetchone()
            if row:
                try:
                    settings[name] = _validate(name, json.loads(row[0]))
                except (ValueError, RecursionError):
                    raise ChatError("本地设置损坏，已停止。") from None
        self.settings = settings
        if self.client:
            self.client.thinking = settings["thinking"]

    def configure(self, **changes):
        if changes.keys() - DEFAULTS.keys():
            raise ChatError("未知设置，请用 /settings 核对。")
        if not self.client:
            for key in changes.keys() - set(GLOBAL):
                if changes[key] != DEFAULTS[key]:
                    raise ChatError("请先连接 API，再设置思考模式、价格和预算。")
            changes = {k: v for k, v in changes.items() if k in GLOBAL}
        updated = {k: _validate(k, v) for k, v in changes.items()}
        settings = self.settings | updated
        if bool(settings["price_in"]) != bool(settings["price_out"]):
            raise ChatError("请成对填写输入和输出单价，或同时留空恢复官方参考价。")
        if self.client and settings["thinking"]:
            self.client.validate_thinking(True, output=settings["output"])
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO runtime_options VALUES(?,?,?,?)",
                                ((*self._key(k), json.dumps(v)) for k, v in updated.items()))
        self.reload()

    def _rate(self, prompt=0, *, at=None, reserve=False, settings=None):
        options = settings or self.settings
        if options["price_in"]:
            return rate(options["price_in"], options["price_out"])
        return tariff(self.client.provider, self.client.model, options["thinking"],
                      prompt=prompt, at=at, reserve=reserve)

    def _ledger(self, period, *, reserving=False):
        stamp = (period, self.db.execute("PRAGMA data_version").fetchone()[0], self.db.total_changes)
        if self._snapshot and self._snapshot[0] == stamp:
            return self._snapshot
        totals, models = Totals(), defaultdict(Totals)
        for model, *row in self.db.execute("""SELECT model,inp,out,cached,reasoning,cost,held FROM api_usage
                                              WHERE scope=? AND month=?""", (self.scope, period)):
            totals.add(*row)
            models[model].add(*row)
        snapshot = stamp, totals, models
        if reserving or not self.db.in_transaction:
            self._snapshot = snapshot
        return snapshot

    def monthly(self, period=None, *, by_model=None):
        _, totals, models = self._ledger(period or month())
        if by_model is not None:
            by_model.update((name, replace(t)) for name, t in models.items())
        return replace(totals)

    def price_note(self):
        if not self.client:
            return "离线规则演示不计费"
        r = self._rate()
        if r is None:
            return "价格未知，启用预算时需手填输入和输出单价"
        label = "手动" if self.settings["price_in"] else "参考"
        return f"{label}价 {self.sign}{r.input} 输入 / {self.sign}{r.output} 输出，每百万 Token"

    def view(self):
        thinking = "请先选择在线模型"
        if self.client:
            try:
                self.client.validate_thinking(True)
                thinking = "深度模式可能增加耗时和费用"
                if self.client.provider in ("kimi", "minimax", "zhipu") or (
                        self.client.provider == "openai" and self.client.model.startswith(("gpt-6.3", "gpt-6.2"))):
                    thinking = "普通为低推理强度，深度为高强度"
            except (AttributeError, ChatError):
                thinking = "此模型未确认支持深度思考"
        return dict(self.settings, currency=self.currency, price_note=self.price_note(),
                    usage="本月 " + self.monthly().short(self.sign), thinking_note=thinking)

    def summary(self):
        s = self.settings
        limits = (f"每题模型请求 {s['rounds'] or '不限'} · 工具调用 {s['calls'] or '不限'} · "
                  f"每次输出上限 {s['output']} Token")
        if not self.client:
            return limits + "\n\n以上设置用于在线请求。离线演示不计费。"
        budget = f"{self.sign}{s['budget']}" if Decimal(s["budget"]) else "未设限"
        return (limits + "\n\n深度思考 " + ("开" if s["thinking"] else "关") +
                f" · 本机本连接每月预算 {budget}\n\n" + self.price_note())

    def report(self):
        if not self.client:
            return "当前离线，无模型请求或 Token 费用。连接 API 后用 /usage 查看统计。"
        period, models = month(), {}
        totals = self.monthly(period, by_model=models)
        breakdown = ""
        if models:
            lines = [f"- `{model}` · {t.count} 次 · {t.short(self.sign)}" for model, t in models.items()]
            breakdown = "**本月各模型**\n\n" + "\n".join(lines) + "\n\n"
        cap = Decimal(self.settings["budget"])
        available = max(ZERO, cap - totals.cost - totals.held)
        budget = (f"月预算 {self.sign}{_amount(cap)} · 剩余约 {self.sign}{_amount(available)}"
                  if cap else "月预算未设限")
        return (f"### 本地用量 · {self.currency}\n\n**最近一次在线提问**　{self.turn.detail(self.sign)}\n\n"
                f"**本次连接**　{self.session.detail(self.sign)}\n\n"
                f"**本机此连接 {period}**　{totals.detail(self.sign)}\n\n{budget}\n\n{breakdown}"
                f"当前模型 {self.client.model} · {self.price_note()}\n\n"
                f"参考价核对日期 {PRICE_DATE}。按每次回执估算，未定价部分未计入金额。"
                "用量不明时尽量保留预估额度。以服务商账单为准。")

    def _reserve(self, prompt, output, period, current, check_cancel):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            check_cancel()
            self.reload()
            if any(self.settings[k] != current[k] for k in DEFAULTS if k != "budget"):
                raise ChatError("设置已在另一窗口变更，请核对 /settings 后重新提问。")
            cap = Decimal(self.settings["budget"])
            price = self._rate(prompt, reserve=True)
            if cap and not price:
                raise ChatError("已启用月预算，当前模型价格未知。请在“设置”中填写单价，未发送本次请求。")
            held = price.reserve(prompt, output) if price else ZERO
            if cap:
                _, totals, _ = self._ledger(period, reserving=True)
                left = max(ZERO, cap - totals.cost - totals.held)
                if held > left or left == 0:
                    raise ChatError(f"预算不足，已在发送前停止。剩余约 {self.sign}{_amount(left)}，"
                                    f"本次需预留约 {self.sign}{_amount(held)}。用 /usage 核对或在“设置”中调整。")
            cursor = self.db.execute("INSERT INTO api_usage(scope,month,model,held) VALUES(?,?,?,?)",
                                     (self.scope, period, self.client.model, str(held)))
            check_cancel()
            return cursor.lastrowid, held, self._snapshot if cap else None

    def send(self, request, *, check_cancel=lambda: None):
        client = self.client
        settings = self.settings.copy()
        if settings["thinking"]:
            client.validate_thinking(True, output=request["max_tokens"])
        private = getattr(client, "reasoning_bytes", lambda: 0)()
        try:
            prompt = len(serialize_request(request).encode()) + private + 1024
        except UnicodeError:
            raise RequestNotSent("请求包含无效字符，未发送。") from None
        output = request["max_tokens"] + (10 if client.provider == "qwen" else 0)
        now = datetime.now(timezone.utc)
        ident, held, snapshot = self._reserve(prompt, output, month(), settings, check_cancel)
        client.last_usage = None
        rejected = False
        attempted = False
        try:
            check_cancel()
            attempted = True
            return client.send(request)
        except RequestNotSent:
            attempted = False
            raise
        except ChatError as exc:
            rejected = exc.status in (400, 401, 402, 403, 404, 422, 429)
            raise
        finally:
            if attempted:
                self._settle(ident, client.last_usage, now, settings, "0" if rejected else str(held), snapshot)
            else:
                with self.db:
                    self.db.execute("DELETE FROM api_usage WHERE id=? AND scope=?", (ident, self.scope))

    def _settle(self, ident, usage, now, settings, held, snapshot):
        t = tokens_from(usage)
        if t:
            price = self._rate(t.input, at=now, settings=settings)
            cost = str(price.charge(t)) if price else None
            values = (t.input, t.output, t.cached, t.reasoning, cost, "0")
        else:
            values = (None, None, None, None, None, held)
        with self.db:
            self.db.execute("""UPDATE api_usage SET inp=?,out=?,cached=?,reasoning=?,cost=?,held=?
                               WHERE id=?""", (*values, ident))
        if snapshot and snapshot is self._snapshot:
            (period, version, changes), totals, models = snapshot
            if changes + 2 == self.db.total_changes:
                totals.add(*values)
                models[self.client.model].add(*values)
                self._snapshot = (period, version, changes + 2), totals, models
        self.turn.add(*values)
        self.session.add(*values)
