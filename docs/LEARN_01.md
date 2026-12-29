## 第 1 章　大语言模型 API 调用原理

**先追踪一句话的去向。** 假设已经选好在线模型，输入“只检查内存”。模型在远端运行，不能直接读取这台电脑的内存。RoboPilot 通过 API 约定的数据格式，把问题和可用工具描述发给模型，再根据返回内容决定是否在本机采集。前五章都围绕这句话展开。练习在 Ubuntu 的 RoboPilot 源码根目录执行，无需真实密钥。

### 从输入框走到网络

1. [Session._ask](../robopilot/session.py) 选择本轮的决策函数。普通在线请求经过 [Meter.send](../robopilot/meter.py) 检查预算并预留额度。加上 `/check` 就由本地规则决策。
2. [Client.send](../robopilot/providers.py) 根据服务商和模型选择协议。走 Responses 分支时，[build_body](../robopilot/openai_responses.py) 将内部消息转换为 `input`，把输出上限写入 `max_output_tokens`。
3. [post_json](../robopilot/transport.py) 检查请求正文，将凭据放入授权请求头，通过 HTTPS 发送 JSON。收到数据后，`unpack` 区分工具请求与最终文本。接口适配集中在这一层，增加新协议时可以复用决策流程，代价是每个协议都要维护转换测试。

### 动手验证

```bash
.venv/bin/python -B -m unittest tests.test_providers.ProtocolTests.test_gpt6_responses_preserve_phase_encrypted_item_and_call_id
```

[这项测试](../tests/test_providers.py) 替换了网络连接。预期显示 `OK`。打开测试找 `function_call_output`，观察第二次请求怎样带回第一次调用的结果。

**面试问答**　请求超时后为什么不自动重发？服务端可能已处理请求，客户端却没收到响应。重发可能重复计费。可以增加请求阶段和耗时记录，排查时避免记录请求正文和授权头。

## 第 2 章　消息结构与上下文和 Token

**为什么第二次请求还要带上原问题？** 单独一条内存读数缺少用途。模型需要同时看到用户要查什么、以前请求了哪个工具、数据由哪个工具返回。这些共同决定当前回复的信息就是上下文。

[run_turn](../robopilot/graph.py) 先组装消息。假设模型请求一次内存检查，第二轮决策时，内部消息按以下顺序排列。不同接口发送前还会转换格式。

| 角色 | 本题的作用 |
| --- | --- |
| `system` | 规定只读边界、证据要求和回答方式 |
| `user` | 提出“只检查内存” |
| `assistant` | 请求调用 `get_memory_info`，带调用编号 |
| `tool` | 按同一编号交回读数，供下一轮总结 |

Token 是模型切分文本后的处理单位。输入包括问题、历史、工具描述和回执等，输出包括模型生成的内容。长回执在后续轮次可能再次作为输入，费用不能只按提问字数估算。[Meter.send](../robopilot/meter.py) 用请求字节数等信息保守预留，收到用量回执后再结算。

### 动手验证

```bash
.venv/bin/python -B - <<'PY'
from robopilot.session import _recent
turns = [(str(i), "答") for i in range(8)]
print([m["content"] for m in _recent(turns) if m["role"] == "user"])
PY
```

预期输出 `['2', '3', '4', '5', '6', '7']`。[这里](../robopilot/session.py) 从最新问答向前取，最多六对，累计超过一万两千字符就停止。限制上下文能减少开销，也可能丢掉早期条件。

**面试问答**　字符上限能保证请求不超出模型窗口吗？不能。切分方式随模型变化，且工具定义等还会占用空间。可以按目标模型估算总量，优先保留当前任务约束和关键回执。

## 第 3 章　Function Calling 工具调用

**谁真正读取了内存？** 模型可以提出调用请求，执行权留在本机。Function Calling 让程序按固定字段接收工具名和参数，省去从自然语言里猜测操作的步骤。

在 [registry](../robopilot/tools.py) 找到 `PC_TOOLS`。它把本地函数包装成 `Tool`，其中 `schema` 描述名称、用途和允许的参数。内存工具无需参数。下面是教学用的内部调用格式，编号仅用于演示。

```json
{
  "id": "demo",
  "type": "function",
  "function": {"name": "get_memory_info", "arguments": "{}"}
}
```

注意 `arguments` 是字符串，解析后才得到空字典。[validate](../robopilot/tools.py) 先检查整个批次，逐项核对工具是否已登记、调用编号是否重复、参数是否完全符合声明。任何一项不合格，整批都不执行。这样避免了执行一半才发现越权的问题，代价是同批的合法操作也要重新提出。

