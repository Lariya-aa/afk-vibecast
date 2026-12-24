#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_DIR="${AFK_VIBECAST_CONFIG_DIR:-$HOME/.config/afk-vibecast}"
UV_BIN="${UV_BIN:-$(command -v uv || true)}"
SERVICE_LABEL="com.afk-vibecast.poller"

if [[ -z "$UV_BIN" ]]; then
  echo "uv is required. Install uv or set UV_BIN explicitly." >&2
  exit 2
fi

if [[ ! -d "$CONFIG_DIR" || ! -f "$CONFIG_DIR/mi.env" ]]; then
  echo "Missing $CONFIG_DIR/mi.env. Run xiaoai_poller.py --setup first." >&2
  exit 2
fi

if [[ ! -f "$CONFIG_DIR/mi.token" ]] && ! grep -Eq '^(MI_PASS|MI_PASS_TOKEN)=' "$CONFIG_DIR/mi.env"; then
  echo "No Xiaomi password, passToken, or cached mi.token was found." >&2
  echo "Run xiaoai_poller.py --setup or --qr-login before installing the service." >&2
  exit 2
fi

LOG_DIR="$CONFIG_DIR/logs"
mkdir -p "$LOG_DIR"
chmod 700 "$CONFIG_DIR" "$LOG_DIR"

render_template() {
  local template="$1"
  local destination="$2"
  python3 - "$template" "$destination" "$REPO_DIR" "$CONFIG_DIR" "$UV_BIN" "$LOG_DIR" <<'PY'
from pathlib import Path
import sys

template, destination, repo_dir, config_dir, uv_bin, log_dir = sys.argv[1:]
content = Path(template).read_text(encoding="utf-8")
for token, value in {
    "__REPO_DIR__": repo_dir,
    "__CONFIG_DIR__": config_dir,
    "__UV_BIN__": uv_bin,
    "__LOG_DIR__": log_dir,
}.items():
    content = content.replace(token, value)
Path(destination).write_text(content, encoding="utf-8")
PY
  chmod 600 "$destination"
}

case "$(uname -s)" in
  Darwin)
    AGENT_DIR="$HOME/Library/LaunchAgents"
    PLIST="$AGENT_DIR/$SERVICE_LABEL.plist"
    mkdir -p "$AGENT_DIR"
    render_template "$REPO_DIR/deploy/launchd/$SERVICE_LABEL.plist.in" "$PLIST"
    launchctl bootout "gui/$(id -u)/$SERVICE_LABEL" >/dev/null 2>&1 || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    launchctl enable "gui/$(id -u)/$SERVICE_LABEL"
    echo "Installed and started $SERVICE_LABEL"
    echo "Logs: $LOG_DIR/poller.log and $LOG_DIR/poller.error.log"
    ;;
  Linux)
    SERVICE_DIR="$HOME/.config/systemd/user"
    SERVICE="$SERVICE_DIR/afk-vibecast-poller.service"
    mkdir -p "$SERVICE_DIR"
    render_template "$REPO_DIR/deploy/systemd/afk-vibecast-poller.service.in" "$SERVICE"
    systemctl --user daemon-reload
    systemctl --user enable --now afk-vibecast-poller.service
    echo "Installed and started afk-vibecast-poller.service"
    ;;
  *)
    echo "Unsupported operating system. Use the templates in deploy/." >&2
    exit 2
    ;;
esac
