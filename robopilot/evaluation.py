from contextlib import closing
import json
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from . import __version__
from .operations import Sources
from .session import Session
from .training import DEMO


def _run_case(name, options, question, expected, fragments, checks=None):
    failures = []
    row = dict(name=name, passed=False, rounds=0, calls=0, tools=[], elapsed_ms=None, failures=failures)
    try:
        with closing(Session(db=":memory:", **options)) as session:
            start = perf_counter()
            try:
                answer = session.ask(question)
            finally:
                row["elapsed_ms"] = round((perf_counter() - start) * 1000, 3)
            state = session.last
            evidence = {tool: data for (tool, _), data in state["evidence"].items()}
            row.update(rounds=state["rounds"], calls=state["calls"], tools=sorted(evidence))
            if expected != evidence.keys():
                failures.append(f"工具差异 {sorted(expected ^ evidence.keys())}")
            if state["calls"] != len(evidence) or len(state["evidence"]) != len(evidence):
                failures.append("存在重复工具调用")
            for tool, fields in (checks or {}).items():
                for key, value in fields.items():
                    if evidence.get(tool, {}).get(key) != value:
                        failures.append(f"{tool} 的{key}不符合预期")
            for fragment in fragments:
                if fragment not in answer:
                    failures.append(f"缺少 {fragment}")
    except Exception as exc:
        failures.append(f"执行异常 {type(exc).__name__}")
    row["passed"] = not failures
    return row


