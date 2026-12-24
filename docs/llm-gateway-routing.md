# 现有模型网关与 VibeCast 的职责边界

## 结论

现有 OpenAI-compatible 服务适合作为 VibeCast 的 **LLM 网关**，不适合作为 Orca 语音动作路由器的替代品。

VibeCast 当前的 `bridge/router.py` 需要先读取本机和 SSH 主机上的真实 Orca 仓库、对话和在线状态，再把语音文本规划成受校验的动作，最后调用 Orca CLI、SSH 或 Bot Webhook，并通过 Home Assistant 播报结果。这些信息和执行能力不属于 OpenAI-compatible 模型网关的职责。

模型网关可以承接以下工作

- 统一 `/v1/chat/completions` 接口
- 选择模型和 provider
- provider 故障切换、限流与用量控制
- 为路由规划和播报摘要提供同一个模型入口

VibeCast 继续负责以下工作

- Xiaomi MiNA ASR 轮询和语音前缀分流
- Orca repo、chat、worktree 和远端主机快照
- `continue_chat`、`new_chat`、`new_worktree`、`bot_webhook`、`clarify` 动作校验
- Orca CLI、SSH、Webhook 的实际执行和幂等控制
- Home Assistant 的即时确认和最终播报

推荐链路如下

```text
小米音箱 / 其他 ASR
        ↓
VibeCast 输入与前缀分流
        ↓
VibeCast router.py
  ├─ 读取 Orca 主机快照
  ├─ 调网关 /v1/chat/completions 规划动作
  └─ 执行 Orca CLI / SSH / Webhook
        ↓
Home Assistant → 小米音箱
```

## 配置方式

网关只需要作为 OpenAI-compatible 地址写入仓库外的 `llm.env`。不要把网关 Key 写入 Git。

```dotenv
LLM_API_URL=http://<gateway-host>:3425/v1/chat/completions
LLM_API_KEY=<gateway-key>
LLM_MODEL=<model-id-from-gateway-v1-models>
LLM_REASONING_EFFORT=low
LLM_ROUTER_TIMEOUT_SECONDS=45
```

项目已有的 `--llm-url` 和 `--router-model` 参数可以在联调时临时覆盖这两个设置。
`LLM_ROUTER_TIMEOUT_SECONDS` 用于覆盖一次智能路由请求的超时时间。网关冷启动或 provider 切换时可以适当增大。

## 不迁移动作路由的原因

模型网关即使可以选择模型，也无法凭空知道某台 Orca 主机是否在线、某个会话的真实 ID、某个仓库是否存在，或者某个动作是否已经执行。把这些状态和执行逻辑放进网关会扩大权限边界，也会让模型网关重试时有重复派发命令的风险。

因此当前实现保持两层边界。模型网关是可替换的后端，VibeCast 是拥有状态和执行权限的编排器。后续若继续解耦，可以将 LLM 调用抽成 `LLMClient`，但仍由 `router.py` 负责动作校验和执行。
