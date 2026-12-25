# 训练曲线诊断

`inspect_metrics` 读取单份 CSV，对比训练前后两个时间窗口。它不加载权重、不运行训练脚本，也不连接真实设备。

## 先用合成数据练习

打开离线入口 [RoboPilot.cmd](../RoboPilot.cmd)，逐行输入。每次执行 `/check` 后可以用 `/evidence` 检查本轮工具回执。

```text
/check YOLO 训练曲线
/check PPO 训练曲线
```

| 样例 | 预期结果 | 下一步核对 |
| --- | --- | --- |
| [YOLO 检测](../examples/yolo.csv) | mAP50-95 在第 4 轮达到 54%，第 8 轮只有 41%。训练损失下降的同时，验证损失上升 | 核对训练与验证数据的划分、标注质量、同一验证集上的各类别指标 |
| [PPO](../examples/ppo.csv) | 前 4 条到后 4 条记录，评估回报均值从 33 升至 46.75，跌倒率均值从 5% 升至 12% | 固定地形、初始状态、评估种子和终止条件，复查奖励分项和失败回合 |

这两份文件各有 8 条合成记录。PPO 最后一条跌倒率为 16%，最后四条的均值为 12%。单点读数和窗口均值衡量的范围不同。程序无法凭这份 CSV 证明误差原因或评估真机可靠性。

## 使用本地训练记录

从项目根目录运行以下任意一条命令。把文件名替换为已有的导出文件。含空格的路径用引号括起来。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --metrics "runs/detect/train/results.csv" --ask "/check YOLO 训练曲线"
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --metrics "runs/ppo/progress.csv" --ask "/check PPO 训练曲线"
```

路径只由本地启动参数指定。工具每次执行时重新读取，训练写入新数据后可再次提问。若文件正写入一半或字段缺失，请等本轮写入完成再检查。程序不会在读取失败时自动改用样例。

本地文件应为 UTF-8 编码的逗号分隔表，可带 BOM。最多 8 MiB、50,000 条数据和 512 列。每份文件只包含一次训练运行。表头可以有首尾空格。步数或轮次应是严格递增的非负整数，没有横轴时按记录顺序比较。重复表头、同一指标存在两列、曲线混合、列数不一致和步数回退都会报错。

## 支持哪些列

| 类型 | 识别示例 | 数值约定 |
| --- | --- | --- |
| YOLO 横轴 | `epoch`、`step` | 训练轮次或步数 |
| YOLO 损失 | `train/box_loss`、`val/box_loss` | 支持 box、cls、dfl、obj，各项按同名分量单独比较 |
| YOLO 检测指标 | `metrics/mAP50-95(B)`、`metrics/mAP50(B)`、`metrics/precision(B)`、`metrics/recall(B)` | 0 至 1。也支持不带 (B) 的列 |
| PPO 横轴 | `time/total_timesteps`、`total_timesteps`、`global_step`、`step` | 环境步数或记录步数 |
| PPO 回报 | `rollout/ep_rew_mean`、`eval/mean_reward`、`mean_reward` | 允许负回报，分别显示采样、评估和未标注来源的数据 |
| PPO 跌倒率 | `eval/fall_rate`、`rollout/fall_rate`、`fall_rate` | 由训练或评估端额外记录。跌倒回合数除以总回合数，16% 写为 0.16 |
| PPO 优化指标 | `train/approx_kl`、`train/entropy_loss`、`train/value_loss`、`train/explained_variance`、`train/clip_fraction` | 熵损失可为负值。裁剪比例在 0 至 1 之间。不设通用 KL 告警阈值 |

识别依赖列名，不能通过列名验证训练算法。TensorBoard 事件文件需先导出并按步数对齐为上面的宽表。两类模型都只返回已识别指标的摘要，忽略未知字段。使用在线模型时，摘要可能发给选中的服务商。查看私人数据建议使用本节的离线命令。

## 如何判读

1. 每个指标独立过滤空单元格。首尾各取有效点数的一半并向下取整，最多各 5 点，窗口不重叠。每个记录等权，未按回合数加权。mAP 峰值相同时显示第一次达到峰值的位置。
2. 非数字、无穷大、NaN 及越界值会标记异常。含异常的列可以查看其余有效读数，但不参加联合判断。没有有效读数时保留未知。
3. 至少 4 条同一横轴的配对数据才触发联合判断。训练损失均值下降且对应验证损失均值上升时提示过拟合迹象。跌倒率只和同口径的回报配对。采样、评估和未标注来源的指标分开处理。只有确认同一口径时，才将未标注的回报和跌倒率一起导出。
4. 若评估回报存在 NaN，即使有完整的采样回报，程序也不会用它代替评估回报。跨来源读数只并列显示，无法归因。规则只对按显示精度能分辨的升降发出提示。跌倒率按百分数显示，保留一位小数，回报和损失保留五位有效数字。
5. 若要比较训练与部署的观测维度、动作维度和时延，请继续阅读[部署摘要对照](LOCOMOTION.md)。CSV 没有自动补齐这些字段。

可在 [metrics.py](../robopilot/metrics.py) 查看完整列名映射，用 `python -m unittest tests.test_metrics` 复核离线样例和异常输入。
