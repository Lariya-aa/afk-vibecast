#!/usr/bin/env python3
"""Multi-host voice intent router for AFK VibeCast.

Collects live Orca repositories and recent chats across the local machine and
optional SSH hosts configured in ~/.config/afk-vibecast/hosts.json, cleans and
routes spoken input through any OpenAI-compatible Chat Completions API,
dispatches the matched Orca action, and sends a spoken acknowledgement back via
Home Assistant.

Usage:
    python3 bridge/router.py --snapshot
    python3 bridge/router.py --dry-run "Open Codex on my-app, no wait, continue the api-server chat"
    python3 bridge/router.py "Continue my-app and run the unit tests"
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from prompts import DEFAULT_ALIASES, ENTRY_ROUTER_SYSTEM_PROMPT
from send_webhook import DEFAULT_CONFIG_DIR, load_env_file, post_webhook

DEFAULT_ORCA_BIN = "/Applications/Orca.app/Contents/Resources/bin/orca"
DEFAULT_LLM_API_URL = "http://127.0.0.1:11434/v1/chat/completions"
DEFAULT_LLM_MODEL = "gpt-4o-mini"
DEFAULT_LLM_ROUTER_TIMEOUT_SECONDS = 45.0

# Direct opener that ignores system HTTP_PROXY for loopback & LAN targets.
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_SPEECH_LOCK = threading.Lock()


def resolve_orca_bin() -> str:
    env_bin = os.environ.get("ORCA_CLI_COMMAND", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin
    if Path(DEFAULT_ORCA_BIN).exists():
        return DEFAULT_ORCA_BIN
    return shutil.which("orca") or DEFAULT_ORCA_BIN


def load_hosts_config(cfg_dir: Path) -> dict[str, Any]:
    default_cfg: dict[str, Any] = {
        "local_host": "local",
        "default_new_chat_host": "local",
        "default_new_chat_repo": "",
        "hosts": [
            {
                "id": "local",
                "label": "Local",
                "transport": "local",
            }
        ],
        "default_repo_hosts": {},
        "webhook_label": "Ops Bot",
        "webhook_topic": "ops",
    }
    hosts_path = cfg_dir / "hosts.json"
    if not hosts_path.exists():
        return default_cfg
    try:
        raw = json.loads(hosts_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_cfg
        hosts = raw.get("hosts")
        if not isinstance(hosts, list) or not hosts:
            return default_cfg
        normalized_hosts: list[dict[str, Any]] = []
        for h in hosts:
            if not isinstance(h, dict):
                continue
            hid = str(h.get("id") or "").strip()
            if not hid:
                continue
            transport = str(h.get("transport") or "local").strip().lower()
            entry: dict[str, Any] = {
                "id": hid,
                "label": str(h.get("label") or hid).strip(),
                "transport": "ssh" if transport == "ssh" else "local",
            }
            if entry["transport"] == "ssh":
                entry["ssh_target"] = str(h.get("ssh_target") or hid).strip()
                entry["orca_bin"] = str(h.get("orca_bin") or DEFAULT_ORCA_BIN).strip()
            else:
                if h.get("orca_bin"):
                    entry["orca_bin"] = str(h["orca_bin"]).strip()
            normalized_hosts.append(entry)
        if not normalized_hosts:
            return default_cfg
        local_host = str(raw.get("local_host") or "").strip()
        if not local_host:
            local_entry = next(
                (h for h in normalized_hosts if h["transport"] == "local"),
                normalized_hosts[0],
            )
            local_host = local_entry["id"]
        default_repo_hosts = raw.get("default_repo_hosts")
        if not isinstance(default_repo_hosts, dict):
            default_repo_hosts = {}
        default_new_chat_host = str(raw.get("default_new_chat_host") or "").strip() or local_host
        default_new_chat_repo = str(raw.get("default_new_chat_repo") or "").strip()
        return {
            "local_host": local_host,
            "default_new_chat_host": default_new_chat_host,
            "default_new_chat_repo": default_new_chat_repo,
            "hosts": normalized_hosts,
            "default_repo_hosts": {
                str(k): str(v) for k, v in default_repo_hosts.items() if str(k).strip() and str(v).strip()
            },
            "webhook_label": str(raw.get("webhook_label") or "Ops Bot").strip(),
            "webhook_topic": str(raw.get("webhook_topic") or "ops").strip(),
        }
    except Exception as exc:
        print(f"[warn] Failed to load hosts.json, falling back to local host: {exc}", file=sys.stderr)
        return default_cfg


def load_llm_config(
    cfg_dir: Path,
    *,
    api_url_override: str = "",
    model_override: str = "",
) -> dict[str, Any]:
    llm_env = load_env_file(cfg_dir / "llm.env")
    api_url = (
        api_url_override
        or os.environ.get("LLM_API_URL")
        or llm_env.get("LLM_API_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or DEFAULT_LLM_API_URL
    ).strip()
    if api_url and not api_url.rstrip("/").endswith("/chat/completions") and api_url.rstrip("/").endswith("/v1"):
        api_url = api_url.rstrip("/") + "/chat/completions"

    api_key = (
        os.environ.get("LLM_API_KEY")
        or llm_env.get("LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()

    model = (
        model_override
        or os.environ.get("LLM_MODEL")
        or llm_env.get("LLM_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or DEFAULT_LLM_MODEL
    ).strip()

    reasoning_effort = (
        os.environ.get("LLM_REASONING_EFFORT")
        or llm_env.get("LLM_REASONING_EFFORT")
        or ""
    ).strip()

    router_timeout_raw = (
        os.environ.get("LLM_ROUTER_TIMEOUT_SECONDS")
        or llm_env.get("LLM_ROUTER_TIMEOUT_SECONDS")
        or str(DEFAULT_LLM_ROUTER_TIMEOUT_SECONDS)
    ).strip()
    try:
        router_timeout_seconds = float(router_timeout_raw)
    except ValueError:
        router_timeout_seconds = DEFAULT_LLM_ROUTER_TIMEOUT_SECONDS
        print(
            f"[warn] Ignoring invalid LLM_ROUTER_TIMEOUT_SECONDS: {router_timeout_raw!r}",
            file=sys.stderr,
        )

    extra_headers: dict[str, str] = {}
    raw_headers = (
        os.environ.get("LLM_EXTRA_HEADERS_JSON")
        or llm_env.get("LLM_EXTRA_HEADERS_JSON")
        or ""
    ).strip()
    if raw_headers:
        try:
            parsed = json.loads(raw_headers)
            if isinstance(parsed, dict):
                extra_headers = {str(k): str(v) for k, v in parsed.items()}
        except Exception as exc:
            print(f"[warn] Ignoring invalid LLM_EXTRA_HEADERS_JSON: {exc}", file=sys.stderr)

    return {
        "api_url": api_url,
        "api_key": api_key,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "router_timeout_seconds": router_timeout_seconds,
        "extra_headers": extra_headers,
    }


def validate_runtime_config(
    cfg_dir: Path,
    hosts_cfg: dict[str, Any],
    llm_cfg: dict[str, Any],
    *,
    interval: float,
    require_ha: bool = False,
) -> list[str]:
    """Return actionable startup warnings without exposing secret values."""

    warnings: list[str] = []
    if interval <= 0:
        warnings.append("poll interval must be greater than zero")

    try:
        router_timeout_seconds = float(
            llm_cfg.get("router_timeout_seconds", DEFAULT_LLM_ROUTER_TIMEOUT_SECONDS)
        )
    except (TypeError, ValueError):
        router_timeout_seconds = DEFAULT_LLM_ROUTER_TIMEOUT_SECONDS
    if router_timeout_seconds <= 0:
        warnings.append("LLM_ROUTER_TIMEOUT_SECONDS must be greater than zero")

    llm_url = str(llm_cfg.get("api_url") or "").strip()
    parsed_llm = urlparse(llm_url)
    if parsed_llm.scheme not in ("http", "https") or not parsed_llm.netloc:
        warnings.append("LLM_API_URL must be an absolute http or https URL")

    hosts = hosts_cfg.get("hosts")
    if not isinstance(hosts, list) or not hosts:
        warnings.append("hosts.json has no usable hosts; local fallback will be used")

    if not cfg_dir.exists():
        warnings.append(f"configuration directory does not exist yet: {cfg_dir}")

    if require_ha:
        ha_env = load_env_file(cfg_dir / "ha.env")
        ha_url = (os.environ.get("HASS_URL") or ha_env.get("HASS_URL") or "").strip()
        token = (os.environ.get("HASS_TOKEN") or ha_env.get("HASS_TOKEN") or "").strip()
        entity_id = (
            os.environ.get("SPEAKER_ENTITY_ID")
            or os.environ.get("XIAOAI_ENTITY_ID")
            or ha_env.get("SPEAKER_ENTITY_ID")
            or ha_env.get("XIAOAI_ENTITY_ID")
            or ""
        ).strip()
        if not ha_url or not token or not entity_id:
            warnings.append("HA acknowledgement is enabled but ha.env is missing HASS_URL, HASS_TOKEN, or SPEAKER_ENTITY_ID")
        elif urlparse(ha_url).scheme not in ("http", "https") or not urlparse(ha_url).netloc:
            warnings.append("HASS_URL must be an absolute http or https URL")
    return warnings


def load_aliases(cfg_dir: Path) -> dict[str, dict[str, list[str]]]:
    merged: dict[str, dict[str, list[str]]] = {
        host: {repo: list(words) for repo, words in mapping.items()}
        for host, mapping in DEFAULT_ALIASES.items()
    }
    custom_path = cfg_dir / "aliases.json"
    if custom_path.exists():
        try:
            custom = json.loads(custom_path.read_text(encoding="utf-8"))
            if isinstance(custom, dict):
                for host, mapping in custom.items():
                    if isinstance(mapping, dict):
                        merged.setdefault(host, {})
                        for repo, words in mapping.items():
                            if isinstance(words, list):
                                merged[host][repo] = [str(w) for w in words if str(w).strip()]
        except Exception as exc:
            print(f"[warn] Failed to read aliases.json, using defaults: {exc}", file=sys.stderr)
    return merged


def _repo_display_name(repo: dict[str, Any]) -> str:
    name = (repo.get("displayName") or repo.get("name") or "").strip()
    if name:
        return name
    path = str(repo.get("path") or "").rstrip("/")
    if path == str(Path.home()).rstrip("/"):
        return "~"
    return Path(path).name or path


def _normalize_session_id(raw_id: str) -> str:
    sid = raw_id.strip()
    return sid if sid.startswith("orca_session_id:") else f"orca_session_id:{sid}"


def _fetch_local_host(host_cfg: dict[str, Any], orca_bin: str, max_chats: int = 10) -> dict[str, Any]:
    host_id = host_cfg["id"]
    label = host_cfg.get("label") or host_id
    resolved_bin = host_cfg.get("orca_bin") or orca_bin
    repos: list[dict[str, Any]] = []
    chats: list[dict[str, Any]] = []
    try:
        r_proc = subprocess.run(
            [resolved_bin, "repo", "list", "--json"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        if r_proc.returncode == 0:
            raw_repos = json.loads(r_proc.stdout).get("result", {}).get("repos", [])
            for r in raw_repos:
                repos.append(
                    {
                        "id": r.get("id"),
                        "name": _repo_display_name(r),
                        "kind": r.get("kind"),
                        "path": r.get("path"),
                    }
                )

        a_proc = subprocess.run(
            [resolved_bin, "agent", "list", "--json"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        if a_proc.returncode == 0:
            raw_agents = json.loads(a_proc.stdout).get("result", {}).get("agents", [])
            raw_agents.sort(key=lambda a: a.get("updatedAt") or 0, reverse=True)
            for a in raw_agents[:max_chats]:
                sid = a.get("orcaSessionId")
                if not sid:
                    continue
                chats.append(
                    {
                        "session_id": _normalize_session_id(str(sid)),
                        "kind": a.get("kind"),
                        "agent": a.get("agent"),
                        "state": a.get("state"),
                        "repo": a.get("repo") or a.get("workspace") or "",
                        "workspace": a.get("workspace") or "",
                        "title": (a.get("title") or "")[:60],
                        "updated_at": a.get("updatedAt") or 0,
                    }
                )
        return {
            "host": host_id,
            "label": label,
            "transport": "local",
            "online": True,
            "repos": repos,
            "chats": chats,
        }
    except Exception as exc:
        return {
            "host": host_id,
            "label": label,
            "transport": "local",
            "online": False,
            "error": str(exc),
            "repos": [],
            "chats": [],
        }


def _fetch_ssh_host(host_cfg: dict[str, Any], max_chats: int = 10) -> dict[str, Any]:
    host_id = host_cfg["id"]
    label = host_cfg.get("label") or host_id
    ssh_target = host_cfg.get("ssh_target") or host_id
    remote_orca = host_cfg.get("orca_bin") or DEFAULT_ORCA_BIN
    remote_py = (
        "import json, pathlib, subprocess\n"
        f"orca = {remote_orca!r}\n"
        "home = str(pathlib.Path.home()).rstrip('/')\n"
        "def run(args):\n"
        "  p = subprocess.run([orca] + args, capture_output=True, text=True, timeout=5)\n"
        "  return json.loads(p.stdout) if p.returncode == 0 else {}\n"
        "raw_repos = run(['repo', 'list', '--json']).get('result', {}).get('repos', [])\n"
        "repos = []\n"
        "for r in raw_repos:\n"
        "  path = str(r.get('path') or '').rstrip('/')\n"
        "  name = (r.get('displayName') or r.get('name') or '').strip() or ('~' if path == home else pathlib.Path(path).name)\n"
        "  repos.append({'id': r.get('id'), 'name': name, 'kind': r.get('kind'), 'path': r.get('path')})\n"
        "raw_agents = run(['agent', 'list', '--json']).get('result', {}).get('agents', [])\n"
        "raw_agents.sort(key=lambda a: a.get('updatedAt') or 0, reverse=True)\n"
        "chats = []\n"
        f"for a in raw_agents[:{int(max_chats)}]:\n"
        "  sid = a.get('orcaSessionId')\n"
        "  if not sid: continue\n"
        "  sid = sid if str(sid).startswith('orca_session_id:') else f'orca_session_id:{sid}'\n"
        "  chats.append({'session_id': sid, 'kind': a.get('kind'), 'agent': a.get('agent'), 'state': a.get('state'), 'repo': a.get('repo') or a.get('workspace') or '', 'workspace': a.get('workspace') or '', 'title': (a.get('title') or '')[:60], 'updated_at': a.get('updatedAt') or 0})\n"
        f"print(json.dumps({{'host': {host_id!r}, 'label': {label!r}, 'transport': 'ssh', 'ssh_target': {ssh_target!r}, 'orca_bin': orca, 'online': True, 'repos': repos, 'chats': chats}}, ensure_ascii=False))\n"
    )
    try:
        proc = subprocess.run(
            [
                "ssh",
                "-o",
                "ConnectTimeout=2",
                "-o",
                "BatchMode=yes",
                ssh_target,
                "python3",
                "-",
            ],
            input=remote_py,
            capture_output=True,
            text=True,
            timeout=7,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            err = (proc.stderr or proc.stdout or f"ssh exit {proc.returncode}").strip()
            return {
                "host": host_id,
                "label": label,
                "transport": "ssh",
                "ssh_target": ssh_target,
                "orca_bin": remote_orca,
                "online": False,
                "error": err[:160],
                "repos": [],
                "chats": [],
            }
        return json.loads(proc.stdout)
    except Exception as exc:
        return {
            "host": host_id,
            "label": label,
            "transport": "ssh",
            "ssh_target": ssh_target,
            "orca_bin": remote_orca,
            "online": False,
            "error": str(exc),
            "repos": [],
            "chats": [],
        }


def collect_cluster_snapshot(
    hosts_cfg: dict[str, Any],
    orca_bin: str | None = None,
    *,
    include_remote: bool = True,
    max_chats: int = 10,
) -> dict[str, dict[str, Any]]:
    resolved_bin = orca_bin or resolve_orca_bin()
    host_entries: list[dict[str, Any]] = hosts_cfg.get("hosts", [])
    results: dict[str, dict[str, Any]] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(host_entries))) as pool:
        future_map: dict[concurrent.futures.Future[dict[str, Any]], str] = {}
        for h in host_entries:
            hid = h["id"]
            if h.get("transport") == "ssh":
                if not include_remote:
                    results[hid] = {
                        "host": hid,
                        "label": h.get("label") or hid,
                        "transport": "ssh",
                        "ssh_target": h.get("ssh_target") or hid,
                        "orca_bin": h.get("orca_bin") or DEFAULT_ORCA_BIN,
                        "online": False,
                        "error": "disabled",
                        "repos": [],
                        "chats": [],
                    }
                    continue
                fut = pool.submit(_fetch_ssh_host, h, max_chats)
            else:
                fut = pool.submit(_fetch_local_host, h, resolved_bin, max_chats)
            future_map[fut] = hid

        for fut, hid in future_map.items():
            results[hid] = fut.result()

    return results


def extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw_text, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        obj = json.loads(cleaned[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"Could not parse router JSON output: {cleaned[:200]}")


def _match_repo_by_spec(repos: list[dict[str, Any]], spec: str) -> dict[str, Any] | None:
    target = spec.strip()
    if not target:
        return None
    target_lower = target.lower()
    target_path = target.rstrip("/")
    for r in repos:
        if str(r.get("name") or "").strip().lower() == target_lower:
            return r
    for r in repos:
        r_path = str(r.get("path") or "").strip().rstrip("/")
        if r_path and target_path and r_path == target_path:
            return r
    return None


def _spoken_repo_name(name: str) -> str:
    return "家目录" if name.strip() == "~" else name


def validate_plan(
    plan: dict[str, Any],
    snapshot: dict[str, dict[str, Any]],
    *,
    local_host: str | None = None,
    default_new_chat_host: str | None = None,
    default_new_chat_repo: str = "",
    webhook_label: str = "Ops Bot",
) -> dict[str, Any]:
    """Ensure LLM-produced host/session_id/repo_id actually exist in live snapshot."""
    action = str(plan.get("action") or "clarify").strip()
    host = plan.get("host")
    if not isinstance(host, str) or host not in snapshot:
        host = None

    normalized = {
        "action": action,
        "host": host,
        "session_id": plan.get("session_id"),
        "repo_id": plan.get("repo_id"),
        "repo_name": plan.get("repo_name"),
        "agent": plan.get("agent"),
        "steer_now": bool(plan.get("steer_now", False)),
        "prompt": str(plan.get("prompt") or "").strip(),
        "ack_speech": str(plan.get("ack_speech") or "").strip(),
        "clarify_speech": plan.get("clarify_speech"),
    }

    if action == "bot_webhook":
        normalized["host"] = local_host or next(iter(snapshot.keys()), None)
        if not normalized["ack_speech"]:
            normalized["ack_speech"] = f"收到，已转交 {webhook_label} 处理。"
        return normalized

    if action == "clarify":
        if not normalized["clarify_speech"]:
            normalized["clarify_speech"] = "没听清要发给哪台电脑或哪个项目，请再说一次。"
        return normalized

    if not host and action in ("new_chat", "new_worktree") and default_new_chat_repo:
        fallback_host = default_new_chat_host or local_host
        if fallback_host and fallback_host in snapshot:
            host = fallback_host
            normalized["host"] = host

    if not host or host not in snapshot:
        host_labels = " / ".join(str(d.get("label") or k) for k, d in snapshot.items())
        normalized["action"] = "clarify"
        normalized["clarify_speech"] = f"没有匹配到目标设备，请说明发给 {host_labels or '目标主机'}。"
        return normalized

    host_data = snapshot[host]
    host_label = str(host_data.get("label") or host)
    if not host_data.get("online"):
        normalized["action"] = "clarify"
        normalized["clarify_speech"] = f"{host_label} 当前离线或休眠，暂时无法派发任务。"
        return normalized

    if action == "continue_chat":
        raw_sid = str(normalized.get("session_id") or "").strip()
        if raw_sid:
            sid = _normalize_session_id(raw_sid)
            matched = next(
                (c for c in host_data.get("chats", []) if c.get("session_id") == sid),
                None,
            )
            if matched:
                normalized["session_id"] = sid
                if not normalized["ack_speech"]:
                    normalized["ack_speech"] = f"收到，已续聊{host_label}的{matched.get('repo') or '对话'}。"
                return normalized
        normalized["action"] = "clarify"
        normalized["clarify_speech"] = "没有找到对应的打开对话，你可以说明要新开对话还是指定项目名。"
        return normalized

    if action in ("new_chat", "new_worktree"):
        repos = host_data.get("repos", [])
        repo_id = str(normalized.get("repo_id") or "").strip()
        repo_name = str(normalized.get("repo_name") or "").strip()
        matched_repo = next((r for r in repos if str(r.get("id")) == repo_id), None) if repo_id else None
        if not matched_repo and repo_name:
            matched_repo = _match_repo_by_spec(repos, repo_name)
        if not matched_repo and not repo_id and not repo_name and default_new_chat_repo:
            matched_repo = _match_repo_by_spec(repos, default_new_chat_repo)
        if matched_repo:
            normalized["repo_id"] = matched_repo["id"]
            normalized["repo_name"] = matched_repo["name"]
            normalized["repo_path"] = matched_repo["path"]
            normalized["repo_kind"] = matched_repo["kind"]
            if action == "new_worktree" and matched_repo.get("kind") != "git":
                normalized["action"] = "new_chat"
            if not normalized["ack_speech"]:
                spoken_repo = _spoken_repo_name(str(matched_repo["name"]))
                normalized["ack_speech"] = f"收到，已在{host_label}的{spoken_repo}开启新对话。"
            return normalized

        normalized["action"] = "clarify"
        normalized["clarify_speech"] = "没有在目标电脑上找到这个项目仓库，请核对项目名称。"
        return normalized

    normalized["action"] = "clarify"
    normalized["clarify_speech"] = "没有识别出可执行动作，请换个说法再试。"
    return normalized


def plan_route(
    raw_text: str,
    snapshot: dict[str, dict[str, Any]],
    aliases: dict[str, dict[str, list[str]]],
    hosts_cfg: dict[str, Any],
    llm_cfg: dict[str, Any],
    *,
    timeout: float = DEFAULT_LLM_ROUTER_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    default_new_chat_host = hosts_cfg.get("default_new_chat_host") or hosts_cfg.get("local_host")
    default_new_chat_repo = hosts_cfg.get("default_new_chat_repo") or ""
    context_payload = {
        "hosts_and_repos": {
            host: {
                "label": data.get("label", host),
                "online": data.get("online", False),
                "repos": data.get("repos", []),
                "aliases": aliases.get(host, {}),
            }
            for host, data in snapshot.items()
        },
        "default_repo_hosts": hosts_cfg.get("default_repo_hosts", {}),
        "default_new_chat_host": default_new_chat_host,
        "default_new_chat_repo": default_new_chat_repo,
        "webhook_label": hosts_cfg.get("webhook_label", "Ops Bot"),
        "recent_chats": {host: data.get("chats", []) for host, data in snapshot.items()},
        "raw_text": raw_text,
    }

    payload_obj: dict[str, Any] = {
        "model": llm_cfg["model"],
        "messages": [
            {"role": "system", "content": ENTRY_ROUTER_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(context_payload, ensure_ascii=False)},
        ],
        "temperature": 0.1,
        "max_tokens": 1536,
    }
    if llm_cfg.get("reasoning_effort"):
        payload_obj["reasoning_effort"] = llm_cfg["reasoning_effort"]

    headers: dict[str, str] = {"Content-Type": "application/json; charset=utf-8"}
    if llm_cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {llm_cfg['api_key']}"
    headers.update(llm_cfg.get("extra_headers") or {})

    req = urllib.request.Request(
        llm_cfg["api_url"],
        data=json.dumps(payload_obj, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
    raw_plan = extract_json_object(content)
    return validate_plan(
        raw_plan,
        snapshot,
        local_host=hosts_cfg.get("local_host"),
        default_new_chat_host=default_new_chat_host,
        default_new_chat_repo=default_new_chat_repo,
        webhook_label=hosts_cfg.get("webhook_label", "Ops Bot"),
    )


def speak_via_ha(message: str, cfg_dir: Path = DEFAULT_CONFIG_DIR) -> tuple[bool, str]:
    with _SPEECH_LOCK:
        ha_env = load_env_file(cfg_dir / "ha.env")
        ha_url = (os.environ.get("HASS_URL") or ha_env.get("HASS_URL") or "").strip().rstrip("/")
        token = (os.environ.get("HASS_TOKEN") or ha_env.get("HASS_TOKEN") or "").strip()
        entity_id = (
            os.environ.get("SPEAKER_ENTITY_ID")
            or os.environ.get("XIAOAI_ENTITY_ID")
            or ha_env.get("SPEAKER_ENTITY_ID")
            or ha_env.get("XIAOAI_ENTITY_ID")
            or ""
        ).strip()
        if not ha_url or not token or not entity_id:
            return False, "ha.env must define HASS_URL, HASS_TOKEN, and SPEAKER_ENTITY_ID"

        body = json.dumps({"entity_id": entity_id, "message": message}, ensure_ascii=False).encode(
            "utf-8"
        )
        req = urllib.request.Request(
            f"{ha_url}/api/services/notify/send_message",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        try:
            with _DIRECT_OPENER.open(req, timeout=8) as resp:
                return (200 <= resp.status < 300), f"HTTP {resp.status}"
        except Exception as exc:
            return False, str(exc)


def _run_orca_command(
    host_data: dict[str, Any],
    orca_args: list[str],
    *,
    orca_bin: str,
    timeout: float = 25.0,
) -> tuple[bool, str]:
    if host_data.get("transport") != "ssh":
        proc = subprocess.run(
            [orca_bin, *orca_args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    else:
        ssh_target = str(host_data.get("ssh_target") or host_data.get("host"))
        remote_orca = str(host_data.get("orca_bin") or DEFAULT_ORCA_BIN)
        remote_runner = (
            "import json, subprocess, sys; "
            "a = json.loads(sys.stdin.read()); "
            f"p = subprocess.run([{remote_orca!r}] + a, capture_output=True, text=True); "
            "sys.stdout.write(p.stdout); sys.stderr.write(p.stderr); sys.exit(p.returncode)"
        )
        proc = subprocess.run(
            [
                "ssh",
                "-o",
                "ConnectTimeout=3",
                "-o",
                "BatchMode=yes",
                ssh_target,
                f"python3 -c {shlex.quote(remote_runner)}",
            ],
            input=json.dumps(orca_args, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    output = (proc.stdout or proc.stderr or "").strip()
    return proc.returncode == 0, output


def execute_plan(
    plan: dict[str, Any],
    snapshot: dict[str, dict[str, Any]],
    *,
    cfg_dir: Path = DEFAULT_CONFIG_DIR,
    hosts_cfg: dict[str, Any] | None = None,
    orca_bin: str | None = None,
    dry_run: bool = False,
    speak_ack: bool = True,
) -> dict[str, Any]:
    action = plan["action"]
    host = plan.get("host")
    resolved_bin = orca_bin or resolve_orca_bin()
    topic = (hosts_cfg or {}).get("webhook_topic") or "ops"

    if action == "clarify":
        msg = str(plan.get("clarify_speech") or "没听清具体项目，请再说一次。")
        ack_res = (True, "dry-run") if (dry_run or not speak_ack) else speak_via_ha(msg, cfg_dir)
        return {"ok": False, "action": "clarify", "spoken": msg, "ack": ack_res}

    if dry_run:
        return {"ok": True, "dry_run": True, "plan": plan}

    if action == "bot_webhook":
        wh_env = load_env_file(cfg_dir / "webhook.env")
        webhook_url = (
            os.environ.get("ORCA_WEBHOOK_URL") or wh_env.get("ORCA_WEBHOOK_URL") or ""
        ).strip()
        if not webhook_url:
            return {"ok": False, "error": "ORCA_WEBHOOK_URL is not configured"}
        status, body = post_webhook(webhook_url, plan["prompt"], topic=topic)
        ok = 200 <= status < 300
        if ok and speak_ack and plan.get("ack_speech"):
            speak_via_ha(plan["ack_speech"], cfg_dir)
        return {"ok": ok, "action": action, "status": status, "detail": body[:200]}

    host_data = snapshot.get(str(host), {})

    if action == "continue_chat":
        sid = str(plan["session_id"])
        chats = host_data.get("chats", [])
        meta = next((c for c in chats if c.get("session_id") == sid), {})
        if meta.get("kind") == "terminal":
            ok_show, out_show = _run_orca_command(
                host_data, ["agent", "show", sid, "--json"], orca_bin=resolved_bin
            )
            handle = None
            if ok_show:
                try:
                    places = json.loads(out_show).get("result", {}).get("places", [])
                    if places:
                        handle = places[0].get("terminalHandle") or places[0].get("handle")
                except Exception:
                    handle = None
            if not handle:
                return {"ok": False, "error": f"No active terminal handle for {sid}"}
            args = [
                "orchestration",
                "send",
                "--to",
                str(handle),
                "--type",
                "dispatch",
                "--subject",
                "AFK VibeCast",
                "--body",
                plan["prompt"],
                "--json",
            ]
        else:
            args = ["agent", "send", sid, plan["prompt"], "--json"]
            if plan.get("steer_now"):
                args.append("--now")
        ok, out = _run_orca_command(host_data, args, orca_bin=resolved_bin)
        if ok and speak_ack and plan.get("ack_speech"):
            speak_via_ha(plan["ack_speech"], cfg_dir)
        elif not ok and speak_ack:
            speak_via_ha("派发对话失败，请在电脑上查看日志。", cfg_dir)
        return {"ok": ok, "action": action, "host": host, "session_id": sid, "detail": out[:300]}

    if action == "new_chat":
        agent = plan.get("agent") or "codex"
        repo_path = str(plan.get("repo_path") or "")
        args = [
            "agent",
            "launch",
            "--agent",
            str(agent),
            "--worktree",
            f"path:{repo_path}",
            "--prompt",
            plan["prompt"],
            "--json",
        ]
        ok, out = _run_orca_command(host_data, args, orca_bin=resolved_bin)
        if ok and speak_ack and plan.get("ack_speech"):
            speak_via_ha(plan["ack_speech"], cfg_dir)
        elif not ok and speak_ack:
            speak_via_ha("新开对话失败，请在电脑上查看日志。", cfg_dir)
        return {"ok": ok, "action": action, "host": host, "repo": plan.get("repo_name"), "detail": out[:300]}

    if action == "new_worktree":
        agent = plan.get("agent") or "codex"
        repo_id = str(plan.get("repo_id") or "")
        slug = f"voice-{datetime.now().strftime('%m%d-%H%M')}"
        args = [
            "worktree",
            "create",
            "--repo",
            f"id:{repo_id}",
            "--name",
            slug,
            "--no-parent",
            "--agent",
            str(agent),
            "--prompt",
            plan["prompt"],
            "--json",
        ]
        ok, out = _run_orca_command(host_data, args, orca_bin=resolved_bin)
        if ok and speak_ack and plan.get("ack_speech"):
            speak_via_ha(plan["ack_speech"], cfg_dir)
        elif not ok and speak_ack:
            speak_via_ha("新建工作区失败，请在电脑上查看日志。", cfg_dir)
        return {"ok": ok, "action": action, "host": host, "repo": plan.get("repo_name"), "detail": out[:300]}

    return {"ok": False, "error": f"Unsupported action: {action}"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AFK VibeCast multi-host Orca voice router")
    parser.add_argument("text", nargs="?", default="", help="Raw spoken transcript to route")
    parser.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument("--llm-url", default="", help="Override OpenAI-compatible Chat Completions URL")
    parser.add_argument("--model", default="", help="Override router LLM model ID")
    parser.add_argument("--no-remote", action="store_true", help="Query local host only (skip SSH hosts)")
    parser.add_argument("--snapshot", action="store_true", help="Print live cluster repo/chat snapshot and exit")
    parser.add_argument("--dry-run", action="store_true", help="Run LLM router and print plan JSON without dispatching")
    parser.add_argument("--no-ack", action="store_true", help="Do not speak acknowledgement via Home Assistant")
    args = parser.parse_args(argv)

    cfg_dir = args.config_dir.expanduser()
    hosts_cfg = load_hosts_config(cfg_dir)
    snapshot = collect_cluster_snapshot(hosts_cfg, include_remote=not args.no_remote)
    if args.snapshot:
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return 0

    raw_text = args.text.strip()
    if not raw_text:
        parser.print_help()
        return 2

    aliases = load_aliases(cfg_dir)
    llm_cfg = load_llm_config(cfg_dir, api_url_override=args.llm_url, model_override=args.model)
    plan = plan_route(raw_text, snapshot, aliases, hosts_cfg, llm_cfg)
    result = execute_plan(
        plan,
        snapshot,
        cfg_dir=cfg_dir,
        hosts_cfg=hosts_cfg,
        dry_run=args.dry_run,
        speak_ack=not args.no_ack,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
