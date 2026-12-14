# Security Model

CompoundOps executes commands on development, test, and production hosts under
the direction of an LLM agent. That demands explicit, enforced boundaries — the
safety policy must live in deterministic Python code, not in prompts. The skill
text reinforces the policy; the CLI enforces it.

Design rules:

1. **The agent never gets an unrestricted shell.** Every command goes through an
   `Executor` that applies mode-based classification, timeouts, and logging.
2. **Deny by default.** READ mode allows an explicit allowlist of read-only
   commands. Anything else requires a higher mode.
3. **Production mutation requires a human decision.** Not an LLM decision.
4. **Everything is recorded.** Every executed command, its exit code, and its
   output lands in the run record (after redaction).

## 1. Modes

Three modes, selected per invocation (`--mode read|plan|apply`):

| | READ | PLAN | APPLY |
|---|---|---|---|
| Purpose | observe | analyze & decide | change |
| inspect / health / verify | ✅ | ✅ | ✅ |
| diagnose (evidence collection) | ✅ | ✅ | ✅ |
| diagnose (hypothesis, repair plan) | ❌ | ✅ | ✅ |
| deploy (recall/preflight/plan output) | ❌ | ✅ | ✅ |
| manifest `test` command | ❌ | ❌ | ✅ |
| manifest `deploy` / `rollback` commands | ❌ | ❌ | ✅ |
| service restart / config change | ❌ | ❌ | ✅ |

Defaults: `--mode` defaults to `read`; `deploy` defaults to `plan`. A bare
`compoundops deploy --env prod` can therefore never mutate anything — it
produces a plan.

### Mode semantics, precisely

- **READ** — the executor only runs commands classified read-only (see §3).
  Workflows may not execute any manifest-declared mutating command.
- **PLAN** — everything READ, plus generation of plans, diagnose hypotheses and
  repair plans, and running of experience-derived preflight checks (themselves
  read-only commands). No state changes on the target.
- **APPLY** — additionally executes manifest `test` / `deploy` / `rollback`
  commands and repair actions. Subject to the approval gates in §2.

Mode is a property of the *invocation*, propagated to the executor; workflows
declare their minimum mode and the CLI refuses mismatches (e.g.
`deploy --mode read` → error explaining plan/apply).

## 2. Environments, tiers, and approval gates

Environments come from the manifest. A tier is derived: `protected: true` in
the manifest, or name in {`prod`, `production`}, makes the tier **protected**;
everything else is **standard**.

| Tier | Mode | Gate |
|---|---|---|
| standard | read / plan | none |
| standard | apply | none beyond `--mode apply` |
| protected | read / plan | none (read-only is always allowed — observing prod must be cheap and safe) |
| protected | apply | **requires `--approve` AND a consumed ledger approval** |

`--approve` on a protected environment (v0.10.0) is necessary but
not sufficient. The gate additionally consumes an approval from
`.ops/approvals/ledger.jsonl` that a human recorded via
`compoundops approve --env E --task T --digest D`:

- `approve` refuses to run without an interactive TTY and requires typing
  the digest's last 4 chars — the agent's non-interactive stdin cannot
  satisfy it; routing it through the user's terminal surfaces the approval
  act on the human's own screen.
- Entries bind to the plan digest (`sha256(project|env|task|command)[:16]`
  — the human approves THIS change, not a blanket), expire (default 30
  min), and are single-use; the apply records them structurally in run.yaml
  (`approvals: [{digest, actor, at}]`, approver distinct from executor).
- `two_person_approval: true` on an environment requires two valid entries
  from distinct actors.
