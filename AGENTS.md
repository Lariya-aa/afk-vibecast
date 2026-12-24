# AGENTS.md — AFK VibeCast Agent Onboarding & Setup Playbook

> **Audience:** AI coding agents (Claude Code, Codex, Antigravity, Cursor, Orca agents, etc.) helping a user understand, install, configure, or troubleshoot **AFK VibeCast** on their own devices.
> **Language:** Respond to the user in their preferred language while following this playbook.

---

## 1. Project Overview (What AFK VibeCast Does)

**Purpose:** AFK VibeCast repurposes **idle, collecting-dust smart speakers** (such as a stock 1st-gen Xiaomi AI Speaker `MDZ-25-DA` / `S12` with no Bluetooth mic mode, no USB/3.5mm audio-in, and no custom firmware support) into a hands-free **voice command deck and spoken result announcer** for [Orca](https://orca.so) AI coding agents—so users can keep coding while gaming or away from the keyboard without Alt-Tabbing.

### Architecture at a Glance

AFK VibeCast has two decoupled directions that can be deployed together or independently:

| Direction | Component | Path | What It Does |
|---|---|---|---|
| **Outbound** *(Spoken Results)* | **Orca Plugin** (`local.afk-vibecast`, API v1, `trusted-worker`) | [`plugin/`](plugin/) | Subscribes to `agent.status.changed` (`done`, `blocked`, `waiting`). Reads the latest assistant reply via local `orca agent read`, summarizes it into **1–2 concise spoken sentences** via any OpenAI-compatible LLM, and casts it to Home Assistant `POST /api/services/notify/send_message` using proxy-bypass direct HTTP (`node:http(s)`). Falls back to short status alerts on LLM timeout. |
| **Inbound** *(Voice Dispatch)* | **Multi-Host LLM Voice Router** | [`bridge/router.py`](bridge/router.py) | Discovers live repos and recent chats across local + optional SSH Orca hosts, cleans noisy ASR text (strips fillers, honors spoken self-corrections, repairs technical/repo typos using live snapshots + alias map), outputs a validated JSON action (`continue_chat`, `new_chat`, `new_worktree`, `bot_webhook`, `clarify`), executes it via `orca` CLI, and speaks an instant confirmation via Home Assistant. |
| **Inbound** *(Xiaomi Cloud ASR)* | **Xiaomi Speaker Poller** (`uv` script) | [`bridge/xiaoai_poller.py`](bridge/xiaoai_poller.py) | Polls **Xiaomi Cloud ASR (MiNA)** conversation history (`userprofile.mina.mi.com`) via `miservice-fork`, matches configurable voice prefixes (`smart` / `chat` / `steer` / `webhook`), and routes commands. Zero speaker flashing or local Whisper required. |
| **Inbound** *(Optional Ops)* | **Orca Webhook CLI** | [`bridge/send_webhook.py`](bridge/send_webhook.py) | Zero-dependency helper to POST structured tasks to an Orca Bot Webhook URL. |
| **Safety** | **Privacy Gate & Mirror Sync** | [`scripts/check_privacy.py`](scripts/check_privacy.py) | Blocks private LAN IPs, personal home paths, real Xiaomi device IDs, secrets, and internal emails from entering Git commits. |

**Prompt Lineage:** Inbound voice-cleaning rules ([`bridge/prompts.py`](bridge/prompts.py)) and outbound direct-delivery summary rules ([`plugin/src/summarizer.ts`](plugin/src/summarizer.ts)) are inspired by [Type4Me](https://github.com/joewongjc/type4me) (MIT License).

---

## 2. Non-Negotiable Agent Rules (Security & Consent)

1. **Keep all user secrets and personal topology outside Git:**
   - Store all local configuration in `~/.config/afk-vibecast/` (or `$AFK_VIBECAST_CONFIG_DIR`), directory `chmod 700`, files `chmod 600`.
   - Never hardcode or commit LAN IPs, Home Assistant tokens, LLM keys, speaker entity IDs, Xiaomi credentials, SSH hostnames, or personal repo names into this repository.
2. **Never ask the user to paste Xiaomi passwords or `passToken` into chat if avoidable:**
   - Instruct the user to run `uv run bridge/xiaoai_poller.py --setup` directly in their own terminal (uses masked `getpass` input and writes `0600` `mi.env`).
3. **Never auto-approve the Orca plugin without explicit user confirmation:**
   - Running `orca plugin dev load ./plugin --json` prints the plugin's exact capabilities (`trusted-worker`, `agent:read`, `workspace:read`, `settings:own`, `storage:own`) and a hash-bound approval fingerprint (`--approve ap1-...`).
   - Show those capabilities and the fingerprint to the user, and wait for explicit user consent before running `--approve`.
4. **Never push to remote public repos without running the privacy check:**
   - Always run `python3 scripts/check_privacy.py` before any commit/push when modifying the repo.

---

## 3. Step 1 — Discover the User's Environment First

Before writing any config files, inspect the local environment (read-only) and ask the user only for what cannot be detected automatically.

### A. Read-Only Local Probes

```bash
# 1. OS & Orca CLI location + version (plugin requires Orca >= 1.4.300)
uname -a
ORCA_BIN="$(command -v orca || echo /Applications/Orca.app/Contents/Resources/bin/orca)"
"$ORCA_BIN" --version
"$ORCA_BIN" repo list --json | head -c 400
"$ORCA_BIN" agent list --json | head -c 400

# 2. Python & uv availability (Python >= 3.11; uv only needed for xiaoai_poller.py)
python3 --version
command -v uv && uv --version || echo "uv not installed"

# 3. Existing config dir check (do NOT print secret file contents)
ls -la ~/.config/afk-vibecast 2>/dev/null || echo "not initialized yet"
```

### B. Questions to Confirm With the User

Ask concisely for any missing pieces:
1. **Machines running Orca:** Single machine, or multiple machines (e.g., Desktop + Laptop + Homelab server)? If multi-host, ask for SSH host aliases and verify non-interactive SSH works (`ssh -o BatchMode=yes -o ConnectTimeout=3 <host> "<remote_orca_bin> --version"`).
2. **Home Assistant & Smart Speaker:**
   - Home Assistant base URL (e.g., `http://homeassistant.local:8123`), Long-Lived Access Token, and speaker `notify.*` entity ID.
   - **Important API contract:** AFK VibeCast sends speech via `POST <HASS_URL>/api/services/notify/send_message` with JSON `{"entity_id": "<SPEAKER_ENTITY_ID>", "message": "<text>"}`.
     - Xiaomi Miot Auto / Xiaomi Home integrations expose `notify.*_play_text_*` entities that work out of the box.
     - If the user's speaker in Home Assistant only exposes a `media_player.*` entity with `tts.speak` (e.g., Sonos, HomePod, Google Nest, ESPHome), tell them immediately and either wrap it via a Home Assistant `notify` integration/script or adapt `speakViaHomeAssistant` in [`plugin/src/ha.ts`](plugin/src/ha.ts) and `speak_via_ha` in [`bridge/router.py`](bridge/router.py).
3. **LLM Endpoint (`llm.env`):** Which fast, low-latency OpenAI-compatible model/endpoint should summarize replies and route voice commands (e.g., local Ollama/LM Studio, OpenAI `gpt-4o-mini`, DeepSeek, MiniMax, OpenRouter)?
   - **Tip for reasoning models:** If using a reasoning-capable model (e.g., MiniMax M3.1 Flash, DeepSeek-R1, o-series), set `LLM_REASONING_EFFORT=low` in `llm.env` so `<think>` tokens stay short and responses return in ~1–2 seconds.
4. **Inbound Voice Hardware:**
   - **Idle Xiaomi AI Speaker** (including locked-down 1st-gen `MDZ-25-DA` / `S12`): Explain that inbound voice uses **Xiaomi Cloud ASR** via `bridge/xiaoai_poller.py` (no firmware flashing, no Bluetooth mic mode needed, requires Xiaomi account + internet).
   - **Other voice input / local ASR** (Whisper, macOS Dictation, Apple Shortcuts, webhook): Skip `xiaoai_poller.py` and invoke `python3 bridge/router.py "<text>"` directly.
   - **Outbound spoken announcements only:** Skip `bridge/` completely; only deploy `plugin/`.
5. **Preferences:** Spoken language (`zh` or `en`), per-machine `deviceLabel` (e.g., `Desktop`, `Laptop`, `Mini`), optional quiet hours (e.g., `23:00-08:00`), and preferred spoken nicknames for their repositories.

---

## 4. Step 2 — Pick the Deployment Mode Based on User Devices

| User Hardware Profile | Outbound (`plugin/`) | Inbound (`bridge/`) | Required Config Files in `~/.config/afk-vibecast/` |
|---|---|---|---|
| **A. Single machine + any HA `notify.*` speaker (announcements only)** | Install on this machine | None | `ha.env`, `llm.env` |
| **B. Multi-machine Orca + HA speaker (announcements only)** | Install on **every** Orca machine with distinct `deviceLabel` | None | `ha.env`, `llm.env` on each machine |
| **C. Single or multi-machine Orca + Idle Xiaomi AI Speaker (full bidirectional loop)** | Install on **every** Orca machine with distinct `deviceLabel` | Run **one** `bridge/xiaoai_poller.py` instance on the always-on host | Always-on host: `ha.env`, `llm.env`, `mi.env`, plus optional `hosts.json`, `aliases.json`, `webhook.env`. Other Orca hosts: `ha.env`, `llm.env` only. |
| **D. Custom ASR (Whisper / Shortcuts / CLI) + Orca** | Optional (`plugin/`) | Pipe text into `python3 bridge/router.py "<text>"` | `llm.env`, plus optional `ha.env` (for spoken ack), `hosts.json`, `aliases.json` |

> **Multi-machine rule:** Install `plugin/` on **every** Orca host so every machine announces its own completed/blocked chats; run `bridge/xiaoai_poller.py` on **only one** host to avoid duplicate voice polling. If a laptop leaves the home LAN, its outbound HA calls fail silently without blocking Orca, and the inbound router detects it as offline (`online: false`) and speaks an offline notice.

---

## 5. Step 3 — Step-by-Step Setup & Verification

### 5.1 Initialize External Config Directory (`chmod 700` / `600`)

```bash
mkdir -p ~/.config/afk-vibecast && chmod 700 ~/.config/afk-vibecast
cp examples/ha.env.example ~/.config/afk-vibecast/ha.env
cp examples/llm.env.example ~/.config/afk-vibecast/llm.env
# Copy optional templates only if needed for the user's topology:
cp examples/hosts.example.json ~/.config/afk-vibecast/hosts.json       # multi-host SSH
cp examples/aliases.example.json ~/.config/afk-vibecast/aliases.json   # spoken repo nicknames
cp examples/webhook.env.example ~/.config/afk-vibecast/webhook.env     # Bot Webhook / custom prefixes
chmod 600 ~/.config/afk-vibecast/*
```

**Config tailoring checklist for the agent:**
- **`ha.env`**: Fill `HASS_URL`, `HASS_TOKEN`, and `SPEAKER_ENTITY_ID`. Verify connectivity from the host with a read-only Home Assistant API check (`curl --noproxy '*' -sS -H "Authorization: Bearer ..." <HASS_URL>/api/`).
- **`llm.env`**: Fill `LLM_API_URL` (ends in `/v1/chat/completions` or `/v1`), `LLM_API_KEY`, `LLM_MODEL`, and optional `LLM_REASONING_EFFORT` / `LLM_EXTRA_HEADERS_JSON`.
- **`hosts.json`** (only when using 2+ Orca machines):
  - Set `local_host`, list the local host (`"transport": "local"`) and each remote host (`"transport": "ssh"`, `"ssh_target"`, `"orca_bin"`).
  - If the same repo name exists on multiple hosts (e.g., a repo cloned on both Desktop and Laptop), add it to `"default_repo_hosts"` so the router knows the default owner when the user doesn't name a machine.
- **`aliases.json`**: Run `python3 bridge/router.py --snapshot` first to see the user's real repo display names on every host, then populate colloquial/phonetic aliases under each host ID.
- **`mi.env`** (Xiaomi Cloud ASR inbound only): Prefer `uv run bridge/xiaoai_poller.py --qr-login` in the user's own terminal, then use `--list-devices`. The QR flow stores the `mi.token` outside Git. Keep `--setup` as the existing fallback for users who explicitly choose account credentials or a browser `passToken`.

### 5.2 Validate, Load, Approve, and Configure the Outbound Plugin (Per Orca Host)

```bash
# 1. Static checks & offline unit tests
"$ORCA_BIN" plugin validate ./plugin
"$ORCA_BIN" plugin check ./plugin
"$ORCA_BIN" plugin test ./plugin --json

# 2. Load as a development plugin (will report approval_required + fingerprint)
"$ORCA_BIN" plugin dev load ./plugin --json
```

**PAUSE HERE FOR USER CONSENT:** Show the user the plugin's capability list and the `--approve ap1-...` fingerprint returned by Orca. Only after the user explicitly approves, run the approval command:

```bash
"$ORCA_BIN" plugin dev load ./plugin --json --approve <fingerprint>
```

Then configure machine-specific plugin settings via worker RPC (adjust `deviceLabel`, `summaryLanguage`, and `orcaCliPath` for non-macOS hosts):

```bash
"$ORCA_BIN" plugin dev request local.afk-vibecast vibecast.setSettings \
  --data '{"deviceLabel":"Desktop","summaryLanguage":"en","summaryMode":"summary","minWorkingSeconds":3,"cooldownSeconds":15}' \
  --json

# Inspect active status and verify end-to-end TTS output on the speaker
"$ORCA_BIN" plugin dev request local.afk-vibecast vibecast.status --json
"$ORCA_BIN" plugin dev request local.afk-vibecast vibecast.testSpeak --json
```

**On additional Orca hosts (e.g., Laptop):** Copy `./plugin/` plus `~/.config/afk-vibecast/{ha.env,llm.env}` (`0600`) to the second machine, load `./plugin`, obtain the user's approval for that machine's fingerprint, set its distinct `deviceLabel`, and run `vibecast.testSpeak`.

### 5.3 Verify Inbound Multi-Host Routing (Offline First, Speaker Last)

```bash
# 1. Offline router unit tests
python3 -m unittest discover -s bridge -p 'test_*.py'

# 2. Live multi-host snapshot (confirm all online hosts, repos, and recent chats)
python3 bridge/router.py --snapshot

# 3. Dry-run LLM voice cleaning + routing (does NOT dispatch or speak)
python3 bridge/router.py --dry-run \
  "Open Claude on frontend, no wait, continue my-app and run the tests"
```

### 5.4 Connect Xiaomi Cloud ASR Poller (If Using a Xiaomi AI Speaker)

```bash
# 1. User runs interactive setup in their own terminal:
uv run bridge/xiaoai_poller.py --setup

# 2. Confirm speaker discovery
uv run bridge/xiaoai_poller.py --list-devices

# 3. Safe dry-run test: speak a command with prefix (e.g. "小鲸 ..." / "vibecast ...")
uv run bridge/xiaoai_poller.py --dry-run

# 4. Run live poller
uv run bridge/xiaoai_poller.py
```

If the user wants the poller running continuously in the background, offer to generate a user-level service unit (`~/Library/LaunchAgents/com.afk-vibecast.poller.plist` on macOS or `~/.config/systemd/user/afk-vibecast-poller.service` on Linux) pointing at `uv run <repo>/bridge/xiaoai_poller.py`.

The repository provides `scripts/install_poller_service.sh` for this setup. It refuses to install when `mi.env` has no password/passToken and no cached `mi.token`, so a failed authentication loop is not started accidentally.

---

## 6. Runtime Reference & Troubleshooting

### Inbound Voice Prefixes (Configurable in `webhook.env` or CLI flags)

| Route | Default Prefixes | Behavior |
|---|---|---|
| **Smart Multi-Host Router** *(Recommended)* | `小鲸`, `vibecast` (`VIBECAST_SMART_PREFIXES`) | Runs `bridge/router.py` across local + SSH hosts, executes `continue_chat` / `new_chat` / `new_worktree` / `bot_webhook` / `clarify`, and speaks an instant confirmation via HA. |
| **Direct Local Chat** | `对话`, `继续`, `窗口` (`VIBECAST_CHAT_PREFIXES`) | Sends directly to `ORCA_CHAT_SESSION_ID` (default `latest`) on the local host without LLM routing. |
| **Immediate Steer** | `插话`, `马上` (`VIBECAST_STEER_PREFIXES`) | Sends directly with `orca agent send --now` to steer an in-flight local chat. |
| **Bot Webhook** | `运维`, `巡检`, `ops` (`VIBECAST_WEBHOOK_PREFIXES`) | POSTs JSON directly to `ORCA_WEBHOOK_URL`. |

### Plugin Settings Reference (`plugin/orca-plugin.json`)

Key settings editable in Orca Settings or via `vibecast.setSettings`:
- `enabled` (`true`), `deviceLabel` (`"Local"`), `summaryMode` (`"summary"` | `"short"`), `summaryLanguage` (`"zh"` | `"en"`)
- `orcaCliPath` (default macOS path `/Applications/Orca.app/Contents/Resources/bin/orca` — **override on Linux/custom installs**; for `bridge/router.py`, also supports `ORCA_CLI_COMMAND` env var or `orca_bin` in `hosts.json`)
- `minWorkingSeconds` (`3`), `cooldownSeconds` (`15`), `quietHours` (`""`, e.g. `"23:00-08:00"`), `prefix` (`""`)
- `announceDone` (`true`), `announceWaiting` (`true`), `announceFailures` (`true`)
- Optional overrides: `llmEnvPath`, `llmApiUrl`, `summaryModel`, `tokenFilePath`, `haUrl`, `entityId`

### Common Issues & Fast Fixes

| Symptom | Likely Cause | Fix |
|---|---|---|
| `orca agent read` fails in plugin | Non-default Orca CLI path (e.g., Linux or custom install) | Run `command -v orca` and set `orcaCliPath` via `vibecast.setSettings` (and `orca_bin` in `hosts.json`). |
| Plugin speaks short fallback instead of 1–2 sentence summary | `llm.env` missing/unreachable, model too slow (>12s), or reasoning model exhausted tokens inside `<think>` | Verify `llm.env`, switch to a fast flash/mini model, and set `LLM_REASONING_EFFORT=low`. |
| HA call returns HTTP 404/400 | `SPEAKER_ENTITY_ID` does not support `notify/send_message` | Check Home Assistant Developer Tools → Services for `notify.send_message` with that entity; if speaker only supports `tts.speak`, add a thin HA wrapper or update `ha.ts` + `router.py`. |
| Local/LAN requests hang behind proxy | System `HTTP_PROXY` / `HTTPS_PROXY` set | Both `plugin/src/http.ts` and `bridge/router.py` already bypass system proxies; verify `HASS_URL` / `LLM_API_URL` IP, port, and firewall. |
| `xiaoai_poller.py --setup` fails login | Xiaomi account 2FA / anti-bot check | Re-run `--setup` and pick option `2` using `passToken` from `account.xiaomi.com` browser cookies. |
| Remote SSH host shows `online: false` | Host asleep, SSH key needs passphrase, or `orca_bin` path wrong | Test `ssh -o BatchMode=yes -o ConnectTimeout=3 <ssh_target> "<orca_bin> --version"`. |
| Speaker is too chatty | Short tool turns or late-night runs | Increase `minWorkingSeconds` / `cooldownSeconds`, set `quietHours`, or click status bar `VibeCast` (or run `afk-vibecast.toggle`) to mute. |

---

## 7. Repository & Maintainer Checks

If you modify code or documentation in this repository, run the full validation suite before committing:

```bash
python3 -m unittest discover -s bridge -p 'test_*.py'
"$ORCA_BIN" plugin validate ./plugin
"$ORCA_BIN" plugin check ./plugin
"$ORCA_BIN" plugin test ./plugin --json
python3 scripts/check_privacy.py
```
