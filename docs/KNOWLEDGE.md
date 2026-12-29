# RoboPilot · 知识库与技能

问“训练 YOLO 时显存不足怎么办”，助手需要了解 `batch` 和显存的关系。问“这台电脑能跑吗”，还需要这台电脑的实测读数。RoboPilot 把知识、技能和工具分开管理。

| 内容 | 在哪里 | 能回答什么 |
| --- | --- | --- |
| 知识库 | [双足轮腿运动策略](../knowledge/locomotion.md)、[YOLO](../knowledge/yolo.md)、[机器人](../knowledge/robot.md) | 某个现象意味着什么，判断有哪些限制 |
| Skills | [策略训练与部署检查](../skills/locomotion.md)、[训练条件评估](../skills/yolo.md)、[机器人排查](../skills/robot.md) | 可以按哪些步骤调查，证据不齐时怎样报告 |
| 工具 | [训练摘要检查](../robopilot/training.py)、[电脑检测](../robopilot/pc_tools.py)、[机器人诊断](../robopilot/robot.py) | 本次实际读取到什么，数据来自哪里 |

## 不用密钥也能看到检索结果

在项目根目录打开 PowerShell，运行以下命令。它们只读取本地资料。

```powershell
.\.venv\Scripts\python.exe -X utf8 -c "from robopilot.knowledge import load_skills, get_skill; print(load_skills()); print(get_skill('robot'))"
.\.venv\Scripts\python.exe -X utf8 -c "from robopilot.knowledge import search; print(search('YOLO 显存不足怎么办'))"
.\.venv\Scripts\python.exe -X utf8 -c "from robopilot.knowledge import search; print(search('ROS2 关节离线'))"
.\.venv\Scripts\python.exe -X utf8 -c "from robopilot.knowledge import search; print(search('双足轮腿 强化学习 模仿学习 策略部署'))"
```

在内置资料中，第二条的首个来源应为 `knowledge/yolo.md#GPU 显存不足与 OOM`，第三条为 `knowledge/robot.md#关节离线与电机未应答`。把“显存”换成“内存”，可以看到首条变成了系统内存与数据加载的说明。显存和内存只差一个字，建议看每条命中的原文和出处再做判断。

## RAG 在哪一步发生

RAG 是检索增强生成。先根据问题查出相关原文，再把这些原文交给模型，让它结合实际情况作答。[knowledge.py](../robopilot/knowledge.py) 的 `search` 负责检索。对话时，模型可以发出 `search_knowledge` 工具请求，LangGraph 将来源和段落随工具结果交回模型，后续回答才是生成环节。[graph.py](../robopilot/graph.py) 最后会把本轮返回的资料来源列在答案下方，方便复核。列出的段落可能只有部分被回答实际采用。

