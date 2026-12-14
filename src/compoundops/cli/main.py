"""compoundops CLI entry point.

Exit codes (the agent-facing contract):
    0  success
    1  run executed and failed
    2  blocked by safety policy / argparse usage error
    3  configuration or usage problem (bad manifest, unknown env)
"""

from __future__ import annotations

import argparse
import json

import yaml

from compoundops.safety.baseline import SafetyBaselineError
import os
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

from compoundops import __version__
from compoundops.manifest.loader import ManifestError, load_manifest
from compoundops.manifest.template import (
    TEMPLATE_NAMES, TEMPLATE_WRAPPERS, template_path,
)
from compoundops.models.run import RunStatus
from compoundops.run.recorder import RunLockBlocked, RunRecorder
from compoundops.safety.policy import SafetyMode
from compoundops.skillcheck import SKILL_HOST_DIRS
from compoundops.workflow.base import WorkflowContext, WorkflowResult
from compoundops.workflow import deploy as deploy_workflow
from compoundops.workflow import diagnose as diagnose_workflow
from compoundops.workflow import health as health_workflow
from compoundops.workflow import inspect as inspect_workflow
from compoundops.workflow import rollback as rollback_workflow
from compoundops.workflow import run_task as run_task_workflow
from compoundops.workflow import testing as test_workflow
from compoundops.workflow import verify as verify_workflow

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2
EXIT_CONFIG = 3

