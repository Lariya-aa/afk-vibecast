#!/usr/bin/env python3
"""Privacy and secret scanner for AFK VibeCast before publishing to GitHub.

Scans either the current Git tracked working tree or the entire commit history
of a target branch (e.g. `github`) against:
  1. Generic structural regex patterns (RFC1918 LAN IPs, personal home paths,
     real numeric Xiaomi DIDs, secret tokens, internal service-account emails).
  2. An optional local-only denylist outside Git (default:
     ~/.config/afk-vibecast/privacy-denylist.txt).
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_DENYLIST = Path(
    os.environ.get("AFK_VIBECAST_CONFIG_DIR", "~/.config/afk-vibecast")
).expanduser() / "privacy-denylist.txt"

ALLOWED_HOME_USERS = {"alice", "bob", "user", "yourname", "username", "example", "runner"}

GENERIC_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "Real Xiaomi device entity ID",
        re.compile(r"notify\.xiaomi_cn_(?!0{6,})\d{6,}", re.IGNORECASE),
    ),
    (
        "Hardcoded numeric Xiaomi user/DID",
        re.compile(r"\bMI_(?:USER|DID)=(?!0{6,})\d{5,}\b"),
    ),
    (
        "Hardcoded external volume path",
        re.compile(r"/Volumes/[A-Za-z0-9._-]+"),
    ),
    (
        "Secret token / JWT / internal webhook ID",
        re.compile(
            r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
            r"|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}|wh_[A-Za-z0-9]{12,})\b"
        ),
    ),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    (
        "Xiaomi passToken assignment",
        re.compile(r"\bMI_PASS_TOKEN=(?!your-browser-passToken\b|[{])[^\s#]+", re.IGNORECASE),
    ),
    (
        "Private GitLab hostname",
        re.compile(
            r"(?:(?:https?|ssh)://|git@)?(?:[^/\s@]+@)?"
            r"[\w.-]*gitlab[\w.-]*\.(?:internal|corp|lan|local)(?::\d+)?",
            re.IGNORECASE,
        ),
    ),
    (
        "Internal service-account or IP-based Git email",
        re.compile(r"service_account_[0-9a-f]{12,}|@noreply\.\d+\.", re.IGNORECASE),
    ),
]

HOME_PATH_RE = re.compile(r"/(?:Users|home)/([A-Za-z0-9._-]+)")
WINDOWS_HOME_PATH_RE = re.compile(r"(?i)(?<![A-Za-z0-9_])[A-Z]:\\Users\\([A-Za-z0-9._-]+)")
IPV4_CANDIDATE_RE = re.compile(r"(?<![0-9A-Fa-f:.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Fa-f:.])")
IPV6_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Fa-f:])(?=[0-9A-Fa-f:]*[0-9A-Fa-f])[0-9A-Fa-f:]*:[0-9A-Fa-f:.]+(?![0-9A-Fa-f:])"
)
ALLOWED_IPS = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")}


def private_network_findings(line: str) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for candidate in IPV4_CANDIDATE_RE.findall(line) + IPV6_CANDIDATE_RE.findall(line):
        if re.search(rf"{re.escape(candidate)}/\d{{1,3}}(?:\b|$)", line):
            continue
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if address in ALLOWED_IPS:
            continue
        is_cgnat = isinstance(address, ipaddress.IPv4Address) and address in ipaddress.ip_network("100.64.0.0/10")
        if address.is_private or address.is_link_local or is_cgnat:
            findings.append(("Private or local network address", candidate))
    return findings


def load_denylist(path: Path) -> list[str]:
    if not path.exists():
        return []
    terms: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        terms.append(line)
    return terms


def scan_text(source: str, text: str, denylist: list[str]) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for label, value in private_network_findings(line):
            findings.append(f"{source}:{lineno} [{label}] matched {value!r}")
        for label, pattern in GENERIC_RULES:
            match = pattern.search(line)
            if match:
                findings.append(f"{source}:{lineno} [{label}] matched {match.group(0)!r}")
        for match in HOME_PATH_RE.finditer(line):
            username = match.group(1)
            if username.lower() not in ALLOWED_HOME_USERS:
                findings.append(f"{source}:{lineno} [Personal home path] matched {match.group(0)!r}")
        for match in WINDOWS_HOME_PATH_RE.finditer(line):
            username = match.group(1)
            if username.lower() not in ALLOWED_HOME_USERS:
                findings.append(f"{source}:{lineno} [Personal home path] matched {match.group(0)!r}")
        lowered = line.lower()
        for term in denylist:
            if term.lower() in lowered:
                findings.append(f"{source}:{lineno} [Local denylist] matched {term!r}")
    return findings


def git_run(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def git_run_bytes(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        check=False,
    )


def scan_tree(repo_root: Path, ref: str, denylist: list[str]) -> list[str] | None:
    tree_proc = git_run(repo_root, ["ls-tree", "-r", "--name-only", ref])
    if tree_proc.returncode != 0:
        print(f"Error reading tree for {ref}: {tree_proc.stderr.strip()}", file=sys.stderr)
        return None
    findings: list[str] = []
    for rel in tree_proc.stdout.splitlines():
        if not rel:
            continue
        blob = git_run_bytes(repo_root, ["show", f"{ref}:{rel}"])
        if blob.returncode != 0:
            stderr = blob.stderr.decode("utf-8", errors="replace").strip()
            print(f"Error reading {ref}:{rel}: {stderr}", file=sys.stderr)
            return None
        if b"\x00" in blob.stdout:
            continue
        try:
            content = blob.stdout.decode("utf-8")
        except UnicodeDecodeError:
            continue
        findings.extend(scan_text(f"{ref}:{rel}", content, denylist))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository or branch history for privacy leaks")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--branch", default="", help="Scan full tree and full commit history of this branch")
    parser.add_argument("--tree-ref", default="", help="Scan only the tip tree of this Git ref")
    parser.add_argument(
        "--require-orphan-from",
        default="",
        help="Verify --branch shares no common ancestor with this reference (e.g. main)",
    )
    parser.add_argument("--denylist", type=Path, default=DEFAULT_DENYLIST)
    args = parser.parse_args(argv)

    repo_root = args.repo.resolve()
    denylist = load_denylist(args.denylist.expanduser())
    findings: list[str] = []

    if args.branch:
        ref = args.branch
        if args.require_orphan_from:
            mb = git_run(repo_root, ["merge-base", ref, args.require_orphan_from])
            if mb.returncode not in (0, 1):
                print(
                    f"Error checking merge-base for {ref} and {args.require_orphan_from}: {mb.stderr.strip()}",
                    file=sys.stderr,
                )
                return 2
            if mb.stdout.strip():
                findings.append(
                    f"BRANCH ERROR: {ref!r} shares ancestor {mb.stdout.strip()[:12]} with {args.require_orphan_from!r}; must be orphan!"
                )

        # Scan full commit metadata and diffs across branch history
        log_proc = git_run(repo_root, ["log", ref, "--format=fuller", "-p", "--no-color"])
        if log_proc.returncode != 0:
            print(f"Error reading git log for {ref}: {log_proc.stderr.strip()}", file=sys.stderr)
            return 2
        findings.extend(scan_text(f"git-log({ref})", log_proc.stdout, denylist))

        tree_findings = scan_tree(repo_root, ref, denylist)
        if tree_findings is None:
            return 2
        findings.extend(tree_findings)
    elif args.tree_ref:
        tree_findings = scan_tree(repo_root, args.tree_ref, denylist)
        if tree_findings is None:
            return 2
        findings.extend(tree_findings)
    else:
        ls_proc = git_run(repo_root, ["ls-files"])
        if ls_proc.returncode != 0:
            print(f"Error listing git files: {ls_proc.stderr.strip()}", file=sys.stderr)
            return 2
        for rel in ls_proc.stdout.splitlines():
            if not rel:
                continue
            fpath = repo_root / rel
            if not fpath.is_file():
                continue
            try:
                content = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            findings.extend(scan_text(rel, content, denylist))

    if findings:
        print(f"FAILED: found {len(findings)} potential privacy leak(s):", file=sys.stderr)
        for item in findings[:80]:
            print(f"  - {item}", file=sys.stderr)
        if len(findings) > 80:
            print(f"  ... and {len(findings) - 80} more", file=sys.stderr)
        return 1

    if args.branch:
        scope = f"branch '{args.branch}' (tree + full history)"
    elif args.tree_ref:
        scope = f"tree '{args.tree_ref}'"
    else:
        scope = "working tree"
    print(f"PASSED: privacy audit clean for {scope} (local denylist rules={len(denylist)}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