1. 以 Markdown 的二级标题切成段落。“末端执行器配置不匹配”和“关节离线”即使写在同一篇文档中，仍然可以分别命中。
2. 用相邻两个汉字切词。例如“显存不足”会切出“显存”“存不”“不足”。英文按词处理，`YOLOv8s` 和 `YOLO` 会映射到同一项。
3. 用 TF-IDF 为词分配权重。同一个词在某一段频繁出现、在其他段较少出现时，通常能更好地代表这一段。标题额外计数一次。
4. 将段落和问题的向量缩放为单位长度。用 [FAISS 的内积索引](https://github.com/facebookresearch/faiss/wiki/MetricType-and-distances#how-can-i-index-vectors-for-cosine-similarity) 计算余弦相似度。问题中权重为零的维度对点积没有贡献，构造索引时可以省去。无法导入 FAISS 或 NumPy 时，Python 直接计算同一公式。
5. 只返回分数至少为 0.03 且不低于首条四分之一的段落，最多三条。这是小型示例库使用的筛选参数。分数衡量词项重合程度，不能用作故障概率。没有匹配结果时，保留未知。

每次检索都重新读取候选文档，核对文件名和内容摘要。内容不变时复用内存中的分词摘要、段落位置和权重，命中的原文仍从本次读取的文件中提取。更换文档、移除文件或覆盖同样长度的内容都会触发更新。技能目录以相同方式核对原文。

当前方案不下载向量模型，也不访问嵌入服务。检索结果依赖词面重合，遇到“手爪”和“末端执行器”这样的同义词时可能漏检。可在资料中补充现场常用的同义词，并用真实提问复查排序。

## 用真实训练记录核对检索结果

按[训练摘要说明](LOCOMOTION.md)指定本次实验的 `--training` 文件。训练摘要只在本机处理，不进入在线模型的工具清单。用 `/trace` 和 `/evidence` 核对工具结果与知识库建议的区别。

1. `get_skill("locomotion")` 提供排查流程，先确认记录来源和指标定义。
2. `inspect_training_run()` 从指定摘要读取首末窗口的回报、回合数和跌倒次数。缺失的数据应保留未知。
3. `search_knowledge("RL 奖励曲线与跌倒率")` 可检索如何核对地形难度、奖励分项和回合长度。这些资料不提供本次实验的测量值。
4. 观察到指标变化后，先固定地形、评估时长和跌倒判据，再用同一批独立场景复核两个检查点。助手不会启动训练或控制真机。

如果研究的是模仿学习，先核对示教数据再解读损失。假设把同一段导航轨迹的奇数帧用于训练、偶数帧用于验证，相邻帧的观测往往很相似。验证损失很低也难以说明策略能完成一段新轨迹。先按完整回合划分集合，再切时间窗口，可以避免这类重叠。不同回合来自同一段原始录制时，还要按录制批次分组。

核对部署接口时，维数只能用于发现数量差异。定位缺失通道还需读取两端的输入清单。判断时延能否满足策略周期，要核对测量是否包含传感器采集、预处理和通信。仅有推理 P99 无法推算总链路的超时比例。

## 如何扩展

在 `knowledge/` 新建 UTF-8 文件，例如 `camera.md`。一级标题描述主题，每个二级标题下面放一个能独立理解的段落。请确保标题在文件内唯一，便于按“文件名加标题”追溯。

```markdown
# 相机采集

## 帧率与延迟

帧率是单位时间内收到的帧数。单帧延迟需要知道采集时刻和接收时刻，还要确认这两个时间使用同一个时钟。
```

如需添加技能，在 `skills/` 新建 `camera.md`。文件名去掉扩展名后就是技能 ID。一级标题用一句话写明用途，后面每行写一个连续编号的步骤。

```markdown
# 检查相机采集记录

1. 询问采集和接收时间戳使用的时钟。
2. 依据已有记录分别计算帧率和延迟。证据不足时列出缺失字段。
```

`load_skills()` 列出简述，`get_skill("camera")` 读取步骤。Markdown 只提供参考文字。它不注册新函数，不执行脚本，也不能取得设备控制权限。若想自动读取相机，仍需单独实现并注册受限工具。

## 读取范围与隐私

- 检索和技能读取均从项目目录出发，每次重新扫描对应目录的第一层，按文件名顺序最多读取 32 个候选文件。文件名主体以小写英文字母开头，支持小写字母、数字、下划线和连字符，最长 32 个字符，扩展名为 `.md`。
- 每个文件最多 16 KiB。二级标题最多 64 个字符，单个段落最多 480 个字符，整个知识库最多参与检索 128 段。检索问题最多 512 个字符。技能标题最多 60 个字符，步骤为 1 至 8 条，每条最多 160 个字符。
- 超限或格式不合要求的内容会被跳过。程序检查常见密钥模式、异常控制字符和链接。自动过滤有漏检可能。只在这两个目录放允许发给模型的内容，避免放入私人日志、客户资料或凭据。
- 检索工具本身只在本机运行。在线模式下，可用技能的名称和简述随工具目录发送给模型。技能正文和知识段落会在相关工具被调用后作为结果回传。修改资料后，运行上面的独立检索命令核对输出。

## 核对来源与回归测试

内置资料中的软件行为可对照 [Ultralytics 训练设置](https://docs.ultralytics.com/modes/train/#train-settings) 和 [PyTorch CUDA 可用性检查](https://docs.pytorch.org/docs/stable/generated/torch.cuda.is_available.html)。机器人消息字段参考 ROS 2 的 [DiagnosticArray](https://github.com/ros2/common_interfaces/blob/rolling/diagnostic_msgs/msg/DiagnosticArray.msg) 与 [DiagnosticStatus](https://github.com/ros2/common_interfaces/blob/rolling/diagnostic_msgs/msg/DiagnosticStatus.msg)。总线监听的局限可对照 [Linux SocketCAN 文档](https://docs.kernel.org/networking/can.html#local-loopback-of-sent-frames)。`robopilot/snapshot`、关节清单和允许的末端型号属于本项目的接入约定。

双足轮腿案例的检查项可以沿着以下资料复核。

| 检查项 | 依据和适用范围 |
| --- | --- |
| 强化学习评估 | [Stable-Baselines3 评估建议](https://stable-baselines3.readthedocs.io/en/master/guide/rl_tips.html)讨论了独立测试环境、随机种子与重复实验。每回合跌倒率的分母需要由具体实验说明。 |
| 示教数据 | [LeRobotDataset v3 数据结构](https://huggingface.co/docs/lerobot/lerobot-dataset-v3#format-design)记录轨迹边界、时间戳及特征。[scikit-learn 的分组验证说明](https://scikit-learn.org/stable/modules/cross_validation.html#cross-validation-iterators-for-grouped-data)解释了为什么相关样本应按组划分。 |
| 闭环表现 | [Ross 等，AISTATS 2011](https://proceedings.mlr.press/v15/ross11a.html)分析了策略动作影响后续观测的问题。训练与验证损失都无法直接给出闭环成功率。 |
| 接口和延迟 | [Isaac Lab 跨仿真器策略迁移](https://isaac-sim.github.io/IsaacLab/v2.3.2/source/experimental-features/newton-physics-integration/sim-to-sim.html)说明关节顺序差异。[ROS 2 实时系统说明](https://design.ros2.org/articles/realtime_background.html)讨论截止时间与延迟。更新频率和时延要求由具体平台决定。 |
| 仿真与真机差异 | [Chamorro 等的轮腿越障研究](https://arxiv.org/html/2402.06143v1)第 III-C 和 IV-B、IV-C 节说明轮胎接触、传感器观测和控制延迟的影响。论文实验对应特定机器人和任务。 |

用以下命令运行[检索与技能测试](../tests/test_knowledge.py)。其中 15 个内置问题只用于检查当前小型示例库的首条命中结果，不能代表真实运维问题的准确率。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest tests.test_knowledge -v
```
