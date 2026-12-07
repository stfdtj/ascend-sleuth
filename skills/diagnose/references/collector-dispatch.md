# Collector Dispatch（证据缺口 → 客户现场采集器）

**何时读**：诊断缺一项现场证据，而已有的日志、分析器结果和采集包都补不齐时。先判断这项证据是否真的缺；已有材料能回答的问题不重复采集。

采集器清单在 `scripts/collectors/`。Agent 可以在工程师工作机核验和准备交付文件。现场采集由客户执行，文件由工程师转交。

## 先判断要不要采

推荐前逐项回答。答不出，或有一项答案是否定的，不推荐：

1. **当前缺的具体证据是什么？** 写成一句可验证的问题，不写「缺日志」这类类别。
2. **已有日志、Analyzer 结果或历史采集材料能否满足？** 能就不采；同一节点、同一时间窗的材料不重复采。
3. **这项证据会改变候选根因判断或下一步处理吗？** 不会就不采。
4. **有没有成本更低的替代？** 先试现有材料、轻量采集、单文件脚本；轻量采集够用时不上全量。
5. **预计耗时、权限要求和业务影响是什么？** 写不出这三个值，先把信息补齐。

默认走「已有证据 + 轻量采集」。全量 Profiling、长时间 Trace、大规模集群采集、多节点重复采集属于高成本操作，除非能说明必要性，否则不推荐。

高成本操作确有必要时，写清四件事：诊断价值（排除或确认哪个假设）、影响面、预计耗时与磁盘开销、现场授权要求。高风险或高成本采集必须提示工程师审核；**Agent 只生成可交付文件，不自行决定在客户环境执行**。

## 按缺口选

| 缺的证据 | 采集器 | 成本 / 风险 | 不要用的情形 |
|---|---|---|---|
| 系统/驱动/固件/CANN/框架版本、NPU 设备与拓扑、进程启动环境、rank table、HCCL 链路状态 | `env-snapshot` | 低，只读 | 已经有可用的环境快照；只需要单个日志文件 |
| Host/CPU 调度切换与频率。中断事件和业务进程证据需要按缺口选采集模式 | `cpu-trace` | 高，root + ftrace | 只需要版本信息；不能在宿主机执行或拿不到 root；没有获批采集窗口 |
| 网卡到 PCI/NUMA 的归属、MSI IRQ、affinity、队列、RPS/XPS、ethtool | `network-evidence` | 中，只读但读中断通常需要 root | 问题不在网络/IRQ 路径；已经有同一窗口的网卡证据 |
| CPU governor、策略/硬件频率上限、业务核实际频率 | `cpu-power-audit` | 低，只读 | 只需要 OS 版本；没有代表性负载或不在业务窗口 |
| iBMC 带外硬件状态、当前告警、SEL、传感器、PSU/风扇 | `ibmc-dump` | 低，带外操作 | 问题明确在 OS/应用层；没有 iBMC 访问权限 |
| plog / device / dmesg / 框架 / rank 日志 | `ascend-logs` | 低，只读 | 已有覆盖问题时间窗的完整日志包；不知道问题时间窗 |

**轻量够用就不上全量**：

- 只要版本与配套 → `env-snapshot`，不跑 `cpu-trace`。
- 只看 Host 调度是否拖慢 NPU → 短时 `cpu-trace`（推荐命令已带 `--minimal --duration 5` 与指定 CPU），不启用中断事件、进程发现和全量跟踪。
- 只看网卡中断与队列 → 单时间窗 `network-evidence`，不抓包、不做多轮大范围采集。
- 只看日志 → 按故障时间窗裁剪后打包，不整目录回传。

Profiling 数据没有新增采集脚本：采集方式仍走已有的 `msprof-collect-parse` 等词条（性能类数据缺口闸门）。`env-snapshot` 与 `cpu-trace` 只补环境与 Host 侧证据，不替代 profiler 采集。

数据形态判不出来就问一句，不要猜。混在一个缺口里的，只推荐当前最需要的那一个。

## 生成 ZIP 采集包

一个 ZIP 里可以放一个或多个采集器。多采集器放在 `collectors/<采集器名>/` 下，避免同名文件冲突。

