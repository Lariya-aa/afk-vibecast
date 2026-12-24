"""Durable state for Xiaomi MiNA conversation polling.

The cursor stores only a timestamp and a record identity. Voice content is not
persisted, which keeps restart recovery useful without creating another local
transcript store.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def conversation_record_key(record: dict[str, Any]) -> tuple[int, str]:
    """Return a stable ordering key for a MiNA conversation record."""

    timestamp = int(record.get("time") or 0)
    identity = str(
        record.get("requestId")
        or record.get("request_id")
        or record.get("id")
        or ""
    ).strip()
    if not identity:
        compact = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        identity = hashlib.sha256(compact.encode("utf-8")).hexdigest()[:24]
    return timestamp, identity


@dataclass
class ConversationCursor:
    """High-water mark for one speaker's conversation stream."""

    timestamp: int = 0
    identity: str = ""

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "ConversationCursor":
        timestamp, identity = conversation_record_key(record)
        return cls(timestamp=timestamp, identity=identity)

    @classmethod
    def load(cls, path: Path) -> "ConversationCursor":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return cls(timestamp=int(raw.get("timestamp") or 0), identity=str(raw.get("identity") or ""))
        except (FileNotFoundError, OSError, ValueError, TypeError, json.JSONDecodeError):
            return cls()

    def is_new(self, record: dict[str, Any]) -> bool:
        return conversation_record_key(record) > (self.timestamp, self.identity)

    def advance(self, record: dict[str, Any]) -> None:
        timestamp, identity = conversation_record_key(record)
        if (timestamp, identity) > (self.timestamp, self.identity):
            self.timestamp = timestamp
            self.identity = identity

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        payload = json.dumps(
            {"timestamp": self.timestamp, "identity": self.identity},
            ensure_ascii=False,
            indent=2,
        ) + "\n"
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent), text=True)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