WORKFLOW_RUNNERS = {
    "inspect": inspect_workflow.run,
    "test": test_workflow.run,
    "verify": verify_workflow.run,
    "health": health_workflow.run,
    "deploy": deploy_workflow.run,
    "rollback": rollback_workflow.run,
    "run": run_task_workflow.run,
    "diagnose": diagnose_workflow.run,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="compoundops",
        description="Agentic delivery, operations & operational memory "
                    "(run `compoundops <command> --help` for details)",
    )
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project-dir", default=".", help="target project root (default: cwd)")

    workflow_parent = argparse.ArgumentParser(add_help=False, parents=[common])
    workflow_parent.add_argument("--env", default="dev", help="environment from the manifest (default: dev)")
    workflow_parent.add_argument(
        "--mode", choices=["read", "plan", "apply"], default=None,
        help="safety mode (default: read; deploy and rollback default to plan)",
    )
    workflow_parent.add_argument("--json", dest="json", action="store_true",
                                 help="machine-readable JSON output")
    workflow_parent.add_argument("--actor", default=None,
                                 help="who is running this (agent id, session, user); "
                                      "default: $COMPOUNDOPS_ACTOR or $USER")

    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "test", "verify", "health"):
        sub.add_parser(name, parents=[workflow_parent], help=f"{name} workflow")
    deploy_p = sub.add_parser("deploy", parents=[workflow_parent], help="deploy workflow")
    deploy_p.add_argument("--approve", action="store_true",
                          help="confirmation token for APPLY on protected environments; "
                               "the agent may pass this only after explicit human approval")
    deploy_p.add_argument("--accept-risks", dest="accept_risks", action="store_true",
                          help="proceed despite failing high-severity preflight checks")
    rollback_p = sub.add_parser("rollback", parents=[workflow_parent],
                                help="rollback workflow")
    rollback_p.add_argument("--approve", action="store_true",
                            help="confirmation token for APPLY on protected environments; "
                                 "the agent may pass this only after explicit human approval")
    run_p = sub.add_parser("run", parents=[workflow_parent],
                           help="run a manifest-declared custom task (tasks:<name>)")
    run_p.add_argument("task_name", metavar="task",
                       help="task name from the manifest's tasks: section")
    run_p.add_argument("--approve", action="store_true",
                       help="confirmation token for APPLY on protected environments; "
                            "the agent may pass this only after explicit human approval")
    for name in ("diagnose",):
        diag_p = sub.add_parser(name, parents=[workflow_parent],
                                help="evidence-driven diagnosis (read-only)")
    diag_p.add_argument("--service", help="scope to one manifest service")
    diag_p.add_argument("--symptom", default="", help="observed symptom text")

    recall_p = sub.add_parser("recall", parents=[workflow_parent],
                              help="recall relevant experiences before a task")
    recall_p.add_argument("--task")
    recall_p.add_argument("--component", action="append", dest="components")
    recall_p.add_argument("--symptom", dest="symptoms", action="append")
    recall_p.add_argument("--keywords", default="")
    recall_p.add_argument("--top", type=int, default=5)
    recall_p.add_argument("--include-candidates", dest="include_candidates",
                          action="store_true")

    learn_p = sub.add_parser("learn", parents=[common],
                             help="extract a lesson candidate from a run record")
    learn_p.add_argument("--run", help="run id or path (default: latest run)")
    learn_p.add_argument("--force", action="store_true",
                         help="override the capture bar and duplicate protection")
    learn_p.add_argument("--json", dest="json", action="store_true")

    init_p = sub.add_parser("init", parents=[common], help="scaffold .ops/project-ops.yaml")
    init_p.add_argument("--force", action="store_true", help="overwrite an existing manifest")
    init_p.add_argument("--template", default="default", choices=TEMPLATE_NAMES,
                        help="scaffold template (default: %(default)s)")
    init_p.add_argument("--detect", action="store_true",
                        help="detect the project kind and use the matching template")
    init_p.add_argument("--json", dest="json", action="store_true",
                        help="machine-readable JSON output")

    skill_p = sub.add_parser("skill-install", parents=[common],
                             help="install the compound-ops skill for Claude Code, "
                                  "Codex and Cursor (one Agent Skills package)")
    skill_p.add_argument("--host", default="claude", choices=["claude", "codex", "cursor", "all"],
                         help="user-level install target (default: %(default)s; "
                              "'all' writes ~/.claude/skills + ~/.agents/skills — the "
                              "shared agents dir is read natively by Codex and Cursor)")
    skill_p.add_argument("--project", nargs="?", const=".", default=None, metavar="DIR",
                         help="install into a project's .agents/skills/ and .claude/skills/ "
                              "so every agent tool discovers it on clone (DIR default: cwd)")
    skill_p.add_argument("--target", default=None,
                         help="explicit skills directory (overrides --host)")
    skill_p.add_argument("--json", dest="json", action="store_true",
                         help="machine-readable JSON output")

    appr_p = sub.add_parser("approve", parents=[common],
                            help="record HUMAN approval of a plan digest "
                                 "(interactive terminal required)")
    appr_p.add_argument("--env", required=True)
    appr_p.add_argument("--task", required=True)
    appr_p.add_argument("--digest", required=True,
                        help="plan digest from the plan/blocked output")
    appr_p.add_argument("--ttl", type=int, default=30, metavar="MIN",
                        help="minutes the approval stays valid (default 30, "
                             "max 1440)")

    val_p = sub.add_parser("validate", parents=[common],
                           help="validate .ops/project-ops.yaml (no side effects)")
    val_p.add_argument("--json", dest="json", action="store_true")

    fb_p = sub.add_parser("feedback", parents=[common],
                          help="file a tool-feedback issue on the configured "
                               "tracker (GitHub Issues by default)")
    fb_p.add_argument("--title", required=True,
                      help="issue title (dedup key: exact open-issue title match)")
    fb_p.add_argument("--body", required=True,
                      help="issue body; environment footer is appended automatically")
    fb_p.add_argument("--kind", choices=["bug", "suggestion"], default="bug",
                      help="feedback kind (default: %(default)s; becomes a label)")
    # dest must not be "command": the subparsers dest is also "command", and
    # the subparser's option default (None) would overwrite the parsed
    # subcommand name in the namespace (argparse copies all sub-namespace
    # attrs over the parent's), breaking dispatch.
    fb_p.add_argument("--command", dest="failed_command",
                      help="the compoundops command that failed or falls short")
    fb_p.add_argument("--run-id", dest="run_id",
                      help="related .ops/runs/<run-id> (referenced in the footer only)")
    fb_p.add_argument("--json", dest="json", action="store_true",
                      help="machine-readable JSON output")

    runs_grp = sub.add_parser("runs", parents=[common],
                              help="run-history queries and cleanup "
                                   "(no manifest needed)")
    runs_grp.add_argument("--json", dest="json", action="store_true",
                          default=argparse.SUPPRESS)
    runs_common = argparse.ArgumentParser(add_help=False)
    runs_common.add_argument("--json", dest="json", action="store_true",
                             default=argparse.SUPPRESS)
    runs_sub = runs_grp.add_subparsers(dest="runs_command", required=True)
    runs_list = runs_sub.add_parser("list", parents=[runs_common],
                                    help="list recorded runs (newest first)")
    runs_list.add_argument("--env")
    runs_list.add_argument("--task")
    runs_list.add_argument("--status", choices=[
        "successful", "failed", "timeout", "error", "blocked", "running"])
    runs_list.add_argument("--actor")
    runs_list.add_argument("--limit", type=int, default=20,
                           help="max rows (default: %(default)s)")
    runs_rep = runs_sub.add_parser("report", parents=[runs_common],
                                   help="cross-run report over a time window")
    runs_rep.add_argument("--env")
    runs_rep.add_argument("--task")
    runs_rep.add_argument("--since", type=int, default=7, metavar="DAYS",
                          help="window in days (default: %(default)s)")
    runs_rep.add_argument("--all", action="store_true",
                          help="ignore the window; report all runs")
    runs_rep.add_argument("--root", default=None, metavar="DIR",
                          help="aggregate over the project directories "
                               "under DIR (multi-project report)")
    runs_show = runs_sub.add_parser("show", parents=[runs_common],
                                    help="show one run in full")
    runs_show.add_argument("run_id", metavar="run-id")
    runs_prune = runs_sub.add_parser("prune", parents=[runs_common],
                                     help="plan (and with --yes, delete) "
                                          "old run dirs")
    runs_prune.add_argument("--keep", type=int, metavar="N",
                            help="keep the newest N run dirs")
    runs_prune.add_argument("--older-than", type=int, dest="older_than",
                            metavar="DAYS",
                            help="delete runs started more than DAYS days ago")
    runs_prune.add_argument("--yes", action="store_true",
                            help="actually delete (default: print the plan only)")
    runs_audit = runs_sub.add_parser("audit", parents=[runs_common],
                                     help="compliance view over (apply) runs: "
                                          "who/when/env, approver chain, "
                                          "baseline, evidence pointers")
    runs_audit.add_argument("--since", type=int, default=30, metavar="DAYS",
                            help="window in days (default: %(default)s)")
    runs_audit.add_argument("--all", action="store_true",
                            help="ignore the window; audit all runs")
    runs_audit.add_argument("--all-modes", dest="all_modes",
                            action="store_true",
                            help="include read/plan runs too (default: "
                                 "apply-mode runs only)")
    runs_audit.add_argument("--env")
    runs_audit.add_argument("--actor")
    runs_audit.add_argument("--task")
    runs_audit.add_argument("--root", default=None, metavar="DIR",
                             help="aggregate over the project directories "
                                  "under DIR (org-wide audit)")

    schk_p = sub.add_parser("skill-check", parents=[common],
                            help="check installed skill copies for drift "
                                 "against this CLI (read-only, advisory)")
    schk_p.add_argument("--json", dest="json", action="store_true",
                        help="machine-readable JSON output")

    exp = sub.add_parser("experience", parents=[common],
                         help="experience store management")
    exp.add_argument("--json", dest="json", action="store_true",
                     default=argparse.SUPPRESS)
    exp_common = argparse.ArgumentParser(add_help=False, parents=[common])
    exp_common.add_argument("--json", dest="json", action="store_true",
                            default=argparse.SUPPRESS)
    exp_sub = exp.add_subparsers(dest="experience_command", required=True)
    exp_list = exp_sub.add_parser("list", parents=[exp_common], help="list experiences")
    exp_list.add_argument("--status", choices=["candidate", "verified", "deprecated"])
    exp_verify = exp_sub.add_parser("verify", parents=[exp_common],
                                    help="promote to verified (human action)")
    exp_verify.add_argument("id")
    exp_dep = exp_sub.add_parser("deprecate", parents=[exp_common], help="mark deprecated")
    exp_pro = exp_sub.add_parser("promote", parents=[exp_common],
                                 help="copy a VERIFIED experience into the "
                                      "org library ($COMPOUNDOPS_ORG_EXPERIENCES)")
    exp_pro.add_argument("id", metavar="EXP-ID")
    exp_pro.add_argument("--scope", choices=["shared", "team", "default"],
                         default="default",
                         help="default: team when project.team is declared, "
                              "else shared")
    exp_pro.add_argument("--force", action="store_true",
                         help="overwrite an earlier promotion of the same "
                              "source experience")
    exp_dep.add_argument("id")
    exp_dep.add_argument("--reason")
    exp_show = exp_sub.add_parser("show", parents=[exp_common], help="show one experience")
    exp_show.add_argument("id")
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return dispatch(args)
    except ManifestError as exc:
        return emit_error(args, f"manifest error: {exc}", EXIT_CONFIG)
    except RunLockBlocked as exc:
        return emit_error(args, str(exc), EXIT_BLOCKED)
    except SafetyBaselineError as exc:
        return emit_error(args, str(exc), EXIT_CONFIG)


