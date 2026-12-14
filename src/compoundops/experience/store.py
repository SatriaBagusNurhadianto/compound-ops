"""Experience store: YAML+Markdown files under .ops/knowledge/experiences/.

Two stores are searched and merged: the project store (committed to the
project repo) and an optional global store (default ~/.compoundops, or
$COMPOUNDOPS_HOME). Project experiences come first so they win ranking ties.
The store is the only component allowed to assign experience ids.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from compoundops.models.experience import (
    STATUSES,
    SEVERITIES,
    TASKS,
    Experience,
    PreflightCheck,
)

_ID_RE = re.compile(r"^EXP-\d{4}$")


class ExperienceError(Exception):
    """Raised for invalid experience files or illegal lifecycle moves."""


@dataclass
class ExperienceStore:
    experiences: list[Experience] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    project_root: Path | None = None

    # -- loading ---------------------------------------------------------

    @classmethod
    def load(cls, project_root: str | Path, global_home: str | Path | None = None) -> ExperienceStore:
        """Merge, in priority order: the project store, the personal store,
        and — when $COMPOUNDOPS_ORG_EXPERIENCES points at an org library —
        its shared/ plus the project team's teams/<team>/.
        Loading happens here so every recall call site (deploy preflight,
        diagnose, run, CLI) blends org experiences with zero wiring."""
        project_root = Path(project_root)
        roots: list[tuple[Path, str]] = [
            (project_root / ".ops" / "knowledge" / "experiences", "project")]
        home = Path(global_home or os.environ.get("COMPOUNDOPS_HOME")
                    or Path.home() / ".compoundops")
        roots.append((home / "knowledge" / "experiences", "personal"))
        for path, scope in _org_roots(project_root):
            roots.append((path, scope))

        experiences: list[Experience] = []
        errors: list[str] = []
        seen_ids: set[str] = set()
        for root, scope in roots:
            if not root.is_dir():
                continue
            for path in sorted(root.glob("*.md")):
                try:
                    exp = _load_file(path)
                    if exp.id in seen_ids:
                        errors.append(f"{path.name}: duplicate id {exp.id} (already loaded)")
                        continue
                    seen_ids.add(exp.id)
                    exp.scope = scope
                    experiences.append(exp)
                except ExperienceError as exc:
                    errors.append(f"{path.name}: {exc}")
        return cls(experiences=experiences, errors=errors, project_root=project_root)

    def get(self, exp_id: str) -> Experience | None:
        return next((e for e in self.experiences if e.id == exp_id), None)

    def require(self, exp_id: str) -> Experience:
        exp = self.get(exp_id)
        if exp is None:
            raise ExperienceError(f"unknown experience {exp_id}")
        return exp

    # -- writing ---------------------------------------------------------

    def add(self, draft: Experience) -> Experience:
        """Assign the next id and write the file into the PROJECT store."""
        if draft.id:
            raise ExperienceError(
                "callers never assign experience ids; pass a draft with empty id"
            )
        project_dir = self.project_root / ".ops" / "knowledge" / "experiences"
        next_n = 1
        for e in self.experiences:
            m = re.match(r"^EXP-(\d{4})$", e.id)
            if m:
                next_n = max(next_n, int(m.group(1)) + 1)
        draft.id = f"EXP-{next_n:04d}"
        path = project_dir / f"{draft.id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_render(draft), encoding="utf-8")
        draft.path = path
        self.experiences.append(draft)
        return draft

    def promote(self, exp_id: str, org_root: str | Path, *, project_name: str,
                scope: str = "default", force: bool = False) -> Experience:
        """Copy a VERIFIED project experience into the org library
        with provenance (source_project/source_id/promoted_at) and a fresh
        org id. The project's human verify gate is the review handoff."""
        org_root = Path(org_root)
        exp = self.require(exp_id)
        if exp.status != "verified":
            raise ExperienceError(
                f"{exp_id} is {exp.status}: only verified experiences can be "
                f"promoted — run `compoundops experience verify {exp_id}` first")
        team = org_team_of(self.project_root) if self.project_root else None
        if scope == "team" and not team:
            raise ExperienceError(
                "scope 'team' needs project.team declared in the manifest")
        if scope == "default":
            scope = "team" if team else "shared"
        if scope not in ("shared", "team"):
            raise ExperienceError("scope must be 'shared' or 'team'")
        target_dir = (org_root / "teams" / team if scope == "team"
                      else org_root / "shared")
        target_dir.mkdir(parents=True, exist_ok=True)
        for existing in target_dir.glob("*.md"):
            try:
                other = _load_file(existing)
            except ExperienceError:
                continue
            if (other.source_project == project_name
                    and other.source_id == exp.id and not force):
                raise ExperienceError(
                    f"{exp_id} already promoted as {other.id} in {scope} "
                    f"(pass --force to overwrite with the current version)")
        next_n = 1
        for path in list(org_root.rglob("*.md")):
            m = re.match(r"^EXP-(\d{4})$", path.stem)
            if m:
                next_n = max(next_n, int(m.group(1)) + 1)
        promoted = Experience(**{**vars(exp)})
        promoted.id = f"EXP-{next_n:04d}"
        promoted.scope = f"org-{scope}"
        promoted.source_project = project_name
        promoted.source_id = exp.id
        promoted.promoted_at = date.today().isoformat()
        promoted.path = target_dir / f"{promoted.id}.md"
        promoted.path.write_text(_render(promoted), encoding="utf-8")
        return promoted

    # -- lifecycle (docs/experience-loop.md section 3) --------------------

    def verify(self, exp_id: str) -> Experience:
        exp = self.require(exp_id)
        if exp.status == "verified":
            raise ExperienceError(f"{exp_id} is already verified")
        exp.status = "verified"
        exp.verified_at = date.today().isoformat()
        _rewrite(exp)
        return exp

    def deprecate(self, exp_id: str, reason: str | None = None) -> Experience:
        exp = self.require(exp_id)
        exp.status = "deprecated"
        exp.deprecated_reason = reason
        _rewrite(exp)
        return exp


