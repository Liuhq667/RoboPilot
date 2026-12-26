# 只读 MCP 工具扩展

RoboPilot 可以按本机用户的配置启动独立的 Python 服务，读取预先约定的状态字段。默认不启动任何外部工具，输入 `/mcp` 可核对当前配置。

## 1. 配置自己已审阅的只读工具

将下列内容按实际情况修改，保存到本机私有目录中的 `mcp.json`。配置只定义协议和允许的字段，不含设备数据。需要已有的服务脚本按所约定的协议回应请求。

```json
{
  "servers": {
    "device": {
      "script": "device_reader.py",
      "tools": {
        "health": {
          "description": "读取设备健康状态",
          "fields": {
            "状态": ["在线", "离线", "未知"],
            "电量百分比": "number"
          }
        }
      }
    }
  }
}
```

使用自己审阅过的配置路径启动。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m robopilot --mcp ".\.robopilot\mcp.json" --stateless --plain
```

输入 `/mcp` 确认出现配置中的名称。列出配置不会启动服务。确认脚本可以在本机运行后，再输入 `/mcp mcp_device_health` 调用。若脚本、工具声明或返回字段无效，程序应阻止接入或直接报告无法获取数据。

在线交互时可用 `--live --provider menu` 替换 `--stateless --plain`。普通在线问答可能向所选服务商发送工具名称、本机配置的描述和筛选后的读数，也可能计费。只想查看本地结果时使用上述离线命令。

## 2. 理解一条工具调用

1. [桥接代码](../robopilot/mcp_bridge.py)检查配置字段和脚本，把服务名 `device` 与工具名 `health` 组合成 `mcp_device_health`。
2. 执行时，客户端复核脚本内容是否改变，再以独立进程运行。按 [MCP 标准输入输出传输规范](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)交换逐行 UTF-8 JSON-RPC 消息。子进程接收协议消息和空参数，不接收原始聊天内容。
3. 客户端发送 `initialize`，协商版本与工具能力，再发送 `notifications/initialized`。支持 2025-11-25 与 2025-06-18 两个版本。具体交互见 [MCP 生命周期规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)。
4. 客户端通过 `tools/list` 检查目标工具名称、只读标记和零参数声明。只有检查通过才发送 `tools/call`。每次调用使用新进程，完成后关闭输入流并回收进程。
5. 结果只保留用户预先配置的字段。远端服务声明的介绍、附加指令和自由文本均不会拼入系统提示。字段变动、服务报错或协议不符合预期时，诊断结果会标记为未知。

## 3. 接入自己审阅过的服务

请按以下约定检查配置。配置和脚本均需可信。配置路径变动时，要重新核对相对路径。

| 配置项 | 约束 |
| --- | --- |
| `servers` | 最多 8 个服务，所有服务合计最多 16 个工具 |
| 服务名、工具名 | 小写英文字母开头，可含小写字母、数字和下划线，最长 24 字符。拼出的工具名必须唯一 |
| `script` | 本机已有的 Python 脚本，使用绝对路径或相对 JSON 所在目录的路径，大小不超过 1 MiB |
| `description` | 由本机用户编写，最多 120 个可显示字符。不要写路径、密钥和个人信息 |
| `fields` | 1 至 16 个必填输出字段，每个值为 `number`、`boolean` 或有限字符串列表。保留字“来源”和“错误”不可自定义 |

服务须支持标准输入输出。工具需要声明 `annotations.readOnlyHint=true`，不能标记为破坏性，也不能要求或声明输入字段。结果应通过 `structuredContent` 提供 JSON 对象。若只有文本结果，允许一个包含完整 JSON 对象的文本块。数值必须有限，布尔值须为 JSON 布尔类型，枚举值必须匹配。详见 [MCP 工具规范](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)。

客户端限制单条消息和配置各为 32 KiB，工具目录最多读取 4 页。协商、查询目录和读取结果共用 5 秒窗口，进程清理另计。服务端日志不会透传到对话。暂不支持远程 HTTP、任意命令行、服务方发起的模型请求和有参数工具。

## 4. 权限边界

**子进程拥有当前系统用户的权限。** Python 隔离模式和工具声明都无法替代操作系统沙箱。客户端不经过 Shell，不传递主程序的模型密钥环境变量，只允许系统目录相关的环境变量。脚本自身仍可能访问当前用户有权读取的文件或网络，也可以产生副作用。只运行你主动选择并审阅过的脚本及其依赖，避免使用他人提供的未审阅配置。只读标记只是接入检查的一部分，详见 [MCP 工具注解](https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations)。

修改脚本后请重新检查并重启程序。更换连接时，外部工具仍属于本次进程，请先核对目标服务是否适合接收这些读数。去掉启动参数 `--mcp` 可完全关闭这项扩展。

回归测试可运行 `python -m unittest -q tests.test_mcp_bridge`，覆盖模拟站点、隔离环境、错误帧、字段筛选和超时回收。
