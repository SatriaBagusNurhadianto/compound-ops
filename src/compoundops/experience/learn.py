"""learn: turn a run record into a lesson candidate (docs/experience-loop.md
section 3).

Deterministic extraction only — facts come from the run record; judgment
fields (root cause narrative, prevention) are scaffolded for human review.
Three governance gates from the reference review:
  - capture bar: a clean successful run has nothing durable to learn
    (force-override available)
  - evidence bar: a failed run with no captured command output (*-output.txt)
    would yield hollow symptoms — refuse unless forced
  - update-don't-duplicate: an overlapping existing experience blocks the
    write and names the id to update instead
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from compoundops.experience.store import ExperienceStore
from compoundops.models.experience import Experience
from compoundops.models.run import RunStatus


class LearnError(Exception):
    pass


_ERROR_LINE = re.compile(
    r"error|denied|refused|not found|traceback|exception|fatal", re.IGNORECASE)
_MAX_EXTRACTED_SYMPTOMS = 3


def _output_evidence_files(run_dir: Path) -> list[Path]:
    evidence = run_dir / "evidence"
    return sorted(evidence.glob("*-output.txt")) if evidence.is_dir() else []


def _extract_error_lines(evidence_files: list[Path]) -> list[str]:
    """Up to 3 error-signature lines from captured command output, file order."""
    picked: list[str] = []
    for path in evidence_files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for line in text.splitlines():
            if line.strip() and _ERROR_LINE.search(line):
                picked.append(line.strip()[:200])
                if len(picked) >= _MAX_EXTRACTED_SYMPTOMS:
                    return picked
    return picked


def learn_from_run(store: ExperienceStore, run_dir: str | Path, *, force: bool = False) -> Experience:
    run_dir = Path(run_dir)
    run_yaml = run_dir / "run.yaml"
    if not run_yaml.is_file():
        raise LearnError(f"run record not found: {run_dir}")
    run = yaml.safe_load(run_yaml.read_text(encoding="utf-8")) or {}

    problems = [str(p) for p in run.get("problems") or []]
    status = run.get("status", "")
    if not problems and status == RunStatus.successful.value and not force:
        raise LearnError(
            "nothing durable to learn: run succeeded with no recorded problems "
            "(capture bar: would the problem plausibly recur without a note?) "
            "— pass --force if you disagree"
        )

    output_evidence = _output_evidence_files(run_dir)
    if (problems and status != RunStatus.successful.value
            and not output_evidence and not force):
        raise LearnError(
            "run record has no captured command output (*-output.txt evidence) — "
            "symptoms would be hollow (e.g. 'deploy command failed (exit=1)'). "
            "Re-run the failing task to capture output (deploy/test/rollback do "
            "this automatically), or pass --force to draft anyway"
        )

    task = run.get("task", "generic")
    environment = run.get("environment", "dev")
    components = _infer_components(problems, store.project_root)

    extracted = _extract_error_lines(output_evidence)
    symptoms = extracted + problems

    draft = Experience.draft(
        title=f"{task}: {symptoms[0][:100]}" if symptoms else f"{task} lesson",
        task=task,
        components=components,
        environments=[environment],
        symptoms=symptoms,
        tags=[],
        severity="medium",
        root_cause="(to be filled during human review)",
        resolution=str(run.get("resolution") or ""),
        verification=[],
        prevention=[],
        preflight_checks=[],
        source_run=run.get("id"),
    )
    draft.body = _scaffold_body(run, run_dir, problems)

    if not force:
        duplicate = _find_duplicate(store, draft)
        if duplicate is not None:
            raise LearnError(
                f"an existing experience already covers this "
                f"(task={draft.task}, overlapping components/symptoms): {duplicate.id} "
                f"at {duplicate.path} — update it instead of duplicating "
                f"(pass --force to create anyway)"
            )
    return store.add(draft)


def _infer_components(problems: list[str], project_root: Path | None) -> list[str]:
    """Services named in the problem text; all services if none named."""
    if project_root is None:
        return []
    try:
        from compoundops.manifest.loader import load_manifest
        manifest = load_manifest(project_root)
    except Exception:
        return []
    named = [name for name in manifest.services
             if any(name.lower() in p.lower() for p in problems)]
    return named or list(manifest.services)


def _find_duplicate(store: ExperienceStore, draft: Experience) -> Experience | None:
    draft_terms = [s.lower() for s in draft.symptoms]
    for exp in store.experiences:
        if exp.task != draft.task:
            continue
        comp_overlap = any(
            dc.lower() in ec.lower() or ec.lower() in dc.lower()
            for dc in draft.components for ec in exp.components
        )
        symptom_overlap = any(
            dt in es.lower() or es.lower() in dt
            for dt in draft_terms for es in exp.symptoms
        )
        if comp_overlap or symptom_overlap:
            return exp
    return None


def _scaffold_body(run: dict, run_dir: Path, problems: list[str]) -> str:
    evidence_files = sorted(p.name for p in (run_dir / "evidence").glob("*")
                            if p.is_file()) if (run_dir / "evidence").is_dir() else []
    evidence_lines = "\n".join(f"- evidence/{name}" for name in evidence_files) or "- (none)"
    symptoms = "\n".join(f"- {p}" for p in problems) or "- (none recorded)"
    return f"""## Context
Project {run.get('project', '?')} / environment {run.get('environment', '?')} /
task {run.get('task', '?')} (mode {run.get('mode', '?')}), run {run.get('id', '?')}.

## Symptoms
{symptoms}

## Evidence
Run record: {run_dir}
{evidence_lines}
Commands log: {run_dir / 'commands.log'}

## Investigation
(to be filled during human review — hypotheses considered, how each was
confirmed or eliminated)

## Root Cause
(to be filled during human review)

## Resolution
{run.get('resolution') or '(to be filled during human review)'}

## Verification
(to be filled — how the fix was proven: checks run, results)

## Prevention
(to be filled — how to detect or avoid this next time; consider adding a
machine-runnable preflight_checks entry)

## Applicability
(when this lesson does NOT apply)
"""
