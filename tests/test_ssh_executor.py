"""Tests for SSHExecutor argv construction (no real ssh involved)."""

from compoundops.executor.ssh import SSHExecutor, build_argv
from compoundops.models.execution import ExecStatus
from compoundops.models.manifest import HostSpec


class TestBuildArgv:
    def test_basic_host(self):
        argv = build_argv(HostSpec(host="srv1"), "uptime")
        assert argv[0] == "ssh"
        assert argv[-1] == "uptime"
        flat = " ".join(argv)
        assert "BatchMode=yes" in flat and "ConnectTimeout=10" in flat

    def test_user_and_port(self):
        argv = build_argv(HostSpec(host="srv1", user="deploy", port=2222), "uptime")
        flat = " ".join(argv)
        assert "deploy@srv1" in flat
        assert "-p 2222" in flat

    def test_no_user_uses_bare_host(self):
        argv = build_argv(HostSpec(host="alias-in-ssh-config"), "uptime")
        assert "alias-in-ssh-config" in argv

    def test_workdir_wraps_with_cd(self):
        argv = build_argv(HostSpec(host="srv1", workdir="/srv/app"), "./scripts/deploy.sh")
        assert argv[-1] == "cd /srv/app || exit $?; ./scripts/deploy.sh"

    def test_env_exports_prefix(self):
        argv = build_argv(HostSpec(host="srv1"), "printenv", env={"FOO": "bar"})
        assert argv[-1] == "export FOO=bar; printenv"


class TestSSHExecutorShape:
    def test_host_label(self):
        ex = SSHExecutor(HostSpec(host="srv1", user="deploy"))
        assert ex.host == "deploy@srv1"


class TestBaseEnv:
    def test_base_env_exported_in_remote_command(self):
        spec = HostSpec(host="h", user="u", workdir="/srv")
        argv = build_argv(spec, "curl http://x", env={"K": "v"},
                          base_env={"LD_LIBRARY_PATH": "/usr/lib64"})
        remote = argv[-1]
        assert "LD_LIBRARY_PATH=/usr/lib64" in remote and "K=v" in remote
        assert remote.index("LD_LIBRARY_PATH") < remote.index("K=")


class TestFactoryEnvResolution:
    def test_host_env_overrides_env_level_and_expands_refs(self):
        from compoundops.executor.factory import make_executor, _expand_env_refs
        from compoundops.models.manifest import EnvironmentSpec, HostSpec

        assert _expand_env_refs({"P": "/usr:${V4_MISSING}", "Q": "${V4_HOME}/x"},
                                {"V4_HOME": "/opt"}) == {"P": "/usr:", "Q": "/opt/x"}
        env = EnvironmentSpec(name="test", type="ssh", host="h",
                              env={"A": "env", "B": "env"},
                              hosts={"t": HostSpec(host="h2", env={"B": "host"})})
        ssh = make_executor(env, host_role="t")
        assert ssh.base_env == {"A": "env", "B": "host"}
        plain = make_executor(env)
        assert plain.base_env == {"A": "env", "B": "env"}


class TestHardenedArgv:
    """bastion, connect timeout, keepalives, multiplex options."""

    def test_bastion_adds_jump_option(self):
        argv = build_argv(HostSpec(host="srv1", bastion="jump@bastion:2202"),
                          "uptime")
        flat = " ".join(argv)
        assert "-J jump@bastion:2202" in flat

    def test_connect_timeout_spec_driven(self):
        argv = build_argv(HostSpec(host="srv1", connect_timeout=25), "uptime")
        assert "ConnectTimeout=25" in " ".join(argv)

    def test_keepalive_options_always_present(self):
        argv = build_argv(HostSpec(host="srv1"), "uptime")
        flat = " ".join(argv)
        assert "ServerAliveInterval=15" in flat
        assert "ServerAliveCountMax=4" in flat

    def test_multiplex_options_with_control_path(self):
        argv = build_argv(HostSpec(host="srv1", multiplex=True), "uptime",
                          control_path="/tmp/x/cm-%C")
        flat = " ".join(argv)
        assert "ControlMaster=auto" in flat
        assert "ControlPath=/tmp/x/cm-%C" in flat
        assert "ControlPersist=10m" in flat

    def test_no_control_path_means_no_multiplex_options(self):
        argv = build_argv(HostSpec(host="srv1", multiplex=True), "uptime")
        flat = " ".join(argv)
        assert "ControlMaster" not in flat


