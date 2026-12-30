import argparse
import sqlite3
import sys
from pathlib import Path

from .transport import ChatError
from .providers import PROVIDERS, manage_key, resolve
from .robot import SOURCES
from .integrations import BUILTINS


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ChatError("参数有误，运行 python -m robopilot --help 查看用法。请勿把密钥放进命令行。")


def parse(args=None):
    from .operations import Sources
    from .telemetry import TOPICS
    parser = Parser(prog="python -m robopilot", allow_abbrev=False,
                    description="RoboPilot · 只读本机诊断，按需接入真实数据源")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--eval", action="store_true", help="只运行离线评估")
    mode.add_argument("--key", choices=["set", "delete"], help="管理 Windows 专用凭据，密钥用隐藏输入")
    mode.add_argument("--live", action="store_true", help="启用云端模型，按用量计费")
    parser.add_argument("--json", action="store_true", help="与 --eval 配套，输出单行 JSON 验收报告")
    parser.add_argument("--provider", choices=[*PROVIDERS, "auto", "custom", "menu"],
                        help="menu 进入聊天并管理 API，auto 检查内置配置，custom 使用自定义服务")
    parser.add_argument("--base-url", help="自定义服务的 HTTPS Base URL，不能含密钥")
    parser.add_argument("--model", help="覆盖所选服务的默认模型名")
    settings = parser.add_argument_group("自定义设置（保存到本机，--stateless 时只在本次有效）")
    settings.add_argument("--rounds", help="每题模型请求次数，0 不限")
    settings.add_argument("--calls", help="每题工具次数，0 不限")
    settings.add_argument("--output-tokens", dest="output", help="每次最大输出 Token")
    settings.add_argument("--thinking", action=argparse.BooleanOptionalAction, help="开启或关闭当前模型深度思考")
    settings.add_argument("--budget", help="本机当前连接的每月预算，0 不设限")
    settings.add_argument("--price", nargs=2, metavar=("INPUT", "OUTPUT"), help="每百万输入、输出 Token 的价格")
    parser.add_argument("--robot", choices=list(SOURCES), help="关节数据源，默认不接入")
    parser.add_argument("--snapshot", help="--robot file 的本地机器人 JSON 快照")
    parser.add_argument("--training", help="仅本地分析训练摘要 JSON")
    parser.add_argument("--project", help="本地 Python 项目目录，/project 自动追踪源码和依赖")
    for adapter in BUILTINS:
        parser.add_argument("--" + adapter.key, help=adapter.cli_help)
    parser.add_argument("--metrics", help="仅本地分析 YOLO 或强化学习 CSV")
    parser.add_argument("--sim2real", help="仅本地分析仿真和实机对照 JSON")
    parser.add_argument("--mcp", help="显式启用可信的本地 MCP 工具配置 JSON")
    parser.add_argument("--logs", choices=("off", "host", "file"), help="系统日志来源")
    parser.add_argument("--log-file", help="本地日志文件，不将文件路径发给模型")
    parser.add_argument("--service", help="仅 Linux，限定 systemd 服务")
    parser.add_argument("--telemetry", choices=("off", "host", "file", "ros2"),
                        help="串口、电机和传感器观测来源")
    parser.add_argument("--telemetry-file", help="遥测快照 JSON")
    parser.add_argument("--topic", choices=TOPICS, help="频率检查的话题")
    parser.add_argument("--can", action="store_true", help="允许在调用 get_can_status 时被动监听 Linux can0")
    parser.add_argument("--ask", help="单次提问并退出，命令会留在终端历史中")
    parser.add_argument("--plain", action="store_true", help="普通文本交互")
    parser.add_argument("--save-history", action="store_true", help="在 SQLite 中保存问答")
    parser.add_argument("--stateless", action="store_true", help="只在内存中保存数据")
    opts = parser.parse_args(args)
    roots = [getattr(opts, adapter.key) for adapter in BUILTINS]
    if opts.json and not opts.eval:
        raise ChatError("--json 仅用于 --eval 离线验收。")
    if opts.eval and (opts.can or opts.save_history or any(value is not None for value in (
            opts.ask, opts.robot, opts.snapshot, opts.training, opts.logs, opts.log_file, opts.service,
            opts.telemetry, opts.telemetry_file, opts.topic, opts.provider, opts.model, opts.base_url,
            opts.metrics, opts.sim2real, opts.mcp, *roots, opts.project))):
        raise ChatError("--eval 只运行内置样例。检查自己的数据请指定数据源并使用 --stateless --ask。")
    opts.topic = opts.topic or "/imu/data"
    if any(v is not None and not v.strip() for v in (opts.training, opts.metrics, opts.sim2real, opts.mcp, *roots, opts.project)):
        raise ChatError("数据文件和 MCP 配置路径不能为空。")
    if opts.mcp and opts.key:
        raise ChatError("管理凭据时请不要启用 MCP。")
    opts.provider = opts.provider or "deepseek"
    opts.changes = {k: getattr(opts, k) for k in ("rounds", "calls", "output", "thinking", "budget")
                    if getattr(opts, k) is not None}
    if opts.price:
        opts.changes.update(price_in=opts.price[0], price_out=opts.price[1])
    if opts.changes and (opts.key or opts.eval):
        raise ChatError("自定义设置不能与凭据管理或离线评测同时使用。")
    if not opts.live and (opts.thinking is not None or opts.budget is not None or opts.price):
        raise ChatError("思考、价格和预算选项需要先用 --live 选择一个 API。")
    test_root = Path(__file__).resolve().parents[1] / "tests"
    for path in (opts.snapshot, opts.training, opts.log_file, opts.telemetry_file, opts.metrics,
                 opts.sim2real, opts.mcp, *roots, opts.project):
        if not path:
            continue
        try:
            if str(path).startswith(("//", chr(92) * 2)) or Path(path).resolve().is_relative_to(test_root):
                raise ChatError("请指定本机真实数据文件。测试目录只供单元测试和 --eval 使用。")
        except (OSError, ValueError, RuntimeError):
            raise ChatError("无法确认本地数据文件的位置。") from None
    isolated = any((opts.robot, opts.snapshot, opts.training, opts.logs, opts.log_file, opts.service,
                    opts.telemetry, opts.telemetry_file, opts.can, opts.metrics, opts.sim2real, opts.mcp))
    fallback = "off" if isolated else "host"
    opts.robot = opts.robot or ("file" if opts.snapshot else "off")
    logs = opts.logs or ("file" if opts.log_file else "host" if opts.service else fallback)
    telemetry = opts.telemetry or ("file" if opts.telemetry_file else
                                    "ros2" if opts.robot == "ros2" else fallback)
    if opts.service is not None and logs != "host":
        raise ChatError("--service 仅用于 --logs host。")
    if opts.service and sys.platform != "linux":
        raise ChatError("--service 仅支持 Linux systemd。Windows 默认读取 System 系统事件。")
    try:
        opts.sources = Sources(logs=logs, log_file=opts.log_file, service=opts.service,
                               telemetry=telemetry, telemetry_file=opts.telemetry_file,
                               topic=opts.topic, can=opts.can)
    except ValueError as error:
        raise ChatError(str(error)) from None
    if (opts.robot == "file") != bool(opts.snapshot):
        raise ChatError("--robot file 与 --snapshot 需配套使用。")
    if opts.key and (opts.ask or opts.model or opts.plain or opts.eval or opts.provider not in PROVIDERS):
        raise ChatError("管理凭据时请单独使用 --key 与具体的 --provider。")
    if opts.provider == "custom":
        if not (opts.live and opts.base_url and opts.model):
            raise ChatError("自定义接口需同时指定 --live --provider custom --base-url 和 --model。")
    elif opts.base_url is not None:
        raise ChatError("--base-url 仅可用于 --provider custom。")
    if opts.provider == "menu" and (not opts.live or opts.model or opts.ask is not None or opts.plain):
        raise ChatError("请使用 --live --provider menu 打开交互选择页。")
    if not opts.live and opts.model:
        raise ChatError("--model 仅在 --live 时有效。")
    return opts


