# Analyzer 读数契约

**何时读**：需要从 `result.json` 直接取关键读数、核对实际检查范围、解释零命中，或判断某项结论能不能用时。先运行分析器并取得 `RESULT_JSON` 路径，再按这里的字段读取；完整明细仍以 `artifacts` 里的原始 JSON 为准。

## 通用约定

`result.json` 顶层的 `structured` 只放诊断时需要直接读取的小规模读数。它不替代 `findings`、`missing`、`artifacts`，也不改变这些字段的语义。

- `status` 是本次调用的执行结果，不是检查覆盖程度。报告生成失败可能让 `status` 变成 `partial`，已算出的读数仍然有效；`status` 为 `ok` 也不表示所有潜在问题都检查过。
- 每个分析器的实际范围看 `structured.coverage`，各分析器的覆盖维度不同，没有统一的覆盖率百分比。
- 零命中看业务计数（例如 `total_hits`、`by_pattern`），不看 `len(findings)`。诊断说明本身也会在零命中时进入 `findings`。
- `null` 表示未观测或该指标不可得，`0` 表示实际测得零；不能把缺失值补成 0。
- 完整命中明细、原始时间序列、全量算子表和完整工作流记录在 `artifacts` 指向的产物里，`structured` 不保存第二份完整副本。
- 历史结果的 `structured` 可能不存在；按 `artifacts` 读原始 JSON，或重新运行。

覆盖要按实际证据解释：

| 情况 | 契约里的表现 | 能得出的结论 |
|---|---|---|
| 未检查 | 阶段未执行、对应字段为 `null` 或没有该项 | 当前没有检查证据 |
| 检查失败 | `failed`、`unavailable` 或 `missing` 中有记录 | 检查未成功，不能当成零命中 |
| 部分覆盖 | 已检查对象数与跳过、缺失、截断标记同时出现 | 结论只限实际检查范围 |
| 分母未知 | 保留观测数，预期数为 `null` | 可以说明观察到多少，不能算覆盖率 |
| 已检查且零命中 | 有效对象数大于 0，业务计数为 0 | 本次范围内未命中条件 |
| 指标不可得 | `null`、`unknown` 或缺失字段 | 不得补零 |

## 这次分析是否真的执行了？

先看顶层 `status`、`reason`、`missing`、`data_needed`。`blocked`、`failed` 没有可用的分析读数；`partial` 要结合 `missing` 判断缺的是分析结果还是报告。`data_needed` 只在本次无法执行、且补材料能继续时非空。

## 硬件是否存在异常或缺卡？

分析器：`ibmc_analyzer`。

- `structured.machines[]` 是逐机记录：`label`、`verdict`、`counts`（P0–P3，已去掉被推翻的 NPU 在位判定）、`npu_inventory`、`ecc`、`sensors`（仅非 ok 读数）。
- `npu_inventory.state` 为 `ok` 时 `count` 才是解析到的 NPU 数；`missing`、`unreadable`、`collection-failed`、`format-unrecognized`、`empty` 时 `count` 为 `null`。`expected` 为 `null` 表示机型未登记预期卡数，不能据此算缺卡或覆盖率。
- `ecc.state` 为 `ok` 时 `counts` 可按设备读单 bit、多 bit 数，`source` 为 `vendor` 或 `adapter`（适配层复读）。`missing`、`unavailable` 时计数不可用，不能当 0。
- `structured.coverage` 给出 `machine_jsons`、`machines_parsed`、`parse_failed`。解析失败的机器不在 `machines` 里。
- 证据入口：`*_bmc.json`、`all_machines_bmc.json` 和 iBMC 报告。原始 JSON 的 `health` 仍保留上游判定，与适配器核对后的 `counts` 可能不同。
- 不能据此得出：缺 `npu_info` 等于零卡；解析成功的机器数等于整个集群规模；传感器非 ok 读数超过阈值（阈值归属仍需另核）。

## 日志中是否出现目标错误？

分析器：`issue-analyzer`。

- `structured.coverage`：`files_scanned`、`files_with_hits`、`binary_skipped`、`truncated`、`time_window`、`patterns_used`。
- `structured.total_hits` 和 `by_pattern` 来自本次 `hits.json`，`by_pattern` 在聚合文件不可用时为 `null`。
- `files_scanned > 0` 且 `total_hits == 0` 才表示本次规则范围内没有命中。`files_scanned == 0` 表示没有扫描到有效文件；`truncated` 为 `true` 表示触发单文件条数上限或全局上限，命中可能不完整；`binary_skipped` 和时间窗外内容未检查。
- 证据入口：`hits.json` 的 `file`、`line`、`patterns`、`text`，`stats.json` 的分布，`manifest.json` 的文件清单。
- 不能据此得出：没有命中就排除了故障；跳过二进制或时间窗外内容没有问题；规则之外没有其他错误。

## 环境是否配套或发生漂移？

分析器：`ascend-dump-analyzer`。

