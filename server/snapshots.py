"""Pre-write snapshots for write_notes rollback (PLAN.md section 4)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from .bridge.protocol import NoteRecord

KEEP_LAST = 20


def default_snapshot_dir() -> Path:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "flmcp" / "snapshots"


class SnapshotStore:
    def __init__(self, directory: Optional[Path] = None):
        self.dir = Path(directory) if directory else default_snapshot_dir()
        self.dir.mkdir(parents=True, exist_ok=True)

    def save(self, pattern: int, channel: int, ppq: int, notes: list[NoteRecord]) -> str:
        snapshot_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}_p{pattern}_c{channel}"
        payload = {
            "snapshot_id": snapshot_id,
            "pattern": pattern,
            "channel": channel,
            "ppq": ppq,
            "notes": [n.model_dump() for n in notes],
        }
        (self.dir / f"{snapshot_id}.json").write_text(json.dumps(payload), encoding="utf-8")
        self._prune()
        return snapshot_id

    def load_latest(self) -> Optional[dict]:
        files = self._files()
        if not files:
            return None
        data = json.loads(files[-1].read_text(encoding="utf-8"))
        data["notes"] = [NoteRecord(**n) for n in data["notes"]]
        return data

    def _files(self) -> list[Path]:
        return sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime)

    def _prune(self) -> None:
        files = self._files()
        for path in files[:-KEEP_LAST]:
            try:
                path.unlink()
            except OSError:
                pass
