import os

import pytest

from compoundops.diagnose.collector import collect_evidence
from compoundops.executor.factory import build_trusted_commands
from compoundops.executor.fake import FakeExecutor
from compoundops.executor.local import LocalExecutor
from compoundops.health import checker
from compoundops.manifest.loader import load_manifest_file
from compoundops.models.manifest import HealthSpec, ServiceSpec
from compoundops.run.recorder import RunRecorder
from compoundops.safety.policy import SafetyMode
from compoundops.workflow import inspect
from compoundops.workflow.base import WorkflowContext


def project(tmp_path):
    path = tmp_path / ".ops/project-ops.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(r"""
project: {name: mixed}
environments:
  dev:
    type: ssh
    host: primary
    platform: windows
    hosts:
      linux: {host: linux, platform: posix}
services:
  app:
    health: {type: process, pattern: worker}
    logs: {paths: ['C:\项目 [a]\a''b $x.log']}
  other:
    host: linux
    health: {type: port, port: 8000}
    logs: {paths: [api.log]}
""", encoding="utf-8")
    return load_manifest_file(path)


def context(tmp_path):
    rec = RunRecorder.create(tmp_path, project="mixed", environment="dev",
                             task="inspect", mode="read")
    return WorkflowContext(project(tmp_path), "dev", SafetyMode.read, FakeExecutor(),
                           rec, executors={"linux": FakeExecutor()})


def test_windows_facts_are_populated(tmp_path):
    ctx = context(tmp_path)
    ctx.executor.policy = lambda cmd: (0, "85" if "DriveInfo" in cmd else "available")
    data = inspect.run(ctx).payload
    assert data["disk_percent"] == 85
    assert "(unavailable)" not in data["facts"].values()
    report = checker.check_health(ctx.manifest, "dev", ctx.executor, service_executor=ctx.executor_for)
    assert report.overall == "DEGRADED"
    assert report.resources["disk_percent"] == 85
    ctx.executor.policy = lambda cmd: (1, "") if "DriveInfo" in cmd else (0, "")
    report = checker.check_health(ctx.manifest, "dev", ctx.executor, service_executor=ctx.executor_for)
    assert report.resources["disk_percent"] is None and report.warnings


def test_mixed_host_routes_service_and_logs(tmp_path):
    ctx = context(tmp_path)
    inspect.run(ctx)
    linux = ctx.executors["linux"]
    assert [r.command for r in linux.calls] == ["nc -z 127.0.0.1 8000"]
    collect_evidence(ctx.manifest, "dev", ctx.executor, service_executor=ctx.executor_for)
    assert linux.calls[-1].command == "tail -n 50 api.log"
    trusted = build_trusted_commands(ctx.manifest, ctx.env)
    assert all(r.command in trusted for r in ctx.executor.calls)
    assert all(r.command not in trusted for r in linux.calls)
    assert "Get-Content -LiteralPath" in ctx.executor.calls[-1].command


@pytest.mark.parametrize("kind,kwargs,success,failure", [
    ("http", {"url": "http://localhost/"}, (0, "204"), (0, "503")),
    ("port", {"port": 8080}, 0, 1),
    ("process", {"pattern": "worker"}, 0, 1),
    ("command", {"command": "Get-Service sshd"}, 0, 1),
])
def test_service_status(kind, kwargs, success, failure):
    service = ServiceSpec("app", "process", health=HealthSpec(kind, **kwargs))
    for value, status in ((success, "READY"), (failure, "FAILED")):
        ex = FakeExecutor(policy=lambda _: value)
        assert checker.check_service(service, ex, platform="windows").status == status


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_literal_log_tail(tmp_path):
    from compoundops.health.probes import log_tail
    path = tmp_path / "中文 [a]'$(oops).log"
    path.write_text("\n".join(f"消息{i}" for i in range(51)), encoding="utf-8")
    ex = LocalExecutor()
    cmd = log_tail(str(path), "windows")
    result = ex.run(cmd)
    assert result.ok and result.stdout.splitlines() == [f"消息{i}" for i in range(1, 51)]
    path.unlink()
    assert not ex.run(cmd).ok


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_windows_relative_probe_with_brackets_in_cwd(tmp_path):
    from compoundops.health.probes import disk_command, log_tail
    root = tmp_path / "target [a]"
    root.mkdir()
    (root / "test.log").write_text("hello", encoding="utf-8")
    ex = LocalExecutor(workdir=str(root))
    assert ex.run(disk_command(".", "windows")).stdout.strip().isdigit()
    assert ex.run(log_tail("test.log", "windows")).stdout.strip() == "hello"


def test_unreadable_windows_log_is_not_ready(tmp_path):
    from compoundops.workflow import verify
    ctx = context(tmp_path)
    ctx.executor.policy = lambda c: ((1, "", "Access denied") if "Get-Content" in c
                                     else (0, "12"))
    result = verify.run(ctx)
    assert result.payload["status"] == "DEGRADED"
    assert result.payload["log_findings"]


def test_failed_deploy_collects_windows_log_tail(tmp_path):
    from compoundops.workflow.deploy import _collect_service_logs
    ctx = context(tmp_path)
    ctx.executor.policy = lambda _: (0, "ERROR sample")
    filenames = _collect_service_logs(ctx)
    assert "service-app-logs.txt" in filenames
    assert ctx.executor.calls[0].command.startswith("Get-Content -LiteralPath")
    assert ctx.executors["linux"].calls[0].command == "tail -n 50 api.log"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_windows_service_and_missing_process():
    ex = LocalExecutor()
    for pattern, ok in (("does-not-exist-ops-72e6", False), (r"python\.exe", True)):
        svc = ServiceSpec("proc", "process", health=HealthSpec("process", pattern=pattern))
        assert ex.run(checker.health_command(svc, platform="windows")).ok is ok
    for name, ok in (("EventLog", True), ("NoSuchService-Ops-72e6", False)):
        command = f"if ((Get-Service -Name '{name}').Status -ne 'Running') {{ exit 1 }}"
        assert ex.run(command).ok is ok


def test_inspect_fails_when_all_core_probes_fail(tmp_path):
    ctx = context(tmp_path)
    ctx.recorder.secret_values = ["sensitive-value"]
    ctx.executor.policy = lambda _: (1, "", "SSH refused sensitive-value")
    result = inspect.run(ctx)
    assert result.exit_code == 1
    assert "SSH refused" in result.human_text()
    assert "sensitive-value" not in str(result.payload) + result.human_text()
    assert (ctx.recorder.run_dir / "status").read_text().strip() == "failed"


def test_verify_log_evidence_is_valid_redacted_json(tmp_path):
    import json
    from compoundops.workflow import verify
    ctx = context(tmp_path)
    ctx.recorder.secret_values = ["示例密钥"]
    ctx.executor.policy = lambda c: ((0, "ERROR token=sample\nERROR 示例密钥")
                                     if "Get-Content" in c else (0, "12"))
    result = verify.run(ctx)
    path = ctx.recorder.run_dir / "evidence/verify.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["log_findings"]
    assert "示例密钥" not in str(data) + str(result.payload)
    assert "token=sample" not in str(data) + str(result.payload)
