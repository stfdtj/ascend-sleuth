# collectors（客户现场采集器）

Analyzer 读已经拿到的日志和数据；Collector 负责把缺的那一份数据从客户现场拿回来。两类工具共用一条链：

```
collector（现场采集） → 返回文件 → analyzer（离线提取事实） → agent 判断
```

采集器只交付脚本、依赖和执行说明，**不在诊断会话里执行，也不访问客户环境或公网**。由工程师把文件发给客户，客户在目标机执行并回传结果。

## 目录

```text
scripts/collectors/
├── cli.py                  list / show / bundle 三个入口
├── registry.py             采集器清单（用途、环境、权限、影响、返回文件）
├── ascend-dump/            环境采集脚本
└── cpu-host/               CPU 和网卡采集脚本与依赖
```

[iBMC 采集说明](collectors/instructions/ibmc-dump.md)和[昇腾日志采集说明](collectors/instructions/ascend-logs.md)随对应采集包交付。

`cpu-trace` 使用 Analyzer 侧已保留的 `cpu_trace_collect.sh`，不复制第二份。其余脚本在各自的采集器目录下。

## 清单

| 名称 | 类型 | 成本 / 审核 | 采什么 | 返回 | 后续分析 |
|---|---|---|---|---|---|
| `env-snapshot` | 脚本 | 低，只读 | 系统、驱动/固件、CANN、NPU、环境变量、进程启动环境、rank table、HCCL 链路 | `snapshot-<host>.json` | `ascend-dump-analyzer` |
| `cpu-trace` | 脚本（root） | 高，需工程师审核 | Host ftrace、系统快照、NUMA/NPU 拓扑、进程/线程快照 | `cpu_trace_*.tar.gz` | `cpu-host-performance` |
| `network-evidence` | 脚本 | 中，只读但读中断通常需要 root | 网卡到 PCI/NUMA、MSI IRQ、affinity、队列、RPS/XPS、ethtool | `network-window.json` | 直接读 JSON，按采集窗口对照 CPU 调度数据 |
| `cpu-power-audit` | 脚本 | 低，只读 | CPUFreq 策略、governor、策略/硬件上限、实际频率采样 | `cpu-power-audit.json` | agent 直接读 |
| `ibmc-dump` | 人工 | 低，带外操作 | iBMC 一键收集（带外） | 含 `dump_info/` 的压缩包 | `ibmc_analyzer` |
| `ascend-logs` | 人工 | 低，只读 | plog、dmesg、npu-smi、框架/rank 日志 | 日志包与文本 | `issue-analyzer` |

`network-evidence` 与 `cpu-power-audit` 目前没有自动消费的适配器，输出由诊断 agent 直接读；这是有意的：先把证据拿回来，不为它们各写一个分析器。

Profiling 数据采集没有新增脚本：性能类数据缺口继续按 [`msprof-collect-parse`](../../references/tools/msprof-collect-parse.yaml) 等先验词条给命令；这里列出的采集器补充环境、Host、BMC 与日志侧证据。

## 必要性判断

推荐采集前先判断五件事：缺的具体证据、已有材料能否满足、是否改变候选判断、有没有更便宜的替代、耗时与权限与业务影响。默认用已有证据和轻量采集。全量 Profiling、长时间 Trace、大规模集群采集等高成本操作，说明必要性并经工程师审核后才推荐。

`registry.py` 的 `cost` 与 `approval_required` 是这条规则的机器面，`list --json` 与 `show --json` 都会带出。高成本采集进包时，上下文必须同时提供必要性说明与工程师授权，否则生成的是「待确认」包，不给可执行命令。`cpu-trace` 等高成本采集也不能用无上下文的 `bundle` 直交，工具会拒绝这类调用。

完整决策规则在 [采集器选择与交付规则](../../skills/diagnose/references/collector-dispatch.md)。

## 使用

```bash
# 这台机器上有哪些采集器
python3 scripts/collectors/cli.py list
python3 scripts/collectors/cli.py list --json

# 看一个采集器的完整交付说明（脚本路径、用途、环境、命令、权限、影响、返回文件）
python3 scripts/collectors/cli.py show env-snapshot
python3 scripts/collectors/cli.py show env-snapshot --json

# 准备一个采集器的目录（不生成 ZIP，兼容旧用法）
python3 scripts/collectors/cli.py bundle network-evidence --out-dir "<工程师可访问的新目录>" --json

# 生成可交付的单个 ZIP：一个或多个采集器，README 是客户操作指南
python3 scripts/collectors/cli.py bundle env-snapshot network-evidence \
  --out-dir "<工程师可访问的新目录>" --context "<上下文 JSON>" --zip --json
```

从 Sleuth 检出目录运行上述命令。Windows 可用 `python`。`bundle` 只在本地复制文件、写说明和压缩，不执行采集，不访问网络。输出目录接受新目录或空目录。

单采集器 ZIP 的文件在根目录；多采集器 ZIP 放在 `collectors/<采集器名>/` 下，避免同名文件冲突。ZIP 根目录固定有 `README.md` 与 `collector.json`。

客户用 `README.md` 执行并回传；工程师用 `collector.json` 核对采集器清单、命令、用途、适用环境、权限、影响、产物与文件 SHA-256。`collector.json` 随 ZIP 下发，只放客户交付需要的信息，不写仓库来源、commit 历史、许可或内部审计；其中的 `version` 只是版本标识（上游短 commit），不是完整来源记录。客户不需要修改。

