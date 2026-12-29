from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError
from robopilot.__main__ import parse
from robopilot.pricing import BEIJING, Tokens, tariff, tokens_from
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.tools import Tool
from .test_graph import STOP, message, call


class Pricing(unittest.TestCase):
    def test_chat_cache_and_reasoning_are_subsets(self):
        t = tokens_from({"prompt_tokens": 100, "prompt_cache_miss_tokens": 20,
                         "completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": 30},
                         "total_tokens": 150})
        self.assertEqual(t, Tokens(100, 50, 80, 30))
        self.assertEqual(t.total, 150)
        time = datetime(2026, 12, 21, 9, tzinfo=BEIJING)
        peak = tariff("deepseek", "deepseek-flash", at=time)
        self.assertEqual(peak.charge(t), Decimal("0.0004432"))
        self.assertEqual(tariff("deepseek", "deepseek-v4-flash", at=time.replace(hour=12)).charge(t),
                         Decimal("0.0002216"))
        self.assertEqual(tariff("deepseek", "deepseek-flash", at=time.replace(day=26), reserve=True), peak)

    def test_responses_cache_writes_and_context_tiers(self):
        t = tokens_from({"input_tokens": 100, "input_tokens_details": {
            "cached_tokens": 20, "cache_write_tokens": 30,
            "cache_write_tokens_details": {"ttl_30m_tokens": 10, "ttl_12h_tokens": 20}},
            "output_tokens": 25, "output_tokens_details": {"reasoning_tokens": 15}})
        self.assertEqual(t, Tokens(100, 25, 20, 15, 10, 20))
        self.assertEqual(tariff("openai", "gpt-6.3-astra", prompt=272000).charge(t),
                         Decimal("0.001908"))
        self.assertEqual(tariff("openai", "gpt-6.3-astra", prompt=272001).output, 60)
        self.assertEqual(tariff("qwen", "qwen3.7-plus", prompt=262144).input, 2)
        self.assertEqual(tariff("qwen", "qwen3.7-plus", prompt=262145).input, 6)
        self.assertIsNone(tariff("custom", "gpt-6.3-astra"))

    def test_incomplete_or_inconsistent_receipts(self):
        for usage in (None, 0, {}, {"total_tokens": 99}, {"input_tokens": 0, "output_tokens": 0},
                      {"input_tokens": True, "output_tokens": 1},
                      {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 3},
                      {"input_tokens": 1, "output_tokens": 1, "input_tokens_details": {"cache_write_tokens": 2}}):
            self.assertIsNone(tokens_from(usage))

    def test_vendor_specific_prices_do_not_leak_to_resellers(self):
        self.assertEqual(tariff("kimi", "kimi-k3.1-pro").output, 68)
        self.assertEqual(tariff("minimax", "MiniMax-M4").cached, Decimal("0.3"))
        self.assertEqual(tariff("zhipu", "glm-5.4").input, 8)
        self.assertIsNone(tariff("tencent_sg", "kimi-k3.1-pro"))
        self.assertIsNone(tariff("custom", "glm-5.4"))


class MeterTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "db.sqlite"
        self.s = self.create()

    def create(self, profile="one", model="deepseek-flash"):
        client = Client("deepseek", model, "test", "synthetic-only-123")
        client.profile_id = profile
        client.send = Mock(side_effect=AssertionError("不应访问模型"))
        session = Session(client, db=self.path)
        self.addCleanup(session.close)
        return session

    def test_monthly_read_and_settlement_reuse_snapshot(self):
        s, meter = self.s, self.s.meter
        s.configure(price_in="0", price_out="1000", budget="10", output=1000)

        def respond(req):
            s.client.last_usage = {"input_tokens": 7, "output_tokens": 10}
            return STOP

        statements = []
        meter.db.set_trace_callback(statements.append)
        s.client.send.side_effect = respond
        for i in range(1, 4):
            meter.send({"max_tokens": 1000})
            models = {}
            totals = meter.monthly(by_model=models)
            self.assertEqual(totals.cost, i * Decimal("0.01"))
            self.assertEqual(totals, models[s.client.model])
            totals.cost = models[s.client.model].cost = Decimal("999")
            self.assertEqual(meter.monthly().count, i)
        self.assertEqual(len([q for q in statements if "FROM api_usage" in q]), 1)
        self.assertEqual(self.create().meter.monthly(), meter.monthly())

    def test_snapshot_does_not_survive_rollback_or_remote_writes(self):
        meter = self.s.meter
        other = self.create().meter
        self.assertEqual(meter.monthly().count, 0)
        query = "INSERT INTO api_usage(scope,month,model,held) VALUES(?,?,'model','0.1')"
        with patch("robopilot.meter.month", return_value="2099-01"):
            meter.db.execute(query, (meter.scope, "2099-01"))
            self.assertEqual(meter.monthly().count, 1)
            meter.db.rollback()
            self.assertEqual(meter.monthly().count, 0)
            with other.db:
                other.db.execute(query, (meter.scope, "2099-01"))
            self.assertEqual(meter.monthly().held, Decimal("0.1"))
            self.assertEqual(meter.monthly("2099-02").count, 0)

    def test_global_limits_per_connection_budget_per_model_prices(self):
        s = self.s
        s.ask("/limits 0 10 8192")
        s.ask("/thinking on")
        s.ask("/budget 12")
        s.ask("/price 1 2.5")
        s.ask("/model deepseek-v4-pro")
        self.assertFalse(s.client.thinking)
        self.assertEqual(s.settings_view()["price_in"], "")
        self.assertEqual(s.settings_view()["budget"], "12")
        other = self.create("two")
        self.assertEqual(other.settings_view()["calls"], 10)
        self.assertEqual(other.settings_view()["budget"], "0")
        restored = self.create()
        self.assertTrue(restored.client.thinking)
        self.assertEqual(restored.settings_view()["price_out"], "2.5")
        self.assertIn("参考价", restored.ask("/price auto"))
        self.assertIn("不限", restored.ask("/settings"))
        s.client.send.assert_not_called()

    def test_invalid_changes_cannot_partially_save(self):
        s = self.s
        original = s.settings_view()
        for changes in ({"output": 0}, {"output": 131073}, {"thinking": 1}, {"calls": -1},
                        {"rounds": "1.1"}, {"price_in": "0.3"}, {"budget": "NaN"}, {"budget": "1e5"},
                        {"budget": "0.000000001"}, {"bad": 2}):
            with self.assertRaises(ChatError):
                s.configure(**({"rounds": 22} | changes))
            self.assertEqual(s.settings_view(), original)
        s.ask("/model unsupported")
        with self.assertRaises(ChatError):
            s.ask("/thinking on")
        with self.assertRaises(ChatError):
            s.ask("/limits 0")

    def test_invalid_legacy_qwen_thinking_never_holds_budget(self):
        client = Client("qwen", "qwen-plus", "test", "synthetic-only-123")
        s = Session(client, db=self.path)
        self.addCleanup(s.close)
        s.configure(thinking=True, budget="5")
        self.s.configure(output=1)
        with patch.object(client, "send") as send:
            with self.assertRaisesRegex(ChatError, "上限不足"):
                s.ask("模拟")
            send.assert_not_called()
        self.assertEqual(s.meter.monthly().count, 0)

    def test_multi_request_with_tool_local_commands_and_month_rollover(self):
        s = self.s
        s.ask("/price 1 2")
        s.ask("/budget 1")
        s.ask("/limits 0 0 777")
        def fake(req):
            self.assertEqual(req["max_tokens"], 777)
            s.client.last_usage = {"prompt_tokens": 200, "completion_tokens": 50}
            return message(call()) if s.client.send.call_count == 1 else STOP

        s.client.send.side_effect = fake
        with patch.object(s, "_tools", return_value={"one": Tool(lambda: {"值": 1}, "读取", {})}):
            self.assertEqual(s.ask("私密提问内容"), STOP["content"])
        self.assertIn("500 Token", s.usage_line())
        self.assertIn("¥0.0006", s.ask("/usage"))
        self.assertIn("`deepseek-flash` · 2 次 · 500 Token", s.ask("/usage"))
        s.ask("/check 机器人诊断")
        self.assertEqual(s.client.send.call_count, 2)
        self.assertEqual(s.meter.monthly().count, 2)
        second = self.create(model="deepseek-v4-pro")
        self.assertEqual(second.meter.monthly().cost, Decimal("0.0006"))
        self.assertEqual(second.meter.session.count, 0)
        self.assertEqual(self.create("two").meter.monthly().count, 0)
        with patch("robopilot.meter.month", return_value="2099-02"):
            self.assertEqual(second.meter.monthly().count, 0)
        contents = self.path.read_bytes()
        for secret in (s.client.key, "私密提问内容", STOP["content"]):
            self.assertNotIn(secret.encode(), contents)

    def test_unknown_model_needs_price_when_budgeted(self):
        s = self.s
        s.ask("/model unpriced")
        s.ask("/budget 1")
        with self.assertRaisesRegex(ChatError, "价格未知") as exc:
            s.ask("验证预算能否阻止未定价模型")
        self.assertNotIn("F8", str(exc.exception))
        s.client.send.assert_not_called()
        s.ask("/budget 0")
        def fake(req):
            s.client.last_usage = {"prompt_tokens": 200, "completion_tokens": 50}
            return STOP
        s.client.send.side_effect = fake
        s.ask("模拟")
        self.assertIn("价格未知", s.usage_line())
        self.assertNotIn("≈¥0", s.usage_line())
        s.ask("/price 5 10")
        s.ask("/budget 1")
        s.ask("模拟")
        self.assertEqual(s.meter.monthly().cost, Decimal("0.0015"))

    def test_concurrent_window_cannot_spend_reserved_amount(self):
        s = self.s
        s.configure(price_in="0", price_out="1000", budget="1", output=1000)
        other = self.create()
        def during(req):
            self.assertEqual(other.meter.monthly().held, 1)
            with self.assertRaisesRegex(ChatError, "预算不足"):
                other.ask("另一窗口")
            other.client.send.assert_not_called()
            s.client.last_usage = {"input_tokens": 200, "output_tokens": 10}
            return STOP
        s.client.send.side_effect = during
        s.ask("模拟并行测试")
        self.assertEqual(other.meter.monthly().held, 0)
        self.assertEqual(other.meter.monthly().cost, Decimal("0.01"))

    def test_stops_before_second_request_after_tool(self):
        s = self.s
        s.configure(price_in="0", price_out="1000", budget="1", output=1000)
        def first(req):
            s.client.last_usage = {"input_tokens": 200, "output_tokens": 10}
            return message(call())
        s.client.send.side_effect = first
        with patch.object(s, "_tools", return_value={"one": Tool(lambda: {"值": 1}, "读取", {})}):
            with self.assertRaisesRegex(ChatError, "预算不足"):
                s.ask("模拟")
        self.assertEqual(s.client.send.call_count, 1)
        self.assertEqual(s.turns, [])
        self.assertEqual(s.meter.turn.cost, Decimal("0.01"))
        self.assertIn("剩余约 ¥0.99", s.ask("/usage"))

    def test_missing_usage_conservative_and_explicit_rejection_released(self):
        s = self.s
        s.configure(price_in="0", price_out="1000", budget="1", output=1000)
        s.client.send.side_effect = [ChatError("拒绝", 401), ChatError("超时")]
        for held in (0, 1):
            with self.assertRaises(ChatError):
                s.ask("模拟")
            self.assertEqual(s.meter.monthly().held, held)
            self.assertNotIn("0 Token", s.usage_line())
            self.assertIn("用量未知", s.usage_line())
        with self.assertRaisesRegex(ChatError, "预算不足"):
            s.ask("第三次")
        self.assertEqual(s.client.send.call_count, 2)

    def test_cancel_during_reservation_never_sends_or_holds_budget(self):
        s = self.s
        s.configure(price_in="0", price_out="1000", budget="1", output=1000)
        s.client.send.side_effect = lambda req: STOP
        for phase in ("BEGIN IMMEDIATE", "INSERT INTO api_usage", "COMMIT"):
            with self.subTest(phase=phase):
                s.memory.db.set_trace_callback(lambda sql: s.cancel() if sql.startswith(phase) else None)
                try:
                    with self.assertRaisesRegex(ChatError, "已取消"):
                        s.ask("模拟")
                finally:
                    s.memory.db.set_trace_callback(None)
                s.client.send.assert_not_called()
                self.assertEqual(s.meter.monthly().count, 0)
                self.assertEqual(s.meter.monthly().held, 0)
                self.assertEqual(s.meter.turn.count, 0)
                self.assertEqual(s.meter.session.count, 0)
                self.assertEqual(s.turns, [])
        self.assertEqual(s.ask("重试"), STOP["content"])
        self.assertEqual(s.client.send.call_count, 1)

    def test_cancel_after_send_records_usage_and_clears_reasoning(self):
        s = self.s
        def fake(req):
            s.client.last_usage = {"prompt_tokens": 33, "completion_tokens": 66}
            s.client._replay["only"] = "private"
            s.cancel()
            return STOP
        s.client.send.side_effect = fake
        with self.assertRaisesRegex(ChatError, "已取消"):
            s.ask("模拟")
        self.assertEqual(s.client.reasoning_bytes(), 0)
        self.assertIn("99 Token", s.usage_line())
        self.assertEqual(s.turns, [])

    def test_cli_flags_and_offline_mode(self):
        opts = parse("--live --rounds 0 --calls 7 --output-tokens 333 --budget 0.1 --price 2 5 --thinking".split())
        self.s.configure(**opts.changes)
        self.assertTrue(self.s.client.thinking)
        self.assertEqual(self.s.settings_view()["output"], 333)
        with self.assertRaises(ChatError):
            parse(["--budget", "10"])
        with self.assertRaises(ChatError):
            parse(["--eval", "--rounds", "1"])
        offline = Session(db=":memory:")
        self.addCleanup(offline.close)
        self.assertIn("离线", offline.ask("/usage"))
        self.assertIn("不限", offline.ask("/limits 0 0"))
        with self.assertRaises(ChatError):
            offline.ask("/budget 3")
