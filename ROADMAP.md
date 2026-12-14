# Roadmap

CompoundOps is maintained by one person, so this file is short on dates and
long on direction. The backlog is reordered by feedback: issues labeled
[`roadmap`](https://github.com/kufeng76/compound-ops/labels/roadmap) are ranked
by 👍 reactions.

## How to influence it

- **Vote:** add a 👍 to the roadmap issue you care about most.
- **Propose:** open a feature request. A sketch of your manifest and a few
  words on what hurts today help more than a feature name.
- **Bring data:** a [benchmark case](docs/benchmark-case-template-zh.md) from
  your own project is the most persuasive input there is.
- **Start small:** issues labeled
  [`good first issue`](https://github.com/kufeng76/compound-ops/labels/good%20first%20issue)
  are scoped to one file or one function.

## Now — 0.21.x: keep the open-source baseline trustworthy

- [Windows support](docs/architecture.md#windows-targets) shipped in 0.21.0.
  Report issues with Windows operators, SSH targets and local PowerShell projects.
- Fix what the first external reports turn up; bugs before features.
- English write-ups of the benchmark case pages (they are Chinese only today).
- More manifest templates, extracted from real projects rather than imagined.

## Next — longer items, ordered by your votes

- **Kubernetes-shaped deploys.** A manifest template for projects that deploy
  through their own `kubectl` or `helm` scripts. Not an operator: the scripts
  stay yours, CompoundOps wraps them.
- **Secret backends.** Resolve secrets from a vault or a platform secret store
  instead of operator-side environment variables only.

## Later

- An MCP interface, so agents that speak MCP can drive the same workflows.
- Per-service actions across hosts. Service-scoped work (health probes,
  diagnose logs) already routes to the host of each service; environment-wide
  actions such as `deploy` still run on the environment's primary target.

## Not planned

Web UI, database, vector store, Kubernetes operator, CMDB, monitoring
platform. CompoundOps wraps the automation a project already has.
