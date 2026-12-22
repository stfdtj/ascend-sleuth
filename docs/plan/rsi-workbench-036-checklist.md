# 实验台 0.36.0 验收后的改动清单

基线为 `rsi/workbench-p1` 的 `a5e73769`。依据工作机脱敏验收报告和自主优化与页面重构需求整理。以下均为待办，勾选时附测试记录。下列页面调整取代旧计划中与其冲突的要求，隔离与计量结论以实机复验为准。

## P0　先保证评分可信

- [x] **隔离参考答案**。`rsi_prep.py` 的样本读取按 `role` 限制字段，默认 `viewer`；只有 `scorer` 且 `outputLocked=true`、`outputSha256` 合法时才返回 `expected`/`rubric` 和摘要。测试：`test_sample_answers_require_scoring_role_and_output_lock`（含 active evaluation/test/holdout 标记答案、非评分角色与未锁定评分器拒读）。
- [x] **宿主关闭记忆与历史会话**。宿主在新建实验会话前检查工具与已挂载记忆插件，无法确认无记忆工具/插件时返回 `E_MEMORY_GUARD`；客户端启动前调用 `isolation-check` 并在不可用时停止显示原因。诊断目标只接收 `input` 与候选文件，隔离后端缺失时 `invoke` 直接失败。测试：`node dsh-plugins/dsh-rsi-observatory/test/host.test.mjs`（含“宿主无法确认记忆关闭时停止…”）与 `tests/self_evolution/test_environment.py`（隔离后端与缺失回执）。
- [x] **拒收不完整回执**。`isolated_executor.py` 和 `ExperimentSession.check_memory()` 使用 `memory_policy.require_memory_receipt()`，字段缺失、非布尔或矛盾值均在评分前抛错，不再补写 `memory_disabled`。测试：`test_memory_receipt_fields_must_be_explicit_and_consistent`、`test_memory_use_rejected_even_with_disabled_flag`。
- [x] **绑定候选和最终得分**。选定候选时保存 `candidate-binding-v1`（标识、摘要、文件清单）；评估派发前核对动作摘要，回执必须回传同一绑定，写入 `eval_scores` 前再次核对实际受评快照；旧状态缺少绑定时标为 `pending_revalidation`。测试：`PairedVerificationTest.test_evaluation_receipt_must_echo_selected_candidate_binding`、`test_tampered_best_files_rejected_before_eval_dispatch`、`test_legacy_result_without_binding_marks_pending_revalidation`。

## P1　让 Agent 选择算法，简化首页

- [x] **Agent 自主选择算法**。客户端不再发送默认 `loop`，指令与 `skills/evolve-drive/SKILL.md` 要求 Agent 按条件选择并写入 `draft.plan`；`plan` 动作生成方案，`design-start`/运行记录保存算法、理由、验证方式与预算，`_check_inputs` 核对实际执行算法和样本划分。测试：`test_plan_preview_does_not_write_bundle_and_saves_algorithm_reason`、客户端“自主优化将轮数和手选样本传入设计会话…”与“启动前先看方案会传入 preview 标记”。
- [x] **覆盖选择边界**。`_experiment_plan()` 标记独立验证/仅探索；ReAPO 缺少独立验证样本时拒绝，GEPA 仅探索时写入“未独立验证”，无可行条件时返回缺失错误；AlphaEvolve 仍限于提案策略入口。测试：`test_reapo_requires_independent_validation_samples`、`test_plan_preview…`、客户端“自主优化首页不提供算法入口…”。
- [x] **移除自主优化首页的算法入口**。首页删除算法下拉、SkillOpt/Baseline/LOO/AlphaEvolve 快捷入口，公式移入优化设置；自定义实验保留算法手选、SkillOpt、原版对照和 LOO。测试：客户端“自主优化首页不提供算法入口，自定义实验保留 SkillOpt、原版对照和 LOO”。
- [x] **自动生成实验方案**。新增 `plan` 只读动作；`generate` 自动写入方案（算法及理由、修改范围、样本划分、固定原版、预算、停止条件、验证方式），`design-start` 保存到 manifest/运行记录；客户端传 `preview`，由指令决定等待确认或直接执行。测试：`test_plan_preview_does_not_write_bundle_and_saves_algorithm_reason`、`test_design_optimization_reaches_live_loop` 的 manifest 断言、客户端预览测试。
- [x] **自动建立原版对照**。移除首页 Baseline 按钮；优化验证自动固定原版起点摘要，原版与候选使用同一验证样本与评分规则，回执与 `eval_scores` 绑定原版/候选标识。测试：`PairedVerificationTest` 各绑定测试、`test_parallel_groups_reserve_verification_without_spending_search_budget`。
- [ ] **连续自主优化**。启动一次后，Agent 在预算内连续生成候选、评估、复盘并推进下一轮，无需用户逐轮接力。用真实模型验收多轮运行，检查每轮记录和停止原因。达到预算、轮数或算法终止条件时停止，尊重用户暂停和停止操作。
- [x] **回归两条启动路径**。客户端自动化覆盖直接启动、先看方案（`preview` 标记）、自定义实验手选算法；历史实验从 manifest/spec 恢复原 loop。测试：客户端“自主优化将轮数…”、“启动前先看方案会传入 preview 标记”、“自主优化首页不提供算法入口…”，`test_prep_load` 相关用例。

