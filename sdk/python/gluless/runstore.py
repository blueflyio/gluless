"""Persisted run state, so a run that stopped for approval can resume.

The runtime keeps transient run state and references, never a system of
record (WSES). What it must keep across the approval wait is small: the
contract reference it ran, the step, the observed state, the record so far and
the one pending action. `RunStore` is the seam: `FileRunStore` is the minimal
implementation (JSON per run under $GLULESS_HOME/runs); a durable workflow
runtime that already owns this concern plugs in behind the same two methods
rather than GluLess growing one.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Protocol

_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class RunStore(Protocol):
    def save(self, run_id: str, state: Dict[str, Any]) -> None: ...

    def load(self, run_id: str) -> Optional[Dict[str, Any]]: ...


class MemoryRunStore:
    def __init__(self) -> None:
        self._runs: Dict[str, str] = {}

    def save(self, run_id: str, state: Dict[str, Any]) -> None:
        # Serialize so a stored run can never alias live runtime objects.
        self._runs[run_id] = json.dumps(state, sort_keys=True)

    def load(self, run_id: str) -> Optional[Dict[str, Any]]:
        raw = self._runs.get(run_id)
        return json.loads(raw) if raw is not None else None


class FileRunStore:
    def __init__(self, root: Optional[str] = None) -> None:
        base = root or os.path.join(os.environ.get("GLULESS_HOME", os.path.expanduser("~/.gluless")), "runs")
        self.root = Path(base)

    def _path(self, run_id: str) -> Path:
        if not _SAFE_RUN_ID.match(run_id):
            raise ValueError(f"run id '{run_id}' is not a safe file name")
        return self.root / f"{run_id}.json"

    def save(self, run_id: str, state: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self._path(run_id)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, sort_keys=True, indent=2), encoding="utf-8")
        os.replace(tmp, target)  # atomic: a reader never sees a half-written run

    def load(self, run_id: str) -> Optional[Dict[str, Any]]:
        target = self._path(run_id)
        if not target.exists():
            return None
        return json.loads(target.read_text(encoding="utf-8"))
