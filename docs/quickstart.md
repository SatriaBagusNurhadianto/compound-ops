# CompoundOps in ten minutes

Goal: **install → first health check → generate a manifest for your own
project**. Everything below runs against the example project's simulated
environment: local files only, read-only where it matters, safe to repeat.

| Step | Time |
|---|---|
| 1 Install the CLI + skill | ~2 min |
| 2 Health-check the example project | ~5 min |
| 3 Generate a manifest for *your* project | ~3 min |

## 0. Prerequisites

- Python ≥ 3.10 (`python3 --version`)
- Claude Code installed (desktop or CLI); Codex and Cursor work too — the
  skill follows the open Agent Skills format
- Network access to PyPI and GitHub

## 1. Install (~2 min)

**Install the CLI** from PyPI:

```bash
pip install cumulops
```

Verify (when running from a source checkout instead, point `COMPOUNDOPS` at
that checkout's interpreter; a pip-installed user keeps the default):

```bash
COMPOUNDOPS="${COMPOUNDOPS:-compoundops}"
$COMPOUNDOPS --help
```

**Install the skill** so your agent can drive the CLI in natural language —
one package serves Claude Code, Codex and Cursor:

```bash
# both user-level locations at once (~/.claude/skills + ~/.agents/skills)
compoundops skill-install --host all
```

The recommended way to roll it out to a team is **through the project repo**:
run this once in the project root and commit — whoever clones gets the skill,
whatever tool they use:

```bash
# run inside your project; commit the .agents/skills and .claude/skills dirs
compoundops skill-install --project
```

**Claude Code only: install it as a plugin instead.** The same skill is
published as a plugin from this repository, so Claude Code can keep it up to
date:

```text
/plugin marketplace add kufeng76/compound-ops
/plugin install compound-ops@compound-ops
```

Either route works. `skill-install` also serves Codex and Cursor; the plugin
route is Claude Code-specific.

Then say to your agent:

> Use $compound-ops to check this project's dev environment

### Upgrading

A release only ever adds a new tag. Upgrade the CLI first, then reinstall the
skill:

```bash
pip install --upgrade cumulops
```

```bash
compoundops --version && compoundops skill-install --host all
```

Project-level skill copies (the ones `--project` committed) are refreshed by
the project's maintainer, who re-runs `compoundops skill-install --project`
and commits.

Finally confirm both sides agree (`overall: ok`; the command itself always
exits 0 — drift is a hint, not an error):

```bash
$COMPOUNDOPS skill-check
```

If you installed the skill as a Claude Code plugin, Claude Code manages its
updates instead of `skill-install`: bring it to the new version with
`claude plugin update compound-ops@compound-ops`. `skill-check` inspects that
copy as well (marked `[claude code plugin]`) and, when it drifts, prints the
`claude plugin` command that fixes it — `skill-install` would only add a
duplicate copy.

## 2. Health-check the example project (~5 min)

The example is a simulated "search-by-image" stack (api / vector-search /
nginx + mysql-redis-kafka). All state lives in local files, so it is safe to
run as often as you like. Get a copy of the repo:

```bash
git clone https://github.com/kufeng76/compound-ops.git compound-ops && cd compound-ops
```

```bash
cd examples/image-search
```

"Power on" the simulated machine (middleware reachable + CANN runtime
installed):

```bash
sh scripts/provision.sh
```

Inspect the environment — what runs on this "machine" and whether the
dependencies are healthy:

```bash
$COMPOUNDOPS inspect --env test
```

Health-check the services — each one is probed and reported as
READY / DEGRADED / FAILED with evidence:

```bash
$COMPOUNDOPS health --env test
```

Every command leaves a run record under `.ops/runs/<run-id>/` (status, command
log, evidence); `summary.md` is the human-readable digest.

Browse that history — `runs list` shows runs, `runs report` summarizes the
last week (success rate, deploy timeline, failure causes, experience recalls),
`runs show <run-id>` opens one run:

```bash
$COMPOUNDOPS runs list
```

```bash
$COMPOUNDOPS runs report
```

```bash
# skip-in-doc-test: use a run id from your own `runs list` output
$COMPOUNDOPS runs show run-20261015-091525-a360
```

Run directories accumulate. Cleanup is plan-first: `runs prune --keep 100`
only lists what it would delete; add `--yes` to actually do it (running runs
are never touched):

```bash
$COMPOUNDOPS runs prune --keep 100
```

Preview a rollback — the default plan mode only shows the command it would
run:

```bash
$COMPOUNDOPS rollback --env test
```

Custom tasks — project-specific jobs such as building an index — are declared
in the manifest and run through `run`, with the same gates and run records:

```bash
# skip-in-doc-test: custom tasks depend on the project's manifest
# once the project declares `tasks: build-index` in .ops/project-ops.yaml:
$COMPOUNDOPS run build-index --env test --mode apply
```

## 3. Generate a manifest for *your* project (~3 min)

The manifest (`.ops/project-ops.yaml`) is the only way CompoundOps knows a
project. The easiest path is to tell Claude Code:

> Help me onboard this project with compoundops

The skill detects the project kind, asks about environments / services /
health checks / existing scripts, then validates until it passes. The manual
equivalent:

```bash
cd ../..
mkdir my-app && cd my-app
cp -r ../examples/image-search/scripts .   # stand-in for your project's own scripts/
```

```bash
$COMPOUNDOPS init --detect
```

`--detect` recommends a template from what it finds (docker-compose.yml,
scripts/, …); you can also choose one explicitly with
`--template compose|scripts|web-service|platform-cli|ibmc|mysql|postgres|ai-service|empty`.
Edit `.ops/project-ops.yaml` with your real environments, services and
scripts, then validate:

```bash
$COMPOUNDOPS validate
```

Once it passes, do a read-only smoke test (on the real project):

```bash
# skip-in-doc-test: needs the real project's environment
$COMPOUNDOPS inspect --env dev
```

The onboarding rule: **reuse the test / deploy / rollback scripts the project
already has; never invent new automation.**

## Bonus: watch a repeat incident get blocked

Demo C is the whole idea in one script — once an incident has been captured
as an experience, the next similar deploy is blocked *before* anything runs:

```bash
cd ../examples/image-search && sh demos/run-demo-c.sh
```

It needs only a POSIX shell, `python3` and compoundops itself. When
`compoundops` is not on your PATH (pip `--user` and venv installs often are
not), the script falls back to `python3 -m compoundops`.

## Deploying to a PaaS or an in-house ops platform?

When the deploy target is not an SSH host but a PaaS or a proprietary ops
platform, start from `--template platform-cli`: besides the manifest it
scaffolds four executable `scripts/paas-*.sh` wrapper skeletons (adjust the
API base URL, auth and app name). The step-by-step guide (six-question survey,
field mapping) is in Chinese for now:
[docs/platform-integration-zh.md](platform-integration-zh.md).

## Provisioning OS installs over iBMC (Huawei BMC / Redfish)?

Use `--template ibmc`: it scaffolds two executable wrappers
(`scripts/ibmc-status.sh`, read-only status, and `scripts/ibmc-install-os.sh`,
the install trigger), with lab / prod environments where prod goes through the
approval chain. Guide: [docs/ibmc-provision-zh.md](ibmc-provision-zh.md).

## Operating MySQL / PostgreSQL instances?

For status checks and backups on MySQL or PostgreSQL, start from
`--template mysql` / `--template postgres`: each scaffolds two executable
wrappers (`*-status.sh` + `*-backup.sh`), again with lab / prod environments.
Guide: [docs/db-ops-zh.md](db-ops-zh.md).

## Operating AI / model-serving stacks?

For a model web front end (containers) plus remote inference / extraction
services and a vector store, start from `--template ai-service`: curl command
health checks, a `docker logs` log channel, `docker inspect` version capture,
container / accelerator (GPU/NPU) diagnose facts, long-running build tasks
(`verify: health`) and data-disk growth rules.

## Next

- **Reference manual** (every command, exit codes, manifest fields, FAQ) —
  [docs/manual-zh.md](manual-zh.md) (Chinese)
- **Architecture** — [docs/architecture.md](architecture.md)
- **Security model** (READ / PLAN / APPLY, production approval gates,
  redaction) — [docs/security-model.md](security-model.md)
- **Operational memory** (the experience loop) —
  [docs/experience-loop.md](experience-loop.md)
- **中文文档**：[十分钟上手](quickstart-zh.md) · [使用与操作手册](manual-zh.md) ·
  [团队推广 checklist](adoption-checklist-zh.md) · [标杆案例模板](benchmark-case-template-zh.md)

## Windows PowerShell

With the CLI installed, open an empty directory in Windows PowerShell 5.1
and run the following local check. The image-search demo above uses Bash.

```powershell
compoundops init --template empty
compoundops validate
compoundops inspect --env dev --json
```

Check OS, disk and memory in the output. The default template also probes
sample services that may be absent. An inspect exit of 0 means collection
finished. If all three system facts are unavailable, inspect exits 1.
For Linux over SSH keep the default POSIX target, use OpenSSH keys
and specify Linux paths. For a Windows SSH target set `platform: windows`
on the environment or host role. See [target selection](architecture.md#windows-targets).
