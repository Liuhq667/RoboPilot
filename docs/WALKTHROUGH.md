# 第一课 · 一句“机器人诊断”如何变成一份报告

先打开 [RoboPilot.cmd](../RoboPilot.cmd)，依次输入以下三行。每行单独按回车。离线示例不需要密钥，也不需要连接机器人。

```text
/check 机器人诊断
/trace
/evidence
```

第一行得到结论，第二行看程序做了什么，第三行看每一步拿到了什么数据。把这三样分开，才能找出一次错误诊断究竟出在模型、工具还是原始数据上。

## 1. 先定位谁在做决策

从 [session.py](../robopilot/session.py) 的 `Session._ask` 开始看。变量 `decide` 保存了一个可以调用的 Python 函数。学过深度学习的话，可以把它类比成评估代码里的预测函数。输入输出格式保持一致，就能替换里面的实现。

- 输入 `/check`，或者使用离线入口，交给 [offline.respond](../robopilot/offline.py)。规则根据问题和已有工具结果选择下一步。
- 在线选择模型后发送普通提问，交给 [Meter.send](../robopilot/meter.py)。程序先检查预算，再由 [Client.send](../robopilot/providers.py) 请求服务商。模型可能直接回答，也可能提出工具调用。

本课复现的是第一条路径。两种路径都进入同一张流程图，在线模型的工具选择和轮数可能不同。

## 2. 看懂四轮决策

打开 [graph.py](../robopilot/graph.py) 的 `build_graph`。LangGraph 在这里负责决定接下来运行哪段代码，`State` 是这些代码共享的本题数据。重点看 `pending` 存的待执行调用，以及 `evidence` 存的已执行结果。

| 离线轮次 | 决策结果 | 该轮结束后有什么新信息 |
| --- | --- | --- |
| 1 | `get_skill` 和 `read_robot_status` | 排查步骤、关节应答和末端配置 |
| 2 | `diagnose_robot` | 有两台电机未应答，末端配置也与预期不符 |
| 3 | `search_knowledge` | 与异常匹配的文档段落和出处 |
| 4 | 返回文字，进入 `finish` | 报告与参考来源 |

第一轮同时选了两个工具，第四轮没有选择工具。把四轮合起来，程序做了四次决策、调用了四个工具，云端请求数为零。切换到在线模型时，决策轮数和工具调用次数也要分别统计。

## 3. 看懂 Function Calling

以读取状态为例。决策函数返回的调用请求在程序里类似下面的 JSON。调用编号用于把请求和回执配对。

```json
{"id":"call_1","type":"function","function":{"name":"read_robot_status","arguments":"{}"}}
```

[tools.py](../robopilot/tools.py) 的 `registry` 把工具名映射到真正的 Python 函数。这里的 `read_robot_status` 对应 [Robot.read](../robopilot/robot.py)。`validate` 先核对整批工具名、参数和调用编号。即使只混入了一个未注册的工具，整批也会停下来。

校验通过后，`execute` 才在本地运行工具。结果以 `role="tool"` 加回消息列表，下一轮就能看到刚查到的数据。如果同一道题再次请求同名同参数工具，就复用已取得的证据。新问题会创建新的机器人对象，重新读取快照。

## 4. 改变证据，检查结论

```text
/sample healthy
/check 机器人诊断
/trace
/evidence
/sample demo
```

故障样例的应答数为 8/10，左臂 3、4 号未应答。正常样例的应答数为 10/10，规则不再请求知识库补查。未应答只说明这次没有收到回复，还需要检查设备供电、通信和编号映射。最后一行恢复故障样例。

## 5. 把观察变成测试

[验收代码](../robopilot/evaluation.py) 对上述两组输入核对工具名、调用次数、回答要点和诊断状态。它还检查缺失数据能否得到“证据不足”。在项目根目录运行下面的命令，可以读到每一题的机器可读结果。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m robopilot --eval --json
```

继续学习时，建议依次读[模型连接](DEPLOY.md)、[预算与计量](USAGE.md)、[检索与技能](KNOWLEDGE.md)、[训练对照实验](LOCOMOTION.md)和[硬件数据来源](TELEMETRY.md)。每学一个模块，先换一组输入或模拟一次失败，再对照证据看程序是否作出了符合预期的判断。