def main(args=None):
    opts = parse(args)
    if opts.key:
        print(manage_key(opts.provider, opts.key))
        return 0
    if opts.eval:
        evaluator = Path(__file__).resolve().parents[1] / "tests" / "evaluation.py"
        if not evaluator.is_file():
            raise ChatError("当前部署未包含测试集，请在完整源码目录中运行 --eval。")
        from tests.evaluation import evaluate
        return 0 if evaluate(json_output=opts.json) else 1

    from .profiles import ProfileStore
    store = ProfileStore()
    client = None
    if opts.live and opts.provider != "menu":
        print("在线按量计费。问题、近期对话、偏好、匹配的记忆与工具结果会发给所选服务。")
        print("只在隐藏提示输入密钥。可用 /check 在本地诊断。")
        client = resolve(opts.provider, opts.model, base_url=opts.base_url)
        if client.provider == "tencent_plan" and (opts.ask is not None or not sys.stdin.isatty()):
            raise ChatError("个人版 Token Plan 仅适用于套餐许可的交互式 AI 工具。自动化任务请使用标准 API。")
        print(f"已选择 {client.label} / {client.model}　凭据来源 · {client.origin}，尚未发送聊天请求。")
    if opts.live and opts.stateless:
        print("当前为 --stateless，未读取之前的月预算和用量。")
    chat(opts, client, store)
    return 0


