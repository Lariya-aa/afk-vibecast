#!/usr/bin/env python3
"""Offline unit tests for the AFK VibeCast multi-host voice router."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from router import (
    extract_json_object,
    load_hosts_config,
    load_llm_config,
    validate_plan,
    validate_runtime_config,
)

MOCK_SNAPSHOT = {
    "desktop": {
        "host": "desktop",
        "label": "Desktop",
        "transport": "local",
        "online": True,
        "repos": [
            {"id": "repo-home-desktop", "name": "~", "kind": "folder", "path": "/Users/alice"},
            {"id": "repo-app", "name": "my-app", "kind": "git", "path": "/Users/alice/projects/my-app"},
            {"id": "repo-api", "name": "api-server", "kind": "git", "path": "/Users/alice/projects/api-server"},
        ],
        "chats": [
            {
                "session_id": "orca_session_id:11111111-2222-3333-4444-555555555555",
                "kind": "chat",
                "agent": "codex",
                "state": "done",
                "repo": "my-app",
                "title": "Fix checkout flow",
            }
        ],
    },
    "laptop": {
        "host": "laptop",
        "label": "Laptop",
        "transport": "ssh",
        "ssh_target": "my-laptop",
        "online": True,
        "repos": [
            {"id": "repo-home-laptop", "name": "~", "kind": "folder", "path": "/Users/alice"},
            {"id": "repo-web", "name": "web-client", "kind": "git", "path": "/Users/alice/projects/web-client"},
            {"id": "repo-docs", "name": "docs", "kind": "folder", "path": "/Users/alice/notes/docs"},
        ],
        "chats": [
            {
                "session_id": "orca_session_id:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "kind": "chat",
                "agent": "claude",
                "state": "done",
                "repo": "web-client",
                "title": "Landing page polish",
            }
        ],
    },
}


class RouterTests(unittest.TestCase):
    def test_extract_json_strips_think_and_fences(self) -> None:
        raw = '<think>reasoning...</think>\n```json\n{"action": "bot_webhook", "prompt": "check cluster status"}\n```'
        obj = extract_json_object(raw)
        self.assertEqual(obj["action"], "bot_webhook")
        self.assertEqual(obj["prompt"], "check cluster status")

    def test_validate_continue_chat_on_remote_host(self) -> None:
        plan = validate_plan(
            {
                "action": "continue_chat",
                "host": "laptop",
                "session_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "prompt": "Fix mobile nav spacing",
                "ack_speech": "Got it, sent to web-client on Laptop.",
            },
            MOCK_SNAPSHOT,
        )
        self.assertEqual(plan["action"], "continue_chat")
        self.assertEqual(plan["session_id"], "orca_session_id:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")

    def test_validate_rejects_hallucinated_session_id(self) -> None:
        plan = validate_plan(
            {
                "action": "continue_chat",
                "host": "desktop",
                "session_id": "orca_session_id:does-not-exist",
                "prompt": "continue",
            },
            MOCK_SNAPSHOT,
        )
        self.assertEqual(plan["action"], "clarify")

    def test_validate_new_worktree_on_folder_downgrades_to_new_chat(self) -> None:
        plan = validate_plan(
            {
                "action": "new_worktree",
                "host": "laptop",
                "repo_id": "repo-docs",
                "repo_name": "docs",
                "agent": "codex",
                "prompt": "Summarize architecture notes",
            },
            MOCK_SNAPSHOT,
        )
        self.assertEqual(plan["action"], "new_chat")
        self.assertEqual(plan["repo_path"], "/Users/alice/notes/docs")

    def test_validate_offline_host_becomes_clarify(self) -> None:
        offline_snapshot = {
            "desktop": MOCK_SNAPSHOT["desktop"],
            "laptop": {
                "host": "laptop",
                "label": "Laptop",
                "transport": "ssh",
                "online": False,
                "repos": [],
                "chats": [],
            },
        }
        plan = validate_plan(
            {
                "action": "new_chat",
                "host": "laptop",
                "repo_name": "web-client",
                "prompt": "Run tests",
            },
            offline_snapshot,
        )
        self.assertEqual(plan["action"], "clarify")
        self.assertIn("离线", plan["clarify_speech"])

    def test_load_hosts_and_llm_config_from_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            (cfg / "hosts.json").write_text(
                json.dumps(
                    {
                        "local_host": "desktop",
                        "default_new_chat_host": "desktop",
                        "default_new_chat_repo": "~",
                        "hosts": [
                            {"id": "desktop", "label": "Desktop", "transport": "local"},
                            {"id": "laptop", "label": "Laptop", "transport": "ssh", "ssh_target": "my-laptop"},
                        ],
                        "default_repo_hosts": {"my-app": "desktop"},
                        "webhook_label": "Ops Bot",
                        "webhook_topic": "ops",
                    }
                ),
                encoding="utf-8",
            )
            (cfg / "llm.env").write_text(
                'LLM_API_URL=http://127.0.0.1:11434/v1\n'
                'LLM_API_KEY=demo-key\n'
                'LLM_MODEL=qwen2.5:7b\n'
                'LLM_EXTRA_HEADERS_JSON={"X-App":"afk-vibecast"}\n',
                encoding="utf-8",
            )
            hosts = load_hosts_config(cfg)
            self.assertEqual(hosts["local_host"], "desktop")
            self.assertEqual(hosts["default_new_chat_host"], "desktop")
            self.assertEqual(hosts["default_new_chat_repo"], "~")
            self.assertEqual(len(hosts["hosts"]), 2)
            self.assertEqual(hosts["default_repo_hosts"]["my-app"], "desktop")

            llm = load_llm_config(cfg)
            self.assertEqual(llm["api_url"], "http://127.0.0.1:11434/v1/chat/completions")
            self.assertEqual(llm["api_key"], "demo-key")
            self.assertEqual(llm["model"], "qwen2.5:7b")
            self.assertEqual(llm["router_timeout_seconds"], 45.0)
            self.assertEqual(llm["extra_headers"], {"X-App": "afk-vibecast"})

    def test_validate_new_chat_falls_back_to_default_host_and_home_repo(self) -> None:
        plan = validate_plan(
            {
                "action": "new_chat",
                "host": None,
                "repo_id": None,
                "repo_name": None,
                "prompt": "Check today's weather and plan",
            },
            MOCK_SNAPSHOT,
            local_host="desktop",
            default_new_chat_host="desktop",
            default_new_chat_repo="~",
        )
        self.assertEqual(plan["action"], "new_chat")
        self.assertEqual(plan["host"], "desktop")
        self.assertEqual(plan["repo_id"], "repo-home-desktop")
        self.assertEqual(plan["repo_name"], "~")
        self.assertEqual(plan["repo_path"], "/Users/alice")
        self.assertIn("家目录", plan["ack_speech"])

    def test_validate_new_chat_on_specified_host_falls_back_to_that_hosts_home(self) -> None:
        plan = validate_plan(
            {
                "action": "new_worktree",
                "host": "laptop",
                "repo_id": None,
                "repo_name": None,
                "prompt": "Check disk space",
            },
            MOCK_SNAPSHOT,
            local_host="desktop",
            default_new_chat_host="desktop",
            default_new_chat_repo="~",
        )
        self.assertEqual(plan["action"], "new_chat")
        self.assertEqual(plan["host"], "laptop")
        self.assertEqual(plan["repo_id"], "repo-home-laptop")
        self.assertEqual(plan["repo_path"], "/Users/alice")

    def test_validate_new_chat_keeps_clarify_for_explicit_nonexistent_repo(self) -> None:
        plan = validate_plan(
            {
                "action": "new_chat",
                "host": "desktop",
                "repo_name": "does-not-exist",
                "prompt": "Run tests",
            },
            MOCK_SNAPSHOT,
            local_host="desktop",
            default_new_chat_host="desktop",
            default_new_chat_repo="~",
        )
        self.assertEqual(plan["action"], "clarify")

    def test_validate_new_chat_keeps_clarify_when_explicit_host_is_offline(self) -> None:
        offline_snapshot = {
            "desktop": MOCK_SNAPSHOT["desktop"],
            "laptop": {
                "host": "laptop",
                "label": "Laptop",
                "transport": "ssh",
                "online": False,
                "repos": [],
                "chats": [],
            },
        }
        plan = validate_plan(
            {
                "action": "new_chat",
                "host": "laptop",
                "repo_id": None,
                "repo_name": None,
                "prompt": "Check disk space",
            },
            offline_snapshot,
            local_host="desktop",
            default_new_chat_host="desktop",
            default_new_chat_repo="~",
        )
        self.assertEqual(plan["action"], "clarify")
        self.assertIn("离线", plan["clarify_speech"])

    def test_validate_runtime_config_reports_invalid_interval_and_url(self) -> None:
        warnings = validate_runtime_config(
            Path("/tmp/afk-vibecast-test-config"),
            {"hosts": [{"id": "local"}]},
            {"api_url": "not-a-url"},
            interval=0,
        )
        self.assertIn("poll interval must be greater than zero", warnings)
        self.assertIn("LLM_API_URL must be an absolute http or https URL", warnings)


if __name__ == "__main__":
    unittest.main()
