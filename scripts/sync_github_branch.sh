#!/usr/bin/env bash
# Sync the current clean tree of `main` onto an orphan `github` branch without
# touching your working tree or pulling any private history from `main`.
#
# Usage:
#   ./scripts/sync_github_branch.sh "feat: initial public release of AFK VibeCast"
#   # Then manually push from your terminal:
#   git push github github:main

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE_REF="${SOURCE_REF:-main}"
TARGET_BRANCH="${TARGET_BRANCH:-github}"
COMMIT_MSG="${1:-}"

cd "$REPO_ROOT"

if [ -n "$(git status --porcelain)" ]; then
  echo "Error: working tree is not clean. Commit or stash changes on ${SOURCE_REF} first." >&2
  exit 1
fi

if ! git rev-parse --verify "${SOURCE_REF}^{commit}" >/dev/null 2>&1; then
  echo "Error: source ref '${SOURCE_REF}' does not exist." >&2
  exit 1
fi
SOURCE_COMMIT="$(git rev-parse "${SOURCE_REF}^{commit}")"
CURRENT_HEAD="$(git rev-parse HEAD)"
if [ "$CURRENT_HEAD" != "$SOURCE_COMMIT" ]; then
  echo "Error: HEAD ${CURRENT_HEAD} does not match SOURCE_REF ${SOURCE_REF} at ${SOURCE_COMMIT}." >&2
  exit 1
fi

# Resolve public GitHub commit identity (strips accidental curly quotes if present).
strip_quotes() {
  printf '%s' "$1" | sed -E 's/^[[:space:]"'"'"'“”‘’]+//; s/[[:space:]"'"'"'“”‘’]+$//'
}

AUTHOR_NAME="$(strip_quotes "${GITHUB_AUTHOR_NAME:-$(git config --get vibecast.githubAuthorName || true)}")"
AUTHOR_EMAIL="$(strip_quotes "${GITHUB_AUTHOR_EMAIL:-$(git config --get vibecast.githubAuthorEmail || true)}")"

if [ -z "$AUTHOR_NAME" ] || [ -z "$AUTHOR_EMAIL" ]; then
  echo "Error: set GITHUB_AUTHOR_NAME / GITHUB_AUTHOR_EMAIL or git config vibecast.githubAuthorName / vibecast.githubAuthorEmail." >&2
  exit 1
fi

echo "==> Step 1/3: Auditing exact ${SOURCE_REF} tree..."
python3 "$REPO_ROOT/scripts/check_privacy.py" --repo "$REPO_ROOT" --tree-ref "$SOURCE_REF"

SOURCE_TREE="$(git rev-parse "${SOURCE_REF}^{tree}")"
if [ -z "$COMMIT_MSG" ]; then
  COMMIT_MSG="$(git log -1 --pretty=%B "$SOURCE_REF")"
fi

PARENT_REF=""
if git show-ref --verify --quiet "refs/heads/${TARGET_BRANCH}"; then
  EXISTING_TREE="$(git rev-parse "${TARGET_BRANCH}^{tree}")"
  if [ "$EXISTING_TREE" = "$SOURCE_TREE" ]; then
    echo "Branch '${TARGET_BRANCH}' already matches '${SOURCE_REF}' tree; nothing to commit."
    python3 "$REPO_ROOT/scripts/check_privacy.py" --repo "$REPO_ROOT" --branch "$TARGET_BRANCH" --require-orphan-from "$SOURCE_REF"
    exit 0
  fi
  PARENT_REF="refs/heads/${TARGET_BRANCH}"
fi

echo "==> Step 2/3: Creating orphan-rooted snapshot commit on '${TARGET_BRANCH}' as ${AUTHOR_NAME} <${AUTHOR_EMAIL}>..."
if [ -n "$PARENT_REF" ]; then
  NEW_COMMIT="$(
    GIT_AUTHOR_NAME="$AUTHOR_NAME" \
    GIT_AUTHOR_EMAIL="$AUTHOR_EMAIL" \
    GIT_COMMITTER_NAME="$AUTHOR_NAME" \
    GIT_COMMITTER_EMAIL="$AUTHOR_EMAIL" \
    git commit-tree "$SOURCE_TREE" -p "$PARENT_REF" -m "$COMMIT_MSG"
  )"
else
  NEW_COMMIT="$(
    GIT_AUTHOR_NAME="$AUTHOR_NAME" \
    GIT_AUTHOR_EMAIL="$AUTHOR_EMAIL" \
    GIT_COMMITTER_NAME="$AUTHOR_NAME" \
    GIT_COMMITTER_EMAIL="$AUTHOR_EMAIL" \
    git commit-tree "$SOURCE_TREE" -m "$COMMIT_MSG"
  )"
fi

echo "==> Step 3/3: Auditing candidate history before updating '${TARGET_BRANCH}'..."
python3 "$REPO_ROOT/scripts/check_privacy.py" \
  --repo "$REPO_ROOT" \
  --branch "$NEW_COMMIT" \
  --require-orphan-from "$SOURCE_REF"

if [ -n "$PARENT_REF" ]; then
  OLD_COMMIT="$(git rev-parse "$PARENT_REF")"
  git update-ref "refs/heads/${TARGET_BRANCH}" "$NEW_COMMIT" "$OLD_COMMIT"
else
  git update-ref "refs/heads/${TARGET_BRANCH}" "$NEW_COMMIT" ""
fi

echo ""
echo "Ready! Branch '${TARGET_BRANCH}' is at ${NEW_COMMIT}."
echo "Push manually to GitHub when ready:"
echo "  git push github ${TARGET_BRANCH}:main"