def _fake_result(command, status, exit_code, stderr=""):
    from compoundops.models.execution import CommandResult, ExecStatus
    return CommandResult(command=command, argv=None, host="h",
                         status=ExecStatus(status), exit_code=exit_code,
                         stdout="", stderr=stderr,
                         started_at="t", finished_at="t", duration_s=0.0)


class TestConnectionSemantics:
    def test_exit_255_is_error_not_failed(self, monkeypatch):
        import compoundops.executor.ssh as ssh_mod
        calls = []
        monkeypatch.setattr(
            ssh_mod, "run_process",
            lambda *a, **k: calls.append(1) or _fake_result(
                "cmd", "failed", 255, stderr="ssh: connect to host"))
        ex = SSHExecutor(HostSpec(host="srv1"))
        result = ex.run("cmd")
        assert result.status.value == "error"
        assert "connection-level" in result.stderr
        assert calls == [1]

    def test_connect_error_retried_then_succeeds(self, monkeypatch):
        import compoundops.executor.ssh as ssh_mod
        monkeypatch.setattr(ssh_mod.time, "sleep", lambda s: None)
        results = [_fake_result("cmd", "error", None, stderr="boom"),
                   _fake_result("cmd", "successful", 0)]
        monkeypatch.setattr(
            ssh_mod, "run_process", lambda *a, **k: results.pop(0))
        ex = SSHExecutor(HostSpec(host="srv1", retries=2))
        result = ex.run("cmd")
        assert result.status.value == "successful"

    def test_command_failure_not_retried(self, monkeypatch):
        import compoundops.executor.ssh as ssh_mod
        calls = []
        monkeypatch.setattr(
            ssh_mod, "run_process",
            lambda *a, **k: calls.append(1) or _fake_result(
                "deploy.sh", "failed", 3, stderr="syntax error"))
        ex = SSHExecutor(HostSpec(host="srv1", retries=3))
        result = ex.run("deploy.sh")
        assert result.status.value == "failed"
        assert calls == [1]  # never retried — rerunning actions is the hazard

    def test_retries_exhausted_returns_last_error(self, monkeypatch):
        import compoundops.executor.ssh as ssh_mod
        monkeypatch.setattr(ssh_mod.time, "sleep", lambda s: None)
        calls = []
        monkeypatch.setattr(
            ssh_mod, "run_process",
            lambda *a, **k: calls.append(1) or _fake_result(
                "cmd", "error", None))
        ex = SSHExecutor(HostSpec(host="srv1", retries=2))
        result = ex.run("cmd")
        assert result.status.value == "error"
        assert len(calls) == 3  # 1 + 2 retries


class TestKnobInheritance:
    """host roles inherit env-level knobs; role declarations win."""

    def test_role_inherits_env_knobs(self):
        from compoundops.executor.factory import make_executor
        from compoundops.models.manifest import EnvironmentSpec, HostSpec

        env = EnvironmentSpec(
            name="test", type="ssh", host="h",
            bastion="jump@corp", connect_timeout=20, retries=1,
            multiplex=False,
            hosts={"gpu": HostSpec(host="gpu1")})
        ssh = make_executor(env, host_role="gpu")
        assert ssh.spec.bastion == "jump@corp"
        assert ssh.spec.connect_timeout == 20
        assert ssh.spec.retries == 1
        assert ssh.spec.multiplex is False

    def test_role_override_wins(self):
        from compoundops.executor.factory import make_executor
        from compoundops.models.manifest import EnvironmentSpec, HostSpec

        env = EnvironmentSpec(
            name="test", type="ssh", host="h",
            bastion="jump@corp", retries=1,
            hosts={"gpu": HostSpec(host="gpu1", bastion="gpu-jump",
                                   retries=3, multiplex=False)})
        ssh = make_executor(env, host_role="gpu")
        assert ssh.spec.bastion == "gpu-jump"
        assert ssh.spec.retries == 3
        assert ssh.spec.multiplex is False

    def test_primary_target_gets_env_knobs_with_defaults(self):
        from compoundops.executor.factory import make_executor
        from compoundops.models.manifest import EnvironmentSpec

        env = EnvironmentSpec(name="test", type="ssh", host="h",
                              bastion="jump@corp")
        ssh = make_executor(env)
        assert ssh.spec.bastion == "jump@corp"
        assert ssh.spec.connect_timeout == 10   # default
        assert ssh.spec.retries == 0            # default
        assert ssh.spec.multiplex is True       # default on (reuse)


