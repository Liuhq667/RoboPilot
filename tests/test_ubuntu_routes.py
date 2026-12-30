from unittest import TestCase
from unittest.mock import Mock, patch

from robopilot import operations, pc_tools, planning
from robopilot.operations import Sources
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.system_tools import SystemTools
from tests.test_graph import call, message


class UbuntuRoutes(TestCase):
    def setUp(self):
        self.enterContext(patch("sys.platform", "linux"))
        self.session = self.open_session()

    def open_session(self, **options):
        session = Session(db=":memory:", sources=Sources(**options))
        self.addCleanup(session.close)
        return session

    def test_training_summary_in_cjk_and_missing_data(self):
        for q in ("分析一下我的PPO训练情况。", "检查PPO", "我的PPO训练摘要"):
            with self.subTest(q=q):
                self.assertIn("--training", self.session.ask(q))
                self.assertEqual(self.session.last["calls"], 0)
        self.assertIn("--metrics", self.session.ask("看看PPO训练曲线"))
        self.assertFalse(planning.objectives("support"))

    def test_specific_queries(self):
        for q, tool in (("检查一下系统有没有出现过OOM。", "get_oom_logs"),
                        ("只检查内存不足日志", "get_oom_logs"),
                        ("检查内核日志里的报错", "get_kernel_logs"),
                        ("这次开机有没有异常", "get_boot_logs"),
                        ("检查系统启动异常", "get_boot_logs"),
                        ("检查Swap和交换分区", "get_memory_info"),
                        ("查看系统负载", "get_cpu_info"),
                        ("查询挂载点和inode", "get_disk_info"),
                        ("检查一下CUDA是否可用", "get_gpu_info"),
                        ("检查显卡温度", "get_gpu_info"),
                        ("检查USB异常日志", "get_error_logs"),
                        ("检查 ROS 2 报错日志", "get_ros2_logs")):
            with self.subTest(q=q):
                self.assertEqual(list(planning.objectives(q)), [tool])

    def test_log_scope(self):
        self.assertEqual(operations.targets("检查 systemd-journald.service 状态"), ["get_service_status"])
        self.assertEqual(set(operations.targets("检查 ssh.service 启动失败")),
                         {"get_service_status", "get_error_logs"})
        for options, expected in (({}, {"get_oom_logs", "get_kernel_logs", "get_boot_logs"}),
                                  ({"service": "test.service"}, {"get_oom_logs"}),
                                  ({"logs": "off"}, set()),
                                  ({"logs": "file", "log_file": "sample.log"}, set())):
            s = self.open_session(**options)
            self.assertEqual(set(s._tools()).intersection(operations.JOURNAL), expected)
            if not expected:
                self.assertIn("检测不到", s.ask("检查 OOM"))
                self.assertFalse(s.last["evidence"])
        with patch("sys.platform", "win32"):
            self.assertFalse(set(self.session._tools()).intersection(operations.JOURNAL))

    def test_classifications_are_in_the_answer(self):
        for name, q in (("get_oom_logs", "检查 OOM"), ("get_kernel_logs", "检查内核日志"),
                        ("get_boot_logs", "检查启动日志")):
            report = {"来源": "Linux systemd 日志", "范围": "本次采样", "记录数": 1,
                      "分类": [{"类型": "内存压力", "次数": 1, "建议": "核对内存"}]}
            with self.subTest(q=q), patch.object(SystemTools, name, return_value=report):
                answer = self.session.ask(q)
                self.assertIn("内存压力", answer)
                self.assertIn("本次采样", answer)
                self.assertEqual(set(self.session.last["evidence"]), {(name, "{}")})

    def test_no_service_inference_and_no_scope_expansion(self):
        with patch.object(SystemTools, "get_service_status", autospec=True,
                          return_value={"状态": "停止"}) as status:
            self.assertIn("--service", self.session.ask("检查服务状态"))
            status.assert_not_called()
            self.assertIn("停止", self.session.ask("检查 demo.service 状态"))
            self.assertEqual(status.call_args.args[0].service, "demo.service")
            self.assertIsNone(self.session.sources.service)
            fixed = self.open_session(service="fixed.service")
            for query in ("检查 other.service 状态", "检查 a.service 和 b.service", "检查 ../bad.service"):
                self.assertIn("服务", fixed.ask(query))
                self.assertEqual(fixed.last["calls"], 0)
            self.assertEqual(status.call_count, 1)

    def test_excluded_logs_and_units_cannot_be_accessed_by_a_specialist(self):
        with patch("robopilot.linux_journal._run", side_effect=AssertionError) as runner:
            for question in ("查看系统日志，不要检查 foo.service", "只检查 OOM，不要查询 foo.service",
                             "不读取任何日志，检查一下有没有 OOM", "不要检查系统日志，只看 OOM",
                             "只查内核日志，不要读取日志", "查询系统报错，禁止读取系统日志"):
                with self.subTest(question=question):
                    self.session.ask(question)
                    self.assertEqual(self.session.last["calls"], 0)
            runner.assert_not_called()

    def test_no_unsubstantiated_all_clear_for_missing_or_partial_measurements(self):
        result = {"answer": "内存和 CPU 一切正常", "evidence": {("get_cpu_info", "{}"): {"型号": "cpu"}}}
        for missing in (None, {"错误": "无权限"}):
            if missing:
                result["evidence"][("get_memory_info", "{}")] = missing
            text = planning.check_observations("检查 CPU 和内存", result)
            self.assertNotIn("一切正常", text)
            self.assertIn("内存", text)
            self.assertIn("CPU", text)

    def test_memory_display_prioritizes_the_requested_measurements(self):
        with patch.dict("robopilot.pc_tools.TOOLS", {
                "get_memory_info": (lambda: {"当前可用内存 (GiB)": 2, "Swap 已用 (GiB)": 0}, "内存")}):
            answer = self.session.ask("只看内存")
            self.assertLess(answer.index("当前可用内存"), answer.index("Swap"))

    def test_host_overview_includes_os_without_widening_focused_queries(self):
        expected = {"get_system_info", "get_cpu_info", "get_memory_info", "get_disk_info"}
        for q in ("帮我检查一下我的ubuntu系统", "检查一下我的 Ubuntu 系统", "看看我的 Linux 系统",
                  "帮我检查一下系统", "我的 Ubuntu 系统状态如何", "检查 Windows 系统",
                  "看看这个 Arch Linux 系统有没有问题", "检查这台 Ubuntu 22.04 LTS 系统",
                  "检查一下我的 Example Linux 41 系统"):
            self.assertEqual(set(planning.objectives(q)), expected, q)
        for q, name in (("检查 Ubuntu 系统的内存", "get_memory_info"),
                        ("帮我检查我的ubuntu系统日志", "get_system_logs"),
                        ("只检查 ubuntu 版本", "get_system_info"),
                        ("帮我检查我的ubuntu系统，只看磁盘", "get_disk_info"),
                        ("Ubuntu 系统怎么安装", "search_knowledge")):
            self.assertEqual(list(planning.objectives(q)), [name], q)
        self.assertFalse(planning.objectives("帮我写一份 Ubuntu 系统的介绍"))
        self.assertNotIn("get_system_info", planning.objectives("检查机器人系统状态"))
        self.assertEqual(set(planning.objectives("查看 Ubuntu 系统版本和内存")), {"get_system_info", "get_memory_info"})

    def test_distribution_is_measured_independently_of_the_question(self):
        question = "/check 只检查 Ubuntu 版本"
        for name, version in (("debian", "13"), ("exampleos", "41.7")):
            with patch("platform.freedesktop_os_release", return_value={"ID": name, "VERSION_ID": version}):
                answer = self.session.ask(question)
                self.assertIn(name, answer)
                self.assertIn(version, answer)
                self.assertNotIn("ubuntu", answer.casefold())
                self.assertEqual(set(self.session.last["evidence"]), {("get_system_info", "{}")})

    def test_os_info_only_exposes_selected_release_fields(self):
        release = {"ID": "ubuntu", "VERSION_ID": "24.04", "PRETTY_NAME": "private-machine-marker"}
        with patch("platform.freedesktop_os_release", return_value=release), \
                patch("platform.release", return_value="6.8.0-generic"), \
                patch("platform.node", side_effect=AssertionError):
            result = pc_tools.get_system_info()
        self.assertIn("ubuntu", str(result).lower())
        self.assertIn("24.04", str(result))
        self.assertIn("6.8.0-generic", str(result))
        self.assertNotIn("private-machine-marker", str(result))
        with patch("platform.freedesktop_os_release", side_effect=OSError):
            self.assertIn("Linux", str(pc_tools.get_system_info()))

    def test_live_ubuntu_check_uses_current_readings_instead_of_claimed_logs(self):
        q = "帮我检查一下我的ubuntu系统"
        client = Client("openai", "test", "test", "unit-test-placeholder")
        session = Session(client, db=":memory:")
        self.addCleanup(session.close)
        fake = {"role": "assistant", "content": "当前系统日志正常，没有错误。"}
        names = ["get_cpu_info", "get_memory_info", "get_gpu_info", "get_disk_info", "get_python_env"]
        client.send = Mock(side_effect=[message(call(names[0]), call(names[1], cid="2")),
                                       message(*(call(n, cid=n) for n in names[2:])), fake, fake])
        tools = {k: (lambda: {"示例读数": 12.75}, k) for k in names}
        with patch.dict(pc_tools.TOOLS, tools):
            self.assertIn("get_system_info", session.ask("/plan " + q))
            answer = session.ask(q)
            self.assertEqual((session.last["rounds"], len(session.last["evidence"])), (3, 5))
            self.assertIn("12.75", answer)
            self.assertIn("未执行", answer)
            self.assertNotIn("日志正常", answer)
            self.assertIn("未取得", session.ask(q))
            self.assertFalse(session.last["evidence"])
            before = client.send.call_count
            local = session.ask("/check " + q)
            self.assertIn("12.75", local)
            self.assertIn("Linux", local)
            self.assertEqual(client.send.call_count, before)
            self.assertEqual({n for n, _ in session.last["evidence"]},
                             {"get_cpu_info", "get_memory_info", "get_disk_info", "get_system_info"})

    def test_partial_check_shows_values_and_unavailable_sources(self):
        result = {"answer": "一切正常", "evidence": {
            ("get_cpu_info", "{}"): {"型号": "fixture cpu"},
            ("get_memory_info", "{}"): {"错误": "权限不足"}}}
        text = planning.check_observations("检查 CPU 和内存", result)
        self.assertIn("fixture cpu", text)
        self.assertIn("权限不足", text)
        self.assertNotIn("一切正常", text)
