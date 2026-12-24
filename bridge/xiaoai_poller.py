#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "miservice-fork>=2.9.3",
#   "aiohttp>=3.9",
#   "qrcode>=7.4",
# ]
# ///
"""Poll Xiaomi AI speaker (MiNA) ASR history and route voice commands to Orca.

Run directly with uv (no manual venv required):
    uv run bridge/xiaoai_poller.py --qr-login
    uv run bridge/xiaoai_poller.py --setup
    uv run bridge/xiaoai_poller.py --list-devices
    uv run bridge/xiaoai_poller.py --dry-run
    uv run bridge/xiaoai_poller.py

All secrets live in 0600 files outside Git (default ~/.config/afk-vibecast/):
  - ha.env       (HASS_URL, HASS_TOKEN, SPEAKER_ENTITY_ID)
  - llm.env      (LLM_API_URL, LLM_API_KEY, LLM_MODEL)
  - hosts.json   (optional multi-host local + SSH Orca cluster config)
  - aliases.json (optional spoken project aliases)
  - webhook.env  (ORCA_WEBHOOK_URL, VIBECAST_*_PREFIXES, ORCA_CHAT_SESSION_ID)
  - mi.env       (MI_USER, MI_PASS or MI_PASS_TOKEN, optional MI_DID / MI_HARDWARE)
  - mi.token     (cached MiService token)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
import qrcode
from miservice import MiAccount, MiNAService, MiTokenStore

# Allow sibling imports when executed via `uv run bridge/xiaoai_poller.py`.
_BRIDGE_DIR = str(Path(__file__).resolve().parent)
if _BRIDGE_DIR not in sys.path:
    sys.path.insert(0, _BRIDGE_DIR)

from router import (
    DEFAULT_ORCA_BIN,
    collect_cluster_snapshot,
    execute_plan,
    load_aliases,
    load_hosts_config,
    load_llm_config,
    plan_route,
    speak_via_ha,
    validate_runtime_config,
)
from device_profiles import hardware_aliases, profile_for
from poller_state import ConversationCursor
from send_webhook import DEFAULT_CONFIG_DIR, load_env_file

CONVERSATION_URL = (
    "https://userprofile.mina.mi.com/device_profile/v2/conversation"
    "?source=dialogu&hardware={hardware}&timestamp={timestamp}&limit={limit}"
)
def match_prefix(query: str, prefixes: list[str], match_all: bool) -> str | None:
    text = query.strip()
    if not text:
        return None
    if match_all:
        return text
    for prefix in prefixes:
        p = prefix.strip()
        if not p:
            continue
        if text.lower().startswith(p.lower()):
            rest = text[len(p) :].lstrip(" ，,：:、。！？!?")
            return rest or text
    return None


def pick_device(
    devices: list[dict[str, Any]],
    *,
    did: str | None = None,
    hardware: str | None = None,
) -> dict[str, Any]:
    if not devices:
        raise RuntimeError("No Xiaomi AI speaker devices found under this account")
    if did:
        for dev in devices:
            if str(dev.get("miotDID", "")) == did or str(dev.get("deviceID", "")) == did:
                return dev
    if hardware:
        candidates = hardware_aliases(hardware)
        for dev in devices:
            if str(dev.get("hardware", "")).upper() in candidates:
                return dev
    return devices[0]


async def fetch_latest_conversations(
    session: aiohttp.ClientSession,
    account: MiAccount,
    *,
    device_id: str,
    hardware: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    for attempt in range(3):
        token_data = account.token or {}
        micoapi = token_data.get("micoapi")
        user_id = token_data.get("userId")
        if not micoapi or not user_id:
            ok = await account.login("micoapi")
            if not ok or not account.token or "micoapi" not in account.token:
                raise RuntimeError("Failed to log in to Xiaomi micoapi; check credentials or 2FA")
            token_data = account.token
            micoapi = token_data["micoapi"]
            user_id = token_data["userId"]

        service_token = micoapi[1]
        url = CONVERSATION_URL.format(
            hardware=hardware,
            timestamp=int(time.time() * 1000),
            limit=limit,
        )
        headers = {
            "Cookie": f"deviceId={device_id}; serviceToken={service_token}; userId={user_id}",
            "User-Agent": "AFKVibeCast",
        }
        try:
            async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status in (401, 403):
                    await account.login("micoapi")
                    last_error = RuntimeError(f"MiNA authentication rejected with HTTP {resp.status}")
                    continue
                resp.raise_for_status()
                payload = await resp.json(content_type=None)

            raw_data = payload.get("data")
            if isinstance(raw_data, str):
                raw_data = json.loads(raw_data)
            if not isinstance(raw_data, dict):
                return []
            records = raw_data.get("records") or []
            return [r for r in records if isinstance(r, dict)]
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < 2:
                await asyncio.sleep(min(2 ** attempt, 4))
    raise RuntimeError(f"MiNA conversation request failed after retries: {last_error}") from last_error


def resolve_orca_bin() -> str:
    env_bin = os.environ.get("ORCA_CLI_COMMAND", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin
    if Path(DEFAULT_ORCA_BIN).exists():
        return DEFAULT_ORCA_BIN
    found = shutil.which("orca")
    return found or DEFAULT_ORCA_BIN


def normalize_session_id(raw_id: str) -> str:
    sid = raw_id.strip()
    if not sid or sid.lower() == "latest":
        return "latest"
    return sid if sid.startswith("orca_session_id:") else f"orca_session_id:{sid}"


def list_orca_chats(orca_bin: str, limit: int = 10) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [orca_bin, "agent", "list", "--json"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"orca exited {proc.returncode}")
    data = json.loads(proc.stdout)
    agents = data.get("result", {}).get("agents", [])
    chats = [a for a in agents if a.get("kind") == "chat"]
    chats.sort(key=lambda a: a.get("updatedAt") or 0, reverse=True)
    return chats[:limit]


def resolve_target_chat_session(orca_bin: str, configured: str) -> tuple[str, str]:
    target = normalize_session_id(configured)
    if target != "latest":
        return target, target
    chats = list_orca_chats(orca_bin, limit=5)
    if not chats:
        raise RuntimeError("No active Orca chat sessions found (kind=chat)")
    picked = chats[0]
    sid = normalize_session_id(str(picked["orcaSessionId"]))
    label = f"{picked.get('agent', 'chat')}/{picked.get('workspace', '')} ({(picked.get('title') or '')[:24]})"
    return sid, label


def send_to_orca_chat(
    orca_bin: str,
    target_spec: str,
    text: str,
    *,
    steer_now: bool = False,
) -> tuple[bool, str]:
    sid, label = resolve_target_chat_session(orca_bin, target_spec)
    cmd = [orca_bin, "agent", "send", sid, text, "--json"]
    if steer_now:
        cmd.append("--now")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return False, f"Send failed ({label}): {err[:220]}"
    try:
        res = json.loads(proc.stdout)
        req_id = res.get("result", {}).get("requestId") or res.get("id") or ""
        return True, f"Sent to {label} (requestId={req_id}, now={steer_now})"
    except Exception:
        return True, f"Sent to {label}"


def route_query(
    query: str,
    *,
    smart_prefixes: list[str],
    webhook_prefixes: list[str],
    chat_prefixes: list[str],
    steer_prefixes: list[str],
    match_all: bool,
    default_route: str,
) -> tuple[str, str, bool] | None:
    """Return (route, clean_text, steer_now) where route is 'smart', 'webhook', or 'chat'."""
    hit = match_prefix(query, smart_prefixes, False)
    if hit is not None:
        return ("smart", hit, False)
    hit = match_prefix(query, steer_prefixes, False)
    if hit is not None:
        return ("chat", hit, True)
    hit = match_prefix(query, chat_prefixes, False)
    if hit is not None:
        return ("chat", hit, False)
    hit = match_prefix(query, webhook_prefixes, False)
    if hit is not None:
        return ("webhook", hit, False)
    if match_all:
        text = query.strip()
        if text:
            return (default_route, text, False)
    return None


async def post_to_orca_webhook(
    session: aiohttp.ClientSession,
    webhook_url: str,
    *,
    speaker: str,
    text: str,
    raw_text: str,
    topic: str,
) -> tuple[int, str]:
    body = {
        "source": "vibecast",
        "speaker": speaker,
        "text": text,
        "raw_text": raw_text,
        "topic": topic,
        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    async with session.post(
        webhook_url,
        json=body,
        timeout=aiohttp.ClientTimeout(total=15),
    ) as resp:
        resp_text = await resp.text()
        return resp.status, resp_text


def interactive_setup(cfg_dir: Path) -> int:
    """Safely prompt for Xiaomi credentials without echoing password or leaving shell history."""
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)
    mi_env_path = cfg_dir / "mi.env"
    existing = load_env_file(mi_env_path)

    default_user = existing.get("MI_USER") or ""
    default_did = existing.get("MI_DID") or ""
    default_device_id = existing.get("MI_DEVICE_ID") or ""

    print("=== AFK VibeCast Xiaomi Speaker Credential Setup (0600, outside Git) ===")
    print("Auth mode:")
    print("  1) Xiaomi Account/UID + Password")
    print("  2) Xiaomi UID + passToken (no stored password, avoids 2FA prompts)")
    mode = input("Select [1/2, default 1]: ").strip() or "1"

    if mode == "2":
        user_prompt = (
            f"Xiaomi numeric UID (from 'userId' cookie, NOT phone number)"
            f"{f' [{default_user}]' if default_user else ''}: "
        )
    else:
        user_prompt = f"Xiaomi Account / Phone / UID{f' [{default_user}]' if default_user else ''}: "
    mi_user = input(user_prompt).strip() or default_user
    if not mi_user:
        print("Cancelled: MI_USER cannot be empty.", file=sys.stderr)
        return 2

    did_prompt = f"Speaker DID (optional, leave blank to auto-pick){f' [{default_did}]' if default_did else ''}: "
    mi_did = input(did_prompt).strip() or default_did

    lines = [f"MI_USER={mi_user}"]
    if mi_did:
        lines.append(f"MI_DID={mi_did}")

    if mode == "2":
        dev_prompt = (
            f"Browser 'deviceId' cookie (e.g. wb_..., required for V1: passToken)"
            f"{f' [{default_device_id}]' if default_device_id else ''}: "
        )
        mi_device_id = input(dev_prompt).strip() or default_device_id
        if mi_device_id:
            lines.append(f"MI_DEVICE_ID={mi_device_id}")
        pass_token = getpass.getpass("Enter passToken (hidden): ").strip()
        if not pass_token:
            print("Cancelled: passToken cannot be empty.", file=sys.stderr)
            return 2
        lines.append(f"MI_PASS_TOKEN={pass_token}")
    else:
        mi_pass = getpass.getpass("Enter Xiaomi password (hidden): ").strip()
        if not mi_pass:
            print("Cancelled: password cannot be empty.", file=sys.stderr)
            return 2
        lines.append(f"MI_PASS={mi_pass}")

    mi_env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(mi_env_path, 0o600)
    token_path = cfg_dir / "mi.token"
    if token_path.exists():
        token_path.unlink()
    print(f"Saved securely to {mi_env_path} (mode 0600).")
    print("Next step — verify speaker discovery:")
    print(f"  uv run {Path(__file__).resolve()} --list-devices")
    return 0


def _parse_xiaomi_json(raw_bytes: bytes) -> dict[str, Any]:
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if text.startswith("&&&START&&&"):
        text = text[11:]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected Xiaomi JSON payload: {text[:160]}")
    return data


async def qr_login(cfg_dir: Path) -> int:
    """Authenticate Xiaomi micoapi via official QR code long-polling (avoids 70016 / 2FA issues)."""
    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)
    token_path = cfg_dir / "mi.token"
    mi_env_path = cfg_dir / "mi.env"
    existing_env = load_env_file(mi_env_path)

    async with aiohttp.ClientSession() as session:
        async with session.get(
            "https://account.xiaomi.com/pass/serviceLogin?sid=micoapi&_json=true",
            ssl=False,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            sl = _parse_xiaomi_json(await resp.read())

        params = {
            "_qrsize": "240",
            "qs": sl.get("qs", "%3Fsid%3Dmicoapi%26_json%3Dtrue"),
            "callback": sl.get("callback", "https://api2.mina.mi.com/sts"),
            "_hasLogo": "false",
            "sid": "micoapi",
            "serviceParam": sl.get("serviceParam", ""),
            "_locale": "zh_CN",
            "_dc": str(int(time.time() * 1000)),
        }
        async with session.get(
            "https://account.xiaomi.com/longPolling/loginUrl",
            params=params,
            ssl=False,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            qr_data = _parse_xiaomi_json(await resp.read())

        if qr_data.get("code") != 0 or not qr_data.get("lp") or not qr_data.get("loginUrl"):
            print(f"Failed to initialize Xiaomi QR login: {qr_data}", file=sys.stderr)
            return 1

        login_url = str(qr_data["loginUrl"])
        qr_img_url = str(qr_data.get("qr") or "")
        lp_url = str(qr_data["lp"])
        timeout_sec = int(qr_data.get("timeout") or 300)

        print("=== AFK VibeCast Xiaomi QR Login (micoapi) ===")
        qr = qrcode.QRCode(border=1)
        qr.add_data(login_url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
        if qr_img_url:
            print(f"QR image URL (optional, open in browser if terminal QR is hard to scan):\n  {qr_img_url}")
        print(f"\n{qr_data.get('qrTips') or '请使用小米手机/米家/扫码工具扫描上方二维码并确认登录。'}")
        print(f"Waiting for scan confirmation (up to {timeout_sec}s)...", flush=True)

        deadline = time.monotonic() + timeout_sec
        lp_result: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            remaining = max(5.0, min(60.0, deadline - time.monotonic()))
            try:
                async with session.get(
                    lp_url,
                    ssl=False,
                    timeout=aiohttp.ClientTimeout(total=remaining),
                ) as resp:
                    payload = _parse_xiaomi_json(await resp.read())
                if payload.get("code") == 0 and payload.get("location"):
                    lp_result = payload
                    break
                if payload.get("code") not in (0, 70022, None):
                    print(f"QR login aborted by server: {payload}", file=sys.stderr)
                    return 1
            except (asyncio.TimeoutError, aiohttp.ClientError):
                continue

        if not lp_result:
            print("QR login timed out. Please re-run `--qr-login`.", file=sys.stderr)
            return 1

        user_id = str(lp_result.get("userId") or "").strip()
        pass_token = str(lp_result.get("passToken") or "").strip()
        ssecurity = str(lp_result.get("ssecurity") or "").strip()
        nonce = lp_result.get("nonce")
        location = str(lp_result.get("location") or "").strip()
        if not (user_id and ssecurity and nonce is not None and location):
            print(f"Incomplete QR login payload: keys={sorted(lp_result.keys())}", file=sys.stderr)
            return 1

        nsec = f"nonce={nonce}&{ssecurity}"
        client_sign = base64.b64encode(hashlib.sha1(nsec.encode()).digest()).decode()
        sep = "&" if "?" in location else "?"
        sts_url = f"{location}{sep}clientSign={urllib.parse.quote(client_sign)}"
        async with session.get(sts_url, ssl=False, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            service_token = ""
            if "serviceToken" in resp.cookies:
                service_token = resp.cookies["serviceToken"].value
            else:
                for c in session.cookie_jar:
                    if c.key == "serviceToken" and "mina.mi.com" in (c["domain"] or ""):
                        service_token = c.value
                        break
            if not service_token:
                for c in session.cookie_jar:
                    if c.key == "serviceToken":
                        service_token = c.value
                        break
        if not service_token:
            print("QR login confirmed, but failed to extract micoapi serviceToken.", file=sys.stderr)
            return 1

        device_id = ""
        for c in session.cookie_jar:
            if c.key == "deviceId" and c.value:
                device_id = c.value
                break
        if not device_id:
            device_id = secrets.token_hex(8).upper()

        token_obj = {
            "deviceId": device_id,
            "userId": user_id,
            "passToken": pass_token,
            "micoapi": [ssecurity, service_token],
        }
        token_path.write_text(json.dumps(token_obj, indent=2), encoding="utf-8")
        os.chmod(token_path, 0o600)

        env_lines = [f"MI_USER={user_id}", f"MI_DEVICE_ID={device_id}"]
        if existing_env.get("MI_DID"):
            env_lines.append(f"MI_DID={existing_env['MI_DID']}")
        if existing_env.get("MI_HARDWARE"):
            env_lines.append(f"MI_HARDWARE={existing_env['MI_HARDWARE']}")
        mi_env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
        os.chmod(mi_env_path, 0o600)

        print(f"\nLogin succeeded! Saved token to {token_path} and metadata to {mi_env_path} (mode 0600).")

        token_store = MiTokenStore(str(token_path))
        account = MiAccount(session, user_id, "", token_store)
        mina = MiNAService(account)
        devices = await mina.device_list()
        if devices:
            print("Discovered Xiaomi AI speakers:")
            for d in devices:
                print(
                    f"  - name={d.get('name')} | hardware={d.get('hardware')} | "
                    f"miotDID={d.get('miotDID')} | deviceID={d.get('deviceID')} | "
                    f"presence={d.get('presence')}"
                )
        else:
            print("Warning: logged in, but no speakers returned by device_list().")
        return 0


def _pick_setting(
    cli_val: str,
    env_keys: tuple[str, ...],
    file_vals: dict[str, str],
    default: str,
) -> str:
    if cli_val:
        return cli_val
    for k in env_keys:
        val = os.environ.get(k) or file_vals.get(k)
        if val:
            return val
    return default


async def run(args: argparse.Namespace) -> int:
    cfg_dir: Path = args.config_dir.expanduser()
    orca_bin = resolve_orca_bin()

    if args.list_chats:
        chats = list_orca_chats(orca_bin, limit=12)
        if not chats:
            print("No active Orca chat sessions found.")
            return 0
        for idx, c in enumerate(chats, start=1):
            print(
                f"{idx:2d}. orca_session_id:{c.get('orcaSessionId')} | "
                f"{c.get('agent'):11s} | {c.get('state'):7s} | "
                f"ws={c.get('workspace') or '-':14s} | {(c.get('title') or '')[:36]}"
            )
        return 0

    if args.setup:
        return interactive_setup(cfg_dir)

    if args.qr_login:
        return await qr_login(cfg_dir)

    wh_env = load_env_file(cfg_dir / "webhook.env")
    mi_env = load_env_file(cfg_dir / "mi.env")
    hosts_cfg = load_hosts_config(cfg_dir)
    llm_cfg = load_llm_config(
        cfg_dir,
        api_url_override=args.llm_url,
        model_override=args.router_model,
    )
    aliases = load_aliases(cfg_dir)

    mi_user = (os.environ.get("MI_USER") or mi_env.get("MI_USER") or "").strip()
    mi_pass = (os.environ.get("MI_PASS") or mi_env.get("MI_PASS") or "").strip()
    mi_pass_token = (
        os.environ.get("MI_PASS_TOKEN") or mi_env.get("MI_PASS_TOKEN") or ""
    ).strip()
    mi_device_id = (
        os.environ.get("MI_DEVICE_ID") or mi_env.get("MI_DEVICE_ID") or ""
    ).strip()
    mi_did = (args.did or os.environ.get("MI_DID") or mi_env.get("MI_DID") or "").strip()
    mi_hw = (args.hardware or os.environ.get("MI_HARDWARE") or mi_env.get("MI_HARDWARE") or "").strip()

    webhook_url = (
        os.environ.get("ORCA_WEBHOOK_URL") or wh_env.get("ORCA_WEBHOOK_URL") or ""
    ).strip()

    smart_prefix_raw = _pick_setting(
        args.smart_prefixes,
        ("VIBECAST_SMART_PREFIXES", "XIAOAI_SMART_PREFIXES"),
        wh_env,
        "小鲸,vibecast",
    )
    smart_prefixes = [p.strip() for p in smart_prefix_raw.split(",") if p.strip()]

    prefix_raw = _pick_setting(
        args.prefixes,
        ("VIBECAST_WEBHOOK_PREFIXES", "XIAOAI_PREFIXES"),
        wh_env,
        "运维,巡检,ops",
    )
    webhook_prefixes = [p.strip() for p in prefix_raw.split(",") if p.strip()]

    chat_prefix_raw = _pick_setting(
        args.chat_prefixes,
        ("VIBECAST_CHAT_PREFIXES", "XIAOAI_CHAT_PREFIXES"),
        wh_env,
        "对话,继续,窗口",
    )
    chat_prefixes = [p.strip() for p in chat_prefix_raw.split(",") if p.strip()]

    steer_prefix_raw = _pick_setting(
        "",
        ("VIBECAST_STEER_PREFIXES", "XIAOAI_STEER_PREFIXES"),
        wh_env,
        "插话,马上",
    )
    steer_prefixes = [p.strip() for p in steer_prefix_raw.split(",") if p.strip()]

    chat_session = (
        args.chat_session
        or os.environ.get("ORCA_CHAT_SESSION_ID")
        or wh_env.get("ORCA_CHAT_SESSION_ID")
        or "latest"
    ).strip()

    topic = args.topic or hosts_cfg.get("webhook_topic") or "ops"
    state_path = (args.state_file or (cfg_dir / "mi.cursor.json")).expanduser()
    config_warnings = validate_runtime_config(
        cfg_dir,
        hosts_cfg,
        llm_cfg,
        interval=args.interval,
        require_ha=not args.no_ack and not args.dry_run,
    )
    for warning in config_warnings:
        print(f"[config] {warning}", file=sys.stderr)

    token_path = cfg_dir / "mi.token"
    has_cached_token = token_path.exists()

    if not mi_user or (not mi_pass and not mi_pass_token and not has_cached_token):
        print(
            f"Missing Xiaomi speaker credentials. Run the interactive setup wizard (hidden input):\n"
            f"  uv run {Path(__file__).resolve()} --setup\n"
            f"Or create {cfg_dir / 'mi.env'} (chmod 600) based on examples/mi.env.example.",
            file=sys.stderr,
        )
        return 2

    if not args.list_devices and not args.dry_run and not webhook_url and not Path(orca_bin).exists():
        print("Neither ORCA_WEBHOOK_URL nor Orca CLI was found; check your configuration.", file=sys.stderr)
        return 2

    cfg_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg_dir, 0o700)

    if mi_pass_token and not token_path.exists():
        seed_token = {
            "deviceId": mi_device_id or secrets.token_hex(8).upper(),
            "userId": mi_user,
            "passToken": mi_pass_token,
        }
        token_path.write_text(json.dumps(seed_token, indent=2), encoding="utf-8")
        os.chmod(token_path, 0o600)

    async with aiohttp.ClientSession() as session:
        token_store = MiTokenStore(str(token_path))
        account = MiAccount(session, mi_user, mi_pass, token_store)
        mina = MiNAService(account)

        devices = await mina.device_list()
        if token_path.exists():
            os.chmod(token_path, 0o600)

        if not devices:
            print(
                "Could not fetch Xiaomi speaker list.\n"
                "  1) Check your credentials or whether Xiaomi triggered a 2FA security check;\n"
                "  2) If 2FA triggers, run `--setup` option 2 with your browser passToken.",
                file=sys.stderr,
            )
            return 1

        if args.list_devices:
            for d in devices:
                print(
                    f"name={d.get('name')} | hardware={d.get('hardware')} | "
                    f"miotDID={d.get('miotDID')} | deviceID={d.get('deviceID')} | "
                    f"presence={d.get('presence')}"
                )
            return 0

        target = pick_device(devices, did=mi_did or None, hardware=mi_hw or None)
        device_id = str(target["deviceID"])
        hardware = str(target.get("hardware") or "S12")
        profile = profile_for(hardware)
        speaker_name = str(target.get("name") or "Speaker")

        host_names = ", ".join(h["id"] for h in hosts_cfg.get("hosts", []))
        print(
            f"[ready] speaker={speaker_name} (hardware={hardware})\n"
            f"  - Smart router ({host_names}): prefixes={smart_prefixes} (model={llm_cfg['model']}, remote={'off' if args.no_remote else 'on'})\n"
            f"  - Bot webhook route: prefixes={webhook_prefixes} ({'configured' if webhook_url else 'unset'})\n"
            f"  - Direct chat route: prefixes={chat_prefixes} / steer={steer_prefixes} -> target={chat_session}\n"
            f"  - Device capabilities: native_tts={profile.native_tts}, command_tts={profile.command_tts}\n"
            f"  - Poll interval={args.interval}s, mode={'dry-run' if args.dry_run else 'live'}"
        )

        # Initialize high-water mark so historic queries are never replayed on boot.
        cursor = ConversationCursor.load(state_path)
        try:
            initial = await fetch_latest_conversations(
                session, account, device_id=device_id, hardware=hardware, limit=10
            )
            if cursor.timestamp:
                print(
                    f"[init] Restored conversation cursor timestamp={cursor.timestamp} "
                    f"identity={cursor.identity[:12]}"
                )
            elif initial:
                for record in initial:
                    cursor.advance(record)
                cursor.save(state_path)
                print(f"[init] Skipped history up to timestamp={cursor.timestamp}")
        except Exception as exc:
            print(f"[warn] Initial history check failed, using current time: {exc}", file=sys.stderr)
            if not cursor.timestamp:
                cursor.timestamp = int(time.time() * 1000)
                cursor.identity = "boot"
                cursor.save(state_path)

        while True:
            try:
                records = await fetch_latest_conversations(
                    session, account, device_id=device_id, hardware=hardware, limit=10
                )
                fresh = sorted(
                    (r for r in records if cursor.is_new(r)),
                    key=lambda r: (int(r.get("time", 0)), str(r.get("requestId") or r.get("id") or "")),
                )
                for rec in fresh:
                    ts = int(rec.get("time", 0))
                    query = str(rec.get("query") or "").strip()
                    if not query:
                        cursor.advance(rec)
                        cursor.save(state_path)
                        continue
                    try:
                        routed = route_query(
                            query,
                            smart_prefixes=smart_prefixes,
                            webhook_prefixes=webhook_prefixes,
                            chat_prefixes=chat_prefixes,
                            steer_prefixes=steer_prefixes,
                            match_all=args.all,
                            default_route=args.default_route,
                        )
                        if routed is None:
                            print(f"[ignore] ts={ts} query={query!r}")
                            continue
                        route, matched, steer_now = routed
                        print(
                            f"[match:{route}{'!' if steer_now else ''}] ts={ts} raw={query!r} -> task={matched!r}"
                        )
                        if not args.dry_run and not args.no_ack:
                            processing_ack = {
                                "smart": "收到，正在分析并派发。",
                                "chat": "收到，正在发送到当前对话。",
                                "webhook": "收到，正在转交运维机器人。",
                            }.get(route, "收到，正在处理。")
                            ack_ok, ack_detail = await asyncio.to_thread(
                                speak_via_ha, processing_ack, cfg_dir
                            )
                            if not ack_ok:
                                print(f"[warn] processing acknowledgement failed: {ack_detail}", file=sys.stderr)
                        if route == "smart":
                            def _run_smart() -> dict[str, Any]:
                                snap = collect_cluster_snapshot(
                                    hosts_cfg,
                                    orca_bin,
                                    include_remote=not args.no_remote,
                                )
                                plan = plan_route(
                                    matched,
                                    snap,
                                    aliases,
                                    hosts_cfg,
                                    llm_cfg,
                                    timeout=float(llm_cfg.get("router_timeout_seconds", 45.0)),
                                )
                                return execute_plan(
                                    plan,
                                    snap,
                                    cfg_dir=cfg_dir,
                                    hosts_cfg=hosts_cfg,
                                    orca_bin=orca_bin,
                                    dry_run=args.dry_run,
                                    speak_ack=False,
                                )

                            res = await asyncio.to_thread(_run_smart)
                            print(f"[smart] {json.dumps(res, ensure_ascii=False)[:320]}")
                        elif args.dry_run:
                            pass
                        elif route == "chat":
                            ok, detail = await asyncio.to_thread(
                                send_to_orca_chat,
                                orca_bin,
                                chat_session,
                                matched,
                                steer_now=steer_now,
                            )
                            if ok:
                                print(f"[sent:chat] {detail}")
                            else:
                                print(f"[error:chat] {detail}", file=sys.stderr)
                        else:
                            if not webhook_url:
                                print("[error:webhook] ORCA_WEBHOOK_URL is not configured", file=sys.stderr)
                            else:
                                status, resp_text = await post_to_orca_webhook(
                                    session,
                                    webhook_url,
                                    speaker=speaker_name,
                                    text=matched,
                                    raw_text=query,
                                    topic=topic,
                                )
                                if 200 <= status < 300:
                                    print(f"[sent:webhook] Orca Webhook HTTP {status}")
                                else:
                                    print(
                                        f"[error:webhook] Orca Webhook HTTP {status}: {resp_text[:200]}",
                                        file=sys.stderr,
                                    )
                    finally:
                        cursor.advance(rec)
                        cursor.save(state_path)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[poll-error] {exc}", file=sys.stderr)

            await asyncio.sleep(args.interval)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="AFK VibeCast: poll Xiaomi AI speaker ASR history and route commands to Orca"
    )
    parser.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument("--did", default="", help="Optional Xiaomi speaker DID")
    parser.add_argument("--hardware", default="", help="Optional speaker hardware code (e.g. S12)")
    parser.add_argument("--smart-prefixes", default="", help="Smart multi-host router trigger prefixes")
    parser.add_argument("--prefixes", default="", help="Bot Webhook trigger prefixes")
    parser.add_argument("--chat-prefixes", default="", help="Direct Orca chat trigger prefixes")
    parser.add_argument("--llm-url", default="", help="Override OpenAI-compatible Chat Completions URL")
    parser.add_argument("--router-model", default="", help="Override router LLM model ID")
    parser.add_argument("--no-remote", action="store_true", help="Disable remote SSH host discovery")
    parser.add_argument("--no-ack", action="store_true", help="Disable spoken acknowledgement via HA")
    parser.add_argument(
        "--chat-session",
        default="",
        help="Target Orca chat session (orca_session_id:... or 'latest')",
    )
    parser.add_argument(
        "--default-route",
        choices=("smart", "chat", "webhook"),
        default="smart",
        help="Default route when --all is enabled (default: smart)",
    )
    parser.add_argument("--topic", default="", help="Override Webhook subject-from topic")
    parser.add_argument("--interval", type=float, default=1.5, help="Poll interval seconds (default: 1.5)")
    parser.add_argument(
        "--state-file",
        type=Path,
        default=None,
        help="Persistent MiNA cursor path (default: <config-dir>/mi.cursor.json)",
    )
    parser.add_argument("--all", action="store_true", help="Route every utterance without prefix matching")
    parser.add_argument("--dry-run", action="store_true", help="Log matched utterances without dispatching")
    parser.add_argument("--list-devices", action="store_true", help="List speakers under Xiaomi account")
    parser.add_argument("--list-chats", action="store_true", help="List recent Orca chat sessions")
    parser.add_argument("--qr-login", action="store_true", help="Log in to Xiaomi micoapi via QR code scan (recommended)")
    parser.add_argument("--setup", action="store_true", help="Interactive Xiaomi credential setup (0600)")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n[stopped] Poller exited.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
