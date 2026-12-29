# 第一课 · 从问题追到真实读数

Ubuntu 运行 `./robopilot-ubuntu.sh --plain`，Windows 打开 [RoboPilot.cmd](../RoboPilot.cmd)，逐行输入下列命令。查询仅在当前主机运行，无需密钥或外部设备。

```text
/sources
/check 检查磁盘剩余空间
/trace
/evidence
```

先看数据源，再看报告和实际调用的工具。Windows 会读取固定盘容量，Linux 会读取根文件系统与已挂载本地分区的容量、使用率和可用的 inode 统计。把报告中的总量和剩余空间与系统显示进行对照，注意单位是 GiB。工具没有遍历文件夹，无法据此定位占用最多的目录。

## 1. 先定位谁在做决策

从 [session.py](../robopilot/session.py) 的 `Session._ask` 开始看。变量 `decide` 保存了一个可以调用的 Python 函数。学过深度学习的话，可以把它类比成评估代码里的预测函数。输入输出格式保持一致，就能替换里面的实现。

- 输入 `/check`，或者使用离线入口，交给 [offline.respond](../robopilot/offline.py)。规则根据问题和已有工具结果选择下一步。
- 在线选择模型后发送普通提问，交给 [Meter.send](../robopilot/meter.py)。程序先检查预算，再由 [Client.send](../robopilot/providers.py) 请求服务商。模型可能直接回答，也可能提出工具调用。

本课复现的是第一条路径。两种路径都进入同一张流程图，在线模型的工具选择和轮数可能不同。

## 2. 看懂一次工具调用

打开 [graph.py](../robopilot/graph.py) 的 `run_turn`。本地决策直接调用四个步骤，在线决策由 `build_graph` 提供可复用的 LangGraph 执行图。每次提问重新创建 `State`。重点看 `pending` 里待执行的调用，以及 `evidence` 里实际取得的结果。

磁盘查询通常先选择 `get_disk_info`，拿到结果后再决定是否结束。用 `/trace` 区分决策轮数和工具调用次数。一轮决策可以选多个工具，也可以直接给出结论。离线决策不消耗模型额度。

## 3. 看懂 Function Calling

以查询磁盘容量为例。决策函数返回的调用请求在程序里类似下面的 JSON。调用编号用于把请求和回执配对。

```json
{"id":"call_1","type":"function","function":{"name":"get_disk_info","arguments":"{}"}}
```

[tools.py](../robopilot/tools.py) 的 `registry` 把工具名映射到真正的 Python 函数。这里的 `get_disk_info` 对应 [pc_tools.py](../robopilot/pc_tools.py) 中的同名函数。`validate` 先核对整批工具名、参数和调用编号。即使只混入了一个未注册的工具，整批也会停下来。

校验通过后，`execute` 才在本地运行工具。结果以 `role="tool"` 加回消息列表，下一轮就能看到刚查到的数据。如果同一道题再次请求同名同参数工具，就复用已取得的证据。新问题有独立的工具结果，必要时重新采集。

## 4. 缺少证据时会怎样

在没有指定机器人数据源的电脑上，发送 `/check 检查电机`。程序应说明检测不到反馈。仅凭电脑上存在串口，无法判断是否有对应的驱动和电机。缺少数据时也不能推断“电机掉线”或“电机正常”。需要读取真实数据时，请按[遥测接入说明](TELEMETRY.md)选择驱动导出的文件或已授权的 ROS 2 网络。

## 5. 把观察变成测试

完整源码仓库中的[验收代码](../tests/evaluation.py) 使用独立测试数据检查工具选择、调用次数、回答要点和缺失数据处理。下面的命令只用于回归测试，不能判断当前主机与机器人状态。运行镜像不包含测试代码。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m robopilot --eval --json
```

继续学习时，建议依次读[模型连接](DEPLOY.md)、[预算与计量](USAGE.md)、[检索与技能](KNOWLEDGE.md)、[训练对照实验](LOCOMOTION.md)和[硬件数据来源](TELEMETRY.md)。每学一个模块，先换一组输入或模拟一次失败，再对照证据看程序是否作出了符合预期的判断。