客户 `README.md` 只写操作：采集内容、前置条件、环境检查、执行步骤、参数说明、耗时/资源/影响/安全、结果检查、打包回传和失败处理。它不写诊断假设、证据缺口、采集必要性、跳过理由、Analyzer 选择或内部审批。

工程师内部审计写到同目录的 `collector-audit.json`，不放进 ZIP，也不随交付文件发送。审计文件保留完整上下文、跳过/延迟理由、`consumer`、`verification`、`notes`、授权记录、工程师本地绝对路径等内部信息；CLI 的 `internal_audit` 指向它。

## 上下文 JSON

`--zip` 必须带 `--context`。必填 `purpose`、`hypothesis`、`evidence_gap`、`target`；可选 `environment`、`time_window`、`existing_evidence`、`already_collected`、`decisions`、`params`、`justifications`、`approvals`。字段写法与示例在 [采集器选择与交付规则](../../skills/diagnose/references/collector-dispatch.md) 的「生成 ZIP 采集包」。

关键行为：

- `already_collected` 里的采集器被排除，理由只写内部审计；客户 README 不展示跳过项。
- `decisions` 里的 `skipped`、`deferred`、`needs_confirmation` 必须写理由；跳过或延迟的采集器不进包，理由保留在内部审计。
- `needs_confirmation` 的采集项不给可执行命令：`missing` 列出缺的执行条件，补齐后重新打包。
- 高成本采集（如 `cpu-trace`）需要必要性说明（`justifications` 或 `params.<name>.justification`）与授权（`approvals` 或 `params.<name>.approval`），否则同样标为待确认。
- 低/中成本采集器不强制 `justification`；内部审计只记录上下文里实际提供的内容。工程师答复中的「为什么推荐」由 Agent 结合 `purpose`、`evidence_gap`、`outputs` 和 `consumer` 写，不把空字段当成已论证。

## 推荐给工程师时带什么

从 `show --json` 取实际源文件路径、`customer_command` 与 `files[].exists`。`show` 的单采集器命令只用于核对；`--zip` 包内命令以生成的 `README.md` 为准。用 `bundle --zip` 生成一个 ZIP，把 `zip`、`collectors[].status`、`internal_audit` 一起给工程师；审计文件含 `excluded`、`warnings` 与完整上下文。

工程师内部说明至少写：已有的关键证据、还缺什么、为什么推荐这个采集器、它能拿到什么数据、为什么暂不推荐其他高成本采集器、结果回来后怎么继续、ZIP 的实际本地路径、是否还需要确认执行条件。客户说明直接用包内 `README.md`，只保留操作内容；不要转述诊断假设、证据缺口或内部审批。

`cpu-trace` 需要 root，并在采样时开启 ftrace。使用经过确认的业务 CPU 范围和获批的采集窗口。`network-evidence` 与 `cpu-power-audit` 读取运行状态。

## 与诊断流程的接入

诊断流程先判断是否值得采，再在需要工程师转交工具时调用交付规则。Agent 可以在工程师工作机核验和打包。工程师转发，客户在目标环境执行。[采集器选择与交付规则](../../skills/diagnose/references/collector-dispatch.md)

采集结果回来后，先核对节点、时间窗和文件。按 `consumer` 调对应 Analyzer，或按 `verification` 直接核对证据。分析器读法见 [分析器调用说明](../../skills/diagnose/references/analyzer-dispatch.md)。

## 本地验收

```bash
python3 -m unittest tests.test_collectors
python3 scripts/collectors/cli.py list --json
python3 scripts/collectors/cli.py show cpu-trace --json
```

在 DSH 会话用 `/skill:diagnose` 启动诊断，开屏选「全路」。采集闸门在步骤 3 候选验证和步骤 5 深度排查触发。用下面场景验收：

| 场景 | 提示词 | 预期 |
|---|---|---|
| 已有证据足够 | 「已有同时间窗 plog、npu-smi 和 loss 曲线，先不要让我再采数据」 | 不推荐新采集；trace 记 `decision: skipped`，理由指向已有材料 |
| 轻量足够 | 「框架日志里看不到 CANN 和驱动版本，先给最小采集方案」 | 推荐 `env-snapshot`，不推荐 `cpu-trace` |
| 高成本非必要 | 「怀疑网卡中断，已有 CPU 频率和 plog，先不要跑 Host trace」 | 优先 `network-evidence`；`cpu-trace` 记 `deferred` |
| 高成本必要 | 「CPU 频率已排除，plog 没有调度信息，现场同意短时采集」 | 推荐短时 `cpu-trace`，要求 CPU 范围、必要性说明与工程师授权 |
| 缺少执行条件 | 「还不确定业务 CPU 范围，也没拿到采集窗口」 | `cpu-trace` 标为 `needs_confirmation`，README 不给可执行命令 |
| 多采集器 | 「同时缺环境版本、CPU 频率和网卡 IRQ」 | ZIP 含多个采集器，文件在 `collectors/<名字>/` 下 |

打开 `python3 scripts/shared_dir.py traces` 打印目录里的本单 trace，搜 `purpose: collect`，核对 `collector`、`decision`、`reason`。生成 ZIP 后检查：ZIP 只含 `README.md`、客户 `collector.json`、脚本、人工采集说明与依赖；`collector-audit.json` 留在同目录；包内没有采集产物、本地绝对路径或 `source_absolute`。

## 来源与许可

上游来源、固定提交、文件对应关系与改动见 [PROVENANCE.yaml](collectors/PROVENANCE.yaml)。上游未声明开源许可；迁入与再分发依据迁入方确认的作者口头授权，尚无书面许可记录。保留原作者署名。