def dispatch(args: argparse.Namespace) -> int:
    project_dir = Path(getattr(args, "project_dir", ".")).resolve()
    command = args.command

    if command == "init":
        return do_init(args, project_dir)

    if command == "skill-install":
        return do_skill_install(args)

    if command == "validate":
        return do_validate(args, project_dir)

    if command == "feedback":
        return do_feedback(args, project_dir)

    if command == "runs":
        return do_runs(args, project_dir)

    if command == "approve":
        return do_approve(args, project_dir)

    if command == "skill-check":
        return do_skill_check(args, project_dir)

    manifest = load_manifest(project_dir)

    if command == "recall":
        return do_recall(args, project_dir)
    if command == "learn":
        return do_learn(args, project_dir)
    if command == "experience":
        return do_experience(args, project_dir)

    env_name = getattr(args, "env", "dev")
    if env_name not in manifest.environments:
        return emit_error(
            args,
            f"unknown environment '{env_name}' "
            f"(manifest defines: {', '.join(sorted(manifest.environments))})",
            EXIT_CONFIG,
        )

    # `run` dispatches on a manifest task name; an unknown name is a config
    # error (exit 3) reported before any run record or mode gate exists.
    if command == "run":
        task_name = getattr(args, "task_name", "")
        if task_name not in manifest.tasks:
            return emit_error(
                args,
                f"unknown task '{task_name}' "
                f"(manifest defines: {', '.join(sorted(manifest.tasks)) or 'none'})",
                EXIT_CONFIG,
            )

    # Mode resolution: read by default; deploy and rollback default to plan
    # so a bare `compoundops deploy` / `compoundops rollback` never mutates.
    raw_mode = getattr(args, "mode", None) or (
        "plan" if command in ("deploy", "rollback") else "read")
    mode = SafetyMode(raw_mode)

    from compoundops.executor.factory import (
        make_role_run_executors, make_run_executor,
    )

    actor = (getattr(args, "actor", None)
             or os.environ.get("COMPOUNDOPS_ACTOR")
             or os.environ.get("USER") or "unknown")
    recorder = RunRecorder.create(
        root=project_dir,
        project=manifest.project.name,
        environment=env_name,
        # `run` records carry the task name (not "run") so recall/diagnose
        # can key on it.
        task=getattr(args, "task_name", command) if command == "run" else command,
        mode=mode.value,
        actor=actor,
        secret_values=_resolve_secret_values(manifest),
    )
    executor = make_run_executor(manifest, env_name, mode, recorder)
    # multi-host: one wrapped executor per declared host role;
    # a single-target manifest gets a map with just the default entry
    executors = make_role_run_executors(manifest, env_name, mode, recorder)
    ctx = WorkflowContext(
        manifest=manifest, env_name=env_name, mode=mode, executor=executor,
        recorder=recorder, executors=executors,
        options={
            "approve": getattr(args, "approve", False),
            "accept_risks": getattr(args, "accept_risks", False),
            "service": getattr(args, "service", None),
            "symptom": getattr(args, "symptom", ""),
        },
    )
    if command == "run":
        ctx.options["task"] = getattr(args, "task_name", "")
    result: WorkflowResult = WORKFLOW_RUNNERS[command](ctx)
    if recorder.status is None:  # workflows that return early without finishing
        recorder.finish(result.status)
    return render_result(args, command, result, recorder)


