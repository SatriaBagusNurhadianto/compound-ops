# CompoundOps 十分钟上手

目标：**安装 → 第一次健康检查 → 学会给新项目生成 manifest**。示例项目的
所有命令都在本地模拟环境运行，只读、安全、可重复。

| 步骤 | 耗时 |
|---|---|
| 1 安装 CLI + Skill | ~2 分钟 |
| 2 体检示例项目 | ~5 分钟 |
| 3 给"你的项目"生成 manifest | ~3 分钟 |

## 0. 前置条件

- Python ≥ 3.10（`python3 --version` 确认）
- 已安装 Claude Code（桌面版或 CLI）
- 能访问 GitHub（安装 CLI 用）

## 1. 安装（~2 分钟）

**安装 CLI** —— 从 PyPI 安装：

```bash
pip install cumulops
```

备用：从 [GitHub Releases](https://github.com/kufeng76/compound-ops/releases) 下载 wheel 后 `pip install cumulops-*.whl`。
验证安装（从仓库源码运行时，先让 `COMPOUNDOPS` 指向仓库的解释器；pip
安装的用户保持默认即可）：

```bash
COMPOUNDOPS="${COMPOUNDOPS:-compoundops}"
$COMPOUNDOPS --help
```

**安装 Skill**（让 Agent 工具能用自然语言驱动；Claude Code / Codex / Cursor
共用同一个技能包，格式遵循开放的 Agent Skills 标准）：

```bash
# 三端一次装全（写入 ~/.claude/skills + ~/.agents/skills）
compoundops skill-install --host all
```

团队推广的推荐方式是**随项目仓库分发**——在项目根目录执行一次并提交，
同事克隆后无论用哪家工具，技能自动就位：

```bash
# cd <你的项目> 后执行；提交 .agents/skills 与 .claude/skills 两个目录
compoundops skill-install --project
```

**只用 Claude Code？也可以装成插件。** 同一个 skill 以插件形式发布在本仓库，
由 Claude Code 负责保持更新：

```text
/plugin marketplace add kufeng76/compound-ops
/plugin install compound-ops@compound-ops
```

两种方式任选。`skill-install` 同时适用于 Codex 和 Cursor；插件方式仅限
Claude Code。

然后对 Agent 说一句试试：

> 使用 $compound-ops 检查当前项目开发环境

### 升级到新版本

发新版只打新 tag、不改写旧 tag。升级顺序：先更 CLI、再重装 skill：

```bash
pip install --upgrade cumulops
```

```bash
compoundops --version && compoundops skill-install --host all
```

项目级分发的 skill（`--project` 提交进项目仓库的那份）由维护者在各项目里
重跑 `compoundops skill-install --project` 后统一提交升级。

升级完成后验证两端一致（看输出 `overall: ok` 即正常；该命令本身恒 exit 0，
漂移也只是提醒不报错）：

```bash
$COMPOUNDOPS skill-check
```

如果你是通过 Claude Code 插件安装的，skill 由 Claude Code 自身管理更新、无需跑
`skill-install`，升到新版本用 `claude plugin update compound-ops@compound-ops`。
`skill-check` 同样会检查这份副本（标注 `[claude code plugin]`），发现漂移时给出
修复用的 `claude plugin` 命令——这时再跑 `skill-install` 只会多装出重复的一份。

## 2. 体检示例项目（~5 分钟）

示例项目是一个模拟的"以图搜图"系统（api / vector-search / nginx /
mysql-redis-kafka），状态全部是本地文件，跑多少遍都安全。先取一份仓库：

```bash
git clone https://github.com/kufeng76/compound-ops.git compound-ops && cd compound-ops
```

```bash
cd examples/image-search
```

模拟环境先"开机"（中间件就绪 + 安装 CANN 运行环境）：

```bash
sh scripts/provision.sh
```

环境体检——看这台"机器"上跑着什么、依赖是否健康：

```bash
$COMPOUNDOPS inspect --env test
```

服务健康检查——三个服务逐个探测，给出 READY/DEGRADED/FAILED 和证据：

```bash
$COMPOUNDOPS health --env test
```

每条命令都会在 `.ops/runs/<run-id>/` 留下运行记录（状态、命令日志、证据），
`summary.md` 是给人看的总结。

翻一翻这些历史——`runs list` 列出运行、`runs report` 汇总最近一周（成功率、
部署时间线、失败原因、经验召回情况），`runs show <run-id>` 看单次详情：

```bash
$COMPOUNDOPS runs list
```

```bash
$COMPOUNDOPS runs report
```

```bash
# skip-in-doc-test: run-id 以 runs list 的实际输出为准
$COMPOUNDOPS runs show run-20261015-091525-a360
```

运行目录会一直累积。清理是"先列后删"：`runs prune --keep 100` 只会列出将
删除的内容，确认无误后加 `--yes` 才执行（进行中的运行永不清理）：

```bash
$COMPOUNDOPS runs prune --keep 100
```

回滚预览——默认 plan 模式只展示将执行的命令，不会真的回滚：

```bash
$COMPOUNDOPS rollback --env test
```

自定义任务——建库/回填这类项目自有作业，在 manifest 里声明后用 `run`
执行，同样的门禁与留痕：

```bash
# skip-in-doc-test: 自定义任务按项目声明执行
# 项目在 .ops/project-ops.yaml 里声明了 tasks: build-index 之后：
$COMPOUNDOPS run build-index --env test --mode apply
```

## 3. 给"你的项目"生成 manifest（~3 分钟）

manifest（`.ops/project-ops.yaml`）是 CompoundOps 认识一个项目的唯一方式。
最省事的接入方式是对 Claude Code 说：

> 帮我把这个项目接入 compoundops

Skill 会先探测项目类型、再问你环境/服务/健康检查/已有脚本，然后迭代校验
直到通过。手动等价流程是：

```bash
cd ../..
mkdir my-app && cd my-app
cp -r ../examples/image-search/scripts .   # 示例：假设你的项目已有 scripts/
```

```bash
$COMPOUNDOPS init --detect
```

`--detect` 会根据 docker-compose.yml / scripts/ 等特征推荐模板（也可用
`--template compose|scripts|web-service|platform-cli|ibmc|mysql|postgres|ai-service|empty` 手选）。编辑
`.ops/project-ops.yaml` 填入真实的环境、服务与脚本后，校验：

```bash
$COMPOUNDOPS validate
```

通过后做一次只读冒烟（真实项目里）：

```bash
# skip-in-doc-test: 需要真实项目的环境
$COMPOUNDOPS inspect --env dev
```

接入原则：**复用项目已有的 test/deploy/rollback 脚本，不发明新自动化**。

## 加餐：看一次"经验拦截"

Demo C 展示 CompoundOps 的核心价值——一次故障沉淀为经验后，下次同类部署
在执行前被自动拦截：

```bash
cd ../examples/image-search && sh demos/run-all.sh
```

（Demo A 部署门禁 / Demo B 故障诊断 / Demo C 经验复用，全程本地模拟。）只想看
核心那一幕，直接 `sh demos/run-demo-c.sh`；它只需要 POSIX shell、`python3` 和
compoundops 本身——`compoundops` 不在 PATH 上时（pip `--user`、venv 安装常如此），
脚本会自动回退到 `python3 -m compoundops`。

## 目标环境在 PaaS/运维平台上？

部署目标不在 SSH 主机、而在 PaaS 平台或专有运维管理平台的项目，用
`--template platform-cli` 脚手架——manifest 之外还会直接生成四个可执行的
`scripts/paas-*.sh` wrapper 骨架（改 API 地址 / 鉴权 / 应用名三处即可用）；
其余按平台接入指南操作（六问调研、字段映射）：
[docs/platform-integration-zh.md](platform-integration-zh.md)。

## 要通过 iBMC 远程装系统？

给华为服务器（iBMC / Redfish）远程装操作系统的场景，用
`--template ibmc` 脚手架——manifest 之外直接生成两个可执行 wrapper
（`scripts/ibmc-status.sh` 只读状态 + `scripts/ibmc-install-os.sh` 装机触
发），lab / prod 双环境，prod 走审批链。接入流程（调研映射、只读优先、
审批门）见 [docs/ibmc-provision-zh.md](ibmc-provision-zh.md)。

## 要做数据库实例运维（MySQL / PostgreSQL）？

给 MySQL / PostgreSQL 实例做状态巡检与备份，用 `--template mysql` /
`--template postgres` 脚手架——各生成两个可执行 wrapper（`*-status.sh`
只读状态 + `*-backup.sh` 备份任务），lab / prod 双环境，prod 走审批链。
接入流程（调研映射、只读优先、备份审批门）见
[docs/db-ops-zh.md](db-ops-zh.md)。

## 要做 AI/算法服务运维？

模型 Web（容器交付）+ 远端推理/提取服务 + 向量库形态的项目，用
`--template ai-service` 脚手架——预置 curl command 型健康检查、`docker logs`
日志通道、`docker inspect` 版本采集、容器/加速器（GPU/NPU）视角 diagnose
facts、长时建模任务（`verify: health`）与数据盘涨盘规则。该形态的实战范例
（接入耗时、拦截过什么事故）见
[docs/benchmark-case-template-zh.md](benchmark-case-template-zh.md)。

## 下一步

- **使用与操作手册（命令参考 / 退出码 / manifest 字段 / FAQ）**：[docs/manual-zh.md](manual-zh.md)
- **团队推广 checklist（接入 SOP / 团队约定 / 成效指标 / 常见坑）**：[docs/adoption-checklist-zh.md](adoption-checklist-zh.md)
- **标杆案例模板（一页/项目，含 reid-eval-pilot 真实示例）**：[docs/benchmark-case-template-zh.md](benchmark-case-template-zh.md)
- 安全模型（READ/PLAN/APPLY、生产审批门、脱敏）：[docs/security-model.md](security-model.md)
- 架构与范围：[docs/architecture.md](architecture.md)
- 经验闭环规范：[docs/experience-loop.md](experience-loop.md)

## Windows PowerShell

安装 CLI 后，在 Windows PowerShell 5.1 中打开空目录，执行以下本地检查。上面的
image-search 示例依赖 Bash。

```powershell
compoundops init --template empty
compoundops validate
compoundops inspect --env dev --json
```

检查输出中的系统、磁盘和内存。默认模板还会检查示例服务，未安装时可能显示失败。
inspect 退出码 0 代表采集流程完成。系统、磁盘、内存全部不可用时退出码为 1。
通过 SSH 管理 Linux 时，保留默认 POSIX 目标，
使用 OpenSSH 密钥和 Linux 路径。Windows SSH 目标需在环境或主机角色上声明
`platform: windows`，详见[手册](manual-zh.md#windows)。
