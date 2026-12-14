"""Generic task workflow: run a manifest-declared custom task (`tasks:`).

Same shape as the established action workflows: APPLY-only, approval-gated
on protected environments, recall surfaces candidates display-only, output
ALWAYS captured as evidence/<task>-output.txt, optional health verify.
Build/backfill/migrate jobs get the same run/evidence discipline as deploy.
"""

from __future__ import annotations

import json

from compoundops.health.checker import check_health
from compoundops.models.run import RunStatus, RunStep
from compoundops.safety.policy import check_approval, check_workflow
from compoundops.workflow.base import (
    WorkflowContext, WorkflowResult, gate_protected_apply, record_action_output,
)


def run(ctx: WorkflowContext) -> WorkflowResult:
    ok, reason = check_workflow("run", ctx.mode)
    if not ok:
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": reason}, [reason])

    # CLI injects options["task"]; programmatic/test callers set recorder.task.
    task_name = str(ctx.options.get("task") or ctx.recorder.task or "")
    spec = ctx.manifest.tasks.get(task_name)
    if spec is None:
        msg = (f"unknown task '{task_name}' "
               f"(manifest defines: {', '.join(sorted(ctx.manifest.tasks)) or 'none'})")
        return WorkflowResult(RunStatus.error, 3, {"error": msg}, [msg])

    # Recall (display-only both tiers; preflight execution stays deploy-only)
    from compoundops.experience.recall import RecallQuery, recall
    from compoundops.experience.store import ExperienceStore

    store = ExperienceStore.load(ctx.manifest.root)
    hits = recall(store, RecallQuery(task=task_name,
                                     components=list(ctx.manifest.services),
                                     environment=ctx.env_name),
                  include_candidates=True)
    recalled_ids = [h.experience.id for h in hits]
    ctx.recorder.add_step(RunStep(
        "recall", "successful",
        f"{len([h for h in hits if h.trust == 'verified'])} verified, "
        f"{len([h for h in hits if h.trust == 'candidate'])} candidate(s) recalled"
        + (f": {', '.join(recalled_ids)}" if recalled_ids else ""),
    ))

    approved, approval_msg, approval_entries = gate_protected_apply(
        ctx, task=task_name, command=spec.command)
    if not approved:
        ctx.recorder.add_step(RunStep("approval", "blocked", approval_msg))
        ctx.recorder.finish(RunStatus.blocked, problems=[approval_msg],
                            resolution="relay the printed approve command to "
                                       "the human's terminal; single use",
                            recalled=recalled_ids)
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": approval_msg},
                              [approval_msg])
    for approval in approval_entries:
        ctx.recorder.record_approval(approval)

    result = ctx.executor.run(spec.command, timeout=spec.timeout, cwd=ctx.action_cwd)
    output_evidence = record_action_output(ctx.recorder, task_name, result)
    ctx.recorder.add_step(RunStep("execute", result.status.value,
                                  f"exit={result.exit_code} "
                                  f"duration={result.duration_s}s",
                                  evidence=[output_evidence]))
    if not result.ok:
        problem = f"task '{task_name}' failed (exit={result.exit_code})"
        ctx.recorder.finish(RunStatus.failed, problems=[problem],
                            resolution=f"inspect evidence/{output_evidence}",
                            recalled=recalled_ids)
        return WorkflowResult(RunStatus.failed, 1,
                              {"run": {"task": task_name,
                                       "exit_code": result.exit_code,
                                       "executed": True},
                               "problems": [problem]},
                              [problem,
                               f"  evidence: {ctx.recorder.run_dir}/evidence/{output_evidence}",
                               f"  run record: {ctx.recorder.run_dir}"])

    if spec.verify == "health":
        report = check_health(ctx.manifest, ctx.env_name, ctx.executor,
                              service_executor=ctx.executor_for)
        ctx.recorder.add_step(RunStep("verify",
                                      "successful" if report.overall != "FAILED" else "failed",
                                      f"health overall={report.overall}"))
        ctx.recorder.add_evidence("post-task-health.json",
                                  json.dumps(report.to_dict(), indent=2))
        if report.overall == "FAILED":
            problem = f"post-task verification FAILED for '{task_name}'"
            ctx.recorder.finish(RunStatus.failed, problems=[problem],
                                resolution="inspect evidence/post-task-health.json",
                                recalled=recalled_ids)
            return WorkflowResult(RunStatus.failed, 1,
                                  {"run": {"task": task_name, "executed": True},
                                   "problems": [problem]},
                                  [problem, f"  run record: {ctx.recorder.run_dir}"])

    ctx.recorder.finish(RunStatus.successful,
                        resolution=f"task '{task_name}' completed",
                        recalled=recalled_ids)
    return WorkflowResult(RunStatus.successful, 0,
                          {"run": {"task": task_name, "exit_code": 0,
                                   "executed": True}},
                          [f"run {ctx.manifest.project.name}/{ctx.env_name}: "
                           f"task '{task_name}' completed",
                           f"  run record: {ctx.recorder.run_dir}"])