通过校验后，[execute](../robopilot/graph.py) 才借助 `run` 调用 [get_memory_info](../robopilot/pc_tools.py)。Ubuntu 分支将读取工作交给 [memory](../robopilot/linux_resources.py)。读数经过检查后，程序用 `tool_call_id` 关联原请求。

举个例子，模型同一轮要查内存和磁盘，程序可以分别返回两份数据。即使两份结果都包含“可用空间”这样的描述，调用编号也能标明它们各自回答了哪个请求，避免按文字猜测来源。

### 动手验证

```bash
.venv/bin/python -B -m unittest tests.test_graph.GraphTests.test_reject_whole_batch_before_any_execution
```

预期显示 `OK`。在[模拟测试](../tests/test_graph.py)里找最后的 `assert_not_called()`，理解它怎样证明出错前没有副作用。

**面试问答**　给内存工具多传一个文件路径会怎样？参数集合不匹配，调用被拒绝。新增工具时可以为它补充缺参、多参和重复字段三组反例。

## 第 4 章　Agent 与普通聊天程序的区别

**“内存还够用吗”和“什么是内存”需要同样的证据吗？** 概念题可以根据已有知识解释。要判断本机情况，就要采集读数，指出范围，再结合任务需要给出结论。Agent 在对话中增加了选择动作、观察结果和调整下一步的能力。

在 [Session._ask](../robopilot/session.py) 找到 `decide`。在线时模型可以选择工具，使用 `/check` 时由 [offline.respond](../robopilot/offline.py) 根据问题和已有回执选择下一步。两条路径都能使用同一批只读工具。本地规则容易复现，对新表达的适应能力有限。在线决策更灵活，普通在线提问的相关上下文和工具结果可能发送给服务商并产生费用。

### 动手验证

在已打开的聊天框依次输入以下四行。各命令只在本机处理，不需要把结果粘贴到普通在线问题中。

```text
/plan 只检查内存
/check 只检查内存
/trace
/evidence
```

第一行预览候选工具，第二行触发实际采集。第三行应看到选择和执行 `get_memory_info`，第四行可核对来源、采集时间与可用内存。若系统无法提供某个字段，就保留未知状态。可用内存会变化，复现实验时请比较执行步骤。

**面试问答**　为什么查完内存还不能保证能启动训练？[采集函数](../robopilot/linux_resources.py) 给出主机内存与可见的资源组限制，训练峰值和显存需求仍未知。后续可把任务需求与可用资源逐项比较，缺少条件时明确指出需要补充哪项证据。

## 第 5 章　LangGraph 状态图和执行循环

**上章只有一次内存读取，为什么会看到两轮决策？** 第一轮决定要查什么，第二轮拿到结果后决定是否结束。在线请求首次使用时，LangGraph 编译执行图。此后复用节点之间的连接，每次提问都有独立的消息、工具和证据。用 `/check` 时，`run_turn` 直接循环调用同一组节点，无需加载在线执行引擎。

打开 [build_graph](../robopilot/graph.py)，先从函数末尾的 `add_edge` 和 `add_conditional_edges` 看连接关系，再回头看节点。跟着内存问题走一遍。

```text
开始 → plan → execute → reflect → plan → finish → 结束
```

1. `plan` 请求决策，把通过校验的调用写入 `pending`。如果已得到最终回答，就直接转到 `finish`。
2. `execute` 用工具名和规范化参数作为键，将读数放入 `evidence`，再把工具回执追加到 `messages`。
3. `reflect` 调用 [review](../robopilot/planning.py) 更新检查清单。下一轮 `plan` 结合新证据继续判断。`finish` 为回答附上可用的来源和采集时间。

把执行和决策分开后，可以只替换决策函数来测试异常路径。调试时若有计划却没有采集记录，先看 `pending` 是否为空，再看是否提前达到轮次上限。设置了轮次上限时，最后一轮只允许总结。

### 动手验证

```bash
.venv/bin/python -B -m unittest tests.test_graph.GraphTests.test_repeated_arguments_share_readings_and_force_finish
```

预期显示 `OK`。[模拟模型](../tests/test_graph.py) 连续请求相同工具。请核对 `assert_called_once()` 和 `tool_choice`。同题相同参数复用已有读数，整批都没有新证据时，下一轮只允许总结。

**面试问答**　如何区分决策、请求与采集次数？`rounds` 记录决策轮数，`calls` 统计通过校验的工具请求数，`len(evidence)` 统计独立调用数。复用降低了耗时，也可能错过快速变化。需要复测时可另起一题，后续还可给时效敏感的工具设置读数有效期。
