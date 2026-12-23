from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .model import utc_now


class OwnershipError(RuntimeError):
    pass


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass(frozen=True)
class DeviceLease:
    lease_id: str
    run_id: str
    owner: str
    token: str
    acquired_at: str
    expires_at: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "run_id": self.run_id,
            "owner": self.owner,
            "token": self.token,
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
        }


class DeviceOwnership:
    """Small file-backed exclusive lease for one orchestrator run.

    The lease is deliberately independent of a UI element abstraction. It
    serializes runner and Agent ownership and survives MCP service restarts.
    """

    _lock = threading.RLock()

    def __init__(self, path: Path, ttl_seconds: float = 1800.0):
        self.path = path
        self.ttl_seconds = max(30.0, float(ttl_seconds))
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def acquire(self, run_id: str, owner: str) -> DeviceLease:
        with self._lock:
            current = self.read()
            if current and not self._expired(current):
                raise OwnershipError(
                    f"设备已由 {current.get('owner', 'unknown')} 占用，run_id={current.get('run_id')}"
                )
            now = datetime.now(timezone.utc)
            lease = DeviceLease(
                lease_id=f"lease_{secrets.token_hex(10)}",
                run_id=run_id,
                owner=owner,
                token=secrets.token_urlsafe(24),
                acquired_at=now.isoformat().replace("+00:00", "Z"),
                expires_at=(now + timedelta(seconds=self.ttl_seconds)).isoformat().replace("+00:00", "Z"),
            )
            temp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
            temp.write_text(json.dumps(lease.as_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp, self.path)
            return lease

    def read(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None

    def release(self, run_id: str, lease_id: str | None = None) -> bool:
        with self._lock:
            current = self.read()
            if not current or current.get("run_id") != run_id:
                return False
            if lease_id and current.get("lease_id") != lease_id:
                raise OwnershipError("lease_id 与当前设备租约不匹配")
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            return True

    def check(self, run_id: str, lease_id: str | None = None) -> dict[str, Any]:
        current = self.read()
        valid = bool(current and current.get("run_id") == run_id and not self._expired(current))
        if lease_id:
            valid = valid and current.get("lease_id") == lease_id
        return {"valid": valid, "lease": current}

    @staticmethod
    def _expired(value: dict[str, Any]) -> bool:
        expiry = _parse_time(value.get("expires_at"))
        return expiry is None or expiry <= datetime.now(timezone.utc)