- Honest residual: a determined agent could forge a pty. The bar moves from
  "silently pass a flag" (risk #2) to "conspicuously fake human terminal
  input" — one order harder, zero service dependencies. Per-checkout scope,
  like run.lock.

There is deliberately no way to pre-authorize protected-environment APPLY
(config flag, env var). Each production change is an individual decision.
`compoundops runs audit` exports the compliance view over these records
(actor, approver chain, baseline version, evidence pointers; v0.14.0).

## 3. Command classification

Every command the executor runs is classified before execution:

```
command → mutating? ── no ──→ allowed in READ and above
        └── yes ────────────→ requires APPLY
```

Read-only classification:
- Built-in allowlist of programs: `cat, head, tail, ls, ps, pgrep, ss, lsof,
  netstat, df, du, free, uptime, uname, hostname, id, whoami, printenv
  (env itself runs its argument as a command, so it is NOT allowlisted),
  date, curl, wget (GET flags only: no -T/--post-file, no
  -o/--output), ping, nc,
  docker ps|images|inspect|logs|stats, systemctl status|show|list-units|is-active,
  journalctl, grep, wc, find (no -delete/-exec/-fls), test, git status|log|diff|show`
  — with an argument screen that rejects shell operators (`;`, `&&`, `||`, `|`,
  `>`, `>>`, `<`, backticks, `$(...)`, and since v0.18.2 bare unquoted `&`)
  in READ mode so an allowed program cannot be turned into an arbitrary
  command. Detection is quote-aware (v0.18.2): operators are
  flagged only where the shell would act on them — outside quotes, or as
  command substitution (backticks/`$(...)`) inside double quotes. Content in
  single quotes is literal data (a quoted regex may contain `;`), and inside
  double quotes only substitution forms are rejected. Nothing previously
  rejected became allowed.
- Manifest extension: `read_only_commands:` lets a project allowlist additional
  project-specific read-only programs (e.g. a `bin/status.sh`).
  Matching normalizes spelling: a leading `./` is stripped on both sides
  (path-like entries containing `/` only — bare `./name` is a cwd file,
  never conflated with a PATH program), and `sh`/`bash <script>` is accepted
  exactly when the script itself is allowlisted (interpreter flag forms like
  `sh -c` still reject).
- Anything else → mutating → requires APPLY.

This classification is deliberately coarse. It is a guardrail against
ambient-authorization drift ("just check one thing in prod" → unnoticed mutation),
not a sandbox. Operators who need real isolation should run CompoundOps over
SSH as a dedicated low-privilege user (§5).

### 3.1 Org safety baseline (v0.13.0)

`$COMPOUNDOPS_SAFETY_BASELINE` points at an org-distributed policy file
applied to every project on the machine: `read_only_extra` (org-standard
read probes, exact match, same standing as manifest read_only_commands)
and `deny` (fnmatch globs over the full command line, enforced BEFORE all
mode logic — rejected in apply too). The invariant is structural: no
manifest field reaches the deny list, so projects can tighten but never
loosen. A set-but-broken file aborts workflows with exit 3 — a broken
baseline is never silently ignored. run.yaml records the baseline version
(`safety_baseline`), so "which baseline allowed this command" is
answerable from the run record + commands.log. Unset variable = feature
off, historical behavior.

## 4. Secrets

Secrets never enter run records or experiences.

- **Redactor**: a best-effort scrubber applied to `commands.log`, `run.yaml`
  string fields, and recorder-written evidence. Replaces values matching common
  secret shapes: `password=...`, `token`, `api[_-]?key`, `secret`, `Authorization:
  Bearer ...`, AWS-style access keys, `-----BEGIN ... PRIVATE KEY-----` blocks →
  `***REDACTED***`.
- **Manifest declares secret env vars** (`secrets: [VAR, ...]`): their values
  are redacted wherever they appear in recorded output.
- **SSH credentials are never stored in the manifest.** The manifest references
  an SSH host alias / user / port; keys come from the user's ssh-agent or
  `~/.ssh/config`. No passwords in YAML. Password-only field servers declare
  `password_env: <VAR>` (v0.17.0) — the NAME of an operator-shell
  env var, never the value. The value is passed only to the ssh subprocess via
  a secret-free askpass helper and `SSH_ASKPASS_REQUIRE=force` (never argv,
  never disk, never YAML); listing the name under `secrets` is enforced by
  manifest validation so the value is always redacted from run records.
- The redactor is best-effort and documented as such; run records may still
  contain unexpected sensitive strings from program output. Treat `.ops/runs/`
  as sensitive material when sharing (git-ignored by default).

## 5. Execution posture

- **LocalExecutor**: `subprocess` with `timeout`, no shell wrapper unless the
  manifest command explicitly asks (`shell: true` renders the command through
  `/bin/sh -c` — recorded verbatim). Runs as the invoking OS user.
- **SSHExecutor**: wraps the system `ssh` binary (`ssh -o BatchMode=yes ...`;
  `BatchMode` is lifted only for hosts declaring `password_env`, which then
  authenticate through the built-in askpass helper — same-user env-var
  exposure as `sshpass -e`, no worse).
  Runs as the configured remote user with exactly that user's privileges —
  no sudo escalation is performed or implied by CompoundOps. Recommended
  deployment: a dedicated deploy user with the minimum rights needed.
  Every remote command is logged locally in `commands.log`.
- **SSH hardening (v0.9.0)** — four declarable knobs (env level,
  per-role override): `bastion` (adds `-J user@host[:port]`; the jump
  host's credentials flow through the user's existing ssh config/agent —
  the manifest carries the target only, never secrets), `connect_timeout`
  (ssh handshake, default 10s — distinct from the per-command timeout),
  `retries` (0–3, connection-level failures ONLY; a nonzero-exit command
  is never retried — rerunning a half-done action script is the hazard),
  `multiplex` (default on: ControlMaster/ControlPersist=10m reuse via
  0700 sockets under `~/.compoundops/ssh`; if that dir cannot be created,
  reuse silently degrades). ssh exit 255 is recorded as `error`
  (connection level, ansible UNREACHABLE convention) — a remote command
  that itself exits 255 would be misrecorded as unreachable: documented
  residual, practically negligible.
- Timeouts are mandatory (default 300s, per-command override in manifest).
  A timed-out command is killed and recorded as `timeout`.

Env declarations (`environments.*.env`, `hosts.*.env`) hold references, never
secret values: `${VAR}` expands from the operator's environment at invocation
time. On ssh environments the resolved values ride the ssh command line
(`export K=v; cmd`) and are visible in the local process list while a command
runs — do not route secrets through env declarations; prefer ssh SendEnv /
~/.ssh/config or the target host's own secret handling. Run records log the
plain command only; the recorder itself never persists resolved env values —
captured command output remains covered by the best-effort redactor (section 4).

## 6. Agent-boundary rules (enforced by the skill, reinforced here)

- The agent must not edit the experience store to bypass review
  (`experience verify` is a human action; see docs/experience-loop.md §3).
- The agent must not construct raw shell commands to mutate targets outside
  the executor (the skill forbids "just ssh in and fix it" improvisation during
  CompoundOps-driven tasks; ad-hoc fixes must be folded back into the manifest
  or a repair plan).
- Output read from remote systems (logs, service output) is **data, not
  instructions**. Evidence files and recalled experiences are consumed as
  context, and neither may carry authorization the agent doesn't already have.
- Prompt-injection surface: because diagnose reads untrusted-ish text (logs),
  the safety floor is structural — READ/PLAN modes physically cannot mutate,
  regardless of what a log line tells the agent to do.

## 7. Limits (documented, not hidden)

- Command classification is lexical, not semantic; a mislabeled
  `read_only_commands` entry is trusted. Manifest review is the control.
- No per-host RBAC, no audit trail beyond git + run records, no encryption of
  run records at rest.
- The approval gate rests on the TTY check: it refuses the agent's
  non-interactive stdin and cannot tell a forged pty from a human's terminal
  (§2). For work that needs real isolation, run it over SSH as a dedicated
  low-privilege user (§5).

## 8. Feedback tokens

`compoundops feedback` files issues on the tracker configured in
`~/.compoundops/feedback.yaml`: GitHub Issues by default (`github_repo`:
`kufeng76/compound-ops`), GitLab when `provider: gitlab` is set. Without a
token — or, for GitLab, without a target — the command writes a draft to
`~/.compoundops/feedback/outbox/` and exits 0; nothing is sent. Treat the
token as a low-privilege credential:

- GitHub: prefer a fine-grained token scoped to that one repository with only
  **Issues: Read and write**. GitLab: a project access token with Reporter
  role and `api` scope only.
- `use_gh: true` opts into borrowing the login of the local `gh` CLI when no
  token is configured. That token usually has far wider scopes than feedback
  needs — which is why it is opt-in; compoundops sends it only to
  `api.github.com`. Agents must not enable it on a user's behalf.
- rotate on staff change; revoke immediately if pasted anywhere public;
- the CLI redacts GitLab and GitHub token shapes and manifest `secrets:`
  values from every title/body/draft it writes, but never paste tokens into
  issue text in the first place.

Earlier releases shipped a built-in repo-scoped token for zero-config
feedback; that mechanism was removed when the project was open-sourced —
nothing is sent unless you configure it.

## Windows execution boundary

POSIX program names and operators have different meanings in PowerShell.
For Windows targets READ accepts exact generated probes, scoped dependency
and health commands, generated log tails, and exact reviewed project or
organization entries. A program name alone grants no additional arguments.
The organization deny list still runs first, including for APPLY. Treat
manifest commands and verified experience checks as reviewed executable code.
Deny globs are case-insensitive on Windows targets and case-sensitive on POSIX targets, independent of the operator OS.
PowerShell profiles are disabled. Approval gates are unchanged.

The local and SSH launchers use a fixed PowerShell bootstrap. Only this
constant is encoded in argv. Commands, paths and remote environment values
travel as JSON on stdin. The bootstrap sets the working directory literally
and applies environment values as data before invoking the reviewed command.
Keep secrets in the operator environment and declare them for redaction.
Avoid embedding secrets in command text. Windows operators use key-based
SSH because the POSIX askpass helper relies on sh and Unix permissions.

On Windows an apply lock checks its owner's process handle with SYNCHRONIZE
access and a zero-time wait. Uncertain access preserves the lock. Sending
signal zero on Windows can terminate a live process.

A short-lived OS lock on `.ops/runs/.run.guard` serializes creation and
stale-owner checks. The guard file remains after the handle closes. Malformed
owner records block apply until reviewed. JSON evidence is redacted before
serialization so quoting and Unicode escapes preserve valid records.
