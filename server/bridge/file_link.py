"""JSON command/response file exchange with the FL-side scripts.

The two FL-side scripts have DISJOINT file sandboxes, so there are two bridge
dirs, one per script:
  * piano roll script: only "Piano roll scripts" is accessible — its bridge
    dir is Settings\\Piano roll scripts\\flmcp-bridge
    (override: FLMCP_BRIDGE_DIR env var);
  * controller script: only its own script folder is accessible (open()
    elsewhere raises SystemError) — its bridge dir is
    Settings\\Hardware\\FLMCP (override: FLMCP_CONTROLLER_DIR env var).
Installer and scripts must be stamped to match any override.

Neither sandbox allows rename (and the pyscript can't remove). Consequences:
  * FL-side scripts write rsp files directly (no tmp+rename), so
    wait_response tolerates catching a partially written file and re-parses;
  * the server deletes every cmd/rsp file — FL-side scripts only try to.

Layout inside the bridge dir:
    cmd_<id>.json   written by the server (atomic tmp+rename), deleted by the
                    server after the response arrives (or by cleanup_stale)
    rsp_<id>.json   written by the FL-side script, deleted by the server
    counter.txt     monotonically increasing command id
    pr_state.json   piano roll script's last-processed id (owned by the script)
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from .protocol import BridgeError, ErrorCode

STALE_AGE_SECONDS = 600


def _fl_settings_dir() -> Path:
    docs = Path(os.environ.get("USERPROFILE") or Path.home()) / "Documents"
    return docs / "Image-Line" / "FL Studio" / "Settings"


def default_bridge_dir() -> Path:
    override = os.environ.get("FLMCP_BRIDGE_DIR")
    if override:
        return Path(override)
    return _fl_settings_dir() / "Piano roll scripts" / "flmcp-bridge"


def default_controller_dir() -> Path:
    override = os.environ.get("FLMCP_CONTROLLER_DIR")
    if override:
        return Path(override)
    return _fl_settings_dir() / "Hardware" / "FLMCP"


class FileLink:
    def __init__(self, bridge_dir: Optional[Path] = None):
        self.dir = Path(bridge_dir) if bridge_dir else default_bridge_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self._counter_file = self.dir / "counter.txt"

    # -- ids ---------------------------------------------------------------

    def next_id(self) -> int:
        try:
            current = int(self._counter_file.read_text().strip())
        except (OSError, ValueError):
            current = 0
        current += 1
        self._counter_file.write_text(str(current))
        return current

    # -- send / receive ----------------------------------------------------

    def cmd_path(self, cmd_id: int) -> Path:
        return self.dir / f"cmd_{cmd_id}.json"

    def rsp_path(self, cmd_id: int) -> Path:
        return self.dir / f"rsp_{cmd_id}.json"

    def send(self, target: str, op: str, args: Optional[dict] = None) -> int:
        cmd_id = self.next_id()
        payload = {"id": cmd_id, "target": target, "op": op, "args": args or {}}
        tmp = self.dir / f"cmd_{cmd_id}.json.tmp"
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.rename(self.cmd_path(cmd_id))
        return cmd_id

    def wait_response(self, cmd_id: int, timeout: float) -> dict[str, Any]:
        """Poll for rsp_<id>.json; returns the parsed dict or raises TimeoutError."""
        rsp = self.rsp_path(cmd_id)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if rsp.exists():
                try:
                    data = json.loads(rsp.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    # Writer may be mid-rename on a slow filesystem; retry briefly.
                    time.sleep(0.05)
                    continue
                self._silent_unlink(rsp)
                self._silent_unlink(self.cmd_path(cmd_id))
                return data
            time.sleep(0.05)
        raise TimeoutError(f"no response file for command {cmd_id} after {timeout}s")

    def cancel(self, cmd_id: int) -> None:
        """Remove an unanswered command so it can't fire later unexpectedly."""
        self._silent_unlink(self.cmd_path(cmd_id))

    # -- housekeeping --------------------------------------------------------

    def cleanup_stale(self) -> int:
        """Delete cmd/rsp files older than STALE_AGE_SECONDS. Returns count."""
        removed = 0
        now = time.time()
        for path in self.dir.glob("cmd_*.json*"):
            removed += self._remove_if_stale(path, now)
        for path in self.dir.glob("rsp_*.json*"):
            removed += self._remove_if_stale(path, now)
        return removed

    def _remove_if_stale(self, path: Path, now: float) -> int:
        try:
            if now - path.stat().st_mtime > STALE_AGE_SECONDS:
                path.unlink()
                return 1
        except OSError:
            pass
        return 0

    @staticmethod
    def _silent_unlink(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass


def unwrap(response: dict[str, Any]) -> dict[str, Any]:
    """Turn an FL-side error envelope into a BridgeError; return `data` otherwise."""
    if response.get("ok"):
        return response.get("data") or {}
    code_name = response.get("error", "FL_ERROR")
    try:
        code = ErrorCode(code_name)
    except ValueError:
        code = ErrorCode.FL_ERROR
    raise BridgeError(code, response.get("detail") or "FL-side script reported an error")