- 单份快照：`structured.coverage.snapshot` 记录来源、采集状态、采集清单和 `gaps`；`structured.software` 给出 `status`、`rule`、`deviation_count`；`structured.versions` 保留组件原值和来源冲突；`structured.boards` 记录板卡核对状态。
- 多份快照：`structured.coverage` 给出 `files_compared`、`skipped_files`、逐份配套检查的 `compatibility`（`status`、`rule`、`deviation_count`、`collection_gaps`、`boards_incompatible`）；`structured.summary` 给出 `total_paths`、`identical_paths`、`diff_count`、`similarity`。
- `software.status` 可以是 `matched`、`deviation`、`unknown`；单份兼容性检查失败时 `compatibility[].status` 可能是 `not-installed`、`unreadable` 或 `failed`。
- 证据入口：`compatibility*.json`、`diff.json`。
- 不能据此得出：配套匹配等于环境健康或没有缺陷；配置一致等于环境绝对正确；单份检查覆盖了业务进程运行环境（`gaps` 会标明未核对项）。

## 哪个 Step 或 rank 最慢？

分析器：`cluster-analysis`。

- `structured.coverage`：`observed_ranks`、`expected_world_size`、`missing_ranks`、`unique_step_count`、`rank_step_samples`、`synthetic_step_ranks`、`known_step_count`、`mode`、`scope`、`mixed_scope`、`stages`（分析阶段状态，不含报告生成）。
- `structured.timing`：`unit`（ms）、`longest_step`、`widest_step`、`shares`。最慢项来自现有 `step_timing.json` 的计算。
- `scope` 为 `whole_prof` 或 `capture_window` 时，计时是整段采集范围，不是单个 Step；`mixed_scope` 为 `true` 时不同口径同时存在，`longest_step`、`widest_step` 为 `null`，不能给出整体排序。
- `structured.insight` 给出已有定位结果的 `summary` 和 `severity`；没有定位结果时为 `null`。
- 证据入口：`workflow_status.json`、`step_timing.json`、`insight_bottlenecks.json` 和各阶段子报告。
- 不能据此得出：未提供的 rank 没有瓶颈；无分步标识的整段 Prof 是单次迭代；`unsupported` 阶段等于没有该问题；混合口径下的整体最长 Step。

## 两次集群运行能否直接比较？

分析器：`cluster-compare`。

- `structured.coverage`：`a`、`b` 各自的 `format`、`steps`、`ranks`、`tables_empty`，以及 `step_pairs`、`matching_rank_pairs`、`shape_only`、`scoped_labels`。
- `structured.step_timing` 保留配对摘要：`steps`、各耗时字段的 `*_ms` 和 `coverage`，单位 `ms`，方向为 B − A。缺失耗时为 `null`。
- `structured.communication` 保留 `unit`（μs）、`groups`（同名算子排行）、`notes`。
- `shape_only` 为 `true` 时只能按采集顺序做形态比较；`matching_rank_pairs < steps` 时差值比较的是两侧各自观测的均值；`tables_empty` 列出的可选表没有读到时，相关带宽或矩阵结论不可用。
- 证据入口：`comparison.json`、`data_a.json`、`data_b.json`。
- 不能据此得出：缺失耗时为 0；形态比较是同一 Step 比较；rank 集合不一致时仍可做严格逐步对比。

## 单卡性能变化来自哪里？

分析器：`prof-compare`。

- `structured.coverage`：`mode`、两侧路径、`device_groups`、`host_items`、`notes`；`execution` 给出执行序列是否可用和序列数。
- `structured.device.degraded`、`device.improved` 是 Device 耗时差排行，每项含 `op`、`core`、`base_ms`、`compare_ms`、`delta_ms`、`ratio`、`partial`、`status`。`structured.host.delta` 是 Host self 耗时差排行，含 `name`、`base_self_ms`、`compare_self_ms`、`delta_ms`。
- 方向和单位：Device 与 Host self 都是 ms，差值为对比侧 − 基准侧；`ratio` 是两侧耗时比。`partial` 为 `true` 表示只比较了部分调用。
- 证据入口：`prof_compare.json`。
- 不能据此得出：未匹配或缺失耗时的分组为 0；部分调用可以当完整调用比较；执行序列不可用等于没有执行序列。

## Host 调度是否存在瓶颈？

分析器：`cpu-host-performance`。

- `structured.coverage`：`events_ok`、`available`（实际读到的事件类型）、`parse_stats`、`cpu_observation_coverage`（CPU 覆盖和调度完整性）、`scheduler_quality`、`collection_integrity`（采集清单、ftrace、HostBound 与 `gaps`）、`bind_design_available`。
- `structured.scheduling` 是 `report_data.json` 的调度指标，含 `lat_p99`（ms）、`lat_count`（配对的 wakeup→switch 样本数）、`lat_note` 和 `pairing`；没有配对样本时 P99 为 `null`。
- `structured.ai_rankings` 给出采集时长 `duration_sec`、归因是否完整和运行时间前几名 `top_runtime_sec`，运行时间单位是 CPU·秒。
- `structured.diagnosis` 给出 `host_status`、`primary` 和 `findings`；`primary` 与 `findings` 是规则候选，不能直接当根因。
- 证据入口：`report_data.json`、`bind_design.json`。
- 不能据此得出：没采到调度样本等于调度正常；未观测 CPU 有完整调度数据；`bind_design_available` 为 `false` 时仍有绑核建议；Host 侧候选直接证明 NPU 根因。
