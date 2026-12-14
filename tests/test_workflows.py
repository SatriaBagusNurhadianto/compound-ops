"""Tests for the six V0.1 workflows, driven through FakeExecutor."""

from pathlib import Path

import pytest
import yaml

from compoundops.executor.fake import FakeExecutor
from compoundops.executor.guarded import GuardedExecutor
from compoundops.executor.local import LocalExecutor
from compoundops.manifest.loader import load_manifest
from compoundops.models.run import RunStatus
from compoundops.run.recorder import RunRecorder
from compoundops.safety.policy import SafetyMode
from compoundops.workflow.base import WorkflowContext
from compoundops.workflow.deploy import run as run_deploy
from compoundops.workflow.health import run as run_health
from compoundops.workflow.inspect import run as run_inspect
from compoundops.workflow.testing import run as run_test
from compoundops.workflow.verify import run as run_verify


def make_ctx(
    tmp_project: Path,
    task: str,
    mode: SafetyMode,
    executor=None,
    env_name: str = "dev",
    **options,
) -> WorkflowContext:
    manifest = load_manifest(tmp_project)
    recorder = RunRecorder.create(
        root=tmp_project, project=manifest.project.name, environment=env_name,
        task=task, mode=mode.value,
    )
    return WorkflowContext(
        manifest=manifest, env_name=env_name, mode=mode,
        executor=executor or FakeExecutor(), recorder=recorder, options=options,
    )


class TestInspect:
    def test_collects_facts_and_dependencies(self, tmp_project):
        ctx = make_ctx(tmp_project, "inspect", SafetyMode.read,
                       executor=FakeExecutor(script={"uname -a": (0, "Linux")}))
        result = run_inspect(ctx)
        assert result.status is RunStatus.successful
        assert result.exit_code == 0
        facts = result.payload["facts"]
        for key in ("os", "disk", "memory", "runtime"):
            assert key in facts
        assert [d["name"] for d in result.payload["dependencies"]] == ["mysql", "redis"]
        ctx.recorder.finish(RunStatus.successful)
        data = yaml.safe_load((ctx.recorder.run_dir / "run.yaml").read_text())
        assert data["status"] == "successful"

    def test_inspect_reports_unreachable_dependencies(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: 1 if "mysqladmin" in c else 0)
        ctx = make_ctx(tmp_project, "inspect", SafetyMode.read, executor=ex)
        result = run_inspect(ctx)
        dep = next(d for d in result.payload["dependencies"] if d["name"] == "mysql")
        assert dep["status"] == "FAIL"

    def test_linux_host_never_runs_macos_vm_stat(self, tmp_project):
        ex = FakeExecutor(script={
            "uname -a": (0, "Linux srv 5.15.0-91 x86_64\n"),
            "free -m": (0, "              total        used        free\n"),
            "vm_stat": (1, "", "sh: vm_stat: command not found"),
        })
        ctx = make_ctx(tmp_project, "inspect", SafetyMode.read, executor=ex)
        result = run_inspect(ctx)
        assert result.status is RunStatus.successful
        assert result.payload["facts"]["memory"].startswith("total")
        assert "vm_stat" not in [c.command for c in ex.calls]

    def test_darwin_host_never_runs_free(self, tmp_project):
        ex = FakeExecutor(script={
            "uname -a": (0, "Darwin mac.local 24.0.0 Darwin Kernel\n"),
            "vm_stat": (0, "Mach Virtual Memory Statistics\n"),
            "free -m": (1, "", "sh: free: command not found"),
        })
        ctx = make_ctx(tmp_project, "inspect", SafetyMode.read, executor=ex)
        run_inspect(ctx)
        assert "free -m" not in [c.command for c in ex.calls]


class TestTestWorkflow:
    def test_read_mode_blocked_without_executing(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "test", SafetyMode.read, executor=ex)
        result = run_test(ctx)
        assert result.status is RunStatus.blocked
        assert result.exit_code == 2
        assert ex.calls == []

    def test_apply_runs_manifest_command(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "test", SafetyMode.apply, executor=ex)
        result = run_test(ctx)
        assert result.status is RunStatus.successful
        assert result.exit_code == 0
        assert any("test.sh" in c.command for c in ex.calls)
        evidence = ctx.recorder.run_dir / "evidence"
        assert any(p.name.startswith("test-output") for p in evidence.iterdir())

    def test_apply_failure_exit_1_with_problem_recorded(self, tmp_project):
        ex = FakeExecutor(script={"./scripts/test.sh": 1})
        ctx = make_ctx(tmp_project, "test", SafetyMode.apply, executor=ex)
        result = run_test(ctx)
        assert result.status is RunStatus.failed
        assert result.exit_code == 1
        assert result.payload["problems"]


