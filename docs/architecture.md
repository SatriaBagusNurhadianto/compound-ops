# CompoundOps Architecture

## 1. What CompoundOps is

An **agentic delivery & operations toolkit**: a small host-agnostic Python core +
CLI (`compoundops`) and a thin agent skill (`skills/compound-ops/`). Agents
(Claude Code, Codex, Cursor) drive the CLI; the CLI enforces safety, executes
deterministically, records evidence, and maintains operational memory.

The product is the loop, not a platform:

```
Task → Recall → Inspect → Preflight → Plan → (Approve) → Execute → Verify →
Record → Learn → Human Review → Verified Experience → next Recall
```

## 2. Layering

```
┌─────────────────────────────────────────────────────────────┐
│  Host: Claude Code / Codex / Cursor (Agent Skills format)   │
│    └─ skills/compound-ops/SKILL.md — policy, routing,       │
│       evidence & recall requirements. No business logic.    │
├─────────────────────────────────────────────────────────────┤
│  CLI  compoundops <workflow> --env --mode [--json]          │
│    stable human + JSON output, stable exit codes            │
├─────────────────────────────────────────────────────────────┤
│  Core (src/compoundops)                                     │
│   workflow/   inspect test verify health deploy diagnose    │
│   safety/     mode policy, approval gates, classification   │
│   experience/ store · recall · learn   (operational memory) │
│   run/        run recorder, evidence, redaction             │
│   manifest/   project-ops.yaml loading + validation         │
│   health/     probes → READY/DEGRADED/FAILED                │
├─────────────────────────────────────────────────────────────┤
│  Executor (deterministic, no LLM)                           │
│   LocalExecutor · SSHExecutor · FakeExecutor(tests)         │
│   future: AnsibleRunner · Docker · Kubernetes               │
├─────────────────────────────────────────────────────────────┤
│  Storage (plain files, git-friendly)                        │
│   .ops/project-ops.yaml · .ops/runs/<id>/ ·                 │
│   .ops/knowledge/experiences/*.md (+ global store)          │
└─────────────────────────────────────────────────────────────┘
```

Dependencies point downward only. Core never imports host/agent code; the skill
never contains logic that belongs in the CLI (testable, host-portable).

**Executor cwd contract (v0.18.1).** Every command an executor
runs resolves relative paths against one predictable working directory: an
explicit `cwd` argument wins (workflow actions pass exactly that), otherwise
the environment default applies — for `ssh` the spec's `workdir`, for `local`
the factory-injected project root (`--project-dir`). Local read probes and
local actions therefore resolve relative paths identically.

**Executor extension contract.** The Executor Protocol (`executor/base.py`) is a
public contract and `executor/factory.py` is the single dispatch point. Core
reserves unprefixed environment types (`local`, `ssh`, and future `docker` /
`k8s`); any future third-party executor types are named with an `x-` prefix
(e.g. `x-mypaas`). Loading third-party executors via Python entry points is
deliberately not built: it becomes worth building when (a) a target needs a
transport a command cannot express (in-cluster execution, streaming API logs),
or (b) a platform team ships an official integration package. When built,
plugins provide execution only and must sit INSIDE the Guarded/Logging stack —
policy, approval, redaction and recording stay in core — activate only via an
explicit manifest type, and ship through the internal git-tag channel with a
declared Protocol version. Platform targets integrate declaratively today:
see docs/platform-integration-zh.md.

## 3. Module map

```
src/compoundops/
├── cli/            main.py (argparse) — human + JSON output, exit codes
├── models/         domain types — the single source of truth
│   ├── manifest.py     Project, Environment, Service, HealthSpec, Dependency, Manifest
│   ├── execution.py    CommandSpec, CommandResult, ExecStatus (enum)
│   ├── run.py          RunStep, RunRecord, RunStatus (enum)
│   └── experience.py   Experience, PreflightCheck, ExperienceStatus (enum)
├── manifest/       loader.py — parse + schema validation with actionable errors;
│                   templates/ — the `init --template` manifests and wrapper skeletons
├── executor/       base.py (Protocol), local.py, ssh.py, fake.py, classify.py,
│                   guarded.py, logging.py, factory.py
├── safety/         policy.py — (workflow, mode, env tier) → allow/deny/gate;
│                   baseline.py — org-wide baseline ($COMPOUNDOPS_SAFETY_BASELINE)
├── run/            recorder.py — run dirs, commands.log, evidence/; redactor.py;
│                   query.py (runs list/report/show/prune/audit), approvals.py
├── experience/     store.py, recall.py (rule scoring), learn.py (candidate extraction)
├── health/         checker.py — service probes, aggregation rules
├── diagnose/       collector.py — read-only evidence bundle builder
├── feedback/       config.py, transport.py, gitlab.py, github.py, service.py —
│                   the `feedback` command (GitHub Issues by default, GitLab optional)
├── skill/          SKILL.md + references/ — shipped in the wheel, placed by
│                   `skill-install`; skillcheck.py reports drift of installed copies
└── workflow/       base.py + inspect.py test.py verify.py health.py deploy.py
                    rollback.py run_task.py diagnose.py
```

