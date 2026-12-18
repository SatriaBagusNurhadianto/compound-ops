# image-search — the CompoundOps demo project

A **simulated** image-search system with the same shape as the real one
(api / vector-search on Ascend / nginx frontend / mysql-redis-kafka), so the
full CompoundOps loop can be demonstrated safely on any machine. Services are
state files under `state/`; "CANN runtime environment" is the file
`state/cann-env`. Nothing about this project is hardcoded in compoundops —
[.ops/project-ops.yaml](.ops/project-ops.yaml) is the entire contract.

## Run the demos

From `examples/image-search` (the demo scripts change to their own directory
and do not accept `--project-dir`, so run them from here or with absolute paths):

```bash
# 1. prepare the repository virtual environment (from the repo root)
cd <repo>
uv sync                     # creates .venv and installs the project

# 2. export the launcher and PYTHONPATH so the demo scripts' child shells inherit them
cd examples/image-search
export PYTHONPATH=../../src
export COMPOUNDOPS="../../.venv/bin/python -m compoundops"

sh demos/run-demo-a.sh   # deploy: test -> plan -> apply -> health -> verify + prod gate
sh demos/run-demo-b.sh   # diagnose: fabricated fault -> evidence report
sh demos/run-demo-c.sh   # experience reuse: incident -> lesson -> next deploy blocked
sh demos/run-all.sh      # all three
```

`COMPOUNDOPS` wins over a `compoundops` on `PATH` and over
`python3 -m compoundops`. If the virtualenv is elsewhere, point it at that
environment's `python` instead of `.venv/bin/python`.

Running any demo script manually deletes and recreates the simulated
environment. Save anything you need from `state/`, `logs/`, `.ops/runs/`
and `.ops/knowledge/` before running it. The pytest demos use temporary
copies and leave these directories untouched in your checkout.

## Demo C — the point of CompoundOps

1. fresh node has no CANN runtime env → `deploy` fails at vector-search
2. `diagnose` collects evidence (health FAIL + `libascendcl.so not found` log tail)
3. operator fixes the env, redeploys, verifies
4. `learn` captures the lesson → candidate EXP-0001; a human reviews it,
   adds a machine-runnable preflight check, and verifies it
5. CANN breaks again → the next `deploy` is **blocked before execution** by
   EXP-0001's preflight check (exit 2) until the environment is fixed

One incident made the next similar operation mechanically safer.

## Mapping to the real image-search project

This simulation proves the loop locally. Against the real system, the same
steps run unchanged — only the manifest changes:

```yaml
environments:
  test: {type: ssh, host: test-web, user: deploy, workdir: /srv/image-search,
         hosts: {compute: {host: test-npu-01, user: deploy}}}
services:
  vector-search:
    host: compute            # runs on the Ascend node
    health: {type: process, pattern: vector_search}
```

plus the project's **existing** test/deploy/rollback scripts and real health
commands (`mysqladmin ping`, `redis-cli ping`, HTTP endpoints). CompoundOps
prefers existing project automation over inventing new automation.

## Regenerating the demo GIF

The animated image at the top of the repository README is this demo, recorded
and re-timed by `demos/media/record_demo.py`. Nothing is acted: the text is
the demo's real output, with the project path shortened to `~/image-search`
and long lines wrapped at word boundaries.

When the demo changes, record it again and render with
[agg](https://docs.asciinema.org/manual/agg/) and ffmpeg (the script uses the
Menlo font, preinstalled on macOS):

```bash
python3 demos/media/record_demo.py --out /tmp/demo-c.cast --rows 17
python3 demos/media/record_demo.py --out /tmp/demo-c-video.cast --profile video
sh demos/media/render.sh /tmp/demo-c.cast /tmp/demo-c-video.cast /tmp/demo-media
```

Then copy the GIF from the output directory over the one the README shows
(it lives under docs/assets in the repository). It comes out about 800 px
wide, which GitHub shows at its natural size; keep its playback under 60
seconds and its size below 4.5 MB: the Claude plugin directory stops
validating files of 5 MiB or more, and the repository root is the plugin
folder. The MP4 is for posts, not for the repository.