def _resolve_secret_values(manifest) -> list[str]:
    """Values of manifest-declared secret env vars, for redaction."""
    return [os.environ[name] for name in manifest.secrets if os.environ.get(name)]


def do_recall(args: argparse.Namespace, project_dir: Path) -> int:
    from compoundops.experience.recall import RecallQuery, recall
    from compoundops.experience.store import ExperienceStore

    store = ExperienceStore.load(project_dir)
    query = RecallQuery(
        task=getattr(args, "task", None),
        components=getattr(args, "components", None),
        environment=getattr(args, "env", None),
        symptoms=getattr(args, "symptoms", None),
        keywords=getattr(args, "keywords", ""),
    )
    hits = recall(store, query,
                  top=getattr(args, "top", 5),
                  include_candidates=getattr(args, "include_candidates", False))
    if store.errors and getattr(args, "json", False) is False:
        for err in store.errors:
            print(f"warning: {err}", file=sys.stderr)
    payload = {"query": query.to_dict(), "results": [h.to_dict() for h in hits]}
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "recall", "data": payload}))
    else:
        if not hits:
            print("no matching experiences (only verified ones are recalled by default)")
        for h in hits:
            signals = ", ".join(h.matched) or "-"
            print(f"{h.experience.id} [score {h.score} | {signals}] "
                  f"{h.experience.task}: {h.experience.title}  ({h.trust})")
            print(f"    {h.experience.path}")
    return EXIT_OK


def do_learn(args: argparse.Namespace, project_dir: Path) -> int:
    from compoundops.experience.learn import LearnError, learn_from_run
    from compoundops.experience.store import ExperienceStore

    run_ref = getattr(args, "run", None)
    runs_dir = project_dir / ".ops" / "runs"
    if run_ref:
        run_dir = Path(run_ref)
        if not run_dir.is_absolute():
            run_dir = runs_dir / run_ref
    else:
        candidates = sorted(p for p in runs_dir.glob("run-*") if p.is_dir())
        if not candidates:
            return emit_error(args, "no runs recorded under .ops/runs yet", EXIT_CONFIG)
        run_dir = candidates[-1]
    store = ExperienceStore.load(project_dir)
    try:
        exp = learn_from_run(store, run_dir, force=getattr(args, "force", False))
    except LearnError as exc:
        return emit_error(args, str(exc), EXIT_CONFIG)
    payload = {"id": exp.id, "status": exp.status, "path": str(exp.path),
               "source_run": exp.source_run}
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "learn", "data": payload}))
    else:
        print(f"candidate {exp.id} written to {exp.path}")
        print(f"review it, then a HUMAN runs: compoundops experience verify {exp.id}")
    return EXIT_OK


def manifest_project_name(project_dir: Path) -> str:
    try:
        data = yaml.safe_load(
            (project_dir / ".ops" / "project-ops.yaml").read_text(encoding="utf-8")) or {}
        name = data.get("project", {}).get("name")
        return name if isinstance(name, str) and name else "unknown"
    except (OSError, yaml.YAMLError, AttributeError):
        return "unknown"


