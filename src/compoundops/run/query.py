"""Read-side of .ops/runs: load, filter, aggregate, prune-plan.

RunRecorder (run/recorder.py) is the write side; everything here is
read-only over the run-*/run.yaml corpus — no manifest, no executor,
no mode gate. Corrupt records never break a query: they surface as
unreadable entries instead.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from compoundops.workflow.base import elide

PRUNE_HINT_THRESHOLD = 200
FAILING_STATUSES = {"failed", "timeout", "error", "blocked"}

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class RunSummary:
    id: str
    project: str = ""  # from run.yaml (multi-project reports)
    environment: str = ""
    task: str = ""
    mode: str = ""
    actor: str = ""
    status: str = ""  # RunStatus value, "running", or "" when unreadable
    started_at: str | None = None
    finished_at: str | None = None
    artifact_version: str | None = None
    problems: list[str] = field(default_factory=list)
    recalled: list[str] = field(default_factory=list)
    resolution: str = ""
    approvals: list = field(default_factory=list)  # approval chain
    safety_baseline: str | None = None  # org baseline version
    artifacts_count: int = 0
    dir: Path | None = None
    unreadable: bool = False

    @property
    def started_at_dt(self) -> datetime | None:
        return _parse_dt(self.started_at)

    @property
    def finished_at_dt(self) -> datetime | None:
        return _parse_dt(self.finished_at)

    @property
    def duration_seconds(self) -> int | None:
        start, end = self.started_at_dt, self.finished_at_dt
        if start is None or end is None:
            return None
        return max(0, int((end - start).total_seconds()))


def _parse_dt(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    # tz-aware required — the recorder always writes offsets; a naive
    # value (e.g. hand-edited) counts as unparseable, since naive vs
    # aware datetimes cannot be compared for sorting.
    if dt.tzinfo is None:
        return None
    return dt


def _is_run_dir(path: Path) -> bool:
    """A prunable/loadable run dir: direct child of runs/, run-* name, real dir."""
    return (path.is_dir() and not path.is_symlink()
            and path.name.startswith("run-"))


def load_runs(root: Path) -> list[RunSummary]:
    runs_dir = Path(root) / ".ops" / "runs"
    if not runs_dir.is_dir():
        return []
    out: list[RunSummary] = []
    for run_dir in sorted(runs_dir.iterdir()):
        if not _is_run_dir(run_dir):
            continue
        out.append(_load_one(run_dir))
    out.sort(key=lambda r: (r.started_at_dt or _EPOCH, r.id), reverse=True)
    return out


def _load_one(run_dir: Path) -> RunSummary:
    run_id = run_dir.name
    yaml_path = run_dir / "run.yaml"
    if not yaml_path.is_file():
        return RunSummary(id=run_id, dir=run_dir, unreadable=True)
    try:
        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return RunSummary(id=run_id, dir=run_dir, unreadable=True)
    if not isinstance(data, dict):
        return RunSummary(id=run_id, dir=run_dir, unreadable=True)
    if data.get("started_at") and _parse_dt(data.get("started_at")) is None:
        return RunSummary(id=run_id, dir=run_dir, unreadable=True)
    return RunSummary(
        id=str(data.get("id") or run_id),
        project=str(data.get("project") or ""),
        environment=str(data.get("environment") or ""),
        task=str(data.get("task") or ""),
        mode=str(data.get("mode") or ""),
        actor=str(data.get("actor") or ""),
        status=str(data.get("status") or ""),
        started_at=data.get("started_at"),
        finished_at=data.get("finished_at"),
        artifact_version=data.get("artifact_version"),
        problems=[str(p) for p in (data.get("problems") or [])],
        recalled=[str(e) for e in (data.get("recalled_experiences") or [])],
        resolution=str(data.get("resolution") or ""),
        approvals=list(data.get("approvals") or []),
        safety_baseline=data.get("safety_baseline"),
        artifacts_count=len(data.get("artifacts") or []),
        dir=run_dir,
    )


def filter_runs(
    runs: list[RunSummary], *, env: str | None = None,
    task: str | None = None, status: str | None = None,
    actor: str | None = None,
) -> list[RunSummary]:
    out = runs
    if env:
        out = [r for r in out if r.environment == env]
    if task:
        out = [r for r in out if r.task == task]
    if status:
        out = [r for r in out if r.status == status]
    if actor:
        out = [r for r in out if r.actor == actor]
    return out


def list_entry(run: RunSummary) -> dict:
    return {
        "id": run.id,
        "task": run.task,
        "environment": run.environment,
        "mode": run.mode,
        "actor": run.actor,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "duration_seconds": run.duration_seconds,
        "artifact_version": run.artifact_version,
        "problems_count": len(run.problems),
        "recalled_count": len(run.recalled),
        "unreadable": run.unreadable,
        "dir": str(run.dir) if run.dir else None,
    }


def _short_dt(value: str | None) -> str:
    dt = _parse_dt(value)
    if dt is None:
        return "-"
    return dt.strftime("%m-%d %H:%M")


def fmt_duration(run: RunSummary) -> str:
    secs = run.duration_seconds
    if secs is None:
        return "-"
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m{secs % 60:02d}s"
    return f"{secs // 3600}h{(secs % 3600) // 60:02d}m"


def render_list(runs: list[RunSummary], *, limit: int) -> str:
    if not runs:
        return "no runs recorded under .ops/runs yet"
    lines = []
    for run in runs[:limit]:
        if run.unreadable:
            lines.append(f"{run.id}  (unreadable)")
            continue
        lines.append(
            f"{run.id}  {run.task:<8} {run.environment:<6} {run.status:<10} "
            f"{run.actor:<8} {_short_dt(run.finished_at or run.started_at):>11} "
            f"{fmt_duration(run):>7}"
        )
    return "\n".join(lines)


def _pct(part: int, total: int) -> int:
    return int(round(part * 100 / total)) if total else 0


def build_report(
    window_runs: list[RunSummary], disk_runs: list[RunSummary], *,
    days: int | None, now: datetime,
) -> dict:
    """window_runs/disk_runs newest-first (load_runs order); failures/timeline
    caps slice on that order."""
    totals = {"total": len(window_runs), "successful": 0, "failed": 0,
              "blocked": 0, "timeout": 0, "error": 0, "running": 0}
    for run in window_runs:
        if run.status in totals:
            totals[run.status] += 1

    by_task: dict[str, dict] = {}
    for run in window_runs:
        row = by_task.setdefault(run.task or "(none)", {
            "task": run.task or "(none)", "total": 0, "successful": 0,
            "failed": 0, "blocked": 0, "timeout": 0, "error": 0})
        row["total"] += 1
        if run.status in row:
            row[run.status] += 1

    timeline = [r for r in window_runs
                if r.task == "deploy" and r.artifact_version]
    timeline = sorted(timeline, key=lambda r: r.started_at_dt or _EPOCH,
                      reverse=True)[:20]

    failures = []
    for run in [r for r in window_runs if r.status in FAILING_STATUSES][:10]:
        # spec §4.2: first problem → else the run's resolution → else the
        # placeholder when neither was recorded.
        problem = (run.problems[0] if run.problems
                   else run.resolution or "(no problem recorded)")
        failures.append({"id": run.id, "project": run.project,
                         "task": run.task,
                         "environment": run.environment, "status": run.status,
                         "started_at": run.started_at, "problem": problem})

    counts: dict[str, int] = {}
    for run in window_runs:
        for exp_id in run.recalled:
            counts[exp_id] = counts.get(exp_id, 0) + 1
    by_experience = [{"id": exp_id, "times": n}
                     for exp_id, n in sorted(counts.items(),
                                              key=lambda kv: (-kv[1], kv[0]))]

    unreadable = sum(1 for r in disk_runs if r.unreadable)
    return {
        "window": {
            "days": days,
            "since": (now - timedelta(days=days)).isoformat(timespec="seconds")
                     if days is not None else None,
            "until": now.isoformat(timespec="seconds"),
        },
        "totals": totals,
        "success_rate": round(totals["successful"] / totals["total"], 2)
                        if totals["total"] else 0.0,
        "by_task": [by_task[k] for k in sorted(by_task)],
        # dict rows (not RunSummary objects) so --json can serialize them
        "deploy_timeline": [
            {"id": r.id, "project": r.project, "environment": r.environment,
             "status": r.status, "started_at": r.started_at,
             "artifact_version": r.artifact_version}
            for r in reversed(timeline)
        ],
        "failures": failures,
        "experience": {
            "runs_with_recall": sum(1 for r in window_runs if r.recalled),
            "by_experience": by_experience,
        },
        "housekeeping": {
            "run_dirs_on_disk": len(disk_runs),
            "unreadable": unreadable,
            "prune_hint": len(disk_runs) > PRUNE_HINT_THRESHOLD,
        },
    }


def render_report(data: dict) -> str:
    t = data["totals"]
    days = data["window"]["days"]
    span = (f"last {days} days" if days is not None
            else "all recorded runs")
    lines = [
        f"# Runs report — {span} (through {data['window']['until']})",
        "",
        f"- total: {t['total']} runs — successful {t['successful']} · "
        f"failed {t['failed']} · blocked {t['blocked']} · "
        f"timeout {t['timeout']} · error {t['error']} · running {t['running']}",
        f"- success rate: {_pct(t['successful'], t['total'])}% "
        "(successful / total; blocked, timeout and error count as not "
        "successful)",
    ]
    if t["total"] == 0:
        hint = (f"no runs in the last {days} days — try --since 30 or --all"
                if days is not None else "no runs recorded")
        lines += ["", hint]
    else:
        lines += ["", "## By task"]
        for row in data["by_task"]:
            extra = ", ".join(f"{row[k]} {k}" for k in
                              ("failed", "blocked", "timeout", "error")
                              if row[k])
            suffix = f" ({extra})" if extra else ""
            lines.append(f"- {row['task']}: {row['total']} runs, "
                         f"{_pct(row['successful'], row['total'])}% "
                         f"successful{suffix}")
        lines += ["", "## Deploy timeline (latest 20)"]
        if data["deploy_timeline"]:
            for row in data["deploy_timeline"]:
                lines.append(
                    f"- {_short_dt(row['started_at'])}  {row['environment']}  "
                    f"{row['artifact_version']}  {row['status']}  ({row['id']})")
        else:
            lines.append("- (no versioned deploys in window)")
        lines += ["", "## Recent failures (latest 10)"]
        if data["failures"]:
            for row in data["failures"]:
                first = row["problem"].splitlines()[0]
                proj = f"{row.get('project') or '?'}:" if row.get("project") else ""
                lines.append(f"- {proj}{row['id']} {row['task']}"
                             f"/{row['environment']}"
                             f" — {elide(first, 120)}")
        else:
            lines.append("- (none)")
        lines += ["", "## Experience activity"]
        exp = data["experience"]
        if exp["runs_with_recall"]:
            listing = ", ".join(f"{e['id']} ×{e['times']}"
                                for e in exp["by_experience"])
            lines.append(f"- recalled in {exp['runs_with_recall']} runs: "
                         f"{listing}")
        else:
            lines.append("- no experiences recalled in window")
        if t["blocked"]:
            lines.append(f"- {t['blocked']} blocked runs (see failures above)")
    hk = data["housekeeping"]
    bits = [f"{hk['run_dirs_on_disk']} run dirs on disk"]
    if hk["unreadable"]:
        bits.append(f"{hk['unreadable']} unreadable")
    lines += ["", "## Housekeeping", "- " + ", ".join(bits)]
    if hk["prune_hint"]:
        lines.append("- consider `compoundops runs prune --keep 100`")
    return "\n".join(lines)


def read_run_yaml(run: RunSummary) -> dict | None:
    if run.dir is None or run.unreadable:
        return None
    try:
        data = yaml.safe_load((run.dir / "run.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def render_show(run: RunSummary) -> str:
    if run.unreadable:
        return (f"{run.id}: (unreadable run record — no parseable run.yaml)\n"
                f"dir: {run.dir}")
    summary = run.dir / "summary.md" if run.dir else None
    if summary is not None and summary.is_file():
        try:
            return f"{summary.read_text(encoding='utf-8').rstrip()}\n\ndir: {run.dir}"
        except (OSError, UnicodeDecodeError):
            pass  # binary or unreadable summary — fall through to basic record
    stale = ""
    if run.status == "running":
        stale = ("\nstill marked running (stale if no compoundops process "
                 "is active)")
    return (f"# Run {run.id}\n\n"
            f"- task: {run.task} / env {run.environment} / mode {run.mode}\n"
            f"- actor: {run.actor} — started {run.started_at}\n"
            f"- status: {run.status}{stale}")


@dataclass
class PrunePlan:
    keep: int | None
    older_than_days: int | None
    to_delete: list[RunSummary]
    skipped_running: list[str]
    skipped_unreadable: list[str]


def plan_prune(
    runs: list[RunSummary], *, keep: int | None = None,
    older_than_days: int | None = None, now: datetime,
) -> PrunePlan:
    """runs must be newest-first (load_runs order). Never touches runs
    still marked running or unreadable ones."""
    pool = [r for r in runs if not r.unreadable and r.status != "running"]
    candidates = pool
    if keep is not None:
        candidates = candidates[keep:]
    if older_than_days is not None:
        cutoff = now - timedelta(days=older_than_days)
        candidates = [r for r in candidates
                      if r.started_at_dt is not None
                      and r.started_at_dt < cutoff]
    return PrunePlan(
        keep=keep, older_than_days=older_than_days, to_delete=candidates,
        skipped_running=[r.id for r in runs
                         if not r.unreadable and r.status == "running"],
        skipped_unreadable=[r.id for r in runs if r.unreadable],
    )


def execute_prune(plan: PrunePlan) -> tuple[list[str], list[str]]:
    """Delete planned run dirs; an undeletable dir is reported, never
    aborts the sweep (partial delete + crash was the old behavior)."""
    deleted: list[str] = []
    failed: list[str] = []
    for run in plan.to_delete:
        if run.dir is None or not _is_run_dir(run.dir):
            continue  # defense in depth: plan is built from loader output only
        try:
            shutil.rmtree(run.dir)
        except OSError:
            failed.append(run.id)
            continue
        deleted.append(run.id)
    return deleted, failed


def prune_plan_payload(plan: PrunePlan) -> dict:
    return {
        "criteria": {"keep": plan.keep, "older_than_days": plan.older_than_days},
        "would_delete_ids": [r.id for r in plan.to_delete],
        "skipped_running": plan.skipped_running,
        "skipped_unreadable": plan.skipped_unreadable,
    }


def render_prune_plan(plan: PrunePlan) -> str:
    crit = []
    if plan.keep is not None:
        crit.append(f"keep={plan.keep}")
    if plan.older_than_days is not None:
        crit.append(f"older-than={plan.older_than_days}d")
    keep_note = (f"; newest {plan.keep} kept"
                 if plan.keep is not None else "")
    lines = [f"# Prune plan ({', '.join(crit)})",
             f"would delete {len(plan.to_delete)} run dirs "
             f"(oldest first{keep_note}):"]
    oldest_first = sorted(plan.to_delete,
                          key=lambda r: r.started_at_dt or _EPOCH)
    for run in oldest_first[:50]:
        lines.append(f"  {run.id}  {run.task:<8} {run.status:<10} "
                     f"{_short_dt(run.started_at):>11}")
    if len(plan.to_delete) > 50:
        lines.append(f"  ... and {len(plan.to_delete) - 50} more")
    if not plan.to_delete:
        lines.append("  (nothing matches — nothing to delete)")
    if plan.skipped_running:
        lines.append(f"skipped {len(plan.skipped_running)} still marked "
                     f"running: {', '.join(plan.skipped_running)}")
        lines.append("  (could be in flight or stale — check with "
                     "`compoundops runs show <id>` first)")
    if plan.skipped_unreadable:
        lines.append(f"skipped {len(plan.skipped_unreadable)} unreadable: "
                     + ", ".join(plan.skipped_unreadable))
    lines.append("re-run with --yes to delete")
    return "\n".join(lines)


# -- multi-project aggregation --------------------------------


def _project_name_of(project_dir: Path) -> str:
    try:
        data = yaml.safe_load(
            (project_dir / ".ops" / "project-ops.yaml").read_text(encoding="utf-8")) or {}
        name = data.get("project", {}).get("name")
        return name if isinstance(name, str) and name else project_dir.name
    except (OSError, yaml.YAMLError, AttributeError):
        return project_dir.name


def discover_project_runs(root: Path) -> dict[str, list[RunSummary]]:
    """Direct children of root that contain .ops/runs -> loaded runs.
    Label prefers the manifest's project.name, falls back to dir name.
    When no child qualifies but root itself is a project, it degrades to
    a single-entry dict (so `--root .` behaves like the plain report)."""
    root = Path(root)
    out: dict[str, list[RunSummary]] = {}
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if (child / ".ops" / "runs").is_dir():
                out[_project_name_of(child)] = load_runs(child)
    if not out and (root / ".ops" / "runs").is_dir():
        out[_project_name_of(root)] = load_runs(root)
    return out


def build_multi_report(project_runs: dict[str, list[RunSummary]], *,
                       days: int | None, now: datetime) -> dict:
    """Per-project rows plus the standard global report over the merged
    set (newest-first). Manifest-free like every runs query."""
    merged = sorted(
        (r for runs in project_runs.values() for r in runs),
        key=lambda r: (r.started_at_dt or _EPOCH, r.id), reverse=True)
    cutoff = now - timedelta(days=days) if days is not None else None

    rows = []
    for name, runs in sorted(project_runs.items()):
        window = [r for r in runs if not r.unreadable and (
            cutoff is None
            or (r.started_at_dt is not None and r.started_at_dt >= cutoff))]
        successful = sum(1 for r in window if r.status == "successful")
        rows.append({
            "project": name,
            "total": len(window),
            "successful": successful,
            "success_rate": round(successful / len(window), 2) if window else 0.0,
            "deploys": sum(1 for r in window if r.task == "deploy"),
            "runs_with_recall": sum(1 for r in window if r.recalled),
            "preflight_blocks": sum(
                1 for r in window
                if r.task == "deploy" and r.status == "blocked"
                and any("preflight" in p for p in r.problems)),
            "unreadable": sum(1 for r in runs if r.unreadable),
        })
    return {"projects": rows,
            "global": build_report(merged, merged, days=days, now=now)}


def render_multi_report(data: dict) -> str:
    lines = [f"# Multi-project runs report — "
             f"{len(data['projects'])} project(s)"]
    lines += ["", "## Projects"]
    for row in data["projects"]:
        if not row["total"] and not row["unreadable"]:
            lines.append(f"- {row['project']}: (no runs in window)")
            continue
        bits = [f"{row['total']} runs",
                f"{_pct(row['successful'], row['total'])}% successful",
                f"{row['deploys']} deploy(s)",
                f"{row['runs_with_recall']} with recall"]
        if row["preflight_blocks"]:
            bits.append(f"{row['preflight_blocks']} preflight block(s)")
        if row["unreadable"]:
            bits.append(f"{row['unreadable']} unreadable")
        lines.append(f"- {row['project']}: " + ", ".join(bits))
    return "\n".join(lines) + "\n\n" + render_report(data["global"])


# -- audit export ---------------------------------------------


def build_audit(runs: list[RunSummary], *, days: int | None, now: datetime,
                all_modes: bool = False) -> dict:
    """Compliance view over (by default) apply-mode runs: who/when/env/task,
    approver chain, safety baseline version, evidence pointers."""
    cutoff = now - timedelta(days=days) if days is not None else None
    rows = []
    for r in runs:
        if r.unreadable:
            continue
        if not all_modes and r.mode != "apply":
            continue
        if cutoff is not None and (r.started_at_dt is None
                                   or r.started_at_dt < cutoff):
            continue
        rows.append({
            "id": r.id, "project": r.project, "environment": r.environment,
            "task": r.task, "actor": r.actor, "mode": r.mode,
            "status": r.status,
            "started_at": r.started_at, "finished_at": r.finished_at,
            "approvals": [{"digest": a.get("digest"), "actor": a.get("actor"),
                           "at": a.get("at")} for a in r.approvals],
            "safety_baseline": r.safety_baseline,
            "problems": r.problems,
            "evidence_files": r.artifacts_count,
            "run_dir": str(r.dir) if r.dir else None,
        })
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
    approvals_by_actor: dict[str, int] = {}
    for row in rows:
        for approval in row["approvals"]:
            actor = str(approval.get("actor") or "?")
            approvals_by_actor[actor] = approvals_by_actor.get(actor, 0) + 1
    return {
        "window": {"days": days,
                   "until": now.isoformat(timespec="seconds")},
        "mode_filter": "all" if all_modes else "apply",
        "runs": rows,
        "summary": {
            "total": len(rows),
            "by_status": by_status,
            "distinct_actors": sorted({r["actor"] for r in rows if r["actor"]}),
            "approvals_by_actor": approvals_by_actor,
        },
    }


def render_audit(data: dict) -> str:
    mode_note = ("all modes" if data["mode_filter"] == "all"
                 else "apply-mode runs only (--all-modes to widen)")
    lines = [f"# Audit report — {mode_note} "
             f"(through {data['window']['until']})"]
    s = data["summary"]
    lines += ["", "## Summary",
              f"- {s['total']} run(s): "
              + ", ".join(f"{v} {k}" for k, v in sorted(s["by_status"].items())),
              f"- distinct actors: {', '.join(s['distinct_actors']) or '-'}",
              f"- approvals consumed: "
              + (", ".join(f"{a} ×{n}" for a, n
                           in sorted(s["approvals_by_actor"].items()))
                 or "none")]
    lines += ["", "## Runs (newest first)"]
    if not data["runs"]:
        lines.append("- (no runs match)")
    for row in data["runs"]:
        rid = row["id"]
        when = row["started_at"] or "?"
        proj = row["project"] or "?"
        actor = row["actor"] or "?"
        lines.append(f"- {when}  {rid}  {proj}/{row['environment']}  "
                     f"{row['task']}  actor={actor}  {row['status']}")
        for approval in row["approvals"]:
            who = approval.get("actor")
            digest = str(approval.get("digest"))[:8]
            at = approval.get("at")
            lines.append(f"    approved by {who} (digest {digest}…, at {at})")
        if row["safety_baseline"]:
            lines.append(f"    baseline: {row['safety_baseline']}")
        for problem in row["problems"][:3]:
            first = problem.splitlines()[0]
            lines.append(f"    ! {elide(first, 120)}")
        lines.append(f"    evidence: {row['evidence_files']} file(s) — "
                     f"{row['run_dir']}")
    return "\n".join(lines)
