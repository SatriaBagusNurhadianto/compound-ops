"""Approval chain: plan digest + per-checkout ledger.

The ledger is the out-of-band human act: `compoundops approve` (TTY-gated,
see cli) appends entries; a protected-apply gate verifies and consumes
them. Scope is the local checkout — `.ops` travels with the clone, like
run.lock; cross-machine coordination is the run record's job, not this
file's.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def plan_digest(project: str, env: str, task: str, command: str) -> str:
    """Stable identity of the exact change being approved — the human
    approves THIS command on THIS environment, not a blanket permission."""
    payload = f"{project}|{env}|{task}|{command}".encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def ledger_path(root: str | Path) -> Path:
    return Path(root) / ".ops" / "approvals" / "ledger.jsonl"


def _parse_dt(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else None


@dataclass
class Verification:
    ok: bool
    message: str
    entries: list[dict]


class ApprovalLedger:
    """Append-only jsonl ledger; consumption rewrites rows in place
    (consumed: true) so the audit trail of who approved what survives."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def append(self, entry: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def _rows(self) -> list[dict]:
        if not self.path.is_file():
            return []
        rows: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue  # corrupt line never blocks an audit read
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def find_valid(self, digest: str, env: str, task: str, *,
                   now: datetime) -> list[dict]:
        out = []
        for row in self._rows():
            if row.get("consumed"):
                continue
            if (row.get("digest") != digest or row.get("env") != env
                    or row.get("task") != task):
                continue
            expires = _parse_dt(str(row.get("expires_at") or ""))
            if expires is None or expires <= now:
                continue
            out.append(row)
        return out

    def consume(self, entries: list[dict]) -> None:
        if not entries:
            return
        wanted = {(e["digest"], e["at"], e.get("actor")) for e in entries}
        rows = self._rows()
        for row in rows:
            key = (row.get("digest"), row.get("at"), row.get("actor"))
            if key in wanted:
                row["consumed"] = True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")


def verify_for_apply(
    path: str | Path, *, digest: str, env: str, task: str,
    now: datetime, two_person: bool = False,
) -> tuple[bool, str, list[dict]]:
    """Gate check for a protected apply: enough valid unconsumed entries?
    Returns (ok, message, entries-to-consume); on ok the caller consumes."""
    ledger = ApprovalLedger(path)
    hits = ledger.find_valid(digest, env, task, now=now)
    hint = (f"human approval required — in YOUR terminal run: "
            f"compoundops approve --env {env} --task {task} --digest {digest}")
    if two_person:
        actors = {e.get("actor") for e in hits}
        if len(hits) < 2 or len(actors) < 2:
            return False, (
                f"two-person review configured for environment '{env}': "
                f"{len(actors)} distinct approver(s) found, need 2. {hint}"
                f" (once per person)"), hits
        return True, "", hits[:2]
    if not hits:
        return False, hint, []
    return True, "", hits[:1]