def chat(opts, client, store):
    from .memory import DEFAULT_DB
    from .session import Session
    roots = {a.root_attr: getattr(opts, a.key) or a.local_root() for a in BUILTINS}
    session = Session(client, source=opts.robot, path=opts.snapshot, training=opts.training,
                      metrics=opts.metrics, sim2real=opts.sim2real, mcp=opts.mcp,
                      sources=opts.sources, project_root=opts.project, adapters=BUILTINS, **roots,
                      db=":memory:" if opts.stateless else DEFAULT_DB, save_history=opts.save_history, store=store)
    try:
        if opts.changes and opts.provider != "menu":
            session.configure(**opts.changes)
            opts.changes = {}
        if client:
            print(session.meter.summary())
            if getattr(client, "catalog_notice", ""):
                print(client.catalog_notice)
        if opts.ask is not None:
            try:
                print(session.ask(opts.ask, print))
            except ChatError:
                if client and session.meter.turn.count:
                    print(session.usage_line())
                raise
        elif opts.plain:
            print(f"RoboPilot · {session.model} · {session.source_label}　/sources 查看来源　/help 帮助　/exit 退出")
            while True:
                line = input("你 > ").strip()
                if line == "/exit":
                    break
                if line:
                    try:
                        print(session.ask(line, print))
                    except ChatError as error:
                        print(error)
                        if client and not line.startswith("/") and session.meter.turn.count:
                            print(session.usage_line())
        else:
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                raise ChatError("Textual 需要交互终端。也可以用 --ask 机器人诊断。")
            from .ui import PilotApp
            return PilotApp(session, chat_first=opts.provider == "menu", changes=opts.changes).run()
    finally:
        session.close()
    return 0


def entry():
    try:
        return main()
    except (EOFError, KeyboardInterrupt):
        return 0
    except ChatError as error:
        print(error, file=sys.stderr)
    except (sqlite3.Error, OSError):
        print("存储或终端不可用，可尝试 --stateless --plain。", file=sys.stderr)
    except ImportError:
        print("缺少运行依赖，请按 docs/DEPLOY.md 安装。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(entry())
