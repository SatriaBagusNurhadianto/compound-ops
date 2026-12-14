"""Operator portability checks, including actual Windows subprocesses on CI."""
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

from compoundops.executor import ssh
from compoundops.executor._proc import run_process
from compoundops.manifest.loader import load_manifest
from compoundops.models.execution import ExecStatus
from compoundops.models.manifest import HostSpec
from compoundops.models.run import RunStatus
from compoundops.run import recorder


def test_windows_lock_preserves_owner(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("unsafe on Windows"))
    kernel = Mock()
    monkeypatch.setattr(recorder, "_windows_kernel", lambda: kernel, raising=False)
    kernel.OpenProcess.return_value = 123
    kernel.WaitForSingleObject.return_value = 258  # WAIT_TIMEOUT
    assert recorder._pid_alive(42)
    kernel.CloseHandle.assert_called_once_with(123)
    kernel.WaitForSingleObject.return_value = 0
    assert not recorder._pid_alive(42)
    kernel.OpenProcess.return_value = None
    kernel.GetLastError.return_value = 5  # denied
    assert recorder._pid_alive(42)
    kernel.GetLastError.return_value = 87  # no such pid
    assert not recorder._pid_alive(42)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process handles")
def test_live_windows_child_survives_lock_check():
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) as proc:
        try:
            assert recorder._pid_alive(proc.pid)
            assert proc.poll() is None
        finally:
            proc.terminate()
    assert not recorder._pid_alive(proc.pid)


def test_windows_operator_uses_native_ssh_without_posix_helpers(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ssh, "_prepare_control_dir", lambda: pytest.fail("control dir"))
    monkeypatch.setattr(ssh, "run_process", lambda *a, **kw: pytest.fail("ssh attempted"))
    ex = ssh.SSHExecutor(HostSpec(host="linux", multiplex=True))
    assert ex.control_path is None
    argv = ssh.build_argv(ex.spec, "pwd", cwd="/srv/my app", env={"X": "a b"})
    assert argv[-1] == "cd '/srv/my app' && export X='a b'; pwd"
    err = ssh.SSHExecutor(HostSpec(host="linux", password_env="MY_PASSWORD")).run("pwd")
    assert err.status == ExecStatus.error and "key" in err.stderr


def test_windows_ssh_connection_error(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess([], 0xffffffff, "", "failed"))
    assert ssh.SSHExecutor(HostSpec(host="linux")).run("pwd").status == ExecStatus.error


def test_utf8_project_and_record(tmp_path):
    project = tmp_path / "项目 space"
    (project / ".ops").mkdir(parents=True)
    (project / ".ops/project-ops.yaml").write_text(
        "project: {name: 样例}\nenvironments: {dev: {type: local}}\n", encoding="utf-8")
    manifest = load_manifest(project)
    assert manifest.project.name == "样例"
    rec = recorder.RunRecorder.create(project, project="样例", environment="dev",
                                      task="inspect", mode="read")
    evidence = rec.add_evidence("example.txt", "日志内容")
    rec.finish(RunStatus.successful)
    assert evidence.read_text(encoding="utf-8") == "日志内容"
    assert "样例" in (rec.run_dir / "summary.md").read_text(encoding="utf-8")


def test_subprocess_utf8_and_bad_bytes():
    result = run_process([sys.executable, "-c",
                          r"import sys;sys.stdout.buffer.write(b'\xe4\xb8\xad\xff');sys.exit(7)"],
                         command="fixture", host="local", timeout=10)
    assert result.stdout == "中\ufffd"
    assert result.exit_code == 7