## P1　重构提案与交付

- [x] **实验结束后自动生成提案**。删除“生成提案”页签；SKILL 与执行任务要求结束时按候选变更和评估证据生成提案，`action_candidate_proposal` 对初始版本和已生成来源返回原因/复用，不重复创建、不触发 PR。测试：`test_candidate_proposal_skips_initial_version_and_duplicate_end_event`、客户端提案页签测试。
- [x] **以提案列表为首页**。提案页默认列表卡片，点击卡片进入详情；卡片复选框阻止打开详情，支持单条“提 PR”和列表多选“为所选提案提 PR”，详情包含来源、基线、改动、评估证据与验证结果。测试：客户端“提案卡片按是否已提 PR 显示状态，提 PR 通过新会话处理”“提案管理以列表为首页…”。
- [x] **仅记录是否已提 PR**。卡片按 deliveries 显示白/绿 `data-pr-submitted` 与“已提/未提 PR”，保留链接；列表移除 PR 状态筛选、刷新按钮和详情 PRTracking 展示，共享 PR 函数保留。测试：客户端“提案卡片按是否已提 PR 显示状态…”与提案页签测试。
- [x] **新会话自动验证并提交**。移除待提交/组合验证页签；`proposal-pr-session` 由 host 新建会话并调用 `proposal-pr-bind`，任务提示单条验证补丁、多条冲突检查与组合验证，通过后复用现有 PR 创建流程；重复请求复用待处理会话，已有 PR 时返回 `alreadySubmitted`。测试：`test_proposal_pr_task_is_scoped_and_reuses_pending_session`、host “提案提 PR 会新建会话并绑定待处理任务”、客户端提 PR 测试；真实仓库 PR 创建未执行。

## P1　精简运行与监控页面

- [x] **合并实验对比入口**。验证页移除“实验对比”子入口；分析页以 `initialView: 'compare'` 保留双实验与帕累托对比。测试：客户端测试中验证页不再出现实验对比、分析页对比与帕累托测试通过。
- [x] **实验监控固定低功耗**。删除 `lowPower` 状态与开关，轮询固定为 10 秒，隐藏高功耗/低功耗选择与相关路径。测试：客户端测试断言监控无“低功耗 ·”按钮，监控刷新与候选展示测试通过。

## P1　修复工作机发现的数据问题

- [ ] **版本一致**。客户端从包版本生成显示值。重启宿主后核对实际加载路径、宿主日志、页面和包版本，排除旧版 0.34.0 缓存。
- [ ] **接入基准样本**。验收时共 141 条记录、140 个不同 ID，加载 51 条，仅 5 条可选。接入其余 90 条，消解重复 ID 并保留来源和用途。逐库核对加载数、可选数与排除原因，禁止自动改为可探索状态。
- [ ] **修复提案统计**。回放历史 7 条提案，单列 2 条演示，真实统计只计 5 条。优先读取结构化判定，验证“不退化”不会被归为退化。换基线后不得继承旧通过结果。
- [x] **核验材料来源**。新增 `material-request` 登记本次请求；`material_matches()` 核对样本编号、请求材料和来源（请求材料、样本记录或请求范围内 Trace），伪造/跨请求/未知请求拒绝回填，合法结果返回 `basis`。测试：`test_material_matches_are_scoped_to_one_request`。