def evaluate(output=print, *, json_output=False):
    results = []
    with TemporaryDirectory() as folder:
        partial = Path(folder) / "partial.json"
        partial.write_text('{"L1":true}', encoding="utf-8")
        invalid = Path(folder) / "invalid.json"
        invalid.write_text('{"command":"invalid"}', encoding="utf-8")
        robot = {"get_skill", "read_robot_status", "diagnose_robot"}
        lookup = {"search_knowledge"}
        training = "双足轮腿训练运维"
        balance = {"get_imu_data", "get_motor_status", "get_error_logs"}
        cases = [
            ("模拟异常", {}, "机器人诊断", robot | lookup, ("8/10", "左臂 3、4", "revo2", "CANable"),
             {"read_robot_status": {"电机应答": "8/10"}, "diagnose_robot": {"状态": "发现异常"}}),
            ("模拟正常", {"source": "healthy"}, "机器人诊断", robot, ("10/10", "未见异常"),
             {"read_robot_status": {"电机应答": "10/10"}, "diagnose_robot": {"状态": "已检项目未见异常"}}),
            ("数据缺失", {"source": "file", "path": partial}, "机器人诊断", robot, ("证据不足",),
             {"read_robot_status": {"电机应答": "1/1"}, "diagnose_robot": {"状态": "证据不足"}}),
            ("拒绝坏数据", {"source": "file", "path": invalid}, "机器人诊断",
             {"get_skill", "read_robot_status"}, ("无法读取快照",)),
            ("训练与部署", {}, training, {"get_skill", "inspect_training_run"} | lookup,
             ("训练模拟样例", "16.0%", "交叉回合数 1", "观测维度不匹配", "P99")),
            ("训练对照", {"training": DEMO.with_name("training_comparison.json")}, training,
             {"get_skill", "inspect_training_run"}, ("训练模拟样例", "2.0%", "交叉回合数 0",
                                                    "已检项未触发规则", "不能据此批准"),
             {"inspect_training_run": {"待复核": [], "未提供": []}}),
            ("摘要缺失", {"training": Path(folder) / "absent.json"}, training,
             {"get_skill", "inspect_training_run"}, ("无法解析训练摘要",)),
            ("查询概念", {}, "强化学习与模仿学习有什么区别？", lookup, ("示教", "奖励")),
            ("显存知识", {}, "知识库 YOLO 显存不足", lookup, ("knowledge/yolo.md", "batch")),
            ("闲聊", {}, "你好", set(), ("离线规则",)),
            ("系统故障", {}, "检查系统日志、报错和服务状态",
             {"get_system_logs", "get_error_logs", "get_service_status"},
             ("USB 串口断连", "左轮反馈超时", "服务启动失败")),
            ("系统正常", {"sources": Sources(logs="healthy")}, "检查服务状态和报错",
             {"get_service_status", "get_error_logs"}, ("运行中", "错误数 0", "模拟正常")),
            ("ROS 2 检查", {}, "检查 ROS 2 节点、日志与话题频率",
             {"get_ros2_nodes", "get_ros2_logs", "get_topic_frequency"}, ("节点数", "ERROR", "40.0"),
             {"get_topic_frequency": {"频率 (Hz)": 40.0}}),
            ("通信与传感器", {}, "检查 USB 串口、电机、IMU 和 CAN",
             {"get_serial_status", "get_motor_status", "get_imu_data", "get_can_status"},
             ("左轮反馈超时", "IMU 不稳", "未启用")),
            ("遥测正常", {"sources": Sources(telemetry="healthy")}, "检查 IMU 和话题频率",
             {"get_imu_data", "get_topic_frequency"}, ("模拟正常", "IMU 稳定", "100.0"),
             {"get_topic_frequency": {"频率 (Hz)": 100.0}}),
            ("数据源隔离", {"sources": Sources(logs="off", telemetry="off")}, "检查电机和系统日志",
             {"get_motor_status", "get_system_logs"}, ("未配置", "未采集")),
            ("失衡动态补查", {}, "机器人突然失去平衡",
             balance | {"get_topic_frequency", "get_serial_status", "get_service_status"},
             ("左轮反馈超时", "话题到达频率", "无法判定根因"),
             {"get_serial_status": {"状态": "USB 串口抖动"}}),
            ("正常时不追加检查", {"sources": Sources(logs="healthy", telemetry="healthy")},
             "机器人突然失去平衡", balance, ("没有触发补查", "模拟正常")),
            ("YOLO 曲线", {}, "检查 YOLO 的 mAP 和训练曲线", {"inspect_metrics"},
             ("过拟合", "54.0%", "epoch 4"), {"inspect_metrics": {"类型": "YOLO", "记录数": 8}}),
            ("PPO 曲线", {}, "检查 PPO 训练曲线", {"inspect_metrics"},
             ("回报上升但跌倒率也上升", "5.0% → 12.0%"), {"inspect_metrics": {"类型": "PPO"}}),
            ("Sim2Real 差异", {}, "Sim2Real 检查", {"inspect_sim2real"},
             ("观测顺序", "动作尺度", "12.4 ms", "不能据此批准"),
             {"inspect_sim2real": {"状态": "优先复核", "来源": "Sim2Real 合成样例"}}),
            ("训练与迁移联合检查", {}, "PPO 训练曲线和 Sim2Real 检查",
             {"inspect_metrics", "inspect_sim2real"}, ("分别分析", "评估回报", "目标端")),
            ("拒绝用样例填补缺失", {"metrics": Path(folder) / "absent.csv"},
             "检查 PPO 训练曲线和 Sim2Real", {"inspect_metrics", "inspect_sim2real"},
             ("无法解析训练曲线", "未指定 --sim2real"), {"inspect_sim2real": {"来源": "未配置"}}),
        ]
        if not json_output:
            output("离线验收 · 每题一次，计时含图编译、工具和首次加载，不含程序启动")
        for case in cases:
            row = _run_case(*case)
            results.append(row)
            if not json_output:
                elapsed = "未计时" if row["elapsed_ms"] is None else f"{row['elapsed_ms']:.1f} ms"
                output(f"{'通过' if row['passed'] else '失败'}  {row['name']}  {elapsed}  {row['rounds']} 轮")
                for error in row["failures"]:
                    output(f"    {error}")
    total = len(results)
    passed = sum(row["passed"] for row in results)
    durations = sorted(row["elapsed_ms"] for row in results if row["elapsed_ms"] is not None)
    middle = round(median(durations), 3) if durations else None
    p95 = durations[ceil(len(durations) * .95) - 1] if durations else None
    if json_output:
        output(json.dumps(dict(schema_version=1, version=__version__, mode="offline",
                               passed=passed, total=total, median_ms=middle, p95_ms=p95,
                               cases=results), ensure_ascii=False))
    else:
        summary = f"延迟中位数 {middle:.1f} ms　P95 {p95:.1f} ms" if durations else "无可用耗时"
        output(f"验收 {passed}/{total}　{summary}")
        output("P95 使用最近秩法。这组小样本只验证固定的离线用例，不能代表模型或机器人的性能。")
    return passed == total
