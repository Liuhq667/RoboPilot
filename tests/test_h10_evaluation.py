import unittest

from robopilot.h10_evaluation import summarize_evaluation


class EvaluationTests(unittest.TestCase):
    def test_balance_groups_and_negative_control_are_separate(self):
        rows = [
            dict(method="ARS", group="normal", condition="stand", seed="71", ok="True"),
            dict(method="ARS", group="stress", condition="bias", seed="72", ok="False"),
            dict(method="ARS", group="negative", condition="off", seed="73", ok="False"),
            dict(method="LQR", group="normal", condition="stand", seed="71", ok="False"),
        ]
        text = "\n".join(summarize_evaluation(rows))
        for expected in ("平衡留出", "ARS", "常规 1/1", "压力 0/1", "负对照通过 0/1", "LQR", "常规 0/1"):
            self.assertIn(expected, text)
        self.assertNotIn("1/3", text)

    def test_confirmation_counts_episodes_without_revealing_names(self):
        rows = [dict(method="START", condition="nominal", passed="1", n="2", reasons="private-note"),
                dict(method="START", condition="unreported", passed="5", n="9", reasons="private-note")]
        text = "\n".join(summarize_evaluation(rows))
        self.assertIn("复核", text)
        self.assertIn("6/11", text)
        self.assertNotIn("private-note", text)
        self.assertNotIn("unreported", text)

    def test_frozen_motion_separates_heights_and_strict_success(self):
        row = dict(method="jump", mode="stairs", h_mm="6", seed="11", passed="True",
                   strict="False", trace="private-name", tail_rate="")
        rows = [row, dict(row, h_mm="9", strict="True")]
        text = "\n".join(summarize_evaluation(rows))
        self.assertIn("冻结", text)
        self.assertIn("6 mm", text)
        self.assertIn("9 mm", text)
        self.assertIn("宽松 1/1", text)
        self.assertIn("严格 0/1", text)
        self.assertNotIn("private-name", text)

    def test_stair_panels_and_modes_are_not_combined(self):
        row = dict(panel="height", method="best", mode="curb", h_mm="6", edge_error_mm="0",
                   n="7", crossed="5", strict="1")
        rows = [row, dict(row, h_mm="9", crossed="2"), dict(row, mode="down", h_mm="-6"),
                dict(row, panel="paired", method="final", crossed="3")]
        text = "\n".join(summarize_evaluation(rows))
        for item in ("越障留出", "高度", "宽松 7/14", "严格 2/14", "宽松 5/7", "宽松 3/7"):
            self.assertIn(item, text)

    def test_first_edge_is_not_a_pass(self):
        result = summarize_evaluation([dict(policy="selected", n="12", first="10", passed="7", strict="3")])
        self.assertIn("首级 10/12", result[0])
        self.assertIn("宽松 7/12", result[0])
        self.assertIn("严格 3/12", result[0])

    def test_higher_panel_uses_all_edges_separately(self):
        row = dict(task="flight_down", mm="14", n="13", all_edges="11", passed="6", strict="3")
        text = "\n".join(summarize_evaluation([row]))
        for item in ("冻结", "全部边沿 11/13", "宽松 6/13", "严格 3/13"):
            self.assertIn(item, text)

    def test_incompatible_columns_cannot_override_counts(self):
        balance = dict(method="ARS", group="normal", condition="stand", seed="7", ok="True")
        stats = dict(policy="selected", n="5", first="3", passed="2", strict="1")
        for row in (dict(balance, n="9"), dict(stats, ok="True"), dict(stats, crossed="5"),
                    dict(stats, first="4", all_edges="2")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                summarize_evaluation([row])

    def test_confirmation_identifies_weak_condition_without_echoing_unknown_labels(self):
        rows = [dict(method="ARS", condition="nominal", passed="4", n="9"),
                dict(method="ARS", condition="bias", passed="1", n="8")]
        text = "\n".join(summarize_evaluation(rows))
        self.assertIn("偏置", text)
        self.assertIn("1/8", text)
        self.assertNotIn("bias", text)

    def test_duplicate_or_invalid_rejected(self):
        row = dict(method="step", mode="stairs", h_mm="16", seed="44", passed="True", strict="False")
        stats = dict(policy="old", n="12", first="9", passed="7", strict="3")
        for invalid in ([], [{}], [row, dict(row, h_mm="16.0")], [row, dict(row, passed="False")],
                        [row, stats], [dict(row, h_mm="inf")], [dict(row, seed="4.1")],
                        [dict(row, method="private")], [dict(row, passed="falsey")],
                        [dict(row, passed="False", strict="True")], [dict(row, peak_pitch_deg="nan")],
                        [dict(stats, n="0")], [dict(stats, first="6")], [dict(stats, strict="8")],
                        [dict(stats, mean_servo_sat="1.5")], [dict(stats, passed="-1")],
                        [dict(stats, n="abc")], [dict(stats, first="13")], [dict(stats, n=None)]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                summarize_evaluation(invalid)
