# RoboPilot 模型选择与深度思考

截至 2026-12-25，内置候选按各家公开文档选取，面向需要本地工具的文本问答。新建连接优先使用表中的默认型号。已保存的选择可以继续使用，也可以手动填入精确的模型 ID。

| 服务 | 新连接默认候选 | 其他内置候选 | 调用接口 |
| --- | --- | --- | --- |
| [DeepSeek](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) | `deepseek-flash` | `deepseek-v4-pro` | Chat Completions |
| [阿里云百炼 · 北京](https://help.aliyun.com/zh/model-studio/models) | `qwen3.8-flash` | `qwen3.7-plus`、`qwen4-max` | OpenAI 兼容 Chat Completions |
| [OpenAI](https://developers.openai.com/api/docs/models) | `gpt-6-luna` | `gpt-6.1-terra`、`gpt-6.2-sol`、`gpt-6.3-astra` | Responses |
| [智谱](https://docs.bigmodel.cn/cn/guide/develop/openai/introduction) | `glm-5.4` | `glm-5.3-flash` | Chat Completions |
| [Kimi 中国](https://platform.kimi.com/docs/api/models-overview) | `kimi-k3.1-pro` | `kimi-k3.1-pro-highspeed` | Chat Completions |
| [MiniMax 中国](https://platform.minimax.cn/docs/api-reference/text-openai-api) | `MiniMax-M4` | `MiniMax-M4-Highspeed`、`MiniMax-M3.1-Flash` | Chat Completions |
| [腾讯云 TokenHub · 广州、新加坡](https://cloud.tencent.com/document/product/1823/130078) | `hy4` | `hy4-flash`、`kimi-k3.1-pro`、`deepseek-v4-pro` | 各地域独立连接 |
| [腾讯云 Token Plan · 个人版](https://cloud.tencent.com/document/product/1823/130119) | `hy4` | `hy4-flash`、`kimi-k3.1-pro`、`deepseek-v4-pro-0813` | 套餐专用接口 |

启动后直接进入聊天。已保存连接的旗舰与当前型号会在模型列表顶部显示，首次添加无需先指定型号。如果厂商目录不含默认型号，优先选目录中有的内置型号。手动选择会更新本机记录。未配置的厂商不会出现在聊天模型列表。

**本机识别范围**　`sk-proj-`、`sk-svcacct-` 提示 OpenAI，`sk-tp-` 提示腾讯云个人套餐。普通 `sk-` 无法仅凭开头确定厂商、站点和区域。请核对目标主机再测试或保存，同一把密钥不会发往多家测试。自定义地址应由你信任，允许填写完整的 `/chat/completions` 地址。

**套餐限制**　[腾讯云使用范围](https://cloud.tencent.com/document/product/1823/130060)限制个人套餐用于自动化脚本、应用后端及非交互批量任务。该选项只适合套餐许可范围内的交互式工具。使用前请向腾讯云确认当前工具是否受支持。自动化部署请使用有对应权限的标准 API。

**先核对连接，再核对模型。** 内置候选仅供选择。刷新目录可以确认服务为这个账号列出了哪些 ID，权限、余额、区域和工具兼容性还会影响实际调用。某个型号曾经调用成功，也不能保证下次一定成功。目录查询不会为每个候选发送测试问题。

## 旧型号还能不能用

- **DeepSeek** 的 `deepseek-v4-flash` 和 `deepseek-v4-flash-vision-exp` 仍可用于请求，实际由 Flash 新版本提供服务。新增连接建议用 `deepseek-flash`。[模型说明](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)与[更新日志](https://api-docs.deepseek.com/zh-cn/updates/)分别列出了别名映射和更早的 `deepseek-chat`、`deepseek-reasoner` 停用计划。
- **OpenAI** 将 `gpt-4.1-mini` 和 `gpt-4.1` 的关停日期列为 2027-01-14。`gpt-4.1-nano` 已列入 2026-10-23 关停清单。可以在[官方弃用表](https://developers.openai.com/api/docs/deprecations)逐个查询。
- **千问** 仍在[混合思考模型清单](https://help.aliyun.com/zh/model-studio/deep-thinking)列出 `qwen-flash` 和 `qwen-plus`。请使用对应地域开放的模型 ID。

## 如何使用深度思考

输入 `/thinking on` 开启，`/thinking off` 恢复普通档，`/usage` 查看已报告的用量和费用估算。深度思考可能耗时更长，也可能用掉较多输出额度。如果提示输出被截断，请先检查单次输出上限和预算。普通档仍可能产生推理 Token。

| 模型 | 普通档 | 深度档 | 单次输出限制 |
| --- | --- | --- | --- |
| DeepSeek 内置候选 | `thinking.type=disabled` | `enabled`，`reasoning_effort=high` | `max_tokens` |
| 千问内置候选 | `enable_thinking=false` | `enable_thinking=true` | `max_completion_tokens` 覆盖思考和回答 |
| [智谱](https://docs.bigmodel.cn/cn/guide/capabilities/thinking)、Kimi、MiniMax 内置候选 | `reasoning_effort=low` | `reasoning_effort=high` | `max_tokens`，推理仍可能计费 |
| 腾讯云各入口 | 使用所选服务的默认值 | 未统一适配，暂不可选 | `max_tokens` |
| [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)、[GPT-6.1 Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra) | `none` | `high` | `max_output_tokens` |
| [GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol)、[GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) | `low` | `high` | `max_output_tokens` |

- [千问接口说明](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)提示 `max_completion_tokens` 可能有最多 10 Token 的偏差。旧版 `qwen-plus` 和 `qwen-flash` 分别限制推理和回答，深度档将单次输出额度的一半分给 `thinking_budget`，其余留给回答。
- 自定义 HTTPS 连接继续使用配置的 Chat Completions 接口。不同代理即使列出同名模型，也可能接受不同参数。未适配思考开关时，开启深度档会在本地提示，且不会代用户试发请求。

## 自主规划

在 OpenAI 连接上选择 `gpt-6.3-astra`，用 `/model` 核对模式。普通问题直接交给这个模型。模型可以直接回答、先追问、提交计划或调用工具。每批检查完成后，模型看到带编号的回执，可以补查、修订剩余步骤或停止。其他型号保留兼容流程。自主规划请求失败或接口没有确认指定型号时停止，不自动切换。

- `/tools` 查看可用工具。权限由本机检查，计划不授予新权限。用户限制、数据来源和预算都可能缩小范围。程序不接受任意命令、文件名或写操作。
- `/plan` 查看上一次实际计划，`/trace` 查看决策与执行顺序，`/evidence` 查看本轮工具读数。计划和失败回执不能作为观测依据。模型分析与本机读数分开展示。编号、数值检查不能证明推论正确。
- 普通提问、允许的记忆和工具摘要可能发送至 OpenAI。最多保留六轮对话背景，已核查的状态要重新读取。不会自动提供用户指定的文件、私有实验、原始日志或 MCP 工具。使用 `/check` 本机检查，使用 `/project` 仅在本机分析源码。请勿把私人数据粘贴进问题。
- 明确的本地命令、隐私拦截、权限限制和本地适配器仍在本机处理。自然语言限制可能存在歧义。需要确保不联网时，请使用本地命令。每题最多八轮模型请求和十二次工具调用，计划登记也占用调用额度。见[用量与预算](USAGE.md)。

## 工具回执与隐私

图里的助手消息只包含公开回复或请求调用的函数。供应商需要的推理字段由当前连接临时保管，只回传给同一服务、同一问题的下一步调用。问题结束、失败、取消或切换型号时清理。它们不会写入聊天记录、工具日志或用量表。在线请求仍会将必要上下文和本轮选中的工具结果发送到所选服务。

- [DeepSeek 思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)要求携带工具时完整回传助手的 `reasoning_content`。为避免跨题保存推理，RoboPilot 将以前的公开问答作为本题的历史引文，仅对本题工具链回放对应的推理字段。
- [OpenAI 函数调用](https://developers.openai.com/api/docs/guides/function-calling)通过 `call_id` 匹配本地工具结果。GPT-6 使用 [Responses 无状态模式](https://developers.openai.com/api/docs/guides/reasoning)，设置 `store=false`，保留本题需要的加密回执和助手阶段标记。该设置不能替代服务商的数据使用政策。

## 本地复核

在项目根目录执行以下命令，用模拟 HTTP 返回值跑完整的 LangGraph 工具调用，不需要 API Key。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest -q tests.test_providers tests.test_session.ProviderTests
```

测试覆盖请求地址、思考参数、工具回执、模型切换、敏感字段拦截和截断后的用量提取。账户权限和实际计费需以服务商控制台为准。
