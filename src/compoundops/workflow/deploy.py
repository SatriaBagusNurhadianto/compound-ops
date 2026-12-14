"""deploy workflow: Recall -> Inspect -> Preflight -> Plan -> Approval ->
Execute -> Verify -> Run Record (docs/architecture.md section 7).

The recall and preflight steps implement the experience loop's core promise:
past incidents surface as known risks here, their machine-runnable
preflight_checks run before anything changes, and a failing check from a
high-severity verified experience blocks APPLY unless --accept-risks.
"""

from __future__ import annotations

import json

from compoundops.health.checker import check_health
from compoundops.health.probes import log_tail
from compoundops.models.manifest import service_scope, target_platform
from compoundops.models.run import RunStatus, RunStep
from compoundops.safety.policy import check_approval, check_workflow
from compoundops.run.approvals import plan_digest
from compoundops.workflow.base import (
    WorkflowContext, WorkflowResult, full_evidence_text,
    gate_protected_apply, record_action_output,
)


def run(ctx: WorkflowContext) -> WorkflowResult:
    ok, reason = check_workflow("deploy", ctx.mode)
    if not ok:
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": reason}, [reason])

    action = ctx.manifest.deploy
    if action is None:
        msg = "no deploy command defined in manifest (deploy.command)"
        return WorkflowResult(RunStatus.error, 3, {"error": msg}, [msg])

    env = ctx.env

    # Recall: what do we already know about deploying this project?
    verified_ids, known_risks, candidate_exps = _recall(ctx)
    recalled_ids = verified_ids + [c["id"] for c in candidate_exps]
    ctx.recorder.add_step(RunStep(
        "recall", "successful",
        f"{len(verified_ids)} verified, {len(candidate_exps)} candidate(s) recalled"
        + (f": {', '.join(recalled_ids)}" if recalled_ids else ""),
    ))

    # Inspect (light): dependencies reachable before touching anything
    dep_failures = []
    for dep in ctx.manifest.dependencies:
        if dep.check:
            result = ctx.executor.run(dep.check, timeout=30)
            if not result.ok:
                dep_failures.append(f"{dep.name} (exit={result.exit_code})")
    ctx.recorder.add_step(RunStep(
        "inspect", "successful" if not dep_failures else "failed",
        "; ".join(dep_failures) or f"{len(ctx.manifest.dependencies)} dependencies reachable",
    ))

    # Preflight: run experience-derived checks (must exit 0)
    preflight, blocking = _preflight(ctx, verified_ids)
    failing = [p for p in preflight if p["status"] == "FAIL"]
    ctx.recorder.add_step(RunStep(
        "preflight",
        "successful" if not failing else "failed",
        f"{len(preflight)} check(s) from recalled experience, "
        f"{len(failing)} failing, {len(blocking)} blocking",
    ))

    plan = {
        "environment": ctx.env_name,
        "protected": env.protected,
        "approval_digest": plan_digest(ctx.manifest.project.name,
                                       ctx.env_name, "deploy", action.command),
        "approval_required": env.protected and ctx.mode.value == "apply",
        "commands": [{"step": "deploy", "command": action.command,
                      "timeout": action.timeout, "cwd": ctx.action_cwd}],
        "rollback": {"command": ctx.manifest.rollback.command}
        if ctx.manifest.rollback else None,
        "known_risks": known_risks,
        "candidate_experiences": candidate_exps,
        "dependency_failures": dep_failures,
        "verify": "health check after deploy (auto)",
    }

    if ctx.mode.value == "plan":
        ctx.recorder.add_step(RunStep("plan", "successful", "plan generated (plan-only run)"))
        ctx.recorder.add_evidence("plan.json", json.dumps(
            {"plan": plan, "preflight": preflight}, indent=2))
        ctx.recorder.finish(RunStatus.successful, resolution="plan generated, nothing executed",
                            recalled=recalled_ids)
        human = [f"deploy plan for {ctx.manifest.project.name}/{ctx.env_name}:"]
        for entry in plan["commands"]:
            human.append(f"  $ {entry['command']}  (timeout {entry['timeout']}s)")
        human.append(f"  approval digest: {plan['approval_digest']}")
        if plan["rollback"]:
            human.append(f"  rollback: {plan['rollback']['command']}")
        for risk in known_risks:
            human.append(f"  known risk {risk['id']} [{risk['severity']}]: {risk['title']}")
        human.extend(_candidate_lines(candidate_exps))
        for entry in failing:
            human.append(f"  ! preflight FAIL {entry['experience']}: "
                         f"{entry['note'] or entry['check']}")
        if dep_failures:
            human.append(f"  ! dependencies unreachable: {', '.join(dep_failures)}")
        human.append("  re-run with --mode apply to execute")
        human.append(f"  run record: {ctx.recorder.run_dir}")
        return WorkflowResult(RunStatus.successful, 0,
                              {"plan": plan, "preflight": preflight}, human)

    # APPLY path: blocking preflight failures require explicit acceptance
    if blocking and not ctx.options.get("accept_risks"):
        detail = "; ".join(
            f"{b['experience']}: {b['note'] or b['check']}" for b in blocking)
        msg = (f"blocked by failing high-severity preflight check(s) from "
               f"recalled experience — {detail}. Fix the underlying condition "
               f"or pass --accept-risks to proceed anyway")
        ctx.recorder.finish(RunStatus.blocked, problems=[msg],
                            resolution="fix condition or --accept-risks",
                            recalled=recalled_ids)
        return WorkflowResult(RunStatus.blocked, 2,
                              {"blocked": msg, "preflight": preflight}, [msg])

    # Approval chain for protected environments: --approve
    # plus a human's terminal-recorded approval of THIS plan digest
    approved, approval_msg, approval_entries = gate_protected_apply(
        ctx, task="deploy", command=action.command)
    if not approved:
        ctx.recorder.add_step(RunStep("approval", "blocked", approval_msg))
        ctx.recorder.finish(RunStatus.blocked, problems=[approval_msg],
                            resolution="relay the printed approve command to "
                                       "the human's terminal; single use",
                            recalled=recalled_ids)
        return WorkflowResult(RunStatus.blocked, 2,
                              {"blocked": approval_msg}, [approval_msg])
    for approval in approval_entries:
        ctx.recorder.record_approval(approval)
    if approval_entries:
        ctx.recorder.add_step(RunStep("approval", "successful",
                                      "ledger approval consumed: "
                                      + ", ".join(e["actor"]
                                                  for e in approval_entries)))

    # Artifact version: what is actually running on the target
    if ctx.manifest.project.version_command:
        vres = ctx.executor.run(ctx.manifest.project.version_command,
                                timeout=60, cwd=ctx.action_cwd)
        version_ev = ctx.recorder.add_evidence(
            "version.txt",
            vres.stdout + (f"\n--- stderr ---\n{vres.stderr}" if vres.stderr else "")
            or "(no output)")
        if vres.ok and vres.stdout.strip():
            artifact_version = vres.stdout.strip().splitlines()[0][:200]
            ctx.recorder.set_artifact_version(artifact_version)
            ctx.recorder.add_step(RunStep("version", "successful",
                                          f"artifact version: {artifact_version}",
                                          evidence=[version_ev.name]))
        else:
            ctx.recorder.add_step(RunStep("version", "failed",
                                          "version command failed or empty",
                                          evidence=[version_ev.name]))

    # Execute
    result = ctx.executor.run(action.command, timeout=action.timeout, cwd=ctx.action_cwd)
    output_evidence = record_action_output(ctx.recorder, "deploy", result)
    stdout_tail = next((ln.strip()[:120] for ln in reversed(result.stdout.splitlines())
                        if ln.strip()), "")
    stderr_lead = next((ln.strip()[:120] for ln in result.stderr.splitlines()
                        if ln.strip()), "")
    detail = f"exit={result.exit_code} duration={result.duration_s}s"
    if not result.ok and stderr_lead:
        detail += f" stderr: {stderr_lead}"
    ctx.recorder.add_step(RunStep("execute", result.status.value, detail,
                                  evidence=[output_evidence]))
    if not result.ok:
        problem = f"deploy command failed (exit={result.exit_code})"
        service_log_evidence = _collect_service_logs(ctx)
        resolution = (f"inspect evidence/{output_evidence} "
                      f"in run record {ctx.recorder.run_dir}")
        if ctx.manifest.rollback:
            resolution += (f"; if a version rollback is warranted: "
                           f"compoundops rollback --env {ctx.env_name}")
        ctx.recorder.finish(RunStatus.failed, problems=[problem],
                            resolution=resolution, recalled=recalled_ids)
        human = [problem, f"  output: {stdout_tail or stderr_lead or '(none)'}",
                 f"  evidence: {ctx.recorder.run_dir}/evidence/{output_evidence}"]
        human += [f"  service logs: evidence/{name}"
                  for name in service_log_evidence]
        human.append(f"  run record: {ctx.recorder.run_dir}")
        return WorkflowResult(RunStatus.failed, 1,
                              {"deploy": {"exit_code": result.exit_code, "executed": True},
                               "problems": [problem]},
                              human)

    # Verify
    report = check_health(ctx.manifest, ctx.env_name, ctx.executor,
                          service_executor=ctx.executor_for)
    ctx.recorder.add_step(RunStep("verify",
                                  "successful" if report.overall != "FAILED" else "failed",
                                  f"health overall={report.overall}"))
    ctx.recorder.add_evidence("post-deploy-health.json", json.dumps(report.to_dict(), indent=2))
    if report.overall == "FAILED":
        problem = "post-deploy verification FAILED"
        resolution = "inspect evidence/post-deploy-health.json"
        if ctx.manifest.rollback:
            resolution += (f"; rollback if appropriate: "
                           f"compoundops rollback --env {ctx.env_name}")
        ctx.recorder.finish(RunStatus.failed, problems=[problem],
                            resolution=resolution, recalled=recalled_ids)
        return WorkflowResult(RunStatus.failed, 1,
                              {"deploy": {"executed": True}, "health": report.to_dict(),
                               "problems": [problem]},
                              [problem, f"  run record: {ctx.recorder.run_dir}"])

    ctx.recorder.finish(
        RunStatus.successful,
        problems=(dep_failures and [f"pre-deploy dependency failures: {dep_failures}"] or []),
        resolution=f"deployed and verified ({report.overall})",
        recalled=recalled_ids,
    )
    human = [f"deploy {ctx.manifest.project.name}/{ctx.env_name}: executed, verified {report.overall}"]
    if stdout_tail:
        human.append(f"  output: {stdout_tail}")
    for entry in failing:
        human.append(f"  ! risk accepted: preflight FAIL {entry['experience']}: "
                     f"{entry['note'] or entry['check']}")
    human.extend(_candidate_lines(candidate_exps))
    human.append(f"  run record: {ctx.recorder.run_dir}")
    return WorkflowResult(RunStatus.successful, 0,
                          {"deploy": {"executed": True}, "health": report.to_dict(),
                           "preflight": preflight}, human)