## 实机验收与合入条件

- [ ] **优先支持 Windows Sandbox 与 bubblewrap**。Windows 优先检测 Windows Sandbox，Linux 优先检测 bubblewrap。分别在真机验证可用性，记录实际后端。不可用时说明具体原因，禁止静默降级为普通进程并签发正式结果。
- [ ] **双平台隔离复验**。分别用人工标记测试记忆文件、历史会话和参考答案拒读，同时验证允许的输入可读。按平台保存脱敏证据，模拟结果不能代替实测。
- [ ] **真实配对复测**。固定版本、样本与配置，在授权预算内完成至少 3 次原版与候选配对。逐次核对调用事件、Token、轨迹 Step、父进程墙钟、分数与预算扣减。报告列出配对差值和方差。预算不足标为未验证。
- [ ] **复核阈值**。现有两次同候选同题运行均得 0.875，Token 分别为 566,306 和 182,337，无法据此推断优化收益。Token 与 Step 各 5% 容忍度、最低收益 3 分、默认复测 2 次均待校准。3 次配对用于验收流程，调整阈值需另附跨样本证据。

## P2　补齐追溯和异常测试

- [x] 保存复算所需的脱敏原始读数、配置版本和公式。报告 JSON 保存 `configVersion`、公式版本/定义、逐轮原始输入与 `recompute`（缺失指标列明）；旧记录渲染时补列缺失指标，不填零。测试：`test_saves_recompute_readings_config_version_and_missing_metrics`。
- [x] 实测中断恢复、重复回执与多实验组并行验证，确认不重复计费、不覆盖历史判定、搜索不占用预留验证预算。自动化测试覆盖重复回执拒绝与计量不变、多实验组验证预算预留且搜索不扣验证预算、验证中断保留 unverified。测试：`test_duplicate_receipt_is_rejected_without_double_count`、`test_parallel_groups_reserve_verification_without_spending_search_budget`、`test_stop_in_verification`。

P0 未关闭或 目标平台隔离或真实配对缺少证据时，暂缓合入主分支。

## 未勾选与待实机复验说明

- **连续自主优化**：已更新 `skills/evolve-drive/SKILL.md` 与客户端启动指令，要求启动后连续多轮推进并遵守暂停/停止；本机没有授权模型与真实 DSH 会话，多轮真实模型验收未执行。
- **版本一致**：客户端显示值改由宿主读取 `package.json` 版本并通过 `mount` 返回，宿主启动日志打印版本与加载目录；已用 host/client 单元测试核对，未重启真实 DSH 宿主核对加载路径和旧版缓存。
- **接入基准样本**：`bootstrap` 已改为按 ID 去重并保留来源/用途，输出加载数、可选数、重复 ID 与排除原因，不自动改变样本状态；工作机验收的 141 条记录与其余 90 条不在当前检出，未做逐库加载与可选数复核。
- **修复提案统计**：`evidenceStatus` 已优先读取结构化判定，修正“不退化”误判，并按基线过滤旧验证结果；7 条历史提案中单列 2 条演示、真实计 5 条需要工作机记录回放，未执行。
- **Windows Sandbox 与 bubblewrap**：已实现平台优先检测、Windows Sandbox 映射目录运行器与执行结果中的实际后端记录；Linux bubblewrap 与 Windows Sandbox 均未在真机验证可用性。
- **双平台隔离复验**：未在 Windows/Linux 真机执行标记记忆文件、历史会话和参考答案拒读测试。
- **真实配对复测与阈值复核**：没有授权模型预算与跨样本证据，未执行 3 次真实配对，也未校准 Token/Step 容忍度、最低收益与默认复测次数。
- 因此“P0 未关闭或目标平台隔离或真实配对缺少证据时，暂缓合入主分支”的合入条件仍未满足；上面未勾选项目保持待办。
