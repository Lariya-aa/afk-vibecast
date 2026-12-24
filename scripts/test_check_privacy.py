#!/usr/bin/env python3
import subprocess
import sys
import tempfile
import unittest
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from check_privacy import scan_text


class PrivacyScannerTests(unittest.TestCase):
    def test_detects_private_networks_and_sensitive_values(self) -> None:
        text = "\n".join(
            [
                "lan=" + "10." + "1.2.3",
                "tailscale=" + "100.100." + "10.20",
                "ula=" + "fd12" + ":3456::1",
                "path=C:" + "\\Users\\" + "devuser\\Projects\\secret",
                "key=" + "ghp_" + "abcdefghijklmnopqrstuv",
                "MI_" + "PASS_TOKEN=" + "tokenvalue1234567890",
                "git@" + "gitlab." + "corp:team/repo.git",
            ]
        )
        findings = scan_text("fixture", text, [])
        joined = "\n".join(findings)
        self.assertIn("10." + "1.2.3", joined)
        self.assertIn("100.100." + "10.20", joined)
        self.assertIn("fd12" + ":3456::1", joined)
        self.assertIn("C:" + "\\\\" + "Users" + "\\\\" + "devuser", joined)
        self.assertIn("ghp_" + "abcdefghijklmnopqrstuv", joined)
        self.assertIn("gitlab." + "corp", joined)

    def test_allows_documentation_placeholders_and_loopback(self) -> None:
        text = "\n".join(
            [
                "LLM_API_URL=http://127.0.0.1:11434/v1",
                "LLM_API_KEY=sk-your-api-key",
                "MI_PASS_TOKEN=your-browser-passToken",
                r"path=C:\Users\alice\projects\demo",
                "path=/Users/alice/projects/demo",
            ]
        )
        self.assertEqual(scan_text("fixture", text, []), [])

    def test_git_show_failure_is_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "file.txt").write_text("safe\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "-qm",
                    "initial",
                ],
                check=True,
            )
            scanner = Path(__file__).with_name("check_privacy.py")
            result = subprocess.run(
                [
                    "python3",
                    str(scanner),
                    "--repo",
                    str(repo),
                    "--branch",
                    "HEAD:file.txt",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2)

    def test_merge_base_failure_is_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "file.txt").write_text("safe\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "-qm",
                    "initial",
                ],
                check=True,
            )
            scanner = Path(__file__).with_name("check_privacy.py")
            result = subprocess.run(
                [
                    "python3",
                    str(scanner),
                    "--repo",
                    str(repo),
                    "--branch",
                    "HEAD",
                    "--require-orphan-from",
                    "missing-ref",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2)

    def test_sync_does_not_update_target_when_audit_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            scripts = repo / "scripts"
            scripts.mkdir()
            source_script_dir = Path(__file__).parent
            for name in ("check_privacy.py", "sync_github_branch.sh"):
                target = scripts / name
                target.write_bytes((source_script_dir / name).read_bytes())
                target.chmod(0o755)
            (repo / "leak.txt").write_text("ghp_" + "abcdefghijklmnopqrstuv", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "-qm",
                    "initial",
                ],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "branch", "-M", "main"], check=True)
            result = subprocess.run(
                [
                    "bash",
                    str(scripts / "sync_github_branch.sh"),
                    "public snapshot",
                ],
                cwd=repo,
                env={
                    **dict(os.environ),
                    "GITHUB_AUTHOR_NAME": "Public Maintainer",
                    "GITHUB_AUTHOR_EMAIL": "public@example.com",
                },
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", "refs/heads/github"]
                ).returncode,
                1,
            )

    def test_branch_scan_skips_binary_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "safe.txt").write_text("safe\n", encoding="utf-8")
            (repo / "image.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "-qm",
                    "initial",
                ],
                check=True,
            )
            scanner = Path(__file__).with_name("check_privacy.py")
            result = subprocess.run(
                ["python3", str(scanner), "--repo", str(repo), "--branch", "HEAD"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)


if __name__ == "__main__":
    unittest.main()
