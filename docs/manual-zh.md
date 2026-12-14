# CompoundOps 使用与操作手册

> **版本声明**：本手册对应 CompoundOps **v0.21.0**。本手册命令与行为以仓库源码为准，用 `compoundops --version` 核对本地版本。

**贡献者约定**

1. 预期输出不进 bash 块：命令的预期输出写在 bash 代码块之外的正文里，不放进代码块本身。
2. 破坏性示例必须带 `# skip-in-doc-test` 标记；全文示例按文档顺序构成一个连续会话——每个 bash 块都会按出现顺序拼进同一个脚本执行，因此后一个块必须在前序块的 cwd 与状态下可运行。

**目录**

- [1. 总览与约定](#1-总览与约定)
- [2. 安装与升级](#2-安装与升级)
- [3. 工作流 runbook：inspect / test / deploy / rollback / verify / health / diagnose](#3-工作流-runbookinspect--test--deploy--rollback--verify--health--diagnose)
- [4. 自定义任务与运行历史（run / runs）](#4-自定义任务与运行历史run--runs)
- [5. 经验库：召回与人工审核（recall / learn / experience）](#5-经验库召回与人工审核recall--learn--experience)
- [6. manifest 字段参考（.ops/project-ops.yaml）](#6-manifest-字段参考opsproject-opsyaml)
- [7. 辅助命令（init / validate / skill-install / skill-check / feedback）](#7-辅助命令init--validate--skill-install--skill-check--feedback)
- [8. 排错 FAQ](#8-排错-faq)

## 1. 总览与约定

### 手册用法

本手册对应 CompoundOps **v0.21.0**。命令与行为以仓库源码为准；拿不准时用 `$COMPOUNDOPS --version` 核对本地版本。

手册中的 `$COMPOUNDOPS` 是调用占位符：已把 `compoundops` 装上 PATH 的读者可直接把它替换为 `compoundops`。除非另有说明，示例命令都假设当前目录（cwd）在目标项目的根目录——本手册统一使用仓库自带的示例项目 `examples/image-search`。

### 全局参数

- `--project-dir`：目标项目根目录，默认为当前目录（cwd）。manifest、run 记录、经验库都从该目录下的 `.ops/` 读取。
- `--json`：输出机器可读的 JSON。稳定的 `--json` 输出与稳定的退出码共同构成 agent 契约——自动化集成应优先按这两者解析结果，而不是解析人类可读文本。
- `--env`：manifest 中声明的环境名，默认 `dev`。
- `--mode`：安全模式，取值 `read` / `plan` / `apply`，默认 `read`；`deploy` 和 `rollback` 默认 `plan`，因此裸的 `compoundops deploy` 不会改动物理环境。
- `--actor`：本次操作者的标识（agent id、会话或用户名），默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER`。actor 会被记录进 run 记录——`--approve` 这类敏感动作的留痕即以此为基础：谁在什么会话里批准、执行了什么，事后可查。

其中 `--env` / `--mode` / `--actor` 为各工作流子命令共有；`--project-dir` 与 `--json` 几乎所有子命令都接受。各子命令的专属参数见后续章节。

### 安全模式一览

| 模式 | 语义（一句话） | 典型命令 |
|---|---|---|
| READ | 只读观察——收集事实、生成报告，不改任何状态 | `inspect`、`verify`、`health`、`diagnose` 的证据收集 |
| PLAN | 计算并展示将要执行的动作，但不执行 | `deploy` / `rollback` 的默认模式（plan-preview） |
| APPLY | 真正执行——跑测试、改动物理环境 | `test`、`run`、`deploy --mode apply` |

各工作流的最低模式（低于最低模式时命令以退出码 `2` 拒绝执行）：

| 工作流 | 最低模式 |
|---|---|
| inspect / verify / health / diagnose | read |
| deploy / rollback | plan（执行需要 apply） |
| test / run | apply |

模式语义、READ 模式下的命令分类与脱敏等完整规则见 [security-model.md](security-model.md)。受保护环境（protected，如 prod）上执行 APPLY 必须先过审批门：agent 只能在人类明确批准该计划之后传 `--approve`，每次过门都写入 run 记录留痕，详见 [security-model.md](security-model.md) 的审批门一节。

### 退出码

| 退出码 | 常量 | 含义与典型触发 |
|---|---|---|
| `0` | EXIT_OK | 成功 |
| `1` | EXIT_FAILED | 运行失败——命令退出非 0、健康探测 FAILED、诊断发现严重问题 |
| `2` | EXIT_BLOCKED | 被安全策略拦截——模式不足（如 READ 下要求 apply）、受保护环境未过审批门 |
| `3` | EXIT_CONFIG | 配置或用法错误——manifest 校验失败、参数错误、目标不存在（如无运行记录） |

## 2. 安装与升级

本手册不复制安装命令——`pip install` / `git clone` / `skill-install` 这类命令本就不可进文档示例会话。安装（CLI 的 git tag 直装与 wheel 备用两种方式）与三端 skill 安装（用户级 `--host all` 一次装全、`--project` 随项目仓库分发）的权威步骤见 [quickstart-zh.md](quickstart-zh.md) §1。

装好后用 `$COMPOUNDOPS --version` 核对版本——本手册对应 **v0.21.0**（封面版本声明）；该命令的运行示例是第 3 章开头的示例块（第 1 章总览亦提及），此处不重复。从仓库源码（未 pip 安装）运行时，让 `$COMPOUNDOPS` 指向仓库解释器，方法见 quickstart §1 的"验证安装"。

升级一句带过：发新版只打新 tag、不改写旧 tag，升级即**换新 tag 重装**——先更 CLI、再重装 skill、最后 `skill-check` 验证两端一致；命令与顺序见 quickstart 的"升级到新版本"一节，`skill-check` 的行为见第 7 章。怀疑文档行为与本机不符时，第一步永远是 `$COMPOUNDOPS --version` 自查（第 8 章 FAQ 第 7 条）。

## 3. 工作流 runbook：inspect / test / deploy / rollback / verify / health / diagnose

```bash
cd examples/image-search
```

```bash
sh scripts/provision.sh
```

```bash
$COMPOUNDOPS --version
```

`$COMPOUNDOPS` 是调用约定的占位——测试中指向仓库源码；读者可直接把 `$COMPOUNDOPS` 换成 `compoundops`。

本章是七个工作流的 runbook：每个命令按"何时用 → 参数 → 示例 → 输出怎么读 → 产出证据"展开。所有示例都在 `examples/image-search`（模拟栈）上按文档顺序可复现，且假设示例项目已完成过一轮部署（如同 demos/run-demo-a.sh：服务已启动），vector-search 日志里并留有一条历史故障行（供 verify 的关键日志扫描命中）；全新 provision、从未部署时，health 会如实报告服务 FAILED——先跑一次 deploy 或 demos 再对照示例。破坏性示例（会执行真实脚本）带 `# skip-in-doc-test` 标记，仅作参考不自动执行。

### `compoundops inspect`

**何时用**：动手改环境之前先体检。inspect 只读收集环境事实（OS/磁盘/内存/运行时）、逐个探测 manifest 声明的依赖（`dependencies.*.check`）与服务健康（`services.*.health`），把"现在机器上是什么状态"固化成一份证据。接到陌生环境、怀疑环境漂移、或任何工作流开始前，先跑它。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（默认 `read`；inspect 只需 read） |
| `--actor` | 操作者标识（agent id、会话或用户名），写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |

```bash
$COMPOUNDOPS inspect --env test
```

预期输出（人类可读模式，os 行内容因机器而异）：

```text
inspect image-search/test
  os: Darwin ... / Linux ...
  run record: .ops/runs/run-20261016-084812-6879
```

**输出怎么读**：第一行是 `项目/环境`；`os:` 给出内核与架构（跨机器执行时先看它——脚本可移植性问题多与此有关）；带 `!` 前缀的行是坏消息，`! dependencies failing: mysql, redis` 列出 check 非零的依赖、`! services failing: vector-search` 列出探测 FAILED 的服务，没有 `!` 行即全部通过；`run record:` 指向本次运行的记录目录。JSON 模式下 `facts`（os/disk/memory/runtime）、`disk_percent`、`dependencies[]`（逐项 PASS/FAIL）、`services[]`（逐服务健康）即上述内容的结构化版本。

**产出证据**：`evidence/inspect.json`——facts、依赖检查、服务探测的完整 JSON；配合 run 记录五件套（见本章末"运行记录解剖"）。

### `compoundops health`

**何时用**：日常巡检。health 逐服务执行声明的健康探测，再查依赖与磁盘水位，聚合成一个总评。它回答"现在系统整体怎么样"，不执行任何变更。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（默认 `read`；health 只需 read） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |

```bash
$COMPOUNDOPS health --env test
```

预期输出（磁盘水位因机器而异）：

```text
health image-search/test: READY
  api: READY — exit=0 api healthy
  vector-search: READY — exit=0 vector-search healthy
  frontend: READY — exit=0 frontend healthy
  run record: .ops/runs/run-20261016-084814-fce0
```

**SKIPPED 服务（v0.19.0 起）**：多拓扑项目里，不属于当前环境的服务（`environments` 未列出该环境，或其 `host` 角色不在该环境的 `hosts:` 表里）显示为 `SKIPPED — <原因>`，不参与 overall 评定——一套 manifest 描述多套部署拓扑时，health 反映的是所选拓扑自身的健康。`diagnose --service` 指定不在范围内的服务返回配置错误（退出码 3）；`inspect` 的 services 列表同样带 SKIPPED 条目与原因；diagnose 报告末尾有「Out-of-scope services (not probed)」一节。

**输出怎么读**：总评聚合规则——任一服务 FAILED 即 `FAILED`（退出码 `1`）；否则任一依赖不可达、任一服务 DEGRADED 或出现告警则为 `DEGRADED`（退出码 `0`）；全绿才是 `READY`。每个服务一行 `名字: 状态 — 探测详情`；`!` 行是两类告警：`! dependency <名>: <详情>` 与 `! disk usage 91% on . (threshold 85%)`——后者是默认磁盘水位规则（`df -h .` 超过 85%），可用 manifest 的 `resources.disk` 按路径定向配置阈值，见第 8 章 FAQ。

**产出证据**：`evidence/health.json`——overall、逐服务 checks、依赖、`resources`（磁盘水位）与 `warnings` 的完整报告。

### `compoundops verify`

**何时用**：刚改完之后的验证。verify 与 health 的分工：verify 面向"我刚执行了一次变更，现在是否真的好了"，health 面向"日常巡检"。verify 在 health 的全部检查之上增加关键日志扫描（每个服务声明的 `logs.paths` 与 `logs.command` 通道，按 error/fatal/traceback/exception/critical 关键词匹配尾部行），日志命中会把结果降级为 DEGRADED——服务活着但日志里有错误，恰恰是"改完没改好"的常见形态。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（默认 `read`；verify 只需 read） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |

```bash
$COMPOUNDOPS verify --env test
```

预期输出：

```text
verify image-search/test: DEGRADED
  ! vector-search: errors in path logs/vector-search.log
  run record: .ops/runs/run-20261016-084814-ba01
```

**输出怎么读**：第一行给出总评（聚合规则同 health，另外日志命中时 READY/DEGRADED 降为 DEGRADED；只有 FAILED 才退出码 `1`）。示例里三个服务探测全部 READY，但关键日志扫描在 `logs/vector-search.log` 尾部命中了历史 FATAL 行——这正是 verify 的职责：把"进程在跑"与"日志在报错"分开呈现。`!` 行指明服务和命中的日志通道（`path <文件>` 或 ``command `<命令>` ``），据此决定是继续观察、翻 `evidence/verify.json` 里的 `log_findings`（每条含命中行原文），还是转入 diagnose 深挖。

**产出证据**：`evidence/verify.json`——`status`、完整 health 报告与 `log_findings`（服务、通道、命中行）。

### `compoundops test`

**何时用**：部署前跑通项目自己的测试。test 执行 manifest 声明的 `test.command`（单元/集成/冒烟由脚本自定），是 APPLY-only 工作流——低于 apply 模式直接以退出码 `2` 拒绝。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（test 需要 `apply`） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |

```bash
# skip-in-doc-test: 在模拟环境外执行真实测试脚本
$COMPOUNDOPS test --env test --mode apply
```

预期输出（通过时）：

```text
tests passed (3s)
  run record: .ops/runs/run-...
```

**apply 互斥**：同一份检出（工作副本）同时只允许一个 apply 模式的 run——test/deploy/rollback/`run <task>` 以 apply 启动时会在 `.ops/runs/run.lock` 登记持有者（pid/host/task/started_at）；若已有活跃的 apply run，本次直接以退出码 `2` blocked 结束并指明持有者。持有者进程已死（残留锁）时自动夺锁并在 stderr 提示；锁来自其他主机时保守 blocked、提示人工处理。注意这是**本地检出级**互斥：`.ops` 随仓库走，两台机器各自克隆的检出之间不共享该锁（跨机器协调靠 run 记录与审批流程，不靠此锁）。read 模式命令（inspect/health/diagnose 等）不占锁。

**输出怎么读**：通过时第一行给出耗时；失败时第一行是 `test command failed (exit=N)`，随后的 `evidence:` 行指向全量输出文件。**试点教训**：测试脚本的完整 stdout/stderr 无条件落盘为 `evidence/test-output.txt`（成功失败都写、不截断中段——超过 1 MiB 才在**文件末尾**追加 `<evidence capped>` 说明，绝不在结构中间插标记，JSON 输出始终可解析），失败排查永远先看它，而不是凭终端上滚掉的片段下结论——run 记录的 resolution 也只会把你指向这个文件。

**产出证据**：`evidence/test-output.txt`——test 命令的完整输出。

### `compoundops deploy`

**何时用**：把当前版本发布到目标环境。deploy 是完整链路：**recall**（召回本项目已验证经验）→ **inspect**（依赖可达性轻检）→ **preflight**（执行召回经验的机器可跑检查，高严重度经验检查失败会阻断 APPLY）→ **plan** → **审批门**（受保护环境 APPLY 需显式 `--approve`）→ **execute** → **verify**（部署后自动 health）→ **记录**。默认模式是 `plan`：裸的 `compoundops deploy` 只生成计划预览，不改动物理环境。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（deploy 默认 `plan`；执行需 `apply`） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |
| `--approve` | 受保护环境（如 prod）APPLY 的审批令牌——agent 只能在人类明确批准该计划后传递；每次过门写入 run 记录 |
| `--accept-risks` | 高严重度 preflight 检查失败时仍继续——显式接受已知风险，仅在确认风险不成立时使用 |

```bash
$COMPOUNDOPS deploy --env test
```

预期输出（plan 预览）：

```text
deploy plan for image-search/test:
  $ ./scripts/deploy.sh  (timeout 120s)
  rollback: ./scripts/rollback.sh
  re-run with --mode apply to execute
  run record: .ops/runs/run-20261016-084815-b84f
```

确认计划后执行（test 为普通环境，无需 `--approve`）：

```bash
# skip-in-doc-test: 在模拟环境外执行真实部署脚本
$COMPOUNDOPS deploy --env test --mode apply --approve
```

**输出怎么读**：plan 模式列出将要执行的命令（含超时）与 manifest 声明的回滚命令；召回的已验证风险以 `known risk <id> [<severity>]: <标题>` 列出，未审核的候选经验以 `? unverified candidate` 列出（候选仅展示，绝不作为 preflight 执行、不阻断）；`! preflight FAIL` / `! dependencies unreachable` 是计划里就可见的坏消息；最后一行提示加 `--mode apply` 才真正执行。APPLY 成功时控制台第一行是 `deploy <项目>/<环境>: executed, verified <总评>`（READY 或 DEGRADED——只要不是 FAILED 都算成功，退出码 `0`），随后是部署命令输出尾行；run 记录的 resolution 字段写作 `deployed and verified (<总评>)`。失败时退出码 `1`，人读输出直接列出证据路径（见下）。

**产出证据**（部署失败时的证据地图——**试点教训**：2026-10-13 试点中根因只存在于 `docker logs` 里，此后失败必须留下日志）：

- `evidence/deploy-output.txt`——部署命令的完整 stdout/stderr（`--- stderr ---` 分隔；成功失败都落盘）。
- `evidence/service-<服务名>-logs.txt`——失败时额外抓取每个服务声明的日志通道：`logs.paths` 逐文件 `tail -n 50`，`logs.command`（如 `docker logs`）原样执行。通道由 manifest 声明，CLI 不含任何 docker 专用代码。
- `commands.log`——append-only，每条实际执行的命令一行（时间 · 主机 · 退出码 · 脱敏后的命令）。
- `summary.md` 的 **Resolution**——只指向真实存在的证据（执行失败指向 `evidence/deploy-output.txt`，部署后验证失败指向 `evidence/post-deploy-health.json`）；仅当 manifest 声明了 rollback 且措辞是"如果需要回滚版本"，才附带 `compoundops rollback --env <env>` 提示——它不默认把你引向回滚，先看证据再决定。
- 成功路径另有 `evidence/version.txt`（`project.version_command` 抓到的制品版本）与 `evidence/post-deploy-health.json`（部署后 health 报告）。

### `compoundops rollback`

**何时用**：把环境回退到 manifest 声明的上一个版本（`rollback.command`）。rollback 与 deploy 同构：默认 `plan` 只预览，执行需 `--mode apply`，受保护环境 APPLY 需显式 `--approve`；输出无条件落盘为证据（失败必须留下日志，与 deploy 同一教训）。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（rollback 默认 `plan`；执行需 `apply`） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |
| `--approve` | 受保护环境（如 prod）APPLY 的审批令牌——agent 只能在人类明确批准该计划后传递 |

```bash
$COMPOUNDOPS rollback --env test
```

预期输出（plan 预览）：

```text
rollback plan for image-search/test:
  $ ./scripts/rollback.sh  (timeout 300s)
  re-run with --mode apply to execute
```

**输出怎么读**：plan 模式列出将要执行的回滚命令与超时；APPLY 成功输出 `rollback ...: executed`，失败时第一行给出 `rollback command failed (exit=N)` 并直接列出证据路径。manifest 未声明 `rollback.command` 时以退出码 `3` 报配置错误。

**产出证据**：`evidence/rollback-output.txt`——回滚命令的完整输出（成功失败都落盘）。

### `compoundops approve`

**何时用**:保护环境（protected）的 APPLY 审批链第二步（v0.10.0 起）。`--approve` 旗标只是必要条件之一;真正的授权是**人在自己的终端**为本计划摘要（record approval）——agent 的 stdin 没有交互终端,物理上无法替人完成这一步,这正是该门存在的意义。

流程:先跑 plan（如 `compoundops deploy --env prod`,默认 plan 模式）拿到 `approval digest: <16位>`;人在**自己的终端**执行 blocked 提示里给出的完整 approve 命令;按提示输入摘要**尾 4 位**确认;30 分钟内重跑 apply（带 `--mode apply --approve`）即消耗该授权（单次有效）。

| 参数 | 说明 |
|---|---|
| `--env` / `--task` / `--digest` | 与计划摘要绑定的三元组（直接复制 blocked 输出给出的整条命令） |
| `--ttl` | 授权有效分钟数（默认 30,上限 1440） |
| `--project-dir` | 目标项目根目录（默认当前目录） |

要点:台账 `.ops/approvals/ledger.jsonl` 追加式留存（谁、何时、批了哪个摘要、何时过期、是否已消耗）;apply 消费后 run.yaml 里出现结构化 `approvals` 记录;非交互 stdin 调用（如 agent 子进程）一律拒绝、退出码 `2`。环境声明 `two_person_approval: true` 后需要**两个不同账号**各批一次。授权是本地检出级的（`.ops` 随仓库走）,与 run.lock 同界。

### `compoundops diagnose`

**何时用**：出了症状、需要证据驱动定位时。diagnose 是严格分工的：CLI 只做**只读采集**——系统事实、逐服务探测与日志尾、依赖状态、最近的 deploy/test/rollback 运行、召回经验（含未审核候选）——产出 `diagnose-bundle.yaml`（机器可读全量）与 `diagnose-report.md`（给人/agent 读的叙事报告，末尾附假设工作区）。假设形成、根因推理、修复规划是 agent 或人的工作；**修复不发生在 diagnose 里**——第 1 章模式表里 diagnose 的最低模式是 read，但任何修复都必须另走 manifest 声明的命令（test/deploy/rollback/run）或在 `--mode plan` 下拟出修复计划、经审批后在 `--mode apply` 执行；报告的工作区明文要求"never mutate the target directly from diagnose"。CLI 永远不会"见错误即自动修"。

| 参数 | 说明 |
|---|---|
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（默认 `read`；采集只需 read，修复另走计划与执行） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |
| `--service` | 只采集一个 manifest 服务（缩小范围）；未知服务名以退出码 `3` 拒绝 |
| `--symptom` | 观察到的症状文本，写入 bundle 与报告，并参与经验召回匹配 |

```bash
$COMPOUNDOPS diagnose --env test --symptom "vector-search 未就绪"
```

预期输出（服务当前健康、症状可能为瞬时/历史状态时）：

```text
diagnose image-search/test: 0 failing signal(s)
  report: .ops/runs/run-.../evidence/diagnose-report.md
  run record: .ops/runs/run-...
```

**输出怎么读**：第一行给出失败信号数——FAILED 的服务、不可达的依赖、最近失败的 deploy/test/rollback 运行，每条一行 `!`；`recent:` 行提示刚失败过的运行；`recalled` 行列出命中的经验（标注 verified/candidate）。退出码按严重度编码：`0` 采集干净，`1` 存在失败信号（脚本可据此告警），`2` 被策略拦截。**报告与 bundle 的位置和读法**：两者都在 run 记录的 `evidence/` 下（人读输出末尾直接给出 `report:` 路径）。先读 `diagnose-report.md`——症状、失败信号、系统事实、逐服务探测与日志尾（每通道 50 行）、依赖、近期运行、召回经验，末尾是假设工作区，提示"只基于上述证据形成假设并逐条验证"；需要完整结构化数据（如让脚本消费）再读同目录的 `diagnose-bundle.yaml`。示例里症状给了但 0 失败信号，报告会注明"所有服务当前健康——症状可能是瞬时或历史状态"，并把注意力引向近期运行与日志尾。

**产出证据**：`evidence/diagnose-bundle.yaml` + `evidence/diagnose-report.md`。

### 运行记录解剖

每个工作流运行都会在 `.ops/runs/<run-id>/` 留下五件套（完整语义见 [architecture.md](architecture.md) §6）：

| 文件 | 是什么 |
|---|---|
| `status` | 一个机器可读的词（successful/failed/blocked/...），启动时**和**收尾时都写——中途被杀的运行也会留下痕迹 |
| `run.yaml` | 完整 RunRecord：项目、环境、任务、模式、actor、步骤列表、召回的经验、问题与 resolution，收尾时定稿 |
| `commands.log` | append-only，每条实际执行的命令一行：时间 · 主机 · 退出码 · 脱敏后的命令 |
| `summary.md` | 人类叙事：步骤、召回经验、遇到的问题、resolution、证据清单 |
| `evidence/` | 各工作流的证据文件——`inspect.json`、`health.json`、`verify.json`、`plan.json`、`test-output.txt`、`deploy-output.txt`、`service-<名>-logs.txt`、`diagnose-bundle.yaml`、`diagnose-report.md` 等 |

排查任何一次运行：先看 `status` 定结局，`summary.md` 看叙事与 resolution 指向，再进 `evidence/` 看原始证据，`commands.log` 核对到底执行过什么。查询与清理历史运行用 `compoundops runs list / report / show / prune`（见第 4 章）。

## 4. 自定义任务与运行历史（run / runs）

本章覆盖两件事：`run` 把 manifest 声明的自定义任务纳入与 deploy 完全相同的执行纪律（run 记录、证据落盘、审批门、经验召回）；`runs` 查询与清理 `.ops/runs/` 里的运行历史。`runs` 系列纯读 run 记录语料，**不需要 manifest**——损坏或写坏一半的记录以 `(unreadable)` 条目出现，不会让查询失败。run 记录本身的解剖（五件套）见第 3 章末"运行记录解剖"。

### `compoundops run`

**何时用**：build、索引重建、数据回填、迁移这类"不是 deploy/test、但同样值得留 run 记录"的作业。`run` 执行 manifest `tasks:` 段声明的命令，结构与 deploy 同构：APPLY-only（低于 apply 模式以退出码 `2` 拒绝）、受保护环境 APPLY 需显式 `--approve`、执行前先召回本项目经验（verified 与候选两级都仅展示，preflight 执行留在 deploy）、命令输出无条件落盘为证据、任务声明 `verify: health` 时成功后自动跑一次 health。

| 参数 | 说明 |
|---|---|
| `task`（位置参数） | manifest `tasks:` 里声明的任务名；未声明的名字以退出码 `3` 拒绝——这个检查发生在模式门之前，不会留下 run 记录 |
| `--env` | 从 manifest 选择环境（默认 `dev`） |
| `--mode` | 安全模式 `read` / `plan` / `apply`（run 需要 `apply`） |
| `--actor` | 操作者标识，写入 run 记录留痕；默认取 `$COMPOUNDOPS_ACTOR` 或 `$USER` |
| `--approve` | 受保护环境（如 prod）APPLY 的审批令牌——agent 只能在人类明确批准该计划后传递 |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |

任务在 manifest 里声明——`command` 必填；`timeout` 为秒数（默认 300，必须为正整数）；`verify` 可选，目前支持 `health`。任务名只能用字母、数字、点、连字符、下划线且以字母或数字开头——任务名会进入 evidence 文件名（`evidence/<task>-output.txt`），含路径字符或空格的名字会在 `validate` 阶段被拒：

```yaml
tasks:
  build-index:
    command: sh scripts/build-index.sh
    timeout: 3600
    verify: health            # 可选：成功后自动 health 验证
```

`examples/image-search` 的 manifest 未声明任务，因此本章的执行示例带 skip 标记；在你自己的项目里声明 `tasks:` 后即可复现：

```bash
# skip-in-doc-test: 需先在 manifest 声明 tasks: 并以 apply 模式执行真实脚本
$COMPOUNDOPS run build-index --env test --mode apply
```

预期输出（成功时）：

```text
run image-search/test: task 'build-index' completed
  run record: .ops/runs/run-...
```

**输出怎么读**：成功时第一行 `run <项目>/<环境>: task '<任务名>' completed`，随后是 run 记录路径；失败时第一行 `task '<名>' failed (exit=N)`，下一行直接指向 `evidence/<任务名>-output.txt`。任务带 `verify: health` 且执行后 health FAILED 时，run 以失败收场并指向 `evidence/post-task-health.json`。run 记录的 task 字段记任务名（不是 "run"），因此 recall、diagnose 与 `runs` 查询都能按任务名检索到它。

**产出证据**：`evidence/<任务名>-output.txt`——任务命令的完整 stdout/stderr（成功失败都落盘）；声明 `verify: health` 时另有 `evidence/post-task-health.json`。

### `compoundops runs`

`runs` 是运行历史查询与清理的父命令。通用参数的位置约定：`--project-dir` 必须写在子命令之前（`compoundops runs --project-dir <dir> list`）——子命令解析器只认各自的过滤参数与 `--json`。

| 参数 | 说明 |
|---|---|
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

### `compoundops runs list`

**何时用**：找 run id、快速浏览最近发生了什么。逐行 newest-first 列出 run 记录，可按环境、任务、状态、actor 过滤。

| 参数 | 说明 |
|---|---|
| `--status` | 只看某状态：`successful` / `failed` / `timeout` / `error` / `blocked` / `running` |
| `--task` | 只看某任务（工作流名或自定义任务名） |
| `--env` | 只看某环境 |
| `--actor` | 只看某操作者 |
| `--limit` | 最多显示多少行（默认 20；JSON 输出的 `total_matching` 是过滤后总数，不受 limit 影响） |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

```bash
$COMPOUNDOPS runs list
```

预期输出（id 与时间因会话而异——第 3 章示例会话留下的七条 run，最旧一条是会话前完成的那轮部署）：

```text
run-20261016-090144-a680  rollback test   successful operator 10-16 09:01      0s
run-20261016-090144-58e2  diagnose test   successful operator 10-16 09:01      1s
run-20261016-090143-b706  health   test   successful operator 10-16 09:01      0s
run-20261016-090143-58bb  verify   test   successful operator 10-16 09:01      0s
run-20261016-090143-276d  deploy   test   successful operator 10-16 09:01      1s
run-20261016-090142-a78b  inspect  test   successful operator 10-16 09:01      3s
run-20261016-090141-9c4f  deploy   test   successful operator 10-16 09:01      2s
```

**输出怎么读**：每行七列——run id、任务、环境、状态、actor、结束时间（未结束的显示启动时间）、耗时；解析不了的记录显示为 `<id>  (unreadable)` 而不是让整条查询失败。还没有任何 run 时输出 `no runs recorded under .ops/runs yet`。

### `compoundops runs report`

**何时用**：跨 run 的周期回顾——成功率、部署时间线、最近失败、经验召回情况、housekeeping。默认统计最近 7 天。

| 参数 | 说明 |
|---|---|
| `--since` | 统计窗口天数（默认 7） |
| `--all` | 忽略窗口，统计全部 run |
| `--root` | 目录：聚合其下各项目目录（各含 `.ops/runs`）做多项目报告——每项目一行（总量/成功率/部署数/经验召回/预检拦截/不可读数），随后是合并的全局报告；项目名取自各 manifest 的 `project.name`（无则目录名）。`--env` / `--task` 跨项目过滤，`--since` / `--all` 定窗口。给出该目录但下面没有项目时报错退出 `3` |
| `--task` | 只统计某任务 |
| `--env` | 只统计某环境 |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

```bash
$COMPOUNDOPS runs report
```

预期输出：

```text
# Runs report — last 7 days (through 2026-10-16T09:01:44+08:00)

- total: 7 runs — successful 7 · failed 0 · blocked 0 · timeout 0 · error 0 · running 0
- success rate: 100% (successful / total; blocked, timeout and error count as not successful)

## By task
- deploy: 2 runs, 100% successful
- diagnose: 1 runs, 100% successful
- health: 1 runs, 100% successful
- inspect: 1 runs, 100% successful
- rollback: 1 runs, 100% successful
- verify: 1 runs, 100% successful

## Deploy timeline (latest 20)
- (no versioned deploys in window)

## Recent failures (latest 10)
- (none)

## Experience activity
- no experiences recalled in window

## Housekeeping
- 7 run dirs on disk
```

**输出怎么读**（各段）：

- **total 与 success rate**：成功率的分母是窗口内全部 run；blocked、timeout、error 都计入分母但不计入分子——它们不是成功。窗口内一条 run 都没有时，报表会提示 `try --since 30 or --all`。
- **By task**：每任务一行——run 数、成功率，失败类计数（failed/blocked/timeout/error）以后缀列出。
- **Deploy timeline**：只收"带制品版本"的 deploy——manifest 的 `version_command` 抓到版本（写入 `artifact_version`）的部署才进时间线，最新 20 条、按时间正序。示例 manifest 没有声明 `project.version_command`，因此部署不记录 `artifact_version`，时间线显示"no versioned deploys"；声明了 `version_command`（见第 6 章）后，时间线才会有内容。
- **Recent failures**：最新 10 条失败类 run（failed/timeout/error/blocked）；每条的问题一栏取 run 记录的第一个 problem，没有则取 resolution，再没有则 `(no problem recorded)`。
- **Experience activity**：本窗口内召回过经验的 run 数，以及每条经验被召回的次数（`EXP-0007 ×3`）——经验库是否真的在被用，看这一段。
- **Housekeeping**：磁盘上的 run 目录总数与 unreadable 数；超过 200 条时提示 `compoundops runs prune --keep 100`。

### `compoundops runs show`

**何时用**：排查某一次具体运行。给出 run 的完整叙事——优先打印 run 目录里的 `summary.md` 全文（步骤、召回经验、问题、resolution、证据清单），目录缺失 `summary.md` 时退化为头部摘要（task/env/mode/actor/状态）；run 目录后附在末尾。

| 参数 | 说明 |
|---|---|
| `run-id`（位置参数） | run id（`runs list` 第一列）；未知的 id 以退出码 `3` 拒绝，错误信息会提示先跑 `runs list` |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON——`run.yaml` 的完整内容外加目录路径 |

```bash
# skip-in-doc-test: 真实 run id（以 runs list 的实际输出为准）
$COMPOUNDOPS runs show run-20261016-090143-276d
```

预期输出（上面 list 里那条 deploy 记录）：

```text
# Run run-20261016-090143-276d

- **project**: image-search
- **environment**: test
- **task**: deploy
- **mode**: plan
- **actor**: operator
- **status**: successful
- **git commit**: n/a

## Steps
- **recall**: successful — 0 verified, 0 candidate(s) recalled
- **inspect**: successful — 3 dependencies reachable
- **preflight**: successful — 0 check(s) from recalled experience, 0 failing, 0 blocking
- **plan**: successful — plan generated (plan-only run)

## Recalled experiences
- none

## Problems encountered
- none

## Resolution
plan generated, nothing executed

## Evidence artifacts
- evidence/plan.json

dir: .ops/runs/run-20261016-090143-276d
```

**输出怎么读**：状态仍是 `running` 的 run 会附注"still marked running (stale if no compoundops process is active)"——中途被杀的运行可能停在这个状态，先确认再清理；unreadable 的记录给出说明行而不是叙事。需要结构化全文时用 `--json`（即 `run.yaml`）。

### `compoundops runs audit`

**何时用**:合规检查与安全评审——"谁在何时对哪个环境执行了什么 apply、谁批的、哪个安全基线版本放行的、证据在哪"。数据全部来自既有 run 记录（actor / approvals / safety_baseline / commands.log / evidence）,本命令只做筛选聚合与导出,无 manifest 也能查。

| 参数 | 说明 |
|---|---|
| `--since` / `--all` | 窗口天数（默认 30）/ 忽略窗口 |
| `--all-modes` | 默认只看 **apply** 模式（审计关注变更）;加此参数包含 read/plan |
| `--env` / `--actor` / `--task` | 跨维度过滤 |
| `--root` | 目录:聚合其下各项目（组织级审计,同 `runs report --root`） |
| `--json` | 机器可读输出（行 + 汇总:按状态计数、操作者名单、各批准人消费的授权数） |

文本输出的每条 run 块:时间与 run id、项目/环境/任务/操作者/状态、审批链（批准人 + 摘要前 8 位 + 批准时刻）、安全基线版本、问题行、证据指针（文件数与 run 目录）。

### `compoundops runs prune`

**何时用**：run 目录太多时的清理。**plan-first 语义（重点）**：默认只打印删除计划——列出将删除哪些目录（oldest first）——`--yes` 才真正执行删除；仍在 `running` 态的 run 与 unreadable 的目录**永不进入删除计划**（计划输出里会单独列出 skipped as running / skipped as unreadable）。`--keep` 与 `--older-than` 至少给一个，否则以退出码 `3` 拒绝；两者可组合（先保留最新 N 条，再在剩余里删超过天数的）。

| 参数 | 说明 |
|---|---|
| `--keep` | 保留最新 N 条 run 目录，其余进入删除计划 |
| `--older-than` | 启动时间早于 N 天的 run 进入删除计划 |
| `--yes` | 真正执行删除（缺省只打印计划） |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON（计划模式下 `would_delete_ids` 即将删的清单） |

```bash
$COMPOUNDOPS runs prune --keep 100
```

预期输出（示例会话只有七条 run，远低于保留线）：

```text
# Prune plan (keep=100)
would delete 0 run dirs (oldest first; newest 100 kept):
  (nothing matches — nothing to delete)
re-run with --yes to delete
```

确认计划无误后执行（带 `--yes` 的示例）：

```bash
# skip-in-doc-test: 真正删除旧 run 目录
$COMPOUNDOPS runs prune --keep 100 --yes
```

**输出怎么读**：计划逐条列出将被删除的 run（最多展示 50 条，超出部分计数）；`skipped N still marked running` 提示这些可能是进行中或僵死的运行——先 `runs show <id>` 核实再处理；执行后输出删除数、剩余数与两类跳过计数。

## 5. 经验库：召回与人工审核（recall / learn / experience）

经验库是 CompoundOps 的运维记忆：一次真实故障沉淀为一条经验后，之后同类任务的 recall 与 deploy preflight 会把它重新摆上桌。存储是纯文件——`.ops/knowledge/experiences/*.md`（YAML frontmatter + Markdown 正文），Git 就是传输、评审与审计机制；项目库（随项目仓库提交）之外还有一个可选的全局库（`$COMPOUNDOPS_HOME`，默认 `~/.compoundops`），recall 时两库合并、排名并列时按经验 id 升序。三个命令的分工：**recall** 动手之前查、**learn** 事后从 run 记录沉淀候选、**experience** 查询与人工审核。完整设计与规则见 [experience-loop.md](experience-loop.md)。

### `compoundops recall`

**何时用**：任何重要任务动手之前——尤其 deploy、变更后的 verify、diagnose、rollback（这些工作流内部也会自动召回；单独跑 `recall` 用于人工查阅或脚本消费）。recall 是纯只读查询：不执行任何命令、不产生 run 记录。

| 参数 | 说明 |
|---|---|
| `--task` | 匹配经验的 task 字段（`deploy` / `test` / `verify` / `health` / `diagnose` / `inspect` / `rollback` / `generic`） |
| `--symptom` | 观察到的症状文本；可重复传（`--symptom A --symptom B`） |
| `--component` | 组件名（通常取 manifest 服务名）；可重复传 |
| `--keywords` | 自由文本关键词，逐词打分 |
| `--top` | 最多返回几条（默认 5） |
| `--include-candidates` | 把未审核的候选经验也纳入召回池（默认只召回 verified；见下文"可见但不可执行"） |
| `--env` | 环境名——参与 environment 匹配打分（recall 没有执行语义，不存在"选择环境"） |
| `--mode` | 为与其他工作流命令统一而接受；recall 只读，无模式门 |
| `--actor` | 为与其他工作流命令统一而接受；recall 不产生 run 记录 |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON（含 matched 信号与 preflight_checks） |

```bash
$COMPOUNDOPS recall --task deploy --env test
```

本手册示例会话的经验库是空的，预期输出一行：

```text
no matching experiences (only verified ones are recalled by default)
```

经验库有货时每条命中两行：

```text
EXP-0002 [score 5 | task, environment] deploy: vector-search fails to start when CANN runtime env is missing  (verified)
    .ops/knowledge/experiences/EXP-0002.md
```

**输出怎么读**：方括号里是总分与触发信号（task / component / environment / symptom / keyword 的并列）；行尾括号标注信任级——`(verified)` 或 `(candidate)`；第二行是经验文件路径，审核或修订直接编辑该文件。打分规则（规则打分，无向量检索）：task 精确相等 +3；component 双向子串重叠 +3；环境命中 +2；symptom/tag 词匹配 +2；keyword 每命中一词 +1、封顶 +3。0 分不返回；deprecated 经验永不返回。

**候选经验"可见但不可执行"**：`--include-candidates` 只扩大"被看见"的范围——候选经验的 `preflight_checks` 永远不会被自动执行。deploy 的 preflight 只运行召回到的 **verified** 经验的检查命令（`run` 工作流里两级经验同样仅展示，preflight 执行留在 deploy）。一条候选从 learn 产生到能影响部署，中间必须过 `experience verify` 这道人工门——这是设计而非疏漏：未审核的教训可以提示人，但不能阻断机器。

### `compoundops learn`

**何时用**：一次失败（或带 problem）的 run 收尾之后，把它的教训沉淀成候选经验。learn 只做确定性提取——事实（task、环境、组件、症状行、resolution、证据清单）全部来自 run 记录，判断性字段（root cause、prevention）留白待人工填写；经验 id（EXP-NNNN）由 store 统一分配，人和 agent 都不手工编号。

| 参数 | 说明 |
|---|---|
| `--run` | run id 或路径；缺省取最新一条 run 记录 |
| `--force` | 覆盖下述治理门（capture bar / evidence bar / 查重） |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON |

```bash
# skip-in-doc-test: 需要一条真实的失败/problem run（本会话的 run 均成功）
$COMPOUNDOPS learn
```

预期输出：

```text
candidate EXP-0002 written to .ops/knowledge/experiences/EXP-0002.md
review it, then a HUMAN runs: compoundops experience verify EXP-0002
```

learn 有三个治理门，任一被拒都以退出码 `3` 结束：

1. **capture bar（值得沉淀吗）**：成功且没有记录 problem 的 run 没什么可沉淀——拒绝。判断标准写在错误信息里："这个问题若无记录是否可能复发"；确实值得留痕才 `--force`。
2. **evidence bar（症状不是空壳吗）**：失败的 run 若没有落盘的命令输出（`*-output.txt` 证据），提炼出的症状只会是 `deploy command failed (exit=1)` 这类空话——拒绝；重跑失败任务让 deploy/test/rollback 自动抓取输出，或 `--force` 强行起草。
3. **update-don't-duplicate（更新而非复制）**：已存在同 task 且 component 或 symptom 重叠的经验时拒绝，并指名应更新的经验 id 与路径——去修订那条经验而不是另建一条；确需并存才 `--force`。

产出的候选文件是完整的经验骨架（Context / Symptoms / Evidence / Investigation / Root Cause / Resolution / Verification / Prevention / Applicability），Evidence 一节自动带上源 run 的路径与证据清单，frontmatter 的 `source_run` 保住溯源。

### `compoundops experience`

`experience` 是经验库管理父命令：查询、人工审核（verify）、退役（deprecate）。与 `runs` 相同的位置约定：`--project-dir` 写在子命令之前，子命令只认各自的参数与 `--json`。

| 参数 | 说明 |
|---|---|
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

### `compoundops experience list`

**何时用**：浏览经验库、找待审核的候选。一行一条：id、`[状态/严重度]`、task、标题。

| 参数 | 说明 |
|---|---|
| `--status` | 只看某状态：`candidate` / `verified` / `deprecated` |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

```bash
$COMPOUNDOPS experience list
```

本手册示例会话的经验库为空——该命令无输出、退出码 `0`。有货时：

```text
EXP-0001 [candidate/medium] health: health status DEGRADED
EXP-0002 [verified/high] deploy: vector-search fails to start when CANN runtime env is missing
```

### `compoundops experience verify`

**人工审核操作**——这一步必须由人执行（skill 明文禁止 agent 自验证）。verify 会把经验放进 recall 的默认池，deploy preflight 从此真实执行它的 `preflight_checks`、其失败可以阻断 APPLY——"谁背书"因此必须可追责；`verified_at` 写入当天日期。

| 参数 | 说明 |
|---|---|
| `id`（位置参数） | 经验 id（EXP-NNNN）；未知的 id 以退出码 `3` 拒绝，已 verified 的再 verify 同样以退出码 `3` 拒绝 |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

```bash
# skip-in-doc-test: 真实经验 id（先 experience list 查实际 id）
$COMPOUNDOPS experience verify EXP-0002
```

预期输出：

```text
EXP-0002 verified (2026-10-16) — now participates in recall
```

**什么该 verify**：因果经过复现验证——不是"改了就好了"的单次巧合；root_cause 与 resolution 已填写且与 run 记录的证据一致；verification 一节记录了实际跑过的检查与结果；若带 `preflight_checks`，检查命令只读、幂等、可独立执行，且失败确实预示风险。**什么该拒绝**（留在 candidate，或直接 deprecate）：只有一次观察、未复现；resolution 含糊（"重启后好了"）；检查命令有副作用或依赖执行时机；经验与本项目/环境无关。

### `compoundops experience promote`

**何时用**:把一条**已 verify** 的项目经验推广进组织经验库（v0.11.0）——A 项目踩过的坑,B 项目的 deploy preflight 就能拦。组织库是一个普通 git 仓库的 clone,`$COMPOUNDOPS_ORG_EXPERIENCES` 指向它;`shared/` 全员可见,`teams/<团队>/` 只对声明了 `project.team: <团队>` 的项目生效。promote 是审核责任的交接点:项目里的 `experience verify`（人工门）必须先过,组织库只收已审教训。

| 参数 | 说明 |
|---|---|
| `EXP-ID` | 项目库中已 verified 的经验 |
| `--scope` | `shared`（全员）/ `team`（本团队,需 manifest 声明 `project.team`）/ 缺省:声明了团队则 team,否则 shared |
| `--force` | 同源经验的再次 promote 覆盖旧版 |

要点:副本获得新的组织库 id,frontmatter 记录 `source_project` / `source_id` / `promoted_at` 溯源;召回时组织经验带 `scope` 与 `source_project` 标注、同分时项目经验优先;组织库的修改/废弃走它自己仓库的 git 流程。promote 后记得把组织库 commit + push,别人的召回才会看到。

### `compoundops experience deprecate`

**何时用**：过时经验的退役——环境或依赖已变、resolution 不再适用、或被更好的经验取代。deprecated 经验从 recall 的任何池中永久排除（`--include-candidates` 也不会召回它）。

| 参数 | 说明 |
|---|---|
| `id`（位置参数） | 经验 id（EXP-NNNN） |
| `--reason` | 退役原因，写入 frontmatter 的 `deprecated_reason`；建议写明替代者或失效原因 |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

```bash
# skip-in-doc-test: 真实经验 id
$COMPOUNDOPS experience deprecate EXP-0002 --reason "superseded by EXP-0007"
```

预期输出：

```text
EXP-0002 deprecated — excluded from recall
```

### `compoundops experience show`

**何时用**：审核前的第一步——看单条经验的全貌：文件路径与正文（Context / Symptoms / Evidence / Investigation / Root Cause / Resolution / Verification / Prevention / Applicability 各节）。JSON 模式返回 frontmatter 全部字段（含 `preflight_checks`）与正文。

| 参数 | 说明 |
|---|---|
| `id`（位置参数） | 经验 id（EXP-NNNN）；未知的 id 以退出码 `3` 拒绝 |
| `--project-dir` | 目标项目根目录（默认当前目录）；写在子命令之前 |
| `--json` | 输出机器可读 JSON |

```bash
# skip-in-doc-test: 真实经验 id
$COMPOUNDOPS experience show EXP-0001
```

预期输出（截取）：

```text
.ops/knowledge/experiences/EXP-0001.md:
## Context
Project image-search / environment test /
task health (mode read), run run-20261016-090144-b706.

## Symptoms
- health status DEGRADED

## Evidence
Run record: .ops/runs/run-20261016-090144-b706
- evidence/health.json
Commands log: .ops/runs/run-20261016-090144-b706/commands.log

## Investigation
(to be filled during human review — hypotheses considered, how each was
confirmed or eliminated)
...
```

**输出怎么读**：`(to be filled during human review)` 标记的各节就是 learn 留白、等审核补齐的判断字段；Evidence 一节给出源 run 的完整证据路径，核实事实从这里入手。

### 经验生命周期

```text
run 记录（失败或带 problem）
  │  compoundops learn [--run <id>]
  ▼
candidate（EXP-NNNN.md，事实来自 run 记录，判断字段留白）
  │  人工审核 gate：compoundops experience verify <id>   ← 唯一必须由人执行的环节
  ▼
verified（进入 recall 默认池；deploy preflight 开始执行它的 preflight_checks）
  │  过时：compoundops experience deprecate <id> --reason "..."
  ▼
deprecated（从 recall 永久排除，文件保留可审计）
```

人工审核 gate 是整条链上唯一必须由人执行的环节：agent 可以 learn、可以展示候选，但 skill 禁止 agent 自验证——verified 经验的检查命令会在真实部署前执行、失败会阻断 APPLY，机器给自己背书会让这道防线失去意义。人工审核补的正是 learn 留白的判断（root cause 是否成立、prevention 怎么写、preflight_checks 是否安全可靠）。生命周期的设计与治理规则见 [experience-loop.md](experience-loop.md)。

## 6. manifest 字段参考（.ops/project-ops.yaml）

manifest 是 CompoundOps 认识一个项目的**唯一方式**：环境、服务、依赖、test/deploy/rollback 命令、观测键全部来自项目根目录下的 `.ops/project-ops.yaml`，core 不硬编码任何项目细节。修改 manifest 的工作循环只有一步：编辑 → `compoundops validate`（无副作用、即时反馈）→ 按报错修正，直到输出 `<路径>: OK`。校验是**全量收集**式的——一次跑完所有问题、逐条列出，而不是碰到第一个错误就停；未知键在每一层都直接报错，拼写错误当场暴露而不是被静默忽略。字段定义与校验规则的源码出处是 `src/compoundops/models/manifest.py`（dataclass）与 `src/compoundops/manifest/loader.py`（规则与报错文案），本章即按这两处核对写成；带注释的完整示例交叉参见 [architecture.md](architecture.md) §5，`validate` 命令本身见第 7 章。

### 顶层字段

| 字段 | 类型 | 必填 | 一句话语义 |
|---|---|---|---|
| `project` | mapping | 必填 | 项目标识：`name`（必填非空字符串）、`description`（可选一行说明）、`version_command`（可选命令——deploy 成功后执行它抓制品版本，写入 run 记录的 `artifact_version` 与 `evidence/version.txt`；`runs report` 的时间线只收带版本的 deploy）、`team`（可选团队名——组织经验库按它选 `teams/<团队>/` 作用域,见第 5 章 `experience promote`） |
| `environments` | mapping：环境名 → 环境定义 | 必填，至少一个 | 环境表：每个环境是一个执行目标（本机或 SSH 主机），所有工作流用 `--env` 按名选择 |
| `services` | mapping：服务名 → 服务定义 | 可选 | 服务表：健康探测与日志通道的声明，供 health / verify / diagnose 与 deploy 失败取证消费 |
| `dependencies` | list | 可选 | 项目之下的依赖清单：`name` + 可选 `check`（只读命令，exit 0 即视为可达）；inspect / health / diagnose 逐项探测 |
| `test` | mapping | 可选 | `test` 工作流执行的命令（结构见"actions 与 tasks"） |
| `deploy` | mapping | 可选 | `deploy` 工作流执行的命令，结构同 `test` |
| `rollback` | mapping | 可选 | `rollback` 工作流执行的回滚命令，结构同 `test`；未声明时 rollback 以退出码 `3` 报配置错误 |
| `tasks` | mapping：任务名 → 任务定义 | 可选 | 自定义任务，经 `compoundops run <任务名>` 执行，与 deploy 同一套执行纪律（第 4 章） |
| `read_only_commands` | list（字符串） | 可选 | READ 模式允许清单的项目扩展——把自有只读程序（脚本、平台查询 CLI）放行给只读工作流 |
| `secrets` | list（字符串） | 可选 | 需要脱敏的环境变量**名**清单：这些变量的**值**从 run 记录与 commands.log 的任何位置被替换 |
| `resources` | mapping | 可选 | 资源水位规则；目前只有 `disk`（按 path + 阈值做定向磁盘告警） |
| `diagnose` | mapping | 可选 | diagnose 的附加采集；目前只有 `facts`（声明的只读事实进诊断报告） |

顶层只认上表 12 个键，多写的键会报 `unknown top-level field`，报错里附全部合法键（见本章末"校验报错怎么读"）。

### environments 细则

| 键 | 类型 / 取值 | 默认 | 说明 |
|---|---|---|---|
| `type` | `local` \| `ssh` | 必填 | 执行方式：`local` 命令在本机执行；`ssh` 经 SSH 到目标主机执行。当前校验只接受这两个值——core 为未来预留无前缀类型 `docker` / `k8s`，第三方扩展类型约定以 `x-` 前缀命名（如 `x-mypaas`，见 [architecture.md](architecture.md) §2 的 Executor 扩展契约），但在相应 executor 落地之前，写入这些值会直接校验失败 |
| `host` | str | — | SSH 主机名或别名；密钥来自 ssh-agent / `~/.ssh/config`，manifest 不存放任何凭据 |
| `user` | str | — | SSH 用户 |
| `port` | int | 22 | SSH 端口 |
| `workdir` | str | — | 该环境上命令的工作目录（仅 `type: ssh`；`local` 环境不使用此字段——所有命令固定以 project-dir 为工作目录，见下文「命令工作目录（cwd）规则」） |
| `protected` | bool | false | 审批门：`true` 时该环境上的 APPLY（deploy / rollback / run）必须显式 `--approve`，每次过门写入 run 记录（第 1 章）。**隐含规则**：名为 `prod` 或 `production` 的环境无论声明与否一律视为 protected |
| `hosts` | mapping：角色 → 主机定义 | 空 | 多主机角色表：每个角色 `{host（必填）、user、port、workdir、env、bastion、connect_timeout、retries、multiplex}`（后四项缺省继承环境级），服务用 `host: <角色名>` 引用（见 services）。**路由范围（v0.8.0 起）**：服务的健康探测、verify 日志扫描、diagnose 服务取证、deploy 失败日志采集与部署后健康检查都会路由到角色主机执行；而 `deploy` / `test` / `rollback` / `run <task>` 的 action 命令、依赖探测、磁盘水位与 diagnose 平台 facts 仍在环境主目标上执行（把单条 action 脚本扩散到每台主机需要按服务声明 action 的 schema 扩展，尚未提供）。每条命令的执行目标都记录在 commands.log 与 CommandResult 的 host 字段里 |
| `env` | mapping：变量=值 | 空 | 注入该环境**每一条**命令的环境变量；值里的 `${VAR}` 在执行时从操作员环境展开（未设置的变量展开为空串）——manifest 只存引用、永不存敏感值 |
| `bastion` | str | — | 跳板机（`user@host[:port]`），SSH 经 `-J` 跳转；跳板机凭据走你现有的 ssh config / agent，manifest 只存目标不存凭据 |
| `connect_timeout` | int | 10 | SSH 握手超时（秒，须为正整数）——与每条命令的执行超时是两回事 |
| `retries` | int (0–3) | 0 | **连接级**失败的重试次数：ssh 层握手/连通失败（含 exit 255）才重试；命令本身非零退出**绝不**重试（半途的部署脚本不该被自动重跑） |
| `two_person_approval` | bool | false | 保护环境双人复核:APPLY 需要两个不同账号各留一条有效授权（见 `compoundops approve`） |
| `multiplex` | bool | true | ControlMaster 连接复用（一次握手、多条命令复用，后台 socket 保留 10 分钟）；socket 位于 `~/.compoundops/ssh`（0700），目录建不出来时自动退化为不复用 |
| `password_env` | str | — | 密码认证（仅 `type: ssh`，v0.17.0 起）：操作者 shell 里的**环境变量名**，值永不进 manifest；变量名必须同时列入顶层 `secrets`（脱敏依赖它，漏列校验失败）。执行时经内置 askpass 助手传给 ssh，不落 argv / 盘。见下文「密码认证」小节 |

以上四个 SSH 加固字段（v0.9.0 起）在环境级声明后对所有角色主机生效，角色条目可各自覆盖；`password_env`（v0.17.0 起）遵循同样的环境级 → 角色级继承。ssh exit 255 记为 `error`（连接级，同 ansible UNREACHABLE 惯例）而非命令失败。

角色引用的解析规则（源码注释即此）：`services.<名>.host` 引用的角色只要**任一**环境定义过即通过校验；执行时对目标环境解析——目标环境定义了该角色就用角色主机（角色自己的 `env` 叠加在环境级 `env` 之上），没定义则回退到该环境自身的 `host`。

```yaml
environments:
  dev:
    type: local
  prod:
    type: ssh
    host: prod-host
    user: deploy
    workdir: /srv/my-project
    protected: true            # 该环境 APPLY 需要 --approve
    hosts:                     # 可选：多主机角色表
      web:
        host: web-prod
        user: deploy
      compute:
        host: compute-prod
        user: deploy
    env:                       # 注入该环境每条命令
      LD_LIBRARY_PATH: /usr/lib64
      PAAS_TOKEN: ${PAAS_TOKEN}   # 执行时从操作员环境展开，值不落盘
```

#### 密码认证（仅密码可达的现场服务器）

现场交付的服务器常只开 root+密码登录（无密钥、禁 ssh-copy-id）。默认情况下
compoundops 走密钥认证（ssh-agent / `~/.ssh/config`）且固定
`BatchMode=yes`——密码提示被禁用，连接直接 exit 255。v0.17.0 起可改声明
`password_env`：manifest 只存**环境变量名**，密码值在操作者 shell 里：

```yaml
environments:
  edge1:
    type: ssh
    host: 203.0.113.3
    user: root
    password_env: EDGE_SSH_PW   # 变量名，不是密码

secrets: [EDGE_SSH_PW]          # 强制：不列入则 manifest 校验失败
```

```bash
# skip-in-doc-test: 需要真实密码/主机
export EDGE_SSH_PW='真实密码'
compoundops inspect --env edge1 --mode read
```

执行语义：密码经 `~/.compoundops/ssh/askpass.sh`（0700，脚本本身不含密码）
+ `SSH_ASKPASS_REQUIRE=force` 只传给 ssh 子进程；argv、manifest、run record
均不出现密码值（`secrets` 列入保证脱敏兜底）。`EDGE_SSH_PW` 未设置时命令
**不发起 ssh**，直接报可读错误。限制：bastion（`-J`）与目标机同时索要密码
时只能应答同一个密码；密钥与密码混用不受影响（公钥优先，出现密码提示才应答）。

#### 命令工作目录（cwd）规则

manifest 里的相对路径（deploy/test/rollback/run 的 action 命令、health 探针、
依赖检查、logs 路径与 `logs.command`、`diagnose.facts`、`version_command`）
按统一规则解析：

- **local 环境**：一律以 `--project-dir`（默认当前目录）为执行目录。v0.18.1 起
  只读探针（health / diagnose / inspect / verify 及 deploy 的内部检查）与
  action 命令完全一致——此前探针误按调用方目录解析，相对路径会报
  `sh: .venv/bin/python: No such file or directory` 之类错误。
- **type: ssh 环境**：一律以 `env.workdir` 为执行目录（未声明则远端登录目录）；
  角色主机用各自的 workdir。

内置 `df -h .` fact 与默认磁盘规则 `path: "."` 同样度量上述执行目录所在的
文件系统（local 环境即项目根所在盘，与 FAQ「DEGRADED」条目的描述一致）。

### services 细则

| 键 | 类型 / 取值 | 默认 | 说明 |
|---|---|---|---|
| `type` | str | `process` | 信息性标签（如 `process` / `nginx` / `platform`）：不参与枚举校验，探测行为完全由 `health` 决定，它只帮人读 manifest |
| `host` | str | — | 可选：环境 `hosts:` 里的角色名——该服务的健康探测、verify 日志扫描、diagnose 服务取证、deploy 失败日志采集都路由到角色主机执行；health/verify 报告里该服务带 `[角色名]` 标注。**范围规则（v0.19.0 起）**：声明了 `host` 的服务，在「有 `hosts:` 角色表但未定义该角色」的环境里不再探测，记为 SKIPPED 并附原因；无 `hosts:` 角色表的环境保持旧行为（回退到环境主目标执行） |
| `environments` | 环境名列表 | 全部环境 | 可选（v0.19.0 起）：服务仅参与所列环境的 health / inspect / verify / diagnose 与 deploy 日志采集；未列出的环境里记为 SKIPPED 并附原因，不计入 overall 评定（既不算 FAILED 也不算 DEGRADED）。环境名必须是 manifest 已定义的，否则校验失败 |
| `health` | mapping | 无 | 健康探测声明（见下表）。不声明 health 的服务在 health / verify 里直接计 READY，详情注明 no health check declared |
| `logs` | mapping | 无 | 日志通道声明：`paths`（文件清单）或 `command`（单条命令）**二选一**，同时声明会校验失败 |

`health` 的四种探测类型，各自的必填键与实际探测命令（探测命令由 core 生成或原样使用，均按只读受信，READ 模式不拦截）：

| `health.type` | 必填键 | 实际探测命令 | 通过标准 |
|---|---|---|---|
| `http` | `url` | `curl -sS -o /dev/null -w '%{http_code}' --max-time 5 <url>` | HTTP 状态码 2xx / 3xx |
| `process` | `pattern` | `pgrep -f <pattern>` | exit 0（匹配到进程） |
| `port` | `port` | `nc -z 127.0.0.1 <port>` | exit 0（端口可连接） |
| `command` | `command` | 声明的命令原样执行 | exit 0 |

`health.type` 缺了对应必填键、或 type 本身不在这四个值里，都是校验错误（报错样例见本章末）。`command` 型探测是平台目标的惯用法——用一条平台查询命令当健康检查（[platform-integration-zh.md](platform-integration-zh.md)）。

`logs` 的两种通道（互斥，声明了 `logs` 块则必须给其中之一）：

- `paths: [logs/api.log]`——**文件通道**：verify / diagnose 各取文件尾部 50 行做关键日志扫描与呈现；deploy 失败时逐文件 `tail -n 50` 落入 `evidence/service-<服务名>-logs.txt`（第 3 章 deploy 的证据地图）。只声明真实存在的文件。
- `command: docker logs --tail 50 api`——**命令通道**：命令原样执行（如 `docker logs`），同样服务于 verify / diagnose 与 deploy 失败取证；CLI 不含任何 docker 专用代码，通道完全由这条声明定义。注意 `logs.command` **不在 READ 自动受信集**——要在 READ 模式（diagnose / verify 的默认模式）下取到日志，需把该命令同时写进 `read_only_commands`。

```yaml
services:
  api:
    type: process
    health:
      type: http               # http | process | port | command
      url: http://localhost:8000/health
    logs:
      paths: [logs/api.log]    # 文件通道；或改用 command 通道，二者互斥
  worker:
    type: process
    host: compute              # 可选：路由到环境 hosts: 里的角色主机
    health:
      type: process
      pattern: my_worker
  edge-collector:
    type: process
    environments: [factory]    # 可选：仅参与所列环境（v0.19.0），其余环境记 SKIPPED
    health:
      type: port
      port: 9100
```

### actions 与 tasks

顶层 `test` / `deploy` / `rollback` 三个键同构：

| 键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `command` | str | 必填非空 | 要执行的命令——指向项目**已有**的脚本，不要为 CompoundOps 新造脚本 |
| `timeout` | int（秒） | 300 | 命令超时；超时的运行以 timeout 状态收尾并留 run 记录 |

`tasks:` 声明自定义任务（`compoundops run <任务名>`，第 4 章），比 action 多一个可选 `verify`：

| 键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `command` | str | 必填非空 | 任务命令；输出无条件落盘为 `evidence/<任务名>-output.txt` |
| `timeout` | int（秒） | 300 | 同上 |
| `verify` | `health` 或省略 | 省略 | 目前仅支持 `health`：任务成功后自动跑一次 health，FAILED 则整个 run 以失败收场 |

两条限制：任务名不能用内置子命令名（`inspect`、`test`、`verify`、`health`、`deploy`、`rollback`、`diagnose`、`recall`、`learn`、`init`、`experience`、`feedback`、`validate`、`skill-install`、`run`）；`tasks:` 若声明则不能是空 mapping。

```yaml
tasks:
  reindex:
    command: sh scripts/reindex.sh
    timeout: 3600
    verify: health            # 可选：成功后自动 health 验证
```

### 安全相关：read_only_commands 与 secrets

- **`read_only_commands`（READ 允许清单扩展）**：把项目自有的只读程序（状态脚本、平台查询 CLI）加入 READ 模式的允许清单，让 inspect / diagnose 这类只读工作流可以执行它们。条目按命令**首词**匹配（`./bin/status.sh` 与 `bin/status.sh` 这类写法会归一化），经 `sh` / `bash` 间接调用同样只有脚本本身在清单里才放行。清单即信任：审 manifest 就是审这批命令的只读性。完整规则见 [security-model.md](security-model.md)。
- **`secrets`（脱敏值清单）**：声明其值需要脱敏的环境变量**名**（如 `MYSQL_PASSWORD`、`PAAS_TOKEN`）；值取自操作员环境，出现在 run 记录与 commands.log 的任何位置都被替换。manifest 永远只存变量名——值经 `environments.<env>.env` 的 `${VAR}` 引用注入，不落盘。`validate` 会在声明的 secret 未在当前 shell 设置时给 `warning:` 提示（脱敏只在值存在时生效）。完整规则见 [security-model.md](security-model.md)。

### 可选观测键：resources.disk 与 diagnose.facts

`resources.disk`——按 path + 阈值做定向磁盘告警：

```yaml
resources:
  disk:
    - path: /srv/my-project    # 每条规则一个监测点
      warn_percent: 85         # int，默认 85
```

health / inspect 对每条规则执行 `df -h <path>`，使用率达到阈值即产生 `disk usage N% on <path> (threshold M%)` 告警（结果 DEGRADED，不是 FAILED）。完全不声明 `resources` 时退化为一条默认规则：工作目录 `df -h .` @ 85%。`warn_percent` > 100 永远不会触发（df 最高只能报告 100%）——`validate` 会对此给出 `warning:` 提示；恰好 100 时磁盘真正占满仍会触发告警。`warn_percent` <= 0 则总是触发，每次 health 检查都报一条告警——`validate` 同样给出 `warning:` 提示。

`diagnose.facts`——声明的只读事实进诊断报告：

```yaml
diagnose:
  facts:
    - name: containers         # 每条 {name, command}
      command: docker ps -a
```

diagnose 执行这些命令，输出作为 facts 写进 diagnose-bundle 与报告（超过 2000 字节时不再原地截断：完整输出落盘为 `evidence/facts/<name>.txt`，bundle 与报告里保留头部预览并给出文件指针——`docker ps -a` 的中段容器证据因此不会丢）；命令失败不会让 diagnose 失败，bundle 里如实记 `(command failed: <原因>)`。这是 inspect 只能看到执行机（操作机 / 跳板机）这一盲区的官方补法——平台侧事实用它声明（[platform-integration-zh.md](platform-integration-zh.md)）。**只读安全由声明者负责**：core 不校验这些命令，READ 模式的拦截规则照常适用——惯用法是让 fact 复用 `health` 的 command 型探测（自动受信），或把命令写进 `read_only_commands`。

### 校验报错怎么读

manifest 校验失败以退出码 `3` 结束；报错打印在 stderr（JSON 模式下在 `error` 字段），格式固定为：

```text
error: invalid manifest <manifest 绝对路径> (N issue(s)):
  - <字段路径>: <问题>
  - <字段路径>: <问题>
```

每个 `  - ` 条目就是一处问题的 file:line 式定位（字段路径代替行号）——按条目逐个修，改完再跑 `compoundops validate`。三条真实样例（`<path>` 为 manifest 绝对路径）：

```text
error: invalid manifest <path> (1 issue(s)):
  - unknown top-level field 'servcies' (allowed: ['dependencies', 'deploy', 'diagnose', 'environments', 'project', 'read_only_commands', 'resources', 'rollback', 'secrets', 'services', 'tasks', 'test'])
```

顶层键拼错（`servcies`）。修法：对照报错附上的合法键清单改名——这个清单就是顶层字段表的全部 12 个键。

```text
error: invalid manifest <path> (3 issue(s)):
  - services.api.health: type 'http' requires 'url'
  - services.worker.health: type 'process' requires 'pattern'
  - services.worker.host: unknown host role 'compute' (defined roles: none)
```

health 声明了 type 却缺该类型的必填键（http 缺 `url`、process 缺 `pattern`），以及服务引用了没有任何环境定义过的主机角色（清单里给出当前已定义的角色，没有则是 `none`）。修法：按 health 表补必填键；给某个环境的 `hosts:` 加 `compute` 角色或删掉服务上的 `host:` 引用。注意三个问题是一次性全量列出的。

```text
error: invalid manifest <path> (1 issue(s)):
  - tasks.deploy: reserved name (built-in subcommand)
```

自定义任务占了内置子命令名。修法：换一个任务名（如 `deploy-all`），再用 `compoundops run deploy-all` 调用。

校验通过后 `validate` 还可能输出 `warning:` **建议**（不退出非 0）：声明的 secret 未在当前 shell 设置、`warn_percent` > 100 永不触发（df 最高只能报告 100%；恰好 100 时磁盘真正占满仍会触发）、`warn_percent` <= 0 总是触发。校验只看结构与引用，不看命令是否真的存在、是否只读——那要靠工作流真正执行（run 记录留痕）与 manifest 评审。

### init 模板差异

`compoundops init --template <名>` 从包内模板脚手架 manifest；十套模板**全部开箱即通过校验**（由测试保证），init 后编辑→validate 循环逐段改成真实项目即可。`init` 命令细节见第 7 章。

| 模板 | 适合什么项目 | 生成的 manifest 要点 |
|---|---|---|
| `default` | 通用起点：想一次看到几乎所有字段的带注释示例 | dev（local）+ test / prod（ssh，prod 带 `protected` 与多主机 `hosts`）三环境；api / worker（挂 `compute` 角色）/ frontend 三服务；mysql / redis 依赖；test / deploy / rollback 三 action；`resources.disk` 一条规则；`diagnose` / `tasks` 以注释形式展示。仓库根 `templates/project-ops.yaml` 是它的可浏览副本（测试保证两者一致） |
| `empty` | 最小骨架：先跑起来再说，其余按需加 | 只有 `project` + 一个 local `dev` 环境；services / test 等全部以注释给出——除 project 与一个环境外一切可选，逐步采用工作流时逐段打开 |
| `compose` | docker-compose 单机栈 | 服务探测混合 http 与 `command` 型（`docker compose ps worker \| grep -q "running"`）；依赖用 `docker compose exec -T` 探测；test / deploy / rollback 全部走 `docker compose` 子命令 |
| `scripts` | 已有 `scripts/` 运维脚本的项目——CompoundOps 驱动你既有的东西 | 与 default 近似的三环境三服务结构（worker 挂 `compute` 角色），action 直接指向 `./scripts/*.sh` |
| `web-service` | 经典 Web 服务：API 进程 + 后台 worker + nginx 前端 | api 与 worker 带文件日志通道（frontend 仅 health）；无多主机角色表，结构比 default 简单 |
| `platform-cli` | 部署 / 验证目标在 PaaS 或专有运维平台上、由操作机上的平台 CLI 驱动 | 预填 `version_command`、环境 `env` 的 `${PAAS_TOKEN}` 引用、command 型 health / logs、`read_only_commands`、`diagnose.facts`、`tasks`（如 scale-out）、`secrets`；两环境都是 local（操作机本身）。接入流程见 [platform-integration-zh.md](platform-integration-zh.md) |
| `ibmc` | 华为服务器（iBMC / Redfish）裸金属远程装机的项目 | 预填 `version_command`（BMC 固件版本）、lab/prod 双环境（prod `protected`，lab 免审批跑通）、`env` 的 `${IBMC_LAB_HOST}` 等引用、bmc 服务 command 型 health / logs、`read_only_commands`、`diagnose.facts`、`tasks.install-os`（装机触发：挂 ISO + 一次性光驱启动 + 上电，timeout 120）、`secrets`。接入流程见 [ibmc-provision-zh.md](ibmc-provision-zh.md) |
| `mysql` | MySQL 实例运维（状态 + 备份）的项目 | 预填 `version_command`（引擎版本）、lab/prod 双环境（prod `protected`，lab 免审批跑通）、`env` 的 `${MYSQL_LAB_HOST}` 等引用、mysql 服务 command 型 health / logs、`read_only_commands`、`diagnose.facts`、`tasks.backup`（mysqldump `--single-transaction` + gzip，timeout 3600）、指向 `backups` 的 `resources.disk`（80% 预警）、`secrets`（operator 侧 4 个）。接入流程见 [db-ops-zh.md](db-ops-zh.md) |
| `postgres` | PostgreSQL 实例运维（状态 + 备份）的项目 | 同 `mysql`，wrapper 换 `postgres-status.sh`（pg_isready + psql）与 `postgres-backup.sh`（`pg_dump -Fc`），引用 / secrets 前缀 `POSTGRES_*`。接入流程见 [db-ops-zh.md](db-ops-zh.md) |
| `ai-service` | AI/算法服务（模型 Web 容器交付 + 远端推理/提取 + 向量库）的项目 | 预填 `version_command`（docker inspect 容器镜像）、curl command 型健康检查、`docker logs` 日志通道、`tasks.build-index`（长时建模任务，`verify: health`）、指向数据盘的 `resources.disk`、容器/加速器视角 `diagnose.facts`（docker ps/inspect、nvidia-smi，昇腾换 `npu-smi info`）；无 wrapper。实战范例见 [benchmark-case-template-zh.md](benchmark-case-template-zh.md) |

`platform-cli` 模板额外脚手架四个**可执行** wrapper 脚本到 `scripts/`：`paas-status.sh` / `paas-deploy.sh` / `paas-rollback.sh` / `paas-logs.sh`（包平台 CLI / API 的薄封装，`PAAS_TOKEN` 从环境注入）。已存在的同名 wrapper **永不覆盖**——`--force` 只管 manifest，用户改过的 wrapper 一律保留。wrapper 的填写方法与六问调研见 [platform-integration-zh.md](platform-integration-zh.md)。

`ibmc` 模板额外脚手架两个**可执行** wrapper 到 `scripts/`：`ibmc-status.sh`（只读：health / facts / `version_command` 复用）与 `ibmc-install-os.sh`（装机触发：三步 Redfish 调用）。同名已存在 wrapper 同样**永不覆盖**。填写方法见 [ibmc-provision-zh.md](ibmc-provision-zh.md)。

`mysql` / `postgres` 模板各脚手架两个**可执行** wrapper 到 `scripts/`：`mysql-status.sh` + `mysql-backup.sh`、`postgres-status.sh` + `postgres-backup.sh`（status 只读，health / facts / `version_command` 复用；backup 是 APPLY-only 任务，prod 过审批链）。同名已存在 wrapper 同样**永不覆盖**。填写方法见 [db-ops-zh.md](db-ops-zh.md)。

## 7. 辅助命令（init / validate / skill-install / skill-check / feedback）

五个不进工作流执行链路的辅助命令：`init` 脚手架 manifest、`validate` 校验 manifest、`skill-install` / `skill-check` 是 Agent 技能包的写侧与读侧、`feedback` 把 compoundops 本身的问题投递到仓库 issue。它们都不产生 run 记录；除 `validate` 以 manifest 为校验对象外，其余没有 manifest 也能跑。字段与模板语义的对照见第 6 章。

### `compoundops init`

**何时用**：给一个新项目生成 `.ops/project-ops.yaml` 起点。模板从包内复制（不依赖仓库检出，pip 安装后任何目录可用）；十套模板的差异对照见第 6 章"init 模板差异"。**覆盖保护**：目标位置已有 manifest 时拒绝执行（退出码 `3`，报错 `<目标路径> already exists (use --force to overwrite)`），只有显式 `--force` 才覆盖——防止一次误跑 init 抹掉改过的 manifest。

| 参数 | 说明 |
|---|---|
| `--template` | 模板十选一：`default`（默认）/ `empty` / `compose` / `scripts` / `web-service` / `platform-cli` / `ibmc` / `mysql` / `postgres` / `ai-service` |
| `--detect` | 按盘上特征自动选模板（推断来源见下），覆盖 `--template` 的取值 |
| `--force` | 覆盖已存在的 `.ops/project-ops.yaml`（缺省拒绝）；`platform-cli` / `ibmc` / `mysql` / `postgres` 的 wrapper 脚本不受它管——已存在的 wrapper 永不覆盖 |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON（`created`、`template`；`platform-cli` / `ibmc` / `mysql` / `postgres` 另有 `wrappers` 的 created / skipped 清单） |

`--detect` 的推断来源（确定性规则，按序取第一个命中——它是提示而非裁决，选错了用 `--template` 手选）：

1. 项目根存在 `docker-compose.yml` / `docker-compose.yaml` / `compose.yml` / `compose.yaml` → `compose`；
2. `scripts/` 目录下存在 `test.sh` 或 `deploy.sh` → `scripts`；
3. 项目根存在 `nginx.conf` / `package.json` / `pyproject.toml` / `go.mod` / `Cargo.toml` → `web-service`；
4. 都不命中 → `default`。

`platform-cli`、`ibmc`、`mysql`、`postgres`、`ai-service` 永远不会被自动选中——平台 / 带外装机 / 数据库 / 行业垂直接入是显式决定，必须 `--template` 手选。

```bash
# skip-in-doc-test: 会写入 .ops/project-ops.yaml（示例项目已有 manifest，会被覆盖保护拒绝）
$COMPOUNDOPS init --detect
```

预期输出（在新项目里成功时）：

```text
scaffolded /path/to/my-app/.ops/project-ops.yaml (template: scripts)
```

生成后进入第 6 章的工作循环：编辑 → `compoundops validate` → 按报错修正。

### `compoundops validate`

**何时用**：manifest 的即时校验器，第 6 章"编辑→validate→修正"循环的工具侧。无副作用、全量收集问题（一次列出全部而不是停在第一个错；报错样例与读法见第 6 章"校验报错怎么读"）。通过时输出 `<manifest 绝对路径>: OK`、退出码 `0`；另有三种不改变退出码的 `warning:` 建议——声明的 secret 未在当前 shell 设置、`warn_percent` > 100 永不触发、`warn_percent` <= 0 总是触发（第 6 章）。

| 参数 | 说明 |
|---|---|
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON（`manifest` 路径与 `advisories` 建议清单） |

```bash
$COMPOUNDOPS validate
```

预期输出（路径是解析后的 manifest 绝对路径；示例会话的 cwd 在 `examples/image-search`，其 manifest 合法）：

```text
/.../examples/image-search/.ops/project-ops.yaml: OK
```

manifest 缺失时以退出码 `3` 报 `no .ops/project-ops.yaml under <根目录> — run 'compoundops init' to scaffold one`。

### `compoundops skill-install`

**何时用**：把 compound-ops 的 Agent Skills 技能包装到 Claude Code / Codex / Cursor（同一包、三端发现）。三种安装位置：

- **用户级 `--host`**：`claude`（默认）写 `~/.claude/skills`；`codex` 写 `~/.agents/skills`；`cursor` 写 `~/.cursor/skills`；`all` 写 `~/.claude/skills` + `~/.agents/skills` 两处——共享目录 `~/.agents/skills` 被 Codex 与 Cursor 原生读取。
- **项目级 `--project <DIR>`**：写入 `<DIR>/.agents/skills` 与 `<DIR>/.claude/skills` 两处，提交进仓库后同事克隆即得（团队推荐的分发方式，quickstart §1）；`--project` 不带值时 DIR 取当前目录。
- **自定义 `--target <目录>`**：显式技能目录，覆盖 `--host`；与 `--project` 互斥，同时给以退出码 `3` 拒绝。

每次安装都写入 `VERSION` 标记（CLI 版本号）；目标位置的 `compound-ops` 目录已存在时**先删后装**——对已装副本的本地改动会丢失，动手前先 `skill-check` 看 drift。

| 参数 | 说明 |
|---|---|
| `--host` | 用户级安装目标：`claude`（默认）/ `codex` / `cursor` / `all`（写 `~/.claude/skills` + `~/.agents/skills`） |
| `--project` | 装进项目的 `.agents/skills/` 与 `.claude/skills/`（DIR 缺省当前目录）；与 `--target` 互斥 |
| `--target` | 显式技能目录（覆盖 `--host`） |
| `--project-dir` | 目标项目根目录（默认当前目录） |
| `--json` | 输出机器可读 JSON（每个目标的位置、文件清单与版本） |

```bash
# skip-in-doc-test: 写入真实 skill 目录
$COMPOUNDOPS skill-install --host all
```

预期输出：

```text
installed compound-ops skill v0.7.0 to /home/you/.claude/skills/compound-ops (~/.claude/skills)
installed compound-ops skill v0.7.0 to /home/you/.agents/skills/compound-ops (~/.agents/skills)
~/.agents/skills is read natively by Codex and Cursor
then try: 使用 $compound-ops 检查当前项目开发环境
```

### `compoundops skill-check`

**何时用**：升级后（或任何时候）巡检磁盘上已安装的 skill 副本与当前 CLI 包内文件是否漂移——`skill-install` 是写侧，本命令是读侧。检查位置有三类：用户级三个宿主目录（`~/.claude/skills`、`~/.agents/skills`、`~/.cursor/skills`）；项目级（`--project-dir` 下的 `.claude/skills` 与 `.agents/skills`）；以及 Claude Code 插件方式安装的副本——只认 Claude Code 插件根目录（`$CLAUDE_CODE_PLUGIN_CACHE_DIR`，未设则为 Claude 配置目录 `$CLAUDE_CONFIG_DIR/plugins`，再未设则 `~/.claude/plugins`）下 `installed_plugins.json` 里记录的安装，也就是 Claude Code 实际加载的那一份；marketplace 检出目录和插件升级后残留的旧版本目录不在其列。同一目录经多条途径可达只列一次。判定：与包内文件**逐文件字节比对**决定是否漂移，副本的 `VERSION` 标记只决定方向；插件副本没有 `VERSION`，方向由插件清单（`.claude-plugin/plugin.json`）的 `version` 决定，取不到版本时只报"方向未知"。**恒退出码 `0`**——巡检是建议性的，漂移只提醒不报错（quickstart 的升级流程因此能拿它当最后一步验证）。

| 参数 | 说明 |
|---|---|
| `--project-dir` | 目标项目根目录（默认当前目录；决定项目级检查位置） |
| `--json` | 输出机器可读 JSON（`cli_version`、逐位置 `locations`——每条带 `kind`（`user` / `project` / `plugin`）、`overall`） |

```bash
$COMPOUNDOPS skill-check
```

预期输出（示例会话的 HOME 是文档测试的干净沙箱，没有已装副本）：

```text
skill check (cli v0.7.0):
no installed skill copies found — remedy: compoundops skill-install --host all
overall: not installed
```

装过副本时的行样式（截取）：

```text
skill check (cli v0.7.0):
  /home/you/.claude/skills/compound-ops   match (v0.7.0)
  /home/you/.agents/skills/compound-ops   cli newer (v0.7.0 > v0.5.0, 2 differing) — remedy: compoundops skill-install --host all
  /home/you/.claude/plugins/cache/compound-ops/compound-ops/0.5.0/skills/compound-ops   [claude code plugin]   cli newer (v0.7.0 > v0.5.0, 2 differing) — remedy: claude plugin update compound-ops@compound-ops
overall: needs attention
```

**输出怎么读**：每行一个副本，五种状态——`match`（与包内一致）；`cli newer`（CLI 更新，重装即可，remedy 已印在行尾）；`skill newer`（副本更新，先升级 CLI 再重装）；`modified locally`（同版本但文件被本地改过）；`differs, direction unknown`（无版本标记或标记不可解析，先把 CLI 升到匹配的 tag）。差异计数按 missing / differing / extra 三类给出。`overall` 聚合：全部 `match` 才是 `ok`，否则 `needs attention`，一处副本都没有则 `not installed`。Claude Code 插件安装的副本行内带 `[claude code plugin]` 标记，remedy 是 `claude plugin` 命令而非 `skill-install`：CLI 较新时为 `claude plugin update compound-ops@compound-ops`（`update` 没有会话内的 `/plugin` 形式）；同版本但文件不同则为先卸载再安装（`update` 在最新版本上不会重装）；插件较新时同样先升级 CLI。对插件副本跑 `skill-install` 修不好它，只会多装出重复的一份。

### `compoundops feedback`

**何时用**：把 compoundops 本身的问题（bug 或改进建议）投到仓库的 issue tracker——人或 agent skill 都可以发。`--title` / `--body` 必填：缺失由 argparse 层拒绝、传空白串由 CLI 校验拒绝，两者都退出码 `2`（两类退出码 `2` 怎么区分见第 8 章末条 FAQ）。

**outbox 兜底语义（重点）**：投递**永不因远端问题失败**——没有 token、离线、tracker 报错时，草稿自动存进 `~/.compoundops/feedback/outbox/`（home 随 `$COMPOUNDOPS_HOME`），**退出码仍为 `0`**；人读输出指明失败原因与草稿路径，修好原因后原样重跑同一命令即可。其余语义（对照 README Feedback 节核实）：**按 open issue 标题精确去重**——命中则在既有 issue 上加一条 +1 评论而不是新开；正文自动追加**环境脚注**（compoundops 版本 / Python / OS / 项目名 / 时间；`--command` 与 `--run-id` 只写进脚注）；标题、正文与命令先过**脱敏**——`glpat` / `glptt`、`ghp_` 等 GitLab 与 GitHub 令牌形状，以及 manifest `secrets` 声明的变量值，一律替换为 `***REDACTED***`。**默认投到 GitHub Issues**（目标仓库 `kufeng76/compound-ops`）：令牌取 `$COMPOUNDOPS_GITHUB_TOKEN` > `~/.compoundops/feedback.yaml` 的 `token:`；没有令牌时落 outbox 草稿。想借用本机已登录的 `gh` CLI，在同一文件写一行 `use_gh: true`（一次性显式开启；这是一次授权，agent 不应替用户擅自配置）。要用 GitLab，则声明 `provider: gitlab` 并给出 `gitlab_url` / `project_path`——只写这两个键而不写 `provider` 时也按 GitLab 处理（兼容旧配置），此时令牌取 `$COMPOUNDOPS_GITLAB_TOKEN`。`labels` 可在配置文件覆盖。缺令牌或（GitLab 下）缺目标都走 outbox 兜底，原因里会点名缺的是哪项。令牌权限与轮换建议见 `docs/security-model.md` §8。

`~/.compoundops/feedback.yaml` 的字段：

| 键 | 说明 |
|---|---|
| `provider` | `github`（默认）或 `gitlab`。不写时：出现 `gitlab_url` / `project_path` 则按 GitLab 处理（兼容旧配置），其余按 GitHub |
| `github_repo` | 目标仓库 `owner/repo`，默认 `kufeng76/compound-ops` |
| `token` | 所选 tracker 的令牌；同 provider 的环境变量优先级更高 |
| `use_gh` | `true`：没有令牌时借用本机已登录 `gh` CLI 的令牌（仅 GitHub 生效） |
| `gitlab_url` / `project_path` | GitLab 实例地址与 `组/项目` 路径（`provider: gitlab` 时必填） |
| `labels` | 附加的 issue 标签，默认 `[agent-feedback]` |

| 参数 | 说明 |
|---|---|
| `--title` | issue 标题，必填非空；**去重键**——与既有 open issue 标题精确匹配 |
| `--body` | issue 正文，必填非空；环境脚注自动追加 |
| `--kind` | `bug`（默认）/ `suggestion`，转为 issue label |
| `--run-id` | 相关的 `.ops/runs/<run-id>`，只进脚注 |
| `--command` | 失败或未达预期的 compoundops 命令，只进脚注 |
| `--project-dir` | 目标项目根目录（默认当前目录；决定脚注里的项目名与 secret 脱敏取值） |
| `--json` | 输出机器可读 JSON |

```bash
# skip-in-doc-test: 向真实 GitLab 发送 issue（离线时会在真实 HOME 落 outbox 草稿）
$COMPOUNDOPS feedback --title "deploy plan output lacks image digest" \
    --body "plan 预览里只列脚本名，看不到将发布的镜像 digest。" --kind suggestion
```

预期输出（三种结局，退出码都是 `0`）。投递成功：

```text
issue #42 filed: https://github.com/kufeng76/compound-ops/issues/42
```

标题精确命中既有 open issue 时改为追加评论：

```text
duplicate of #41 — added a +1 comment: https://github.com/kufeng76/compound-ops/issues/41
```

离线或令牌失效（过期 / 被吊销）时落 outbox 草稿：

```text
submission failed (401 — token invalid or expired; check $COMPOUNDOPS_GITHUB_TOKEN or `token:` in feedback.yaml)
draft saved to /home/you/.compoundops/feedback/outbox/20261016-093000-deploy-plan-output-lacks-image-digest.md — fix the cause above, then re-run compoundops feedback
```

## 8. 排错 FAQ

每条按 **症状（真实报错原文）→ 原因 → 处置** 展开；样例输出来自真实运行，`/...` 与 `<...>` 为因机器而异的部分。通用入口：任何一次运行失败，先看 run 记录五件套（第 3 章末"运行记录解剖"）——`status` 定结局、`summary.md` 看叙事与 resolution、`evidence/` 看原始证据、`commands.log` 核对到底执行过什么。

### 1. `error: invalid manifest ... (N issue(s)):` —— 校验失败怎么读

症状（真实样例，退出码 `3`，stderr）：

```text
error: invalid manifest /.../my-app/.ops/project-ops.yaml (3 issue(s)):
  - environments.dev.env: must be a mapping of VAR=value
  - services.api.helth: unknown field
  - services.api.host: unknown host role 'gpu-node' (defined roles: none)
```

原因：manifest 结构或引用校验未过。校验是**全量收集**式的——`N issue(s)` 与逐条 `  - ` 列表一次给出全部问题，每条以字段路径定位（代替行号）。三类高频：**unknown field**（键拼错或多写，位置由字段路径给出；顶层拼错还会附全部合法键）；**env 映射写错**（`environments.<名>.env` 必须是 `VAR: 值` 的 mapping 且值为字符串，写成标量即 `must be a mapping of VAR=value`）；**unknown host role**（服务 `host:` 引用的角色没有任何环境定义过，报错附已定义角色清单，没有则 `none`）。

处置：按条目逐个修，改完 `compoundops validate` 直到 `<路径>: OK`；字段语义查第 6 章。health 缺必填键、保留任务名等更多样例见第 6 章"校验报错怎么读"。

### 2. `cannot parse ...: manifest must be a YAML mapping`

症状：`error: cannot parse /.../.ops/project-ops.yaml: manifest must be a YAML mapping`（退出码 `3`）。

原因：顶层结构写错——manifest 顶层必须是 mapping（`键: 值`），写成了顶格列表（如 `- project`）或纯标量。若是缩进、未闭合等 YAML 语法错，同一前缀后面跟的是 yaml 库的详细错误而不是这句。

处置：把顶层改为 mapping（合法键见第 6 章顶层字段表）；或从 `compoundops init` 的模板起步——十套模板全部开箱通过校验（第 6 章），结构错误无从发生。

### 3. `no runs recorded under .ops/runs yet`

症状：`runs list` 打印这行时**退出码是 `0`**（提示，不是错误）；同一局面下 `compoundops learn`（不带 `--run` 时取最新一条 run）报 `error: no runs recorded under .ops/runs yet`，退出码 `3`。

原因：`.ops/runs/` 为空——新 clone、还没跑过任何工作流、或历史刚被 prune 清理；也可能是 `--project-dir` 指错了项目根（run 历史按项目目录存在；`runs` 纯读 `.ops/runs/`，不需要 manifest）。

处置：先在正确的项目根跑 `runs list`；`--project-dir` 必须写在子命令之前（`compoundops runs --project-dir <dir> list`，第 4 章）。确实没有历史时先跑一次只读工作流（如 `inspect`）即产生记录。`runs show <未知 id>` 同样以退出码 `3` 报 `unknown run '<id>' — find ids with `compoundops runs list``。

### 4. 总评 DEGRADED 但服务全部正常——磁盘水位告警

症状：`health` / `verify` 总评 DEGRADED（退出码 `0`），逐服务全部 READY，`!` 行是磁盘告警：`! disk usage 91% on . (threshold 85%)`。

原因：DEGRADED 不只看服务——依赖不可达与磁盘水位告警同样降级。不声明 `resources` 时只有一条默认规则：`df -h .` @ 85%——`.` 是命令执行位置所在的文件系统（local 环境即项目根；`type: ssh` 环境是 `env.workdir` 所在盘）。跳板机或共享 home 分区占用高时，与服务无关的文件系统超线也会把总评拉成 DEGRADED。

处置：看告警行里的路径与阈值，判断是不是与服务相关的盘。与服务真正相关的数据盘用 `resources.disk` 按路径定向声明（每条 `path` + `warn_percent`，health / inspect 对每条规则各跑一次 `df`）；无关路径不声明、不误伤；共享盘水位确实高就清理或调阈值。语义与边界（`warn_percent` > 100 永不触发，<= 0 总是触发）见第 6 章"可选观测键"。

### 5. SSH 环境上的命令失败怎么排查

症状：`type: ssh` 环境里探测 FAIL 或部署失败，服务详情如 `api: FAILED — exit=255 ...`（255 是 ssh 自身的连接/认证失败码），部署输出里是 ssh 报错。

原因：连接面（host / user / port 写错、密钥不可用、网络不通）或远端面（`workdir` 不存在、远端缺依赖）失败。manifest 只存 host / user / port / workdir，凭据不落盘——密钥来自 ssh-agent / `~/.ssh/config`；未声明 `password_env` 时连接固定带 `ssh -o BatchMode=yes`（不能交互输密码），声明了则改走密码认证（见第 6 章「密码认证」小节：`EDGE_SSH_PW` 之类变量未 export 时，命令不发起 ssh 并直接报错）。

处置：（1） 核对 manifest 的 `host` / `user` / `port` / `workdir`；（2） 手工验证连通：`ssh -o BatchMode=yes <user>@<host> true`，通了再 `cd <workdir>` 验证目录；（3） 按证据定位：`commands.log` 每行带主机与退出码，deploy / test 失败看 `evidence/*-output.txt` 全量输出，health 细节看 `evidence/health.json`；（4） 需要系统性采集时跑 `diagnose`。退出码对照：255 → 连接或认证失败；127 → 远端找不到命令；其余 → 远端命令自己的退出码。

### 6. 经验召不回（recall 查不到明明相关的经验）

症状：库里明明有相关经验，`recall` 却输出 `no matching experiences (only verified ones are recalled by default)`。

原因：recall 是**规则打分、不是语义检索**（规则全文见第 5 章）——task 精确相等、component 双向子串重叠、symptom / tag 词匹配、keyword 逐词命中；查询词与经验 frontmatter 里 symptom / component 的**既有拼写**对不上就拿不到分，而 0 分不返回。另有两个更基本的原因：经验还是 candidate（默认只召回 verified）；经验已 deprecated（任何池都不返回）。

处置：先 `compoundops experience list`（带 `--status candidate` 看候选）确认库里实际有什么、symptom / component 的确切拼写，再用同样的词 `--symptom` / `--component` / `--keywords` 重查；想看未审核候选加 `--include-candidates`（候选仅展示，preflight 永不执行）。中英混拼是常见的召不回原因——经验里写 `vector-search`，只查"向量检索"是匹配不上的。

### 7. 文档说的行为本机没有——版本太旧

症状：手册或 skill 里描述的命令 / 字段在本机不存在，例如 `compoundops runs list` 报 argparse 的 `invalid choice: 'runs'`（退出码 `2`，与策略拦截的区分见下一条）。

原因：本机装的是旧版。`runs` / `skill-check` 等是 v0.6.0 引入的；本手册与 skill 跟随当前 tag。

处置：`$COMPOUNDOPS --version` 自查（手册封面声明对应版本）。不一致按 quickstart"升级到新版本"操作：换新 tag 重装 CLI → 重装 skill（用户级 `skill-install --host all`；项目级的由维护者重跑 `skill-install --project` 后统一提交）→ `skill-check` 确认两端一致（`overall: ok`）。

### 8. 退出码 `2` 一定是被安全策略拦截吗——也可能是命令行用法错误

症状：命令以退出码 `2` 结束，但输出与第 1 章退出码表的"被安全策略拦截"对不上。实测两类（均在 stderr，退出码都是 `2`）。

用法错误——argparse 层。`$COMPOUNDOPS runs list --project-dir .`（`--project-dir` 误放在子命令之后）的真实输出：

```text
usage: compoundops [-h] [--version] {inspect,...,experience} ...
compoundops: error: unrecognized arguments: --project-dir .
```

`$COMPOUNDOPS runs --bogus` 同样退出码 `2`，报 `compoundops runs: error: the following arguments are required: runs_command`。

策略拦截——安全层。如 `--mode read` 下跑 deploy，或受保护环境 APPLY 未带 `--approve`：

```text
environment 'prod' is protected: APPLY requires explicit human approval — pass --approve only after the user approved the plan
```

原因：退出码 `2` 由两个来源共用——CLI 源码头部的契约注记即 "blocked by safety policy / **argparse usage error**"，argparse 对用法错误自身的约定也是 2；第 1 章退出码表描述的是安全侧语义，未覆盖 argparse 侧。

怎么区分：**用法错误**的输出以 `usage:` 行开头，`error:` 点名参数或缺失的子命令（`unrecognized arguments` / `the following arguments are required` / `invalid choice`）；**策略拦截**没有 usage 行，正文点名模式门或审批门（`workflow '...' requires --mode plan or higher (got read)`、上例的 `environment '...' is protected: APPLY requires ...`）。

处置：用法错误按 usage 提示改命令——`runs` / `experience` 的 `--project-dir` 写在子命令之前（第 4 章），拿不准的 flag 对照第 7 章各命令的参数表；策略拦截按第 1 章安全模式与审批门处理（提升 `--mode`，受保护环境等人批准后传 `--approve`）。

### 9. `submission failed (401 — ...)` —— feedback 报 401 / 403 / 404 怎么办

症状（真实输出）：``submission failed (401 — token invalid or expired; check $COMPOUNDOPS_GITHUB_TOKEN or `token:` in feedback.yaml)``，随后 `draft saved to ...`，退出码 `0`。

原因：`$COMPOUNDOPS_GITHUB_TOKEN` 或 `feedback.yaml` 的 `token:` 值无效（过期、被吊销）。同属兜底范畴的还有两种：`403`——令牌对目标仓库没有开 issue 的权限（fine-grained 令牌需要 **Issues: Read and write**）；`404`——`github_repo` 写错，或私有仓库对看不见它的令牌也报 404。GitLab（`provider: gitlab`）下的对应原因是 `project_path` / `gitlab_url` 写错，或令牌对该项目无权限。

处置：草稿已落在 outbox，换一个有效令牌（或修正 `github_repo`）后**原样重跑同一命令**即可投出。完全没配令牌时草稿原因为 `no token — set ...`；GitLab 下没配目标时为 `no feedback target — set gitlab_url and project_path ...`——按提示在 `~/.compoundops/feedback.yaml` 补齐后重跑。

### 10. 组织安全基线怎么配（`$COMPOUNDOPS_SAFETY_BASELINE`）

v0.13.0 起支持组织级安全基线：一台机器一个环境变量指向策略文件（组织用 MDM / dotfiles 仓库统一下发），对**该机器上所有项目**生效：

```yaml
version: "2026-10-22-01"     # 任意标签，写入每条 run 记录（run.yaml 的 safety_baseline）
read_only_extra:             # 组织标准只读探测：READ 模式放行（精确匹配，
  - kubectl get pods         #   与 manifest 的 read_only_commands 同等待遇）
deny:                        # 全命令行 glob（fnmatch）：任何模式（含 apply）一律拒绝
  - 'mkfs*'
  - 'shutdown*'
```

**项目只能收紧、不能放松**：`deny` 在所有模式逻辑之前检查，manifest 没有任何字段能触碰它——把被拒命令写进 `read_only_commands` 也无效。被拒命令的结果带 `denied by org safety baseline: rule '<模式>'`（记入 commands.log 与 evidence）。变量未设置时特性关闭（行为与历史版本一致）；**设置了但文件缺失/损坏则所有工作流直接退出 `3`**——坏基线绝不静默忽略。留痕：`run.yaml` 的 `safety_baseline` 字段 + commands.log 的逐命令 host/status,「哪个基线版本放行了哪条命令」可回溯。安全模型详见 security-model §3。

## Windows

本地项目自动使用当前系统。在 Windows PowerShell 5.1 中可用
`compoundops init --template empty` 从空清单开始。默认模板中的 MySQL、Redis、
示例进程和 HTTP 地址都需要按项目修改。使用 `inspect --json` 核对事实和各项状态。系统、磁盘和内存全部无法采集时，
inspect 返回 1 并记录错误。仅缺少 Python 或示例服务不会触发该错误。

SSH 默认面向 POSIX 系统。Windows 操作端管理 Linux 时，保留 Linux 路径和命令，
使用系统 OpenSSH 和密钥认证。Windows 操作端关闭连接复用，不支持
`password_env`。Windows 目标需有可用的 `powershell.exe`，无需安装 CompoundOps。
在 SSH 环境或 `hosts` 下的角色声明 `platform: windows`。角色可用
`platform: posix` 覆盖环境设置。示例见[混合环境](architecture.md#windows-targets)。

```yaml
project: {name: example}
environments:
  dev: {type: local}
  test:
    type: ssh
    host: win-test
    platform: windows
    workdir: 'C:\Project Files\app'
services:
  events:
    health:
      type: command
      command: "if ((Get-Service -Name EventLog).Status -ne 'Running') { exit 1 }"
    logs:
      paths: ['logs\app.log']
test:
  command: '& .\scripts\test.ps1'
```

本例假设 dev 也在 Windows 上。用项目自己的服务名和脚本替换示例。服务停止或
不存在时健康检查失败。进程按可见命令行匹配 .NET 正则，端口检查连接本机，
日志读取 UTF-8 文件末 50 行，磁盘检查使用本地盘符。内置探针会解析带空格和
方括号的路径。自定义 PowerShell 命令遇到方括号目录时，建议将绝对路径传给
`-LiteralPath`。脚本和经验预检按原文执行，Bash 包装脚本需要自行提供 PowerShell
等价版本。命令以非交互方式运行，标准输入用于传输请求。READ 模式下自定义
日志命令和诊断命令需在 `read_only_commands` 中列出完整命令，并审查其只读性。
