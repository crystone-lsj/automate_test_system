from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class TapwrightError(RuntimeError):
    pass


@dataclass(frozen=True)
class TapwrightConfig:
    executable: Path
    app: str
    call_timeout: float = 120.0
    accounts_file: Path | None = None

    @staticmethod
    def executable_path(project_root: Path) -> Path:
        default = project_root / ".ios-smoke-tools" / "ft-tw-poc" / "bin" / "tapwright"
        executable = Path(os.environ.get("TAPWRIGHT_BIN") or default).expanduser()
        return executable if executable.is_absolute() else project_root / executable

    @classmethod
    def from_environment(cls, project_root: Path, app: str) -> "TapwrightConfig":
        executable = cls.executable_path(project_root)
        timeout = float(os.environ.get("TAPWRIGHT_CALL_TIMEOUT", "120"))
        configured_accounts = os.environ.get("TAPWRIGHT_ACCOUNTS_FILE")
        accounts = Path(configured_accounts).expanduser() if configured_accounts else project_root / ".tapwright-accounts.local.json"
        if not accounts.exists():
            accounts = None
        return cls(executable=executable, app=app, call_timeout=timeout, accounts_file=accounts)


class OfficialTapwrightClient:
    """Thin client for the official Tapwright daemon tool surface.

    ``tapwright call`` forwards the named MCP tool to the running official
    Tapwright daemon. No project-specific element model or device adapter is
    introduced here.
    """

    def __init__(self, config: TapwrightConfig):
        self.config = config
        self._daemon: subprocess.Popen[str] | None = None

    def start(self, keep_alive: bool = False) -> None:
        if not self.config.executable.exists():
            raise TapwrightError(f"Tapwright executable not found: {self.config.executable}")
        command = [str(self.config.executable), "serve", "--apps", self.config.app]
        if self.config.accounts_file is not None:
            command.extend(["--accounts", str(self.config.accounts_file)])
        if keep_alive:
            command.append("--keep-alive")
        self._daemon = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.monotonic() + 30
        output: list[str] = []
        while time.monotonic() < deadline:
            if self._daemon.poll() is not None:
                break
            line = self._daemon.stdout.readline() if self._daemon.stdout else ""
            if line:
                output.append(line.strip())
                if "Tapwright is serving" in line:
                    return
            else:
                time.sleep(0.1)
        raise TapwrightError("Tapwright daemon did not become ready: " + " | ".join(output[-5:]))

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        arguments = arguments or {}
        command = [
            str(self.config.executable),
            "call",
            tool,
            json.dumps(arguments, ensure_ascii=False),
            "--apps",
            self.config.app,
            "--no-hints",
            "--json",
            "--timeout",
            str(int(self.config.call_timeout)),
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=self.config.call_timeout + 15,
            check=False,
        )
        if completed.returncode:
            detail = (completed.stderr or completed.stdout).strip()
            raise TapwrightError(f"official Tapwright call {tool!r} failed: {detail}")
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise TapwrightError(f"invalid Tapwright response for {tool!r}: {completed.stdout[:500]}") from exc

    def stop(self) -> None:
        if self._daemon is not None and self._daemon.poll() is None:
            # Keep the daemon lifecycle message out of the test result stream.
            # The runner records lifecycle events in events.jsonl instead.
            subprocess.run(
                [str(self.config.executable), "serve", "--stop"],
                check=False,
                capture_output=True,
                text=True,
            )
            try:
                self._daemon.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._daemon.terminate()
        self._daemon = None
