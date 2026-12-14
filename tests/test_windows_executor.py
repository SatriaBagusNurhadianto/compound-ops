import json
import os
import subprocess

import pytest

from compoundops.executor import factory
from compoundops.executor.fake import FakeExecutor
from compoundops.executor.guarded import GuardedExecutor
from compoundops.executor.local import LocalExecutor
from compoundops.manifest.loader import ManifestError, load_manifest_file
from compoundops.models.execution import ExecStatus
from compoundops.safety.policy import SafetyMode


def manifest(tmp_path, env):
    path = tmp_path / "project.yaml"
    path.write_text("project: {name: test}\nenvironments:\n  dev: " + env, encoding="utf-8")
    return load_manifest_file(path)


def test_target_platform_by_role(tmp_path):
    env = manifest(tmp_path, "{type: ssh, host: win, platform: windows, hosts: "
                   "{db: {host: linux, platform: posix}, web: {host: web}}}").environments["dev"]
    assert factory.target_platform(env) == "windows"
    assert factory.target_platform(env, "web") == "windows"
    assert factory.target_platform(env, "db") == "posix"
    assert factory.make_executor(env, "web").spec.platform == "windows"
    assert factory.make_executor(env, "db").spec.platform == "posix"
    assert factory.target_platform(manifest(tmp_path, "{type: ssh, host: h}").environments["dev"]) == "posix"


def test_invalid_platform(tmp_path):
    other = "windows" if os.name != "nt" else "posix"
    for env in ("{type: ssh, host: h, platform: other}",
                "{type: local, platform: " + other + "}",
                "{type: ssh, host: h, hosts: {db: {host: h, platform: 123}}}"):
        with pytest.raises(ManifestError, match="platform"):
            manifest(tmp_path, env)


def test_windows_read_rejects_untrusted_commands():
    fake = FakeExecutor()
    ex = GuardedExecutor(fake, SafetyMode.read, platform="windows",
                         trusted_commands={"Get-Service", "Forbidden"},
                         deny_patterns=["Forbidden"])
    for cmd in ["powershell.exe -Command x", "ls", "Get-Service; echo x", "Forbidden"]:
        assert not ex.run(cmd).ok
    assert not fake.calls
    assert ex.run("Get-Service").ok


def test_ssh_powershell_keeps_data_out_of_argv(tmp_path, monkeypatch):
    env = manifest(tmp_path, "{type: ssh, host: win, platform: windows, multiplex: false,"
                   " env: {X: default}}").environments["dev"]
    def capture(args, **kwargs):
        assert args[-1].startswith("powershell.exe -NoProfile -NonInteractive ")
        assert "private" not in str(args)
        assert "export" not in args[-1]
        payload = json.loads(kwargs["input"])
        assert payload["env"]["X"] == "private"
        assert payload["cwd"] == r"C:\项目 a"
        return subprocess.CompletedProcess(args, 0, "ok", "")
    monkeypatch.setattr(subprocess, "run", capture)
    assert factory.make_executor(env).run("pwd", cwd=r"C:\项目 a", env={"X": "private"}).ok


@pytest.mark.skipif(os.name != "nt", reason="native Windows PowerShell")
def test_native_windows_local(tmp_path):
    work = tmp_path / "中文 [a]'b"
    work.mkdir()
    ex = LocalExecutor({"VAR": "base"}, workdir=str(work))
    result = ex.run('Write-Output "$env:VAR 中文"; (Get-Location).Path', env={"VAR": "over"})
    assert result.ok and result.stdout.splitlines() == ["over 中文", str(work)]
    assert ex.run("cmd.exe /c exit 7").exit_code == 7
    assert not ex.run("Get-Item -LiteralPath missing").ok
    assert not ex.run("echo bad", cwd=str(work / "absent")).ok
    assert ex.run("Start-Sleep 12", timeout=2).status is ExecStatus.timeout


def test_deny_patterns_use_target_case_rules():
    for platform, allowed in (("windows", False), ("posix", True)):
        fake = FakeExecutor()
        ex = GuardedExecutor(fake, SafetyMode.read, platform=platform,
                             trusted_commands={"get-service"}, deny_patterns=["Get-Service"])
        assert ex.run("get-service").ok is allowed
        assert len(fake.calls) == int(allowed)
