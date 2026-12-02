# Collector Dispatch（证据缺口 → 客户现场采集器）

**何时读**：诊断缺一项现场证据，而已有的日志、分析器结果和采集包都补不齐时。先判断这项证据是否真的缺；已有材料能回答的问题不重复采集。

采集器清单在 `scripts/collectors/`。Agent 可以在工程师工作机核验和准备交付文件。现场采集由客户执行，文件由工程师转交。

## 先看有没有对口的采集器

```bash
python3 scripts/collectors/cli.py list --json
python3 scripts/collectors/cli.py show <名字> --json
```

从当前 Sleuth 检出目录运行命令，Windows 可用 `python`。用 `show` 取 `files[].source_absolute`、`files[].target`、`bundle_command`、权限、影响、产物与回传用途。`installed` 和 `exists` 反映本次查询所在环境。

## 按缺口选

| 缺的证据 | 采集器 | 不要用的情形 |
|---|---|---|
| 系统/驱动/固件/CANN/框架版本、NPU 设备与拓扑、进程启动环境、rank table、HCCL 链路状态 | `env-snapshot` | 已经有可用的环境快照；只需要单个日志文件 |
| Host/CPU 调度切换与频率。中断事件和业务进程证据需要按缺口选采集模式 | `cpu-trace` | 只需要版本信息；不能在宿主机执行或拿不到 root |
| 网卡到 PCI/NUMA 的归属、MSI IRQ、affinity、队列、RPS/XPS、ethtool | `network-evidence` | 问题不在网络/IRQ 路径；已经有同一窗口的网卡证据 |
| CPU governor、策略/硬件频率上限、业务核实际频率 | `cpu-power-audit` | 只需要 OS 版本；没有代表性负载或不在业务窗口 |
| iBMC 带外硬件状态、当前告警、SEL、传感器、PSU/风扇 | `ibmc-dump` | 问题明确在 OS/应用层；没有 iBMC 访问权限 |
| plog / device / dmesg / 框架 / rank 日志 | `ascend-logs` | 已有覆盖问题时间窗的完整日志包 |

Profiling 数据没有新增采集脚本：采集方式仍走已有的 `msprof-collect-parse` 等词条（性能类数据缺口闸门）。`env-snapshot` 与 `cpu-trace` 只补环境与 Host 侧证据，不替代 profiler 采集。

数据形态判不出来就问一句，不要猜。混在一个缺口里的，只推荐当前最需要的那一个。

## 转交前核验

1. 把缺口写成一个待验证的问题。先用手上的材料确认是否已经有对应节点和时间窗的证据。
2. 在工程师能打开的本地工作区核对每个文件的绝对路径。打开入口脚本或随附说明，核对参数、依赖、工作目录和输出位置。参数以本次交付的版本为准。看到 `installed=false` 或文件无法读取时，指出具体缺的文件和可行的补证方式。若当前会话看不到工程师工作机，标明路径无法核验。
3. 单文件脚本可以直接交付。脚本依赖其他模块、配置或资源时，先用下方命令打包。检查 `delivery_files` 中的每个绝对路径，用包内相对路径保留子目录。包内 `README.md` 可以转发，`collector.json` 用于工程师核对文件哈希和来源。
4. 词条或候选 case 提到的其他工具也按这套核验。对通过客户现场安装的命令，说明需要的安装或版本条件。工程师本机找到同名命令时，只能确认本机有这份工具。无法确认某个选项受支持时，给出核验方式和需要客户回传的结果。

```bash
python3 scripts/collectors/cli.py bundle <名字> --out-dir "<工程师可访问的新目录>" --json
```

`bundle` 只复制文件，可以在本地准备交付。若需要多个采集器，为每个使用独立目录。

## 给工程师的答复

先写出**发哪些文件和本地绝对路径**。多文件包列出入口和依赖，说明如何保留子目录。写明这批证据要验证当前哪个问题，以及回传后使用哪个分析器或直接核对哪些字段。

另附一段**可转发给客户**的说明。用收到的文件名和相对路径给出可复制的命令或界面操作。指定节点与宿主机或容器，写清权限、依赖、运行影响和要替换的参数。补上实际输出位置、要回传的文件及对应时间窗。文件未生成时，请客户返回报错或命令输出。

用 `show` 的 `customer_instructions` 或包内 `README.md` 作底稿。按本次已确认的现场信息缩写。简单操作可只用几句和一条命令。未知节点、CPU 范围或版本条件需要明确标出。转发段使用客户能理解的用途和文件名，工程师工作机路径、内部校验清单和 Sleuth 命令留在内部段。

## 边界

- **只推荐，不执行**：诊断 agent 不在客户机器上运行采集脚本，也不代客户上传或回传。
- **先确认采集范围**。`cpu-trace` 需要 root，并短时开启 ftrace。确认目标是 Linux 宿主机、现场已批准采集窗口、业务逻辑 CPU 范围已核实。缺少这些信息时先问缺项，等确认后再给可执行命令。保留 `--cpu-list`，脚本省略该参数时会采集所有 CPU。`network-evidence` 读取中断信息通常也需要 root。只读采集也要写明范围。
- **不联网、不上传**：`env-snapshot` 保留 `--no-probes`；任何采集器都不访问公网、不自动回传。
- **不重复采集**：已有证据够用时不再推荐；同一窗口的证据不要重复采。
- **没有对应采集器时如实说**：写清缺什么、为什么现有材料不够，不临时手写采集脚本，也不要用其他时间窗的数据顶替。
- **敏感信息**：脚本的脱敏不是分享许可；返回前按客户要求复核 IP、路径、模型名、账号与业务数据。

## 数据回来之后

先核对结果文件、节点、相关 rank、时间窗和时区。缺件或采集失败时按报错只补本轮需要的证据。按 `show` 的 `consumer` 选 Analyzer。没有适配器时按 `verification` 直接复核读数。分析器的读法见 `analyzer-dispatch.md`。

| 采集器 | 后续分析 |
|---|---|
| `env-snapshot` | 单份用 `ascend-dump-analyzer` 核对采集环境版本配套。业务进程已加载库与采集缺项见兼容性 JSON。变更前后两份可比对配置漂移。 |
| `cpu-trace` | `cpu-host-performance` |
| `network-evidence` | 没有自动适配器；直接读 JSON 的计数增量与亲和性，按时间窗对照已有 CPU 调度数据 |
| `cpu-power-audit` | 没有自动适配器；直接读 JSON 的 governor、上下限与频率采样 |
| `ibmc-dump` | `ibmc_analyzer` |
| `ascend-logs` | 先解包，把日志目录或日志文件交给 `issue-analyzer` |

采集成功不等于诊断成立：Analyzer 只提取事实，根因、fix 与 severity 仍由诊断 agent 判。

## trace 记什么

复用 `reference_lookup`，不新增 action 词表：

```yaml
- {action: reference_lookup, step: <当前步>, purpose: collect, outcome: hit,
   ref_id: sleuth-collectors, output: "推荐 <采集器名>：<一句话目的>",
   reason: "<缺哪项证据、为什么现有材料不够>"}
```

推荐了但工程师决定先不采，`outcome` 仍记 `hit`（推荐发生了），在 `reason` 写明「已推荐、未执行」。
没有对应采集器时 `outcome` 记 `miss`，`reason` 写清缺什么、现有材料为什么不够。
