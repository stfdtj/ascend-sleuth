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

# 生成可交付的单个 ZIP：一个或多个采集器，README 按本次故障写
python3 scripts/collectors/cli.py bundle env-snapshot network-evidence \
  --out-dir "<工程师可访问的新目录>" --context "<上下文 JSON>" --zip --json
```

从 Sleuth 检出目录运行上述命令。Windows 可用 `python`。`bundle` 只在本地复制文件、写说明和压缩，不执行采集，不访问网络。输出目录接受新目录或空目录。

单采集器 ZIP 的文件在根目录；多采集器 ZIP 放在 `collectors/<采集器名>/` 下，避免同名文件冲突。ZIP 根目录固定有 `README.md` 与 `collector.json`。

客户用 `README.md` 执行并回传；工程师用 `collector.json` 核对采集器清单、文件 SHA-256 与来源。`collector.json` 随 ZIP 下发，含校验与来源字段，客户不需要修改。

## 上下文 JSON

`--zip` 必须带 `--context`。必填 `purpose`、`hypothesis`、`evidence_gap`、`target`；可选 `environment`、`time_window`、`existing_evidence`、`already_collected`、`decisions`、`params`、`justifications`、`approvals`。字段写法与示例在 [采集器选择与交付规则](../../skills/diagnose/references/collector-dispatch.md) 的「生成 ZIP 采集包」。

关键行为：

- `already_collected` 里的采集器被排除，ZIP 与 `collector.json` 记录「已有材料覆盖，不重复采集」。
- `decisions` 里的 `skipped`、`deferred`、`needs_confirmation` 必须写理由；跳过或延迟的采集器不进包，理由保留在清单与 README。
- `needs_confirmation` 的采集项不给可执行命令：`missing` 列出缺的执行条件，补齐后重新打包。
- 高成本采集（如 `cpu-trace`）需要 `justifications` 与 `approvals` 同时存在，否则同样标为待确认。

## 推荐给工程师时带什么

从 `show --json` 取实际源文件路径和 `bundle_command`。打开脚本或说明核对参数、依赖和生成文件。用 `bundle --zip` 生成一个 ZIP，把 `zip`、`collectors[].status`、`excluded`、`warnings` 一起给工程师。`customer_instructions` 可作为单采集器说明的底稿；ZIP 内的 `README.md` 已按本次上下文生成，优先用它。

给工程师列出发哪个 ZIP、其中有哪些采集器，以及回传后要验证的问题。客户说明用包内文件名和相对路径，写明执行环境、完整命令、权限、运行影响、输出目录和回传文件。脚本未生成结果时收集报错。

`cpu-trace` 需要 root，并在采样时开启 ftrace。使用经过确认的业务 CPU 范围和获批的采集窗口。`network-evidence` 与 `cpu-power-audit` 读取运行状态。

## 与诊断流程的接入

诊断流程先判断是否值得采，再在需要工程师转交工具时调用交付规则。Agent 可以在工程师工作机核验和打包。工程师转发，客户在目标环境执行。[采集器选择与交付规则](../../skills/diagnose/references/collector-dispatch.md)

采集结果回来后，先核对节点、时间窗和文件。按 `consumer` 调对应 Analyzer，或按 `verification` 直接核对证据。分析器读法见 [分析器调用说明](../../skills/diagnose/references/analyzer-dispatch.md)。

## 来源与许可

上游来源、固定提交、文件对应关系与改动见 [PROVENANCE.yaml](collectors/PROVENANCE.yaml)。上游未声明开源许可；迁入与再分发依据迁入方确认的作者口头授权，尚无书面许可记录。保留原作者署名。
