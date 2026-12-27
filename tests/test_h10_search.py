import unittest

from robopilot.h10_search import summarize_cem, summarize_climb


def synthetic_cem(kind, index, value, best, peak):
    return {"kind": kind, "round": str(index), "mean_val": str(value),
            "best_iter": str(best), "best_mean": str(peak)}


def synthetic_climb(height, index, value, best, passed=0, strict=0):
    return {"h_mm": str(height), "generation": str(index), "mean_val": str(value),
            "best_gen": str(best), "passed": str(passed), "strict": str(strict),
            "edges": "[0, 1, 1, 2, 2]"}


class SearchSummaryTests(unittest.TestCase):
    def test_cem_keeps_independent_peaks_and_last_scores_per_motion(self):
        lines = summarize_cem([
            synthetic_cem("jump", 0, -3.75, 0, -3.75),
            synthetic_cem("step", 0, 41, 0, 41),
            synthetic_cem("jump", 1, -11.25, 0, -3.75),
            synthetic_cem("step", 1, 63, 1, 63),
        ])
        self.assertEqual(len(lines), 2)
        jump = next(x for x in lines if "跳跃" in x)
        step = next(x for x in lines if "迈步" in x)
        self.assertRegex(jump, r"最高.*-3\.75.*末轮.*-11\.25")
        self.assertRegex(step, r"最高.*63.*末轮.*63")
        self.assertNotIn("-3.75", step)

    def test_cem_growing_table_does_not_claim_completion(self):
        row = synthetic_cem("jump", 0, 8, 0, 8)
        lines = summarize_cem([dict(row, note="[unsafe](file:///private)")])
        self.assertEqual(len(lines), 1)
        self.assertNotIn("unsafe", lines[0])
        self.assertIn("已记录", lines[0])
        self.assertIn("趋势未知", lines[0])
        self.assertNotIn("已完成", lines[0])

    def test_cem_rejects_wrong_best_round_even_on_tied_scores(self):
        first = synthetic_cem("step", 0, 7, 0, 7)
        for last in (synthetic_cem("step", 1, 7, 1, 7),
                     synthetic_cem("step", 1, 11, 0, 7),
                     synthetic_cem("step", 1, 11, 1, 13)):
            with self.subTest(last=last), self.assertRaises(ValueError):
                summarize_cem([first, last])

    def test_climb_separates_height_and_qualifying_choice_from_peak(self):
        lines = summarize_climb([
            synthetic_climb(37, 0, 81, 0),
            synthetic_climb(37, 1, 74, 1, 5, 4),
            synthetic_climb(69, 0, -12, 0),
            synthetic_climb(69, 1, -23, 0, 1),
        ])
        self.assertEqual(len(lines), 2)
        low = next(x for x in lines if "37 mm" in x)
        high = next(x for x in lines if "69 mm" in x)
        self.assertRegex(low, r"最高.*81.*末代.*74")
        self.assertIn("选定第 1 代", low)
        self.assertRegex(low, r"通过 5.*严格通过 4")
        self.assertRegex(high, r"最高.*-12.*末代.*-23")
        self.assertIn("选定第 0 代", high)

    def test_climb_does_not_infer_rate_or_success_from_missing_denominator(self):
        row = synthetic_climb(37, 0, 81, 0, 1)
        del row["edges"]
        line, = summarize_climb([row])
        self.assertIn("通过 1", line)
        self.assertIn("趋势未知", line)
        self.assertNotIn("%", line)
        self.assertNotIn("晋级", line)

    def test_climb_rejects_impossible_counts_and_unjustified_selection(self):
        first = synthetic_climb(37, 0, 81, 0)
        for last in (synthetic_climb(37, 1, 92, 0), synthetic_climb(37, 1, 24, 1),
                     synthetic_climb(37, 1, 92, 1, 1, 2), synthetic_climb(37, 1, 92, 1, 6)):
            with self.subTest(last=last), self.assertRaises(ValueError):
                summarize_climb([first, last])

    def test_climb_cannot_override_peak_before_the_final_generation(self):
        with self.assertRaises(ValueError):
            summarize_climb([synthetic_climb(37, 0, 81, 0),
                             synthetic_climb(37, 1, 65, 1, 5, 4),
                             synthetic_climb(37, 2, 85, 2)])

    def test_climb_rejects_invalid_edge_counts_without_echoing_text(self):
        for value in ("[0, private]", "", "[2, -1]", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as error:
                    summarize_climb([dict(synthetic_climb(37, 0, 41, 0), edges=value)])
                self.assertNotIn("private", str(error.exception))

    def test_malformed_or_repeated_records_never_expose_input(self):
        for summarize, first, group, axis in (
            (summarize_cem, synthetic_cem("step", 0, 7, 0, 7), "kind", "round"),
            (summarize_climb, synthetic_climb(37, 0, 81, 0), "h_mm", "generation"),
        ):
            for rows in ([], [{}], [first, first], [first, {**first, axis: "2"}],
                         [dict(first, mean_val="NaN")], [dict(first, mean_val="1e5000")],
                         [dict(first, mean_val=None)], [{**first, group: "[private]"}],
                         [dict(first, mean_val="106\n[private]")]):
                with self.subTest(rows=rows):
                    with self.assertRaises(ValueError) as error:
                        summarize(rows)
                    self.assertNotIn("private", str(error.exception))
