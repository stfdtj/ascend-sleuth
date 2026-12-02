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

| 名称 | 类型 | 采什么 | 返回 | 后续分析 |
|---|---|---|---|---|
| `env-snapshot` | 脚本 | 系统、驱动/固件、CANN、NPU、环境变量、进程启动环境、rank table、HCCL 链路 | `snapshot-<host>.json` | `ascend-dump-analyzer` |
| `cpu-trace` | 脚本（root） | Host ftrace、系统快照、NUMA/NPU 拓扑、进程/线程快照 | `cpu_trace_*.tar.gz` | `cpu-host-performance` |
| `network-evidence` | 脚本 | 网卡到 PCI/NUMA、MSI IRQ、affinity、队列、RPS/XPS、ethtool | `network-window.json` | 直接读 JSON，按采集窗口对照 CPU 调度数据 |
| `cpu-power-audit` | 脚本 | CPUFreq 策略、governor、策略/硬件上限、实际频率采样 | `cpu-power-audit.json` | agent 直接读 |
| `ibmc-dump` | 人工 | iBMC 一键收集（带外） | 含 `dump_info/` 的压缩包 | `ibmc_analyzer` |
| `ascend-logs` | 人工 | plog、dmesg、npu-smi、框架/rank 日志 | 日志包与文本 | `issue-analyzer` |

`network-evidence` 与 `cpu-power-audit` 目前没有自动消费的适配器，输出由诊断 agent 直接读；这是有意的：先把证据拿回来，不为它们各写一个分析器。

Profiling 数据采集没有新增脚本：性能类数据缺口继续按 [`msprof-collect-parse`](../../references/tools/msprof-collect-parse.yaml) 等先验词条给命令；这里列出的采集器补充环境、Host、BMC 与日志侧证据。

## 使用

```bash
# 这台机器上有哪些采集器
python3 scripts/collectors/cli.py list
python3 scripts/collectors/cli.py list --json

# 看一个采集器的完整交付说明（脚本路径、用途、环境、命令、权限、影响、返回文件）
python3 scripts/collectors/cli.py show env-snapshot
python3 scripts/collectors/cli.py show env-snapshot --json

# 准备有依赖的采集包。换成工程师能打开的新目录。
python3 scripts/collectors/cli.py bundle network-evidence --out-dir "<工程师可访问的新目录>" --json
```

从 Sleuth 检出目录运行上述命令。Windows 可用 `python`。`bundle` 只在本地复制文件，输出目录接受新目录或空目录。

发送 `delivery_files` 列出的文件并保留子目录。客户用 `README.md` 确认命令。工程师用 `internal_manifest` 指向的 `collector.json` 核对文件哈希与来源。

## 推荐给工程师时带什么

从 `show --json` 取实际源文件路径和 `bundle_command`。打开脚本或说明核对参数、依赖和生成文件。包含依赖时先打包，用 `delivery_files` 的绝对路径核对每个文件。`customer_instructions` 可作为转发说明的底稿。

给工程师列出发哪些文件、本地路径，以及回传后要验证的问题。客户说明用收到的文件名，写明执行环境、完整命令、权限、运行影响、输出目录和回传文件。脚本未生成结果时收集报错。

`cpu-trace` 需要 root，并在采样时开启 ftrace。使用经过确认的业务 CPU 范围和获批的采集窗口。`network-evidence` 与 `cpu-power-audit` 读取运行状态。

## 与诊断流程的接入

诊断流程在需要工程师转交工具时调用交付规则。Agent 可以在工程师工作机核验和打包。工程师转发，客户在目标环境执行。[采集器选择与交付规则](../../skills/diagnose/references/collector-dispatch.md)

采集结果回来后，先核对节点、时间窗和文件。按 `consumer` 调对应 Analyzer，或按 `verification` 直接核对证据。分析器读法见 [分析器调用说明](../../skills/diagnose/references/analyzer-dispatch.md)。

## 来源与许可

上游来源、固定提交、文件对应关系与改动见 [PROVENANCE.yaml](collectors/PROVENANCE.yaml)。上游未声明开源许可；迁入与再分发依据迁入方确认的作者口头授权，尚无书面许可记录。保留原作者署名。