def org_root_env() -> Path | None:
    from compoundops.experience.store import org_root
    return org_root()


def do_experience(args: argparse.Namespace, project_dir: Path) -> int:
    from compoundops.experience.store import ExperienceError, ExperienceStore

    sub = args.experience_command
    store = ExperienceStore.load(project_dir)
    try:
        if sub == "list":
            wanted = getattr(args, "status", None)
            entries = [e for e in store.experiences if not wanted or e.status == wanted]
            payload = {"experiences": [{
                "id": e.id, "title": e.title, "task": e.task, "status": e.status,
                "severity": e.severity, "path": str(e.path) if e.path else None,
            } for e in entries]}
            if getattr(args, "json", False):
                print(json.dumps({"ok": True, "command": "experience", "data": payload}))
            else:
                for e in entries:
                    print(f"{e.id} [{e.status}/{e.severity}] {e.task}: {e.title}")
            return EXIT_OK
        if sub == "verify":
            exp = store.verify(args.id)
            payload = {"id": exp.id, "status": exp.status, "verified_at": exp.verified_at}
            human = [f"{exp.id} verified ({exp.verified_at}) — now participates in recall"]
        elif sub == "deprecate":
            exp = store.deprecate(args.id, reason=getattr(args, "reason", None))
            payload = {"id": exp.id, "status": exp.status}
            human = [f"{exp.id} deprecated — excluded from recall"]
        elif sub == "promote":
            org_root = org_root_env()
            if org_root is None:
                return emit_error(
                    args,
                    "$COMPOUNDOPS_ORG_EXPERIENCES is not set — point it at "
                    "your clone of the org experience library to enable "
                    "promote", EXIT_CONFIG)
            promoted = store.promote(args.id, org_root,
                                     project_name=manifest_project_name(
                                         project_dir),
                                     scope=getattr(args, "scope", "default"),
                                     force=getattr(args, "force", False))
            payload = {"id": promoted.id, "source_id": args.id,
                       "scope": promoted.scope,
                       "path": str(promoted.path)}
            human = [f"promoted {args.id} -> {promoted.id} "
                     f"({promoted.scope}) at {promoted.path}",
                     "commit & push the org library so others' recall "
                     "picks it up"]
        elif sub == "show":
            exp = store.require(args.id)
            payload = {"id": exp.id, "title": exp.title, "task": exp.task,
                       "components": exp.components, "environments": exp.environments,
                       "symptoms": exp.symptoms, "tags": exp.tags,
                       "severity": exp.severity, "root_cause": exp.root_cause,
                       "resolution": exp.resolution, "prevention": exp.prevention,
                       "preflight_checks": [c.to_dict() for c in exp.preflight_checks],
                       "status": exp.status, "source_run": exp.source_run,
                       "path": str(exp.path) if exp.path else None, "body": exp.body}
            human = [f"{exp.path or exp.id}:", exp.body]
        else:  # pragma: no cover - argparse enforces choices
            return emit_error(args, f"unknown experience command {sub!r}", EXIT_CONFIG)
    except ExperienceError as exc:
        return emit_error(args, str(exc), EXIT_CONFIG)
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "experience", "data": payload}))
    else:
        print("\n".join(human))
    return EXIT_OK


def render_result(
    args: argparse.Namespace, command: str, result: WorkflowResult, recorder: RunRecorder
) -> int:
    if getattr(args, "json", False):
        print(json.dumps({
            "ok": result.exit_code == EXIT_OK,
            "command": command,
            "status": result.status.value,
            "data": result.payload,
            "run": str(recorder.run_dir),
        }))
    else:
        text = result.human_text()
        if text:
            print(text)
    return result.exit_code