No framework, no DI container. Functions and dataclasses; PyYAML is the only
runtime dependency. Python ≥ 3.10 (type hints, enums, `X | None`).

## 4. Domain model (key types)

Statuses are enums defined in exactly one module each (a lesson from
ansible-runner's string-status drift):

```python
class ExecStatus(Enum):     # terminal status of one command, precedence-decided
    successful = "successful"; failed = "failed"; timeout = "timeout"; error = "error"

class RunStatus(Enum):      # terminal status of one workflow run
    successful, failed, timeout, error, blocked   # blocked = denied by safety policy

@dataclass
class CommandResult:        # what every executor returns, always
    command: str; argv: list[str] | None
    host: str               # "local" or "user@host"
    status: ExecStatus; exit_code: int | None
    stdout: str; stderr: str
    started_at, finished_at: datetime; duration_s: float

@dataclass
class RunStep:              # a named workflow step
    name: str; status: RunStatus | ExecStatus; detail: str
    evidence: list[Path]

@dataclass
class RunRecord:            # serialized to .ops/runs/<id>/run.yaml
    id, project, environment, task, mode: str
    git_commit: str | None; started_at, finished_at
    status: RunStatus; steps: list[RunStep]
    recalled_experiences: list[str]      # exp ids consulted before acting
    problems: list[str]; resolution: str
    artifacts: list[Path]
```

Health evaluation produces per-service `ServiceHealth` (READY / DEGRADED /
FAILED with per-check evidence); aggregate: any FAILED → FAILED, else any
DEGRADED → DEGRADED, else READY.

## 5. Project Ops Manifest (`.ops/project-ops.yaml`)

The only way CompoundOps knows a project. Nothing about image-search (or any
real system) is hardcoded in core. Minimal validated schema:

```yaml
project: {name: image-search, description: ...}

environments:
  dev:  {type: local}
  test: {type: ssh, host: test-host, user: deploy, workdir: /srv/image-search}
  prod: {type: ssh, host: prod-host, user: deploy, protected: true,
         hosts: {web: {...}, compute: {...}}}     # optional multi-host roles

services:
  api:
    type: process
    health: {type: http, url: "http://localhost:8000/health"}
    logs: {paths: ["logs/api.log"]}
  vector-search:
    type: process
    host: compute                # optional host role from environment
    health: {type: process, pattern: vector_search}
  frontend:
    type: nginx
    health: {type: http, url: "http://localhost/"}

dependencies:
  - {name: mysql,  check: "mysqladmin ping"}
  - {name: redis,  check: "redis-cli ping"}
  - {name: kafka,  check: "kafka-broker-api-versions --bootstrap-server localhost:9092"}

test:     {command: ./scripts/test.sh,     timeout: 600}
deploy:   {command: ./scripts/deploy.sh,   timeout: 900}
rollback: {command: ./scripts/rollback.sh, timeout: 300}

read_only_commands: [bin/status.sh]        # extends the READ allowlist
secrets: [MYSQL_PASSWORD, KAFKA_SASL_TOKEN] # values redacted from records
```

Optional keys: resources.disk scopes disk warnings per path+threshold;
services.*.logs.command declares a command log channel (docker logs etc.)
used by diagnose/verify and captured as evidence on deploy failure;
diagnose.facts adds declared read-only facts to diagnose reports.
tasks: declares custom tasks run via compoundops run;
project.version_command captures the deployed artifact version into run
records; environments env: injects into every command (${VAR} expands from the operator
environment); host-level env under hosts.<role> applies when a workflow targets
that role (multi-host targeting is future work).

Validation is code (`manifest/loader.py`), not regex: unknown fields, missing
health types, bad env references, and services pointing at unknown host roles
produce file:line-ish errors naming the field. `compoundops init` scaffolds from
`templates/project-ops.yaml`.

## 6. Run records (`.ops/runs/<run-id>/`)

Borrowing ansible-runner's filesystem-as-interface discipline:

```
run-20260919-014422-a1b2/
├── status          # one machine-readable word, written at start AND finalize
├── run.yaml        # the RunRecord (§4), finalized at end
├── commands.log    # append-only: ts · host · exit · redacted command (one per line)
├── summary.md      # human narrative generated per workflow
└── evidence/       # health.json, plan.yaml, diagnose/bundle.yaml, log excerpts...
```

Interim state is written at start (a killed run leaves a trace — an explicit
ansible-runner post-mortem lesson). All recorder-written text passes the
redactor (docs/security-model.md §4). Action workflows (test/deploy/rollback)
always capture full command output as `evidence/<task>-output.txt`. Deploy
failures additionally capture each declared service log channel as
evidence/service-<name>-logs.txt. Run records carry actor
(--actor > $COMPOUNDOPS_ACTOR > $USER) and, on deploy, artifact_version
from project.version_command.
Retention is manual by design: `compoundops runs list/report/show` read the
corpus; `runs prune --keep N / --older-than D` prints a deletion plan and
executes only with `--yes`, never touching runs still marked `running` or
unreadable ones.

## 7. Workflows

| Workflow | Min mode | Steps (recorded as RunSteps) |
|---|---|---|
| inspect | read | os/cpu/mem/disk/net facts → runtime → dependencies → services process/port → prerequisites → report |
| test | apply | recall → run manifest test command (unit/integration/smoke per script) → parse result → record |
| deploy | plan (execute needs apply) | recall → inspect → preflight (experience checks!) → plan → approval gate (protected env) → execute → verify → record |
| rollback | plan (execute needs apply) | rollback workflow: plan-preview + approval-gated execution of the manifest rollback command, output captured as evidence |
| run | apply | recall → approval gate (protected env) → execute → (verify) |
| verify | read | process → port → dependencies → health endpoints → smoke → critical logs → READY/DEGRADED/FAILED + evidence |
| health | read | per-service probes → dependencies → resources → warnings → structured report |
| diagnose | read (repair needs plan/apply) | symptom → recall (+candidates) → evidence collection → bundle + hypothesis workspace → (agent reasons; CLI stays deterministic) → lesson candidate handoff |

`recall`, `learn`/`experience`, `runs list/report/show/prune` (run-history
queries + plan-first cleanup), and `skill-check` (installed-skill drift
advisory) are supporting commands, not workflows.

**Diagnose division of labor** (Agent decides, tools execute): the CLI
deterministically collects the evidence bundle and recalled experiences and
emits `diagnose/bundle.yaml` + `report.md`; hypothesis formation and repair
planning are the agent's job reading that bundle; repairs execute through
manifest commands or a repair plan under APPLY. The CLI must never "see error
→ auto-fix".

## 8. Safety & experience summaries

- Modes READ/PLAN/APPLY, protected-env approval gates, READ-mode command
  classification, redaction: [docs/security-model.md](security-model.md).
- Experience schema, candidate→verified→deprecated lifecycle with human review
  gate, rule-based recall scoring, experience→preflight injection:
  [docs/experience-loop.md](experience-loop.md).

## 9. Host decoupling

Core + CLI know nothing about Claude Code. The skill depends only on:
(1) the `compoundops` binary on PATH, (2) file conventions under `.ops/`,
(3) generic agent capabilities (run commands, read files, ask the human).
No host-specific tool names in skill prose; stable `--json` + exit codes are
the agent contract. The same package serves Claude Code, Codex and Cursor — all
three read the open Agent Skills format; `skill-install` places it per host.

## 10. Scope

**In:** the eight workflows; Local, SSH and Fake executors with per-host-role
routing; the manifest with validation, detection and templates; run records
with redaction and run-history queries (`runs list / report / show / prune /
audit`); the experience store with recall, learn, lifecycle and an org library;
preflight injection; the approval chain and the central safety baseline; the
`feedback` command; `skill-install` and `skill-check`; the image-search example
project and demos A/B/C; a hermetic test suite.

**Out (hard line):** web UI, microservices, DB/vector store, GraphRAG/knowledge
graph, multi-agent orchestration, Kubernetes operator, CMDB, monitoring
platform, custom SSH/config management, cross-agent converters.

## 11. High-risk points & mitigations

| # | Risk | Mitigation |
|---|---|---|
| 1 | Rule-based recall misses phrasing variance (false negatives) | corpus-first vocabulary (reuse existing symptom/component spellings — ce-plugin lesson); substring+token matching; recall ranking tests with realistic queries; `--include-candidates` for diagnose |
| 2 | `--approve` is physically passable by the agent | deploy defaults to plan; a protected APPLY additionally consumes a human-recorded approval bound to the plan digest (`compoundops approve`, TTY-gated); the skill forbids running it; every gate passage lands in commands.log. Structural limit documented honestly |
| 3 | Preflight check portability (macOS dev vs Linux targets) | checks are plain `sh` commands from experiences; example targets Linux; local demo uses portable constructs; inspect records OS facts |
| 4 | Redaction is best-effort | pattern allowlist + manifest `secrets:` + runs git-ignored + documented residual risk |
| 5 | One-host-per-env simplification vs real multi-node deployment | RESOLVED v0.8.0: service-scoped work (health probes, verify/diagnose logs, deploy failure collection) routes through per-role executors; env-scoped actions stay on the primary target. Follow-ups: per-service action schema, parallel probes, cross-host disk |
| 6 | SSH executor untestable in CI | SSHExecutor kept thin (wraps `ssh` argv); all workflow tests run on FakeExecutor + LocalExecutor |
| 7 | Experience store rot (dupes, stale entries) | update-don't-duplicate on learn (overlap check refuses dupes without `--force`); `experience deprecate`; human review gate |
| 8 | Diagnose starved of logs/configs | manifest declares `logs.paths`; collector degrades gracefully and records what was unavailable |
| 9 | Scope creep — the actual biggest risk | §10 hard line; every proposal is judged against the loop — does it make the next similar task safer or faster? |

## 12. History

V0.1 (2026-09) proved the loop on the simulated image-search example — the
report is [docs/demo-report.md](demo-report.md). Releases since then hardened
it for real projects: failure evidence and rollback, custom tasks, platform
targets, run-history queries and the skill drift check, SSH hardening, multi-host
executor routing, the approval chain, the org experience library, the central
safety baseline, the audit export, and vertical templates (iBMC provisioning,
MySQL/PostgreSQL, AI services). The project was open-sourced in 2026-11 from a
fresh, sanitized history.

## Windows targets

| Operator | Target | Shell and paths |
| --- | --- | --- |
| Windows | Linux SSH | Default POSIX shell and remote POSIX paths |
| Windows | Local | Windows PowerShell 5.1 and local project root |
| macOS or Linux | Windows SSH | Explicit PowerShell session and Windows paths |

A local environment follows the operator OS. On SSH the optional
`platform` is `posix` by default. Each host role can override its
environment with `windows` or `posix`. Declare the target explicitly even
when connecting from Windows. Facts, disks and dependencies run on the
primary target. Service checks and log tails use the service's host role.

```yaml
environments:
  test:
    type: ssh
    host: linux-primary
    hosts:
      win:
        host: windows-app
        platform: windows
        workdir: 'C:\Project Files\app'
services:
  events:
    host: win
    health:
      type: command
      command: "if ((Get-Service -Name EventLog).Status -ne 'Running') { exit 1 }"
    logs:
      paths: ['logs\app.log']
```

Use a key with the system OpenSSH client. Windows operators omit ControlMaster
and reject `password_env` before connecting. Windows targets require
`powershell.exe` on PATH. SSH uses the default login shell to start it, so
the target can keep cmd.exe as its default. No target-side CLI is needed.
The Python runtime fact is optional. Process checks match a .NET regular
expression against visible command lines, port checks connect to loopback,
and file probes read the last 50 lines as UTF-8. Windows disk percentages
refer to the local drive containing the specified path. Missing disk data
or an unreadable log produces a warning in health or verify respectively.

Choose commands for the target OS. Use PowerShell scripts in place of
Bash wrappers for Windows projects. Existing experience preflights run
verbatim on the primary target. Provide compatible checks before deploying.
The PowerShell runner consumes stdin for its request, so interactive commands
and commands that require piped input are unsupported.
