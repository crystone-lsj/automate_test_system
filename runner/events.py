from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .model import utc_now


class EventLog:
    """Append-only JSONL event log for one test run."""

    def __init__(self, path: Path, run_id: str):
        self.path = path
        self.run_id = run_id
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: str, **fields: Any) -> dict[str, Any]:
        record = {"at": utc_now(), "run_id": self.run_id, "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return record