def do_init(args: argparse.Namespace, project_dir: Path) -> int:
    name = getattr(args, "template", "default")
    if getattr(args, "detect", False):
        from compoundops.manifest.detect import detect_template

        name = detect_template(project_dir)
    target = project_dir / ".ops" / "project-ops.yaml"
    if target.exists() and not getattr(args, "force", False):
        return emit_error(
            args, f"{target} already exists (use --force to overwrite)", EXIT_CONFIG
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(str(template_path(name)), target)
    wrappers: dict[str, list[str]] | None = None
    if name in TEMPLATE_WRAPPERS:
        from importlib.resources import as_file

        from compoundops.manifest.template import wrapper_path

        scripts = project_dir / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        created: list[str] = []
        skipped: list[str] = []
        for wname in TEMPLATE_WRAPPERS[name]:
            dest = scripts / f"{wname}.sh"
            if dest.exists():
                skipped.append(str(dest))
                continue
            with as_file(wrapper_path(wname)) as src:
                shutil.copyfile(src, dest)
            dest.chmod(0o755)
            created.append(str(dest))
        wrappers = {"created": created, "skipped": skipped}
    if getattr(args, "json", False):
        payload = {"ok": True, "command": "init", "created": str(target),
                   "template": name}
        if wrappers is not None:
            payload["wrappers"] = wrappers
        print(json.dumps(payload))
    else:
        print(f"scaffolded {target} (template: {name})")
        if wrappers is not None:
            print(f"scaffolded {len(wrappers['created'])} wrapper script(s) "
                  f"into scripts/ (executable)")
            for path in wrappers["skipped"]:
                print(f"skipped existing: {path}")
    return EXIT_OK


def do_validate(args: argparse.Namespace, project_dir: Path) -> int:
    path = project_dir / ".ops" / "project-ops.yaml"
    try:
        manifest = load_manifest(project_dir)
    except ManifestError as exc:
        return emit_error(args, str(exc), EXIT_CONFIG)
    advisories: list[str] = []
    for name in manifest.secrets:
        if name not in os.environ:
            advisories.append(
                f"secret {name} is not set in the current shell — deploy "
                f"time re-checks nothing; redaction uses it only when set")
    if manifest.resources:
        for rule in manifest.resources.disk:
            if rule.warn_percent > 100:
                advisories.append(
                    f"resources.disk[{rule.path}].warn_percent "
                    f"{rule.warn_percent} is > 100 and can never trigger")
            elif rule.warn_percent <= 0:
                advisories.append(
                    f"resources.disk[{rule.path}].warn_percent "
                    f"{rule.warn_percent} is <= 0 and always triggers")
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "validate",
                          "manifest": str(path), "advisories": advisories}))
    else:
        print(f"{path}: OK")
        for advisory in advisories:
            print(f"warning: {advisory}")
    return EXIT_OK


def do_feedback(args: argparse.Namespace, project_dir: Path) -> int:
    from compoundops.feedback.config import FeedbackConfigError
    from compoundops.feedback.service import submit_feedback

    title = getattr(args, "title", "").strip()
    body = getattr(args, "body", "").strip()
    if not title or not body:
        return emit_error(args, "--title and --body are both required "
                                "(non-empty)", EXIT_BLOCKED)
    try:
        result = submit_feedback(
            title=title, body=body,
            kind=getattr(args, "kind", "bug"),
            command=getattr(args, "failed_command", None),
            run_id=getattr(args, "run_id", None),
            project_dir=project_dir,
        )
    except FeedbackConfigError as exc:
        return emit_error(args, str(exc), EXIT_CONFIG)
    except OSError as exc:
        return emit_error(args, f"feedback submission failed: {exc}",
                          EXIT_FAILED)
    payload = result.to_dict()
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "feedback", "data": payload}))
    elif result.result == "created":
        print(f"issue #{result.iid} filed: {result.url}")
    elif result.result == "commented":
        print(f"duplicate of #{result.iid} — added a +1 comment: {result.url}")
    else:
        print(f"submission failed ({result.reason})")
        print(f"draft saved to {result.draft_path} — fix the cause above, "
              f"then re-run compoundops feedback")
    return EXIT_OK


def do_skill_install(args: argparse.Namespace) -> int:
    from importlib.resources import as_file, files

    if getattr(args, "project", None) is not None and getattr(args, "target", None):
        return emit_error(args, "--project and --target are mutually exclusive", EXIT_CONFIG)

    if getattr(args, "project", None) is not None:
        pdir = Path(args.project).resolve()
        dests = [
            ("project .agents/skills", pdir / ".agents" / "skills"),
            ("project .claude/skills", pdir / ".claude" / "skills"),
        ]
        note = (f"commit {pdir}/.agents/skills and {pdir}/.claude/skills so every "
                "agent tool (Claude Code, Codex, Cursor) discovers the skill on clone")
    elif getattr(args, "target", None):
        dests = [("custom", Path(args.target))]
        note = None
    else:
        home = Path.home()
        host = getattr(args, "host", "claude")
        names = ["claude", "codex"] if host == "all" else [host]
        dests = [(f"~/{'/'.join(SKILL_HOST_DIRS[n])}",
                  home / SKILL_HOST_DIRS[n][0] / SKILL_HOST_DIRS[n][1]) for n in names]
        note = ("~/.agents/skills is read natively by Codex and Cursor"
                if host == "all" else None)

    try:
        results = []
        with as_file(files("compoundops.skill")) as src_dir:
            for label, root in dests:
                target = root / "compound-ops"
                if target.exists():
                    shutil.rmtree(target)
                root.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src_dir, target,
                                ignore=shutil.ignore_patterns("__init__.py", "__pycache__"))
                (target / "VERSION").write_text(__version__ + "\n", encoding="utf-8")
                results.append({
                    "label": label,
                    "target": str(target),
                    "files": sorted(str(p.relative_to(target)) for p in target.rglob("*")
                                    if p.is_file()),
                    "version": __version__,
                })
    except OSError as exc:
        return emit_error(args, f"skill install failed: {exc}", EXIT_CONFIG)
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "skill-install", "targets": results}))
    else:
        for r in results:
            print(f"installed compound-ops skill v{__version__} to "
                  f"{r['target']} ({r['label']})")
        if note:
            print(note)
        print("then try: 使用 $compound-ops 检查当前项目开发环境")
    return EXIT_OK


