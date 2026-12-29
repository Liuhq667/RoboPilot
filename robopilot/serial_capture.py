import argparse
from contextlib import closing
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import sys
from threading import Thread

from .privacy import local_folder, unique_keys
from .telemetry import _checked


MAX_FRAME = 8192
TIMEOUT = 3.0
RESET = "打开串口可能因 DTR/RTS 电平变化使控制器复位，请先确认设备处于可安全复位的状态。"


class CaptureError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CaptureError("参数有误，请用 --help 核对参数。")


def _port_name(name):
    if sys.platform == "win32" and re.fullmatch(r"COM[1-9][0-9]{0,2}", name):
        return name
    if sys.platform.startswith("linux") and re.fullmatch(r"/dev/tty(?:ACM|USB)[0-9]{1,3}", name):
        return name
    raise CaptureError("请明确指定本机 USB 串口，如 Windows COM7 或 Linux /dev/ttyUSB0。")


def _serial_line(name, baud):
    port = _port_name(name)
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        raise CaptureError("串口采集需可选依赖 pyserial。离线管线可直接用 --stdin。") from None
    if not any(p.device == port and p.vid is not None and p.pid is not None
               for p in list_ports.comports()):
        raise CaptureError("未在 USB 枚举中确认该端口，未打开设备。")
    if sys.platform.startswith("linux") and (Path(port).is_symlink() or not Path(port).is_char_device()):
        raise CaptureError("设备节点无效，未打开设备。")
    print(RESET, file=sys.stderr, flush=True)
    with closing(serial.Serial(port=None, baudrate=baud, timeout=TIMEOUT, xonxoff=False,
                               rtscts=False, dsrdtr=False)) as channel:
        channel.dtr = False
        channel.rts = False
        channel.port = port
        channel.open()
        return channel.read_until(expected=b"\n", size=MAX_FRAME + 1)


def _stdin_line():
    if sys.stdin.isatty():
        raise CaptureError("--stdin 需要管线或文件重定向。")
    fd = sys.stdin.fileno()
    inbox = Queue(maxsize=1)

    def read_pipe():
        buf = bytearray()
        try:
            while len(buf) <= MAX_FRAME:
                chunk = os.read(fd, min(4096, MAX_FRAME + 1 - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
                if b"\n" in chunk:
                    break
            first, sep, _ = bytes(buf).partition(b"\n")
            inbox.put(first + sep)
        except OSError:
            inbox.put(b"")

    Thread(target=read_pipe, daemon=True).start()
    try:
        return inbox.get(timeout=TIMEOUT)
    except Empty:
        raise CaptureError("等待管线数据超时。") from None


def _snapshot(frame):
    if not frame.endswith(b"\n") or len(frame) > MAX_FRAME:
        raise CaptureError("未收到完整的一行，可能超时、缺少换行或超过 8 KiB。")
    try:
        data = _checked(json.loads(frame.decode("utf-8-sig"), object_pairs_hook=unique_keys))
        if not data.get("driver") and not data.get("imu"):
            raise ValueError
        return (json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n").encode("ascii")
    except (TypeError, ValueError, RecursionError):
        raise CaptureError("帧校验失败。请核对遥测协议、数值和字段。") from None


def _destination(name):
    path = Path(name)
    reserved = getattr(os.path, "isreserved", None)
    if (path.suffix.lower() != ".json" or str(path).startswith(("\\\\", "//"))
            or ":" in path.name or (reserved and reserved(path))
            or not path.parent.is_dir() or path.is_symlink()):
        raise CaptureError("输出应为本地已有目录中的新 .json 文件。")
    if path.exists():
        raise FileExistsError
    return path


def main(args=None):
    parser = Parser(prog="python -m robopilot.serial_capture", allow_abbrev=False,
                    description="等待一条机器人遥测快照，仅接收，不发送串口数据。", epilog=RESET)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--stdin", action="store_true", help="从管线接收，不访问串口")
    source.add_argument("--port", help="已确认的本机 USB 串口，如 COM7 或 /dev/ttyUSB0")
    parser.add_argument("--baud", choices=(9600, 57600, 115200, 230400, 460800, 921600),
                        type=int, default=115200, help="串口波特率，默认 115200")
    parser.add_argument("--output", "--out", required=True, help="新建 .json 快照文件，拒绝覆盖")
    try:
        opts = parser.parse_args(args)
        path = _destination(opts.output)
        with local_folder(path.absolute().parent) as parent:
            frame = _stdin_line() if opts.stdin else _serial_line(opts.port, opts.baud)
            payload = _snapshot(frame)
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
            if os.name == "nt":
                with local_folder(parent) as folder:
                    fd = os.open(folder / path.name, flags, 0o600)
            else:
                fd = os.open(path.name, flags, 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
        print("已新建一份本地快照。内容通过格式校验，未验证设备身份。")
        return 0
    except CaptureError as error:
        print(error, file=sys.stderr)
    except FileExistsError:
        print("目标已存在，未覆盖。请指定新文件名。", file=sys.stderr)
    except KeyboardInterrupt:
        print("采集已取消。", file=sys.stderr)
    except Exception:
        print("采集或保存失败，请检查端口、权限和文件状态。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