def _candidate_lines(candidate_exps: list[dict]) -> list[str]:
    lines = [f"  ? unverified candidate {c['id']}: {c['title']}"
             for c in candidate_exps]
    if candidate_exps:
        lines.append("  review with: compoundops experience show <id> "
                     "(or run diagnose)")
    return lines


def _recall(ctx: WorkflowContext) -> tuple[list[str], list[dict], list[dict]]:
    """(verified_ids, known_risks, candidate_entries) for a deploy.

    Candidates are display-only: surfaced in plan/human output and the run
    record, never run as preflight checks, never blocking — unreviewed
    machine-runnable code must not enter the APPLY path.
    """
    from compoundops.experience.recall import RecallQuery, recall
    from compoundops.experience.store import ExperienceStore

    store = ExperienceStore.load(ctx.manifest.root)
    hits = recall(store, RecallQuery(
        task="deploy",
        components=list(ctx.manifest.services),
        environment=ctx.env_name,
    ), include_candidates=True)
    verified = [h for h in hits if h.trust == "verified"]
    candidates = [h for h in hits if h.trust == "candidate"]
    ids = [h.experience.id for h in verified]
    risks = [{
        "id": h.experience.id,
        "title": h.experience.title,
        "severity": h.experience.severity,
        "prevention": h.experience.prevention,
        "source_run": h.experience.source_run,
        "path": str(h.experience.path) if h.experience.path else None,
    } for h in verified]
    candidate_entries = [{"id": h.experience.id, "title": h.experience.title}
                         for h in candidates]
    return ids, risks, candidate_entries