1. **写本次采集上下文**（JSON 文件）。必填四项：`purpose`、`hypothesis`、`evidence_gap`、`target`。`purpose`、`hypothesis`、`evidence_gap` 是内部决策依据，只留在 `collector-audit.json`；`target`、`environment`、`time_window` 是执行位置，会写进客户 README 与客户 `collector.json` 的 `execution`。可选项用来记录现场条件与决策：

   ```json
   {
     "purpose": "确认 Host 调度是否拖慢 NPU",
     "hypothesis": "业务核被其他进程抢占，step 时间周期性抖动",
     "evidence_gap": "缺少业务窗口内 CPU 调度切换与频率证据",
     "target": "训练节点 8（宿主机，非容器）",
     "environment": "Linux 宿主机，root 已授权",
     "time_window": "故障时间窗（起止时间与时区）",
     "existing_evidence": ["plog 已覆盖同一时间窗"],
     "already_collected": [],
     "decisions": [
       {"collector": "cpu-trace", "decision": "deferred", "reason": "先看网卡证据，暂不上 Host trace"}
     ],
     "params": {"cpu-trace": {"cpu_list": "0-7,16"}},
     "justifications": {"cpu-trace": "只有 Host 调度证据能区分抢占与算子耗时"},
     "approvals": {"cpu-trace": "工程师已确认采集窗口与 root 权限"}
   }
   ```

   `decisions[].decision` 取值：`recommended` / `skipped` / `deferred` / `needs_confirmation`。`skipped`、`deferred`、`needs_confirmation` 必须写 `reason`。
   `already_collected` 里的采集器不会进包，记「已有材料覆盖，不重复采集」。

2. **打包**：

   ```bash
   python3 scripts/collectors/cli.py bundle <名字> [<名字> ...] \
     --out-dir "<工程师可访问的新目录>" --context "<上下文 JSON>" --zip --json
   ```

   `--out-dir` 必须不存在或为空。`--zip` 在目录内生成单个 ZIP；默认名为 `<采集器名>.zip`，多采集器为 `collector-package.zip`，可用 `--zip-name` 改名。`cpu-trace` 等高成本或高风险采集不能用无上下文的 `bundle` 直交，必须带 `--context` 提供必要性说明与工程师授权。

3. **看返回值再交付**：
   - `zip`：发给客户的单个文件。没生成 ZIP 时交付 `delivery_files`，保留子目录。
   - `collectors[].status`：`ready` 才给可执行命令；`needs_confirmation` 不给命令，按 `missing` 补齐条件后重新打包。
   - `warnings`、`excluded`：写出跳过或延迟采集的理由，同时写进内部审计。
   - `internal_audit`：工程师内部审计文件，含完整上下文、`consumer`、`verification`、`notes`、授权记录与本地绝对路径；**不进 ZIP，不发给客户**。

4. **检查包内指引**：`README.md` 是客户操作指南，只写采集内容、前置条件、环境检查、执行步骤、参数说明、耗时/影响/安全、结果检查、打包回传和失败处理；不写诊断假设、证据缺口、采集必要性、跳过理由、Analyzer 选择或内部审批。命令必须与包内相对路径、真实工作目录和输出位置一致。客户包内 `collector.json` 记录采集器清单、版本标识（上游短 commit）、命令、用途、适用环境、权限、影响、产物、文件 SHA-256 与执行位置，不写仓库来源、commit 历史、许可或内部审计；内部审计写到 `collector-audit.json`，不随 ZIP 下发。

## 转交前核验

1. 把缺口写成一个待验证的问题。先用手上的材料确认是否已经有对应节点和时间窗的证据。
2. 用 `show` 取 `files[].source_absolute`、`files[].target`、`bundle_command`、权限、影响、产物与回传用途。`installed` 和 `exists` 反映本次查询所在环境。
3. 在工程师能打开的本地工作区核对每个文件的绝对路径。打开入口脚本或随附说明，核对参数、依赖、工作目录和输出位置。参数以本次交付的版本为准。看到 `installed=false` 或文件无法读取时，指出具体缺的文件和可行的补证方式。若当前会话看不到工程师工作机，标明路径无法核验。
4. 默认用上面的 `bundle --zip` 生成一个 ZIP；只有临时交付单个无依赖、非高成本脚本时才直接给文件。高成本或高风险采集一律打包，不能绕过上下文与授权检查。脚本依赖其他模块、配置或资源时必须打包。检查 `delivery_files` 中的每个绝对路径，用包内相对路径保留子目录。包内 `README.md` 可以转发，客户 `collector.json` 用于核对文件哈希和交付清单；`collector-audit.json` 是工程师内部审计，不随包发送。
5. 词条或候选 case 提到的其他工具也按这套核验。对通过客户现场安装的命令，说明需要的安装或版本条件。工程师本机找到同名命令时，只能确认本机有这份工具。无法确认某个选项受支持时，给出核验方式和需要客户回传的结果。

## 给工程师的答复

先写出**发哪个 ZIP 或哪些文件**，再写内部说明。内部段至少包含：

- 当前已有的关键证据：手上已经有什么、能回答到什么程度。
- 还缺什么信息：具体到节点、时间窗、指标或文件，不写「缺日志」这类类别。
- 为什么推荐这个采集器：它补的是哪项缺口、为什么现有材料不够。低/中成本采集器即使没有 `justification`，也要结合 `purpose`、`evidence_gap`、`outputs` 写出这条理由；空字段不等于已论证。
- 这个采集器能拿到什么数据：会新增哪些字段、文件或读数。
- 为什么暂不推荐其他高成本采集器：跳过或延迟了谁、理由是什么。
- 采集结果回来后怎么继续：看哪个字段、用哪个 Analyzer、还是直接和现有证据对照。
- ZIP 的实际本地路径：工程师去哪里取文件。
- 是否还需要工程师确认执行条件：缺 CPU 范围、时间窗、权限或授权时逐项写清。