def do_runs(args: argparse.Namespace, project_dir: Path) -> int:
    from compoundops.run.query import (
        filter_runs, list_entry, load_runs, render_list,
    )

    sub = args.runs_command
    runs = load_runs(project_dir)

    if sub == "list":
        limit = getattr(args, "limit", 20)
        if limit < 1:
            return emit_error(args, "--limit must be >= 1", EXIT_CONFIG)
        matched = filter_runs(
            runs, env=getattr(args, "env", None),
            task=getattr(args, "task", None),
            status=getattr(args, "status", None),
            actor=getattr(args, "actor", None))
        payload = {"runs": [list_entry(r) for r in matched[:limit]],
                   "total_matching": len(matched)}
        if getattr(args, "json", False):
            print(json.dumps({"ok": True, "command": "runs", "data": payload}))
        else:
            print(render_list(matched, limit=limit))
        return EXIT_OK

    if sub == "report":
        from compoundops.run.query import build_report, render_report

        now = datetime.now().astimezone()
        if getattr(args, "root", None):
            from compoundops.run.query import (
                build_multi_report, discover_project_runs, render_multi_report,
            )
            projects = discover_project_runs(Path(args.root))
            if not projects:
                return emit_error(
                    args,
                    f"no .ops/runs found under {args.root}/* (each project "
                    f"directory needs its own .ops/runs)", EXIT_CONFIG)
            wanted_env = getattr(args, "env", None)
            wanted_task = getattr(args, "task", None)
            projects = {
                name: [r for r in prs if not r.unreadable
                       and (not wanted_env or r.environment == wanted_env)
                       and (not wanted_task or r.task == wanted_task)]
                for name, prs in projects.items()}
            if getattr(args, "all", False):
                days = None
            else:
                days = getattr(args, "since", 7)
            data = build_multi_report(projects, days=days, now=now)
            if getattr(args, "json", False):
                print(json.dumps({"ok": True, "command": "runs", "data": data}))
            else:
                print(render_multi_report(data))
            return EXIT_OK
        filtered = [r for r in runs if not r.unreadable]
        if getattr(args, "env", None):
            filtered = [r for r in filtered if r.environment == args.env]
        if getattr(args, "task", None):
            filtered = [r for r in filtered if r.task == args.task]
        if getattr(args, "all", False):
            days = None
            window_runs = filtered
        else:
            days = getattr(args, "since", 7)
            cutoff = now - timedelta(days=days)
            window_runs = [r for r in filtered
                           if r.started_at_dt is not None
                           and r.started_at_dt >= cutoff]
        data = build_report(window_runs, runs, days=days, now=now)
        if getattr(args, "json", False):
            print(json.dumps({"ok": True, "command": "runs", "data": data}))
        else:
            print(render_report(data))
        return EXIT_OK

    if sub == "show":
        from compoundops.run.query import read_run_yaml, render_show

        target = None
        for run in runs:
            if args.run_id in (run.id, run.dir.name if run.dir else ""):
                target = run
                break
        if target is None:
            return emit_error(
                args,
                f"unknown run '{args.run_id}' — find ids with "
                f"`compoundops runs list`", EXIT_CONFIG)
        if getattr(args, "json", False):
            data = read_run_yaml(target)
            payload = data if data is not None else {
                "id": target.id, "unreadable": True}
            payload["dir"] = str(target.dir)
            print(json.dumps({"ok": True, "command": "runs", "data": payload}))
        else:
            print(render_show(target))
        return EXIT_OK

    if sub == "audit":
        from compoundops.run.query import (
            build_audit, discover_project_runs, render_audit,
        )
        root = getattr(args, "root", None)
        if root:
            project_map = discover_project_runs(Path(root))
            if not project_map:
                return emit_error(
                    args,
                    f"no .ops/runs found under {root}/*", EXIT_CONFIG)
            runs = [r for prs in project_map.values() for r in prs]
        if getattr(args, "all", False):
            days = None
        else:
            days = getattr(args, "since", 30)
        data = build_audit(
            filter_runs(runs,
                        env=getattr(args, "env", None),
                        task=getattr(args, "task", None),
                        actor=getattr(args, "actor", None)),
            days=days, now=datetime.now().astimezone(),
            all_modes=bool(getattr(args, "all_modes", False)))
        if getattr(args, "json", False):
            print(json.dumps({"ok": True, "command": "runs", "data": data}))
        else:
            print(render_audit(data))
        return EXIT_OK

    if sub == "prune":
        from compoundops.run.query import (
            execute_prune, plan_prune, prune_plan_payload,
            render_prune_plan,
        )

        keep = getattr(args, "keep", None)
        older_than = getattr(args, "older_than", None)
        if keep is None and older_than is None:
            return emit_error(
                args,
                "give at least one criterion: --keep N and/or "
                "--older-than DAYS", EXIT_CONFIG)
        if keep is not None and keep < 0:
            return emit_error(args, "--keep must be >= 0", EXIT_CONFIG)
        if older_than is not None and older_than < 0:
            return emit_error(args, "--older-than must be >= 0", EXIT_CONFIG)
        now = datetime.now().astimezone()
        plan = plan_prune(runs, keep=keep, older_than_days=older_than,
                          now=now)
        if not getattr(args, "yes", False):
            payload = prune_plan_payload(plan)
            if getattr(args, "json", False):
                print(json.dumps(
                    {"ok": True, "command": "runs", "data": payload}))
            else:
                print(render_prune_plan(plan))
            return EXIT_OK
        deleted, failed = execute_prune(plan)
        payload = {
            "criteria": {"keep": plan.keep,
                         "older_than_days": plan.older_than_days},
            "deleted_ids": deleted, "deleted": len(deleted),
            "failed_to_delete": failed,
            "remaining": len(runs) - len(deleted),
            "skipped_running": plan.skipped_running,
            "skipped_unreadable": plan.skipped_unreadable,
        }
        if getattr(args, "json", False):
            print(json.dumps({"ok": True, "command": "runs", "data": payload}))
        else:
            failed_note = (f"; FAILED to delete {len(failed)}: "
                           f"{', '.join(failed)} (check permissions)"
                           if failed else "")
            print(f"deleted {len(deleted)} run dirs "
                  f"({len(runs) - len(deleted)} remain, "
                  f"{len(plan.skipped_running)} skipped as running, "
                  f"{len(plan.skipped_unreadable)} skipped as unreadable)"
                  f"{failed_note}")
        return EXIT_OK

    return emit_error(args, f"unknown runs command {sub!r}", EXIT_CONFIG)


