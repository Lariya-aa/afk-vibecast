<div align="center">

<img src="assets/banner.svg" alt="AFK VibeCast — 一边打游戏一边 Vibe Coding" width="100%" />

<br />
<br />

[![License: MIT](https://img.shields.io/badge/License-MIT-34d399.svg?style=flat-square)](LICENSE)
[![闲置硬件再利用](https://img.shields.io/badge/Purpose-Repurpose_Idle_Hardware-f59e0b.svg?style=flat-square)](#为什么做-afk-vibecast)
[![Orca Plugin API](https://img.shields.io/badge/Orca_Plugin-API_v1-818cf8.svg?style=flat-square)](plugin/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B_(uv)-38bdf8.svg?style=flat-square)](bridge/)
[![TypeScript](https://img.shields.io/badge/TypeScript-Worker-60a5fa.svg?style=flat-square)](plugin/src/worker.ts)
[![Home Assistant](https://img.shields.io/badge/Home_Assistant-TTS_Notify-22d3ee.svg?style=flat-square)](examples/ha.env.example)

<p>
  <strong>简体中文</strong> &nbsp;·&nbsp; <a href="AGENTS.md">AI Agent 接入指南</a>
</p>

</div>

---

## 为什么做 AFK VibeCast？

> **项目初衷——利用闲置物品，让吃灰老设备重获新生**：本项目并非要求你添置新硬件，而是把家里原本吃灰的闲置智能音箱（比如连蓝牙麦克风、3.5mm 音频口和第三方刷机都不支持的**初代小米 AI 音箱 `MDZ-25-DA` / `S12`**）重新利用起来，零改装变成桌边常驻的 AI Coding 语音交互终端。

正在打游戏、手在手柄或鼠标上，突然想到一个改动，或者后台跑着的 Coding Agent 刚好完成了一轮重构——切屏（Alt-Tab）太出戏，不管又让 Agent 干等。

**AFK VibeCast** 把 **闲置智能音箱（小爱音箱等）+ Home Assistant + [Orca](https://orca.so)** 串成了一套免手操作的 **语音调度台与结果播报器**：

- **零改装盘活闲置硬件** —— 不拆机、不刷固件、不额外买桌面麦克风，也不用本地部署 Whisper，一台吃灰多年的初代小爱就能直接上岗。
- **AFK 动嘴派活** —— 直接对音箱自然说话（如 *“小鲸，在前端项目开个 Claude，不对，改成续聊后端对话把单测跑完”*）。路由器自动清理口语冗余、处理改口自我修正、按真实仓库表纠偏英文错字，并跨本机与多台 SSH 远端主机精准投递。
- **听懂真正的结果，而不只是“任务已完成”** —— Orca 插件监听所有会话状态，结束或卡住等待确认时自动读取最终回复，用任意 OpenAI 兼容模型提炼为 **1~2 句干净口语摘要**（自动点明哪台电脑、哪个项目、核心结论或卡点）直接播报。
- **配置外置、默认安全** —— 所有内网 IP、Token、音箱实体 ID、SSH 主机列表、项目中文别名全部保存在仓库外 `~/.config/afk-vibecast/`（`0600` 权限），源码零隐私耦合。

<p align="center">
  <a href="https://x.com/aaw1164411/status/2135723498706477102">
    <img src="assets/ai-roast.jpg" alt="AI 对 AFK VibeCast 的吐槽" width="88%" />
  </a>
  <br />
  <sub>来自 AI 的锐评 · <a href="https://x.com/aaw1164411/status/2135723498706477102">查看 X 原帖</a></sub>
</p>

---

## 架构总览

<p align="center">
  <img src="assets/architecture.svg" alt="AFK VibeCast 双向语音闭环架构" width="100%" />
</p>

| 模块 | 路径 | 职责说明 |
|---|---|---|
| **出口插件** | [`plugin/`](plugin/) | Orca `trusted-worker` 插件（`AFK VibeCast`）：订阅 `agent.status.changed`，自动 `orca agent read` → 调 LLM 提炼 1~2 句口语摘要 → 经 Home Assistant 播报到智能音箱。 |
| **多机语音路由器** | [`bridge/router.py`](bridge/router.py) | 并行收集本机与 SSH 远端主机的 Orca 仓库和最近对话，经 LLM 解析为 `continue_chat` / `new_chat` / `new_worktree` / `bot_webhook` / `clarify`，派发后即时语音回执。 |
| **小爱音箱轮询器** | [`bridge/xiaoai_poller.py`](bridge/xiaoai_poller.py) | 免 venv 的 `uv` 脚本，轮询 **小米云端 ASR**（MiNA）对话转写记录，并按前缀分流到智能路由、本地对话续聊、即时插话或 Bot Webhook。 |
| **Webhook 工具** | [`bridge/send_webhook.py`](bridge/send_webhook.py) | 零依赖命令行脚本，直接触发 Orca Bot Webhook 自动化。 |
| **隐私安全门禁** | [`scripts/check_privacy.py`](scripts/check_privacy.py) | 发布前自动扫描内网 IP、本机路径、真实设备号、敏感词与提交邮箱。 |

### 现有模型网关的路由边界

如果家中已有 OpenAI-compatible 模型网关，可以把它配置成 `llm.env` 中的模型后端。网关负责模型选择、provider 转发和故障切换，VibeCast 仍负责读取 Orca 主机状态、校验动作、执行 CLI / SSH / Webhook，以及通过 Home Assistant 播报。完整边界说明见 [`docs/llm-gateway-routing.md`](docs/llm-gateway-routing.md)。

### 语音识别机制说明（基于小米云端 ASR）

默认入口轮询器（[`bridge/xiaoai_poller.py`](bridge/xiaoai_poller.py)）采用的是 **小米云端 ASR（语音转文字）**，而非本地麦克风录音或本地 Whisper 推理：

1. 直接对原厂固件的小爱音箱说话，并以自定义口令前缀开头（如 `小鲸 ...` / `vibecast ...`）。
2. 音箱将语音上传至 **小米云端** 完成 ASR 识别，并将转写文本写入你的 MiNA 对话记录。
3. `xiaoai_poller.py` 通过 `miservice-fork` 定时轮询小米云端 MiNA 对话历史接口，匹配到指定前缀后交由 [`bridge/router.py`](bridge/router.py) 进行清洗、纠偏与跨机派发。
4. 轮询器会把 `(时间戳, requestId)` 游标保存到 `~/.config/afk-vibecast/mi.cursor.json`，重启后不会重复派发同一条口令，游标文件不保存语音文本。

**方案取舍与注意事项：**
- **为什么用云端 ASR**：为了最大程度兼容无法刷机、不支持 `open-xiaoai` 导出音频流、也不支持蓝牙 HFP 麦克风上行的老型号音箱（例如初代小米 AI 音箱 `MDZ-25-DA` / `S12`），做到**零硬件改造即可盘活**。
- **依赖与隐私边界**：入口轮询需要小米账号（账号密码或 `passToken`）和外网连接，且存在轻微轮询延迟（默认 `1.5` 秒）；对着小爱说出的口令文本会经过小米云端 ASR，请勿通过语音口述密钥或高度敏感信息。
- **可解耦替换**：[`bridge/router.py`](bridge/router.py) 本身只接收纯文本命令行输入，出口插件（[`plugin/`](plugin/)）则通过局域网直连 Home Assistant；你可以只使用出口语音播报，也可以随时把入口替换为本地 Whisper 或其他语音转写源。

---

## 核心特性

- **口语自我修正与同音纠偏**：识别“不对 / 算了 / 改成 / scratch that”等改口表达并剔除前文，结合实时仓库名与别名表修正英文和专有名词识别错误。
- **单机开箱即用，多机 SSH 扩展（`hosts.json`）**：默认管理本机 Orca，配置 `hosts.json` 即可同时调度台式机 + 笔记本 + 家庭服务器；远端主机休眠离线时自动跳过并语音告知。
- **任意 OpenAI 兼容模型（`llm.env`）**：兼容 OpenAI、OpenRouter、DeepSeek、MiniMax、Ollama、LM Studio 或自建兼容网关。
- **完善的防打扰机制**：右下角状态栏一键静音（`VibeCast`）、最短运行秒数过滤（默认 3 秒）、同会话防抖冷却（默认 15 秒）、免打扰时段（如 `23:00-08:00`）、自动忽略手动取消/打断、摘要超时自动降级短提醒。
- **无视系统代理的局域网直连**：插件采用原生 `node:http(s)`、Python 端跳过环境变量代理，防止本机代理干扰 Home Assistant 或本地网关通信。
- **语音回执串行化**：派发前立即播报收到提示，Home Assistant 与 Orca 插件的播报请求会串行执行，减少音箱重叠播放。

---

## 常用语音口令示例

| 触发前缀（可自定义） | 路由方式 | 说话示例 |
|---|---|---|
| **`小鲸 ...` / `vibecast ...`** *(推荐)* | 跨机智能路由 + 即时语音回执 | • *“小鲸，继续 my-app 对话，帮我把单测跑完”*<br>• *“小鲸，在前端项目开 Claude，不对，改成用 Codex 修一下移动端导航”*<br>• *“小鲸，在 api-server 新建 worktree 做限流功能”* |
| **`继续 ...` / `对话 ...`** | 直达本机最近活跃的 Orca 对话 | *“继续，把刚加的接口补上测试”* |
| **`插话 ...` / `马上 ...`** | 实时引导（`orca agent send --now`） | *“插话，先别改数据库迁移脚本”* |
| **`运维 ...` / `ops ...`** | 直达 Orca Bot Webhook 自动化 | *“运维，检查一下服务器容器和磁盘状态”* |

---

## 快速上手

> **交给 AI Coding Agent 自动配置？** 直接让你的 Agent（Claude Code、Codex、Antigravity、Cursor、Orca 等）阅读 [**`AGENTS.md`**](AGENTS.md)——里面包含专为 Agent 编写的项目功能说明、安全红线以及按用户设备自适应的安装调试手册，可直接根据你的电脑数量、Home Assistant、模型接口与闲置音箱型号完成配置。

### 1. 初始化仓库外配置目录（`0600` 权限）

```bash
mkdir -p ~/.config/afk-vibecast && chmod 700 ~/.config/afk-vibecast
cp examples/ha.env.example ~/.config/afk-vibecast/ha.env
cp examples/llm.env.example ~/.config/afk-vibecast/llm.env
cp examples/hosts.example.json ~/.config/afk-vibecast/hosts.json       # 可选：多机 SSH 拓扑
cp examples/aliases.example.json ~/.config/afk-vibecast/aliases.json   # 可选：项目中文别名
cp examples/webhook.env.example ~/.config/afk-vibecast/webhook.env     # 可选：Bot Webhook
chmod 600 ~/.config/afk-vibecast/*
```

按注释填入你的 Home Assistant 地址、长期访问令牌（Long-Lived Access Token）、音箱 `notify.*` 实体 ID，以及 `llm.env` 中的接口地址、Key 与模型名。

### 2. 安装并启用 Orca 出口插件

```bash
# 校验并运行插件单测
orca plugin validate ./plugin
orca plugin test ./plugin --json

# 以开发插件方式加载（随后在 Orca 中核对权限并批准）
orca plugin dev load ./plugin
```

> **多机提示**：在每台安装 Orca 的机器上加载同一份 `plugin/`，并在 **Orca Settings → Plugins → AFK VibeCast** 设置各自的 `deviceLabel`（例如 `Mini`、`MBP`、`Desktop`），播报时就会自动区分来源机器。

### 3. 测试跨机语音路由（无需先连音箱）

```bash
# 查看已配置主机的实时仓库与最近对话快照
python3 bridge/router.py --snapshot

# 干跑测试（仅打印路由计划 JSON，不实际派发）
python3 bridge/router.py --dry-run \
  "在前端项目开个Claude，不对，改成续聊my-app对话帮我跑下单测"
```

### 4. 接入小爱音箱真机语音（可选入口）

```bash
# 交互式安全录入小米账号或 passToken（隐藏输入，不入命令历史）
uv run bridge/xiaoai_poller.py --setup

# 使用二维码登录
uv run bridge/xiaoai_poller.py --qr-login

# 确认设备列表，然后启动轮询
uv run bridge/xiaoai_poller.py --list-devices
uv run bridge/xiaoai_poller.py
```

### 5. 后台常驻小米轮询器

完成小米账号认证后，在当前系统安装用户级常驻服务：

```bash
bash scripts/install_poller_service.sh
```

macOS 会创建并启动 `~/Library/LaunchAgents/com.afk-vibecast.poller.plist`。Linux 会创建并启动 `systemd --user` 服务 `afk-vibecast-poller.service`。生成的服务只从 `~/.config/afk-vibecast/` 读取凭据。

---

## 开发与验证

```bash
# 路由器离线单测
python3 -m unittest discover -s bridge -p 'test_*.py'

# Orca 插件静态检查与单测
orca plugin validate ./plugin
orca plugin check ./plugin
orca plugin test ./plugin --json

# 推送公开仓库前的隐私与敏感信息扫描
python3 scripts/check_privacy.py
```

---

## Prompt 设计与致谢

本项目参考了 [xiaogpt](https://github.com/yihong0618/xiaogpt) 对小米音箱云端服务与 MiNA 设备能力的接入思路。VibeCast 使用小米云端 ASR 对话记录作为语音入口，再由自己的路由器完成 Orca 会话派发，并通过 Home Assistant 完成结果播报。

本项目面向多机 Orca 语音路由与智能音箱结果播报编写了专用系统提示词，其中**语音清洗、口语改口纠偏与零套话直出**的核心 Prompt 设计思路借鉴了开源语音输入项目 [**Type4Me**](https://github.com/joewongjc/type4me)（MIT 协议）：

- **入口语音清洗与路由（[`bridge/prompts.py`](bridge/prompts.py)）**：借鉴了 Type4Me「语音润色」与「Prompt 优化」模式的设计思路——包括严格的 ASR 输入边界隔离（将语音转写视为原始数据而非对路由器的直接命令）、最高优先级的口语自我修正规则（参考了 `不对 / 算了 / 改成 / 不是A是B` 等中文改口触发模式）、口语填充词清理、按任务复杂度轻重分档以及禁止编造约束。
- **出口播报摘要（[`plugin/src/summarizer.ts`](plugin/src/summarizer.ts)）**：借鉴了 Type4Me「代办模式」的直出规范（“第一个字就是成品的第一个字”、零开场套话、纯文本无 Markdown 标记）。

特此向 [Type4Me](https://github.com/joewongjc/type4me) 作者致谢。

---

## 开源协议

基于 [MIT License](LICENSE) 开源。