class TestPasswordEnvResolution:
    def test_env_level_inherited_by_primary_and_roles(self):
        from compoundops.executor.factory import resolve_host_spec, resolve_ssh_knobs
        from compoundops.models.manifest import EnvironmentSpec, HostSpec

        env = EnvironmentSpec(name="t", type="ssh", host="h", password_env="PW",
                              hosts={"r": HostSpec(host="h2")})
        assert resolve_ssh_knobs(env, resolve_host_spec(env)).password_env == "PW"
        assert resolve_ssh_knobs(env, env.hosts["r"]).password_env == "PW"

    def test_role_level_overrides_env_level(self):
        from compoundops.executor.factory import resolve_ssh_knobs
        from compoundops.models.manifest import EnvironmentSpec, HostSpec

        env = EnvironmentSpec(name="t", type="ssh", host="h", password_env="PW",
                              hosts={"r": HostSpec(host="h2", password_env="PW2")})
        assert resolve_ssh_knobs(env, env.hosts["r"]).password_env == "PW2"


class TestPasswordAuthArgv:
    def test_no_batch_mode_when_password_env(self):
        argv = build_argv(HostSpec(host="srv1", password_env="EDGE_SSH_PW"), "uptime")
        assert "BatchMode=yes" not in " ".join(argv)

    def test_batch_mode_kept_without_password_env(self):
        argv = build_argv(HostSpec(host="srv1"), "uptime")
        assert "BatchMode=yes" in " ".join(argv)


class TestAskpassHelper:
    def test_helper_secret_free_secure_and_idempotent(self, monkeypatch, tmp_path):
        from compoundops.executor.ssh import _ASKPASS_BODY, _prepare_askpass

        monkeypatch.setenv("COMPOUNDOPS_SSH_DIR", str(tmp_path / "ssh"))
        path = _prepare_askpass()
        assert path is not None and path.name == "askpass.sh"
        assert path.read_text() == _ASKPASS_BODY
        assert "COMPOUNDOPS_SSH_PASSWORD" in _ASKPASS_BODY
        assert (path.stat().st_mode & 0o777) == 0o700
        assert _prepare_askpass() == path  # idempotent rewrite

    def test_helper_degrades_to_none_when_dir_unwritable(self, monkeypatch, tmp_path):
        from compoundops.executor.ssh import _prepare_askpass

        monkeypatch.setenv("COMPOUNDOPS_SSH_DIR", str(tmp_path / "file" / "deep"))
        (tmp_path / "file").write_text("not a dir")
        assert _prepare_askpass() is None


class TestPasswordAuthRun:
    def _capture(self, monkeypatch):
        from compoundops.models.execution import CommandResult, ExecStatus

        calls = []

        def fake_run_process(argv, *, command, host, timeout,
                             cwd=None, env=None, extra_env=None):
            calls.append({"argv": list(argv), "extra_env": dict(extra_env or {})})
            return CommandResult(command=command, argv=argv, host=host,
                                 status=ExecStatus.successful, exit_code=0,
                                 stdout="ok", stderr="",
                                 started_at="t", finished_at="t", duration_s=0.0)

        monkeypatch.setattr("compoundops.executor.ssh.run_process", fake_run_process)
        return calls

    def test_missing_password_env_fails_fast_without_ssh(self, monkeypatch):
        calls = self._capture(monkeypatch)
        monkeypatch.delenv("EDGE_SSH_PW", raising=False)
        ex = SSHExecutor(HostSpec(host="srv1", password_env="EDGE_SSH_PW",
                                  multiplex=False))
        result = ex.run("uptime")
        assert result.status is ExecStatus.error
        assert "EDGE_SSH_PW" in result.stderr and "not set" in result.stderr
        assert calls == []  # no ssh attempt, no retries

    def test_password_rides_subprocess_env_not_argv(self, monkeypatch, tmp_path):
        calls = self._capture(monkeypatch)
        monkeypatch.setenv("EDGE_SSH_PW", "s3cret")
        monkeypatch.setenv("COMPOUNDOPS_SSH_DIR", str(tmp_path / "ssh"))
        ex = SSHExecutor(HostSpec(host="srv1", password_env="EDGE_SSH_PW",
                                  multiplex=False))
        result = ex.run("uptime")
        assert result.status is ExecStatus.successful
        flat = " ".join(calls[0]["argv"])
        assert "s3cret" not in flat and "BatchMode" not in flat
        extra = calls[0]["extra_env"]
        assert extra["COMPOUNDOPS_SSH_PASSWORD"] == "s3cret"
        assert extra["SSH_ASKPASS_REQUIRE"] == "force"
        assert extra["SSH_ASKPASS"].endswith("askpass.sh")
        assert extra["DISPLAY"]