# -- file parsing / rendering ---------------------------------------------

def org_team_of(project_root: Path) -> str | None:
    """project.team read straight from the manifest yaml (store must not
    depend on the manifest loader); None when undeclared/unreadable."""
    try:
        data = yaml.safe_load(
            (project_root / ".ops" / "project-ops.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    project = data.get("project") if isinstance(data, dict) else None
    team = project.get("team") if isinstance(project, dict) else None
    return team if isinstance(team, str) and team else None


def org_root() -> Path | None:
    value = os.environ.get("COMPOUNDOPS_ORG_EXPERIENCES", "").strip()
    return Path(value) if value else None


def _org_roots(project_root: Path) -> list[tuple[Path, str]]:
    root = org_root()
    if root is None:
        return []
    out = [(root / "shared", "org-shared")]
    team = org_team_of(project_root)
    if team:
        out.append((root / "teams" / team, "org-team"))
    return out


def _load_file(path: Path) -> Experience:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ExperienceError("file must start with a YAML frontmatter block")
    try:
        _, fm_raw, body = text.split("---", 2)
    except ValueError:
        raise ExperienceError("missing closing '---' for frontmatter") from None
    try:
        fm = yaml.safe_load(fm_raw) or {}
    except yaml.YAMLError as exc:
        raise ExperienceError(f"unparseable frontmatter: {exc}") from exc
    if not isinstance(fm, dict):
        raise ExperienceError("frontmatter must be a mapping")

    def as_list(key: str) -> list:
        value = fm.get(key, [])
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            raise ExperienceError(f"{key} must be a list")
        return [str(v) for v in value]

    exp_id = str(fm.get("id", ""))
    if not _ID_RE.match(exp_id):
        raise ExperienceError(f"bad id {exp_id!r} (expected EXP-NNNN)")
    if path.stem != exp_id:
        raise ExperienceError(f"filename must match id (file is {path.stem}, id is {exp_id})")
    task = str(fm.get("task", "generic"))
    if task not in TASKS:
        raise ExperienceError(f"task {task!r} not in {sorted(TASKS)}")
    status = str(fm.get("status", "candidate"))
    if status not in STATUSES:
        raise ExperienceError(f"status {status!r} not in {sorted(STATUSES)}")
    severity = str(fm.get("severity", "medium"))
    if severity not in SEVERITIES:
        raise ExperienceError(f"severity {severity!r} not in {sorted(SEVERITIES)}")

    checks_raw = fm.get("preflight_checks") or []
    checks: list[PreflightCheck] = []
    if not isinstance(checks_raw, list):
        raise ExperienceError("preflight_checks must be a list")
    for item in checks_raw:
        if isinstance(item, str):
            checks.append(PreflightCheck(check=item))
        elif isinstance(item, dict) and item.get("check"):
            checks.append(PreflightCheck(check=str(item["check"]),
                                         note=str(item.get("note", ""))))
        else:
            raise ExperienceError("preflight_checks entries need a 'check' command")

    if status == "verified" and not fm.get("verified_at"):
        raise ExperienceError("verified experiences require verified_at")

    return Experience(
        id=exp_id,
        title=str(fm.get("title", "")),
        task=task,
        components=as_list("components"),
        environments=as_list("environments"),
        symptoms=as_list("symptoms"),
        tags=as_list("tags"),
        severity=severity,
        root_cause=str(fm.get("root_cause", "")),
        resolution=str(fm.get("resolution", "")),
        verification=as_list("verification"),
        prevention=as_list("prevention"),
        preflight_checks=checks,
        status=status,
        created=str(fm.get("created", "")),
        updated=str(fm.get("updated", "")),
        source_run=fm.get("source_run"),
        verified_at=fm.get("verified_at"),
        deprecated_reason=fm.get("deprecated_reason"),
        path=path,
        body=body.strip(),
        source_project=fm.get("source_project"),
        source_id=fm.get("source_id"),
        promoted_at=fm.get("promoted_at"),
    )


def _render(exp: Experience) -> str:
    fm = yaml.safe_dump(exp.frontmatter_dict(), sort_keys=False, allow_unicode=True)
    return f"---\n{fm}---\n\n{exp.body}"


def _rewrite(exp: Experience) -> None:
    if exp.path is None:
        raise ExperienceError(f"{exp.id} has no backing file to update")
    exp.updated = date.today().isoformat()
    exp.path.write_text(_render(exp), encoding="utf-8")
