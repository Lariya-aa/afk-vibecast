#!/usr/bin/env python3
"""Focused offline checks for durable MiNA polling state."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from poller_state import ConversationCursor, conversation_record_key


class PollerStateTests(unittest.TestCase):
    def test_request_id_breaks_same_timestamp_ties(self) -> None:
        first = {"time": 100, "requestId": "a"}
        second = {"time": 100, "requestId": "b"}
        self.assertLess(conversation_record_key(first), conversation_record_key(second))

    def test_fingerprint_handles_records_without_request_id(self) -> None:
        record = {"time": 100, "query": "vibecast status"}
        self.assertEqual(conversation_record_key(record), conversation_record_key(dict(record)))

    def test_cursor_round_trips_without_storing_voice_text(self) -> None:
        record = {"time": 100, "requestId": "req-1", "query": "private text"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mi.cursor.json"
            cursor = ConversationCursor.from_record(record)
            cursor.save(path)
            loaded = ConversationCursor.load(path)
            self.assertFalse(loaded.is_new(record))
            self.assertNotIn("private text", path.read_text(encoding="utf-8"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