另附一段**可转发给客户**的说明。用包内 `README.md` 作底稿，按本次已确认的现场信息缩写。客户段只写操作：目标节点、宿主机或容器、权限、依赖、完整命令、输出位置、结果检查和回传要求。不要写诊断假设、证据缺口、采集必要性、跳过理由、Analyzer 选择或内部审批记录。文件未生成时，请客户返回报错或命令输出。

不常见术语在首次出现时用一句自然语言解释，例如「IRQ affinity：中断由哪些 CPU 处理」「NUMA：CPU 与内存的分组」「ftrace：Linux 内核跟踪工具」「governor：CPU 调频策略」。客户段只解释与执行直接相关的术语（如宿主机、root 权限、逻辑 CPU 编号），不展开无关原理。

转发段使用客户能理解的用途和文件名，工程师工作机路径、内部审计文件和 Sleuth 命令留在内部段。

## 边界

- **只推荐，不执行**：诊断 agent 不在客户机器上运行采集脚本，也不代客户上传或回传。`bundle` 只读文件、只复制、只压缩，不执行现场采集，不联网。
- **高成本不直交**：`cpu-trace` 等高成本或高风险采集不能用无上下文的 `bundle` 直接交付；没有必要性说明与工程师授权时，工具会拒绝生成可执行包。
- **先确认采集范围**。`cpu-trace` 需要 root，并短时开启 ftrace。确认目标是 Linux 宿主机、现场已批准采集窗口、业务逻辑 CPU 范围已核实。缺少这些信息时先问缺项，等确认后再给可执行命令。保留 `--cpu-list`，脚本省略该参数时会采集所有 CPU。`network-evidence` 读取中断信息通常也需要 root。只读采集也要写明范围。
- **不联网、不上传**：`env-snapshot` 保留 `--no-probes`；任何采集器都不访问公网、不自动回传。
- **不重复采集**：已有证据够用时不再推荐；同一窗口的证据不要重复采。上下文里的 `already_collected` 由 `bundle` 直接排除，理由只写进 `collector-audit.json`，客户 README 不展示跳过项。
- **没有对应采集器时如实说**：写清缺什么、为什么现有材料不够，不临时手写采集脚本，也不要用其他时间窗的数据顶替。
- **敏感信息**：脚本的脱敏不是分享许可；返回前按客户要求复核 IP、路径、模型名、账号与业务数据。`README.md` 与客户 `collector.json` 不写工程师本地绝对路径、内部日志或不相关脚本；这些内部信息只留在 `collector-audit.json`。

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

复用 `reference_lookup`，不新增 action 词表。purpose 记 `collect`，另带 `collector` 与 `decision` 两个字段：

| 决策 | `outcome` | 什么时候记 | `reason` 写什么 |
|---|---|---|---|
| `recommended` | `hit` | 推荐并生成交付包 | 缺哪项证据、为什么现有材料不够、为什么选这个采集器、成本与授权 |
| `skipped` | `skipped` | 已有证据足够，或不需要新采集 | 哪份材料已经回答了这个缺口 |
| `deferred` | `skipped` | 高成本采集非必要，或等更多信息 | 为什么本轮不采、什么条件下再采 |
| `needs_confirmation` | `hit` | 缺目标机、CPU 范围、时间窗、权限或授权 | 缺哪个执行条件、补齐后再打包 |

```yaml
- {action: reference_lookup, step: 5, purpose: collect, outcome: hit,
   ref_id: sleuth-collectors, collector: env-snapshot, decision: recommended,
   output: "生成 ZIP：env-snapshot.zip", reason: "缺环境版本配套；plog 没有版本横幅；只读且 5–60 秒"}
- {action: reference_lookup, step: 5, purpose: collect, outcome: skipped,
   ref_id: sleuth-collectors, collector: null, decision: skipped,
   reason: "已有同节点同时间窗的 plog 与 npu-smi 输出，足以核对版本与链路"}
- {action: reference_lookup, step: 5, purpose: collect, outcome: skipped,
   ref_id: sleuth-collectors, collector: cpu-trace, decision: deferred,
   reason: "全量 Host trace 成本高；现有 CPU 频率读数已排除降频，本轮不需要再采"}
- {action: reference_lookup, step: 5, purpose: collect, outcome: hit,
   ref_id: sleuth-collectors, collector: cpu-trace, decision: needs_confirmation,
   reason: "缺已核实的业务 CPU 范围与获批采集窗口，补齐前不生成可执行命令"}
```

推荐了但工程师决定先不采，`outcome` 仍记 `hit`（推荐发生了），在 `reason` 写明「已推荐、未执行」。
没有对应采集器时 `outcome` 记 `miss`，`reason` 写清缺什么、现有材料为什么不够。
