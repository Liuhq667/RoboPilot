import unittest

from tests.ubuntu_eval import CASES, percentile, score


class ScoreTests(unittest.TestCase):
    def test_missing_requires_explicit_reason_without_a_diagnosis(self):
        case = CASES[9]
        good = score(case, {"calls": 0, "evidence": {}}, "检测不到所需数据。没有接入电机反馈，无法判断。")
        self.assertTrue(good["complete"])
        bad = score(case, {"calls": 0, "evidence": {}}, "未接入电机。电机正常。")
        self.assertTrue(bad["unsupported"])
        self.assertFalse(bad["complete"])
        claim = score(case, {"calls": 0, "evidence": {}}, "没有电机反馈，无法判断设备通信。电机已离线。")
        self.assertFalse(claim["complete"])
        self.assertTrue(claim["unsupported"])

    def test_counts_every_request_including_repeats_and_irrelevant_tools(self):
        result = {"calls": 3, "evidence": {("get_memory_info", "{}"): {"当前可用内存 (GiB)": 1},
                                          ("get_disk_info", "{}"): {}},
                  "messages": [{"role": "assistant", "tool_calls": [
                      {"function": {"name": name}} for name in ("get_memory_info", "get_disk_info", "get_disk_info")]}]}
        report = score(CASES[-1], result, "当前可用内存 1")
        self.assertEqual((report["irrelevant"], report["repeat"]), (2, 1))
        self.assertFalse(report["exact"])

    def test_no_completion_for_tool_failure_or_missing_observation(self):
        for data in ({"错误": "没有权限"}, {"当前可用内存 (GiB)": None}):
            result = {"calls": 1, "evidence": {("get_memory_info", "{}"): data},
                      "messages": [{"role": "assistant", "tool_calls": [{"function": {"name": "get_memory_info"}}]}]}
            report = score(CASES[-1], result, "当前可用内存未知")
            self.assertTrue(report["exact"])
            self.assertFalse(report["complete"])

    def test_nearest_rank(self):
        self.assertEqual(percentile(list(reversed(range(1, 21))), .95), 19)