class TestVerify:
    def test_healthy_environment_is_ready(self, tmp_project):
        ctx = make_ctx(tmp_project, "verify", SafetyMode.read)
        result = run_verify(ctx)
        assert result.payload["status"] == "READY"
        assert result.exit_code == 0

    def test_failed_service_makes_verify_fail(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: 1 if "8000" in c else 0)
        ctx = make_ctx(tmp_project, "verify", SafetyMode.read, executor=ex)
        result = run_verify(ctx)
        assert result.payload["status"] == "FAILED"
        assert result.exit_code == 1

    def test_error_logs_degrade_service(self, tmp_project):
        ex = FakeExecutor(
            policy=lambda c: (0, "Traceback (most recent call last): boom")
            if c.startswith("tail") else 0
        )
        ctx = make_ctx(tmp_project, "verify", SafetyMode.read, executor=ex)
        result = run_verify(ctx)
        assert result.payload["status"] == "DEGRADED"
        assert result.payload["log_findings"]
        assert any(f["service"] == "api" for f in result.payload["log_findings"])

    def test_log_command_channel_scanned_for_errors(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n")
        ex = FakeExecutor(policy=lambda c: (0, "Traceback (most recent call last): boom")
                          if c.startswith("docker logs") else 0)
        ctx = make_ctx(tmp_path, "verify", SafetyMode.read, executor=ex)
        result = run_verify(ctx)
        assert result.payload["status"] == "DEGRADED"
        finding = result.payload["log_findings"][0]
        assert finding["service"] == "web"
        assert "docker logs" in finding["channel"]

    def test_log_command_stderr_scanned_for_errors(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n")
        ex = FakeExecutor(script={
            "docker logs --tail 50 web": (0, "", "Traceback (most recent call last): boom")})
        ctx = make_ctx(tmp_path, "verify", SafetyMode.read, executor=ex)
        result = run_verify(ctx)
        assert result.payload["status"] == "DEGRADED"
        assert result.payload["log_findings"][0]["service"] == "web"


class TestDeploy:
    def test_plan_mode_produces_plan_without_executing(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.plan, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.successful
        assert result.exit_code == 0
        plan = result.payload["plan"]
        assert any("deploy.sh" in c["command"] for c in plan["commands"])
        assert plan["rollback"]["command"] == "./scripts/rollback.sh"
        assert not any("deploy.sh" in c.command for c in ex.calls)

    def test_apply_on_standard_env_executes_and_verifies(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.apply, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.successful
        assert result.exit_code == 0
        assert any("deploy.sh" in c.command for c in ex.calls)
        data = yaml.safe_load((ctx.recorder.run_dir / "run.yaml").read_text())
        step_names = [s["name"] for s in data["steps"]]
        assert "recall" in step_names and "execute" in step_names and "verify" in step_names

    def test_protected_env_apply_blocked_without_approval(self, tmp_project):
        ex = FakeExecutor()
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.apply, executor=ex,
                       env_name="prod", approve=False)
        result = run_deploy(ctx)
        assert result.status is RunStatus.blocked
        assert result.exit_code == 2
        assert "--approve" in result.human_text()
        assert not any("deploy.sh" in c.command for c in ex.calls)

    def test_deploy_failure_recorded_as_failed(self, tmp_project):
        ex = FakeExecutor(script={"./scripts/deploy.sh": 1})
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.apply, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.failed
        assert result.exit_code == 1

    def test_deploy_failure_captures_output_evidence(self, tmp_project):
        ex = FakeExecutor(script={
            "./scripts/deploy.sh": (1, "",
                "Error: [Errno 13] Permission denied: '/app/config.container.json'")})
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.apply, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.failed
        ev = ctx.recorder.run_dir / "evidence" / "deploy-output.txt"
        assert ev.is_file()
        assert "Permission denied" in ev.read_text()
        data = yaml.safe_load((ctx.recorder.run_dir / "run.yaml").read_text())
        execute = next(s for s in data["steps"] if s["name"] == "execute")
        assert execute["evidence"] == ["deploy-output.txt"]
        assert "Permission denied" in execute["detail"]
        assert "deploy-output.txt" in data["resolution"]
        assert "commands.log" not in data["resolution"]

    def test_deploy_success_also_writes_output_evidence(self, tmp_project):
        ex = FakeExecutor(script={"./scripts/deploy.sh": (0, "deployed ok")})
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.apply, executor=ex)
        run_deploy(ctx)
        content = (ctx.recorder.run_dir / "evidence" / "deploy-output.txt").read_text()
        assert "deployed ok" in content

    def test_verify_failed_resolution_omits_rollback_when_not_declared(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: no-rb}\nenvironments: {dev: {type: local}}\n"
            "services:\n  api: {type: process, health: {type: command, command: 'false'}}\n"
            "deploy: {command: ./scripts/deploy.sh, timeout: 60}\n")
        ex = FakeExecutor(script={"./scripts/deploy.sh": (0, "deployed"), "false": 1})
        ctx = make_ctx(tmp_path, "deploy", SafetyMode.apply, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.failed  # post-deploy health FAILED
        data = yaml.safe_load((ctx.recorder.run_dir / "run.yaml").read_text())
        assert "rollback" not in data["resolution"]
        assert "post-deploy-health.json" in data["resolution"]

    def test_verify_failed_resolution_points_at_plan_first_rollback(self, tmp_project):
        ex = FakeExecutor(policy=lambda c: 1 if "8000" in c else 0)
        ctx = make_ctx(tmp_project, "deploy", SafetyMode.apply, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.failed
        data = yaml.safe_load((ctx.recorder.run_dir / "run.yaml").read_text())
        assert "compoundops rollback --env dev" in data["resolution"]
        assert "--mode apply" not in data["resolution"]

    def test_deploy_failure_collects_service_log_channels(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n"
            "deploy: {command: ./scripts/deploy.sh, timeout: 60}\n")
        ex = FakeExecutor(script={
            "./scripts/deploy.sh": (1, "", "Error: startup failed"),
            "docker logs --tail 50 web": (0,
                "Error: [Errno 13] Permission denied: '/app/config.container.json'"),
        })
        ctx = make_ctx(tmp_path, "deploy", SafetyMode.apply, executor=ex)
        result = run_deploy(ctx)
        assert result.status is RunStatus.failed
        ev = ctx.recorder.run_dir / "evidence" / "service-web-logs.txt"
        assert ev.is_file()
        assert "Permission denied" in ev.read_text()
        assert any("service-web-logs.txt" in ln for ln in result.human)

    def test_deploy_success_does_not_collect_service_logs(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(
            "project: {name: d}\nenvironments: {dev: {type: local}}\n"
            "services:\n  web:\n    type: process\n    logs:\n"
            "      command: docker logs --tail 50 web\n"
            "deploy: {command: ./scripts/deploy.sh, timeout: 60}\n")
        ex = FakeExecutor(script={"./scripts/deploy.sh": (0, "deployed")})
        ctx = make_ctx(tmp_path, "deploy", SafetyMode.apply, executor=ex)
        run_deploy(ctx)
        assert not (ctx.recorder.run_dir / "evidence"
                    / "service-web-logs.txt").exists()


class TestGuardedExecutor:
    def test_read_mode_blocks_mutating_command(self):
        inner = FakeExecutor()
        guarded = GuardedExecutor(inner, SafetyMode.read, extra_allowed=[])
        result = guarded.run("./scripts/deploy.sh")
        assert result.status.value == "error"
        assert "READ" in result.stderr
        assert inner.calls == []

    def test_read_mode_allows_readonly(self):
        inner = FakeExecutor()
        guarded = GuardedExecutor(inner, SafetyMode.read, extra_allowed=[])
        result = guarded.run("cat /etc/hosts")
        assert result.ok
        assert len(inner.calls) == 1

    def test_read_mode_respects_manifest_allowlist(self):
        inner = FakeExecutor()
        guarded = GuardedExecutor(inner, SafetyMode.read, extra_allowed=["bin/status.sh"])
        assert guarded.run("bin/status.sh --verbose").ok

    def test_apply_mode_passes_everything_through(self):
        inner = FakeExecutor()
        guarded = GuardedExecutor(inner, SafetyMode.apply, extra_allowed=[])
        assert guarded.run("./scripts/deploy.sh").ok


ISSUE19_MANIFEST = """\
project:
  name: cwd-demo

environments:
  lab:
    type: local

services:
  s3:
    type: process
    health:
      type: command
      command: cat probe-marker.txt
    logs:
      paths: [rel-service.log]

dependencies:
  - name: db
    check: cat dep-marker.txt

diagnose:
  facts:
    - name: labfact
      command: cat fact-marker.txt
"""


class TestLocalProbeCwdIssue19:
    """local read probes must resolve relative paths against the
    project-dir (like run/deploy actions via action_cwd), not the invoking
    cwd. Reproduced with a REAL LocalExecutor and monkeypatch.chdir away
    from the project — the CLI wiring (factory workdir) is covered by
    tests/test_executor.py::TestFactoryLocalWorkdir."""

    def _cwd_project(self, tmp_path: Path) -> Path:
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(ISSUE19_MANIFEST)
        (tmp_path / "probe-marker.txt").write_text("probe-ok")
        (tmp_path / "dep-marker.txt").write_text("dep-ok")
        (tmp_path / "fact-marker.txt").write_text("fact-ok")
        (tmp_path / "rel-service.log").write_text(
            "2026-11-20T09:54:00 ERROR sample put: InternalError\n")
        return tmp_path

    def _ctx_from_outside(self, tmp_path, monkeypatch, task):
        project = self._cwd_project(tmp_path)
        outside = tmp_path.parent / "issue19-outside"
        outside.mkdir(exist_ok=True)
        monkeypatch.chdir(outside)
        ex = LocalExecutor(workdir=str(project))
        return make_ctx(project, task, SafetyMode.read, executor=ex,
                        env_name="lab")

    def test_health_probe_and_dependency_resolve_in_project_dir(
            self, tmp_path, monkeypatch):
        ctx = self._ctx_from_outside(tmp_path, monkeypatch, "health")
        result = run_health(ctx)
        assert result.status is RunStatus.successful
        svc = result.payload["services"][0]
        assert (svc["name"], svc["status"]) == ("s3", "READY")
        # health payload dependencies carry the CheckResult under "check"
        assert result.payload["dependencies"][0]["check"]["status"] == "PASS"

    def test_verify_reads_relative_log_channel_from_project_dir(
            self, tmp_path, monkeypatch):
        ctx = self._ctx_from_outside(tmp_path, monkeypatch, "verify")
        result = run_verify(ctx)
        findings = result.payload["log_findings"]
        assert findings and findings[0]["service"] == "s3"
        assert "InternalError" in findings[0]["lines"][0]


class TestScopeFilteringAcrossWorkflows:
    SCOPE_LOGS_MANIFEST = """\
project:
  name: scopedlogs

environments:
  east:
    type: local
  west:
    type: local

services:
  east-api:
    type: process
    environments: [east]
    health: {type: port, port: 9001}
    logs:
      paths: [logs/east-api.log]
  shared-web:
    type: process
    health: {type: port, port: 9002}

dependencies: []
test: {command: ./t.sh}
deploy: {command: ./d.sh}
rollback: {command: ./r.sh}
"""

    @pytest.fixture
    def scoped_logs_project(self, tmp_path):
        ops = tmp_path / ".ops"
        ops.mkdir()
        (ops / "project-ops.yaml").write_text(self.SCOPE_LOGS_MANIFEST)
        return tmp_path

    def test_verify_skips_out_of_scope_log_scan(self, scoped_logs_project):
        ex = FakeExecutor(policy=lambda c: (0, "ERROR boom line")
                          if c.startswith("tail") else 0)
        ctx = make_ctx(scoped_logs_project, "verify", SafetyMode.read,
                       env_name="west", executor=ex)
        result = run_verify(ctx)
        assert result.payload["status"] == "READY"
        assert not result.payload["log_findings"]

    def test_inspect_lists_skipped_services(self, scoped_logs_project):
        ctx = make_ctx(scoped_logs_project, "inspect", SafetyMode.read,
                       env_name="west")
        result = run_inspect(ctx)
        entry = next(s for s in result.payload["services"]
                     if s["name"] == "east-api")
        assert entry["status"] == "SKIPPED"
        assert ("not scoped to environment 'west'"
                in entry["checks"][0]["detail"])