def _preflight(ctx: WorkflowContext, verified_ids: list[str]) -> tuple[list[dict], list[dict]]:
    """Run recalled VERIFIED experiences' preflight checks. Returns (results, blocking)."""
    from compoundops.experience.store import ExperienceStore

    store = ExperienceStore.load(ctx.manifest.root)
    results: list[dict] = []
    blocking: list[dict] = []
    for exp_id in verified_ids:
        exp = store.get(exp_id)
        if exp is None:
            continue
        for pc in exp.preflight_checks:
            result = ctx.executor.run(pc.check, timeout=60)
            entry = {
                "experience": exp_id,
                "check": pc.check,
                "note": pc.note,
                "status": "PASS" if result.ok else "FAIL",
                "exit_code": result.exit_code,
            }
            results.append(entry)
            if not result.ok and exp.severity == "high":
                blocking.append(entry)
    return results, blocking


def _collect_service_logs(ctx: WorkflowContext) -> list[str]:
    """Tail every declared service log channel into evidence (failure only).

    The 2026-10-13 pilot's root cause lived only in `docker logs`; this puts
    the container's own output into the run record without any docker-specific
    code in the CLI — the manifest declares the channel.
    """
    names: list[str] = []
    for svc in ctx.manifest.services.values():
        if service_scope(svc, ctx.env) is not None:
            continue  # out of scope for this environment
        if not svc.logs:
            continue
        executor = ctx.executor_for(svc)  # collect from the service's host
        parts: list[str] = []
        if svc.logs.command:
            result = executor.run(svc.logs.command, timeout=30)
            parts.append(f"$ {svc.logs.command}\n"
                         f"{result.stdout or result.stderr or '(no output)'}")
        for path in svc.logs.paths:
            cmd = log_tail(path, target_platform(ctx.env, svc.host))
            result = executor.run(cmd, timeout=30)
            parts.append(f"$ {cmd}\n{result.stdout or '(no output)'}")
        if parts:
            name = f"service-{svc.name}-logs.txt"
            ctx.recorder.add_evidence(name, full_evidence_text("\n\n".join(parts)))
            names.append(name)
    return names
