from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from robopilot.sim2real import inspect_sim2real
from robopilot.privacy import safe_text


DEMO = Path(__file__).parent / "fixtures" / "sim2real.json"


class Sim2RealTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(DEMO.read_text(encoding="utf-8"))
        self.file = Path(self.enterContext(TemporaryDirectory())) / "private.json"

    def analyze(self, data=None):
        self.file.write_text(json.dumps(self.data if data is None else data), encoding="utf-8")
        return inspect_sim2real(self.file)

    def test_demo_and_copy_preserve_origin_and_priority(self):
        self.assertIn("未指定", inspect_sim2real()["错误"])
        result = inspect_sim2real(DEMO)
        self.assertEqual(result, self.analyze())
        self.assertEqual(result["来源"], "Sim2Real 合成样例")
        self.assertEqual(result["状态"], "优先复核")
        self.assertEqual(result["未提供"], [])
        self.assertIn("跌倒率 3.0% → 12.0%", str(result["指标"]))
        self.assertIn("成功率 92.0% → 78.0%", str(result["指标"]))
        self.assertIn("12.4 ms", str(result["指标"]))
        self.assertIn("观测顺序", result["待复核"][0])
        self.assertIn("动作尺度", str(result["待复核"]))
        self.assertIn("端到端延迟 P99", str(result["待复核"]))
        self.assertIn("不能据此批准", result["限制"])
        self.assertNotIn("right_speed", str(result))
        self.assertTrue(safe_text(json.dumps(result, ensure_ascii=False)))

    def test_matching_summary_still_cannot_authorize_hardware(self):
        self.data["synthetic"] = False
        self.data["real"] = deepcopy(self.data["sim"])
        report = self.analyze()
        self.assertIn("本地", report["来源"])
        self.assertEqual(report["状态"], "已检项未触发规则")
        self.assertEqual(report["待复核"], [])
        self.assertIn("不能据此批准", report["限制"])

    def test_alignment_uses_names_and_never_returns_them(self):
        obs = self.data["real"]["observation"]
        obs[0]["unit"] = "deg"
        obs[1]["scale"] *= -1
        obs[2]["name"] = "private_id"
        self.data["real"]["action"].pop()
        result = self.analyze()
        for term in ("动作维度", "观测字段", "观测单位", "观测尺度"):
            self.assertIn(term, str(result["待复核"]))
        self.assertNotIn("private_id", str(result))
        self.assertNotIn("观测顺序", str(result["待复核"]))

    def test_unknown_is_distinct_from_consistent(self):
        for partial in ({"sim": {"mass_kg": 5}}, {"real": {"latency_p99_ms": 2}},
                        {"sim": {"mass_kg": 1}, "real": {"mass_kg": 3}}):
            report = self.analyze(dict(schema_version=1, synthetic=False, **partial))
            self.assertEqual(report["状态"], "证据不足")
            self.assertTrue(report["未提供"])
            self.assertFalse(report["待复核"])
        one = self.analyze(dict(schema_version=1, synthetic=True,
                                real={"latency_p99_ms": 5, "period_ms": 5}))
        self.assertEqual(one["状态"], "优先复核")

    def test_rates_need_matching_protocol_and_use_percentage_points(self):
        self.data["real"] = dict(self.data["sim"], episodes=1000, falls=80, successes=850)
        self.data["same_protocol"] = False
        unmatched = self.analyze()
        self.assertEqual(unmatched["状态"], "证据不足")
        self.assertFalse(unmatched["待复核"])
        self.assertNotIn("百分点", str(unmatched["指标"]))
        del self.data["same_protocol"]
        self.assertEqual(self.analyze()["状态"], "证据不足")
        self.data["same_protocol"] = True
        self.assertEqual(self.analyze()["状态"], "建议复核")
        self.data["thresholds"].update(fall_increase_pp=5, success_drop_pp=7)
        self.assertEqual(self.analyze()["待复核"], [])
        self.data["real"].update(falls=3, successes=990)
        self.assertEqual(self.analyze()["待复核"], [])

    def test_physical_thresholds_and_latency_are_independent(self):
        self.data["real"] = dict(self.data["sim"], period_ms=10.2, mass_kg=8.4,
                                 friction=0.7, gyro_bias_rad_s=-0.02)
        self.assertFalse(self.analyze()["待复核"])
        self.data["real"].update(period_ms=10.3, mass_kg=8.41, friction=0.69,
                                 gyro_bias_rad_s=-0.025)
        issues = str(self.analyze()["待复核"])
        for label in ("控制周期", "质量", "摩擦", "陀螺仪"):
            self.assertIn(label, issues)

    def test_reject_invalid_values_even_in_unpaired_fields(self):
        for field, value in (("mass_kg", -1), ("period_ms", 0), ("latency_p99_ms", float("inf")),
                             ("episodes", False), ("falls", 201), ("successes", 3.2),
                             ("friction", float("nan")), ("mass_lb", 10), ("action", [])):
            with self.subTest(field=field):
                data = dict(self.data, sim={**self.data["sim"], field: value})
                self.assertIn("错误", self.analyze(data))
        for field, value in (("unit", "km/day"), ("name", "right_torque"),
                             ("scale", "1.0"), ("scale", 0), ("unexpected", False)):
            with self.subTest(field=field):
                data = deepcopy(self.data)
                data["sim"]["action"][0][field] = value
                self.assertIn("错误", self.analyze(data))
        for patch in ({"thresholds": {"mass_pct": -1}}, {"thresholds": {"other": 2}},
                      {"same_protocol": 1}, {"synthetic": "true"}, {"schema_version": True},
                      {"other": "not-for-output"}, {"real": {"falls": 1}}):
            result = self.analyze({**self.data, **patch})
            self.assertIn("错误", result)
            self.assertNotIn("not-for-output", str(result))

    def test_bad_inputs_do_not_fall_back_to_sample_or_leak_details(self):
        self.assertIn("错误", inspect_sim2real(self.file))
        for raw in ('{"sim":{},"sim":{}}', "[]", "{}", "bad", "0" * 65537, b"\xff"):
            self.file.write_bytes(raw if isinstance(raw, bytes) else raw.encode())
            result = inspect_sim2real(self.file)
            self.assertEqual(set(result), {"来源", "错误"})
            self.assertNotIn("合成", str(result))
            self.assertNotIn(str(self.file), str(result))
        self.assertIn("错误", inspect_sim2real(self.file.with_suffix(".py")))

    def test_large_vectors_keep_fixed_output_budget(self):
        for side in ("sim", "real"):
            self.data[side]["observation"] = [
                dict(name=f"field_{i}", unit="rad", scale=1 if side == "sim" else 0.5)
                for i in range(256)]
        result = self.analyze()
        self.assertIn("观测尺度", str(result["待复核"]))
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), 4500)
