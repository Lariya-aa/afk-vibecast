# AFK VibeCast (Orca Plugin)

`trusted-worker` plugin for [Orca](https://orca.so) that turns any Home Assistant TTS-capable smart speaker (such as Xiaomi AI Speaker) into your hands-free voice announcer while you are away from the keyboard or gaming.

When any Orca-managed Chat or terminal agent transitions to `done`, `blocked`, or `waiting`:

1. Reads the latest assistant reply via local `orca agent read`;
2. Distills the reply into **1–2 concise spoken sentences** (no Markdown, file paths, or filler) using any OpenAI-compatible Chat Completions endpoint configured in `~/.config/afk-vibecast/llm.env`;
3. Speaks the summary over your smart speaker via Home Assistant (`POST /api/services/notify/send_message`, using direct `node:http(s)` to bypass system proxies on local/LAN requests).

## Local Credentials (`0600`, outside Git)

- `~/.config/afk-vibecast/ha.env` — see [`../examples/ha.env.example`](../examples/ha.env.example)
- `~/.config/afk-vibecast/llm.env` — see [`../examples/llm.env.example`](../examples/llm.env.example)

When running on multiple machines, set `deviceLabel` in Orca plugin settings (e.g. `Desktop` vs `Laptop`) so every spoken announcement identifies which machine finished.