def do_approve(args: argparse.Namespace, project_dir: Path) -> int:
    """The out-of-band human act. Must run at an interactive
    terminal: the digest-tail confirmation is typed by a person, so an
    agent's non-interactive stdin can never satisfy this gate."""
    from compoundops.run.approvals import ApprovalLedger, ledger_path

    if not sys.stdin.isatty():
        return emit_error(
            args,
            "approve must run in the human's interactive terminal — this "
            "gate exists so an agent cannot approve a protected apply "
            "silently. The blocked run printed the exact command to relay.",
            EXIT_BLOCKED)
    digest = args.digest.strip()
    if len(digest) < 4:
        return emit_error(args, "--digest looks wrong (need the 16-char "
                                "plan digest)", EXIT_CONFIG)
    if not 1 <= args.ttl <= 1440:
        return emit_error(args, "--ttl must be 1..1440 minutes", EXIT_CONFIG)
    tail = digest[-4:]
    print(f"approve {args.task} on environment '{args.env}' "
          f"(digest {digest})")
    print(f"valid for {args.ttl} minute(s), consumed by the next matching "
          f"protected apply")
    answer = input(f"type '{tail}' to approve: ").strip()
    if answer != tail:
        print("aborted — confirmation did not match the digest tail")
        return EXIT_FAILED
    actor = (os.environ.get("COMPOUNDOPS_ACTOR")
             or os.environ.get("USER") or "unknown")
    now = datetime.now().astimezone()
    entry = {"digest": digest, "env": args.env, "task": args.task,
             "actor": actor,
             "at": now.isoformat(timespec="seconds"),
             "expires_at": (now + timedelta(minutes=args.ttl))
             .isoformat(timespec="seconds"),
             "consumed": False, "via": "tty"}
    ApprovalLedger(ledger_path(project_dir)).append(entry)
    print(f"recorded: {args.task} on {args.env} approved by {actor}, "
          f"expires {entry['expires_at']}")
    return EXIT_OK


def do_skill_check(args: argparse.Namespace, project_dir: Path) -> int:
    from compoundops.skillcheck import (
        check_location, discover_locations, overall_remedy, package_files,
        read_plugin_version, render_report, remedy_for,
    )

    pkg = package_files()
    locations = []
    for kind, path in discover_locations(project_dir):
        entry = {"path": str(path), "kind": kind}
        entry.update(check_location(
            path, pkg,
            version=read_plugin_version(path) if kind == "plugin" else None))
        if entry["status"] != "match":
            entry["remedy"] = remedy_for(path, kind, entry["status"])  # kind-aware overwrite
        locations.append(entry)
    if locations:
        overall = ("ok" if all(loc["status"] == "match" for loc in locations)
                   else "needs_attention")
    else:
        overall = "not_installed"
    data = {"cli_version": __version__, "locations": locations,
            "overall": overall, "remedy": overall_remedy(overall)}
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": "skill-check", "data": data}))
    else:
        print(render_report(data))
    return EXIT_OK


def emit_error(args: argparse.Namespace, message: str, code: int) -> int:
    if getattr(args, "json", False):
        print(json.dumps({"ok": False, "command": getattr(args, "command", "?"), "error": message}))
    else:
        print(f"error: {message}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
