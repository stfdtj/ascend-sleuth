# 轻量诊断

工程师需要尽早知道下一步怎样验证。根据现场证据决定先回答、查资料、问问题还是深入排查。已有信息直接用，只追问能改变当前判断的事实，说明不同结果会怎样影响排查。无需先选流程或填完采集表。生产中断可查 [应急指南](emergency.md)。

## 怎样使用证据

只分析工程师提供的脱敏材料和可核验的公开资料。日志只取故障时间窗、相关 rank 和栈尾。区分现场事实、推断和未确认事项。结论要指向原文、文件位置或可复查的命令，指出什么结果会推翻判断。

已知案例编号可直接读原文。只有症状时先查索引，可跨分类。训练或推理以现场事实为准，不清楚时两边都查。设备侧主证据可查 `domains.yaml`，分类树 `triage-tree.yaml` 按需使用。

```bash
python3 scripts/sleuth_search.py "Alloc ns id fail" --platform A2
python3 scripts/sleuth_search.py EI0002 --kind reference
```

关键词按字面匹配，`--kind case` 只查案例，平台仅影响排序。每次最多返回五条及原文路径。检索失败时查 `knowledge/_index/`、`references/_summary-index.yaml`、流程分片或错误码表。先验资料可解释机制，不能代替案例核验。必要时查 `postmortems/`、[深度排查](steps/5-deep-dive.md) 或已有专业分析工具。只取需要的方法。

每单最多读五条候选案例全文，逐条核对平台、版本和 `quickly_check`。中断看报错签名，精度看数值阈值，性能看 profiler 指标。案例版本不符或无法比较时只提供线索和核验办法，不能判命中或照搬修复。详见 [版本判定](steps/4-verify.md)。

## 给建议前

- 有数据丢失风险时只建议先停训练、保留现场、通知 owner。不给修复或绕行办法。
- 由工程师操作，禁止访问或修改客户环境。会影响服务时说明副作用、操作窗口、验证和回退方法。证据不足时说明缺口。
- 同一问题两次实际应用修复仍失败，转人工。排除候选不计入失败次数。

## 留一份能续接的记录

记录必要原始证据或可访问的引用、关键判断及依据、排除项、风险、已尝试的修复和反馈、下一步。区分未查、查无匹配、记录缺失。只记发生过的动作。未分类时在结论的 `reason` 写明为何能直接判断，`output` 写核验结果。未验证前保留假设，不虚构命中或未命中。

**手工记录**　用 `python3 scripts/trace_begin.py --lite --slug YYYY-MM-DD-短名 --summary "现场现象"` 建单。用 `python3 scripts/shared_dir.py traces` 取主检出绝对路径。按 [事件格式](diagnosis-trace.md) 追加关键事件，保留时间和证据引用。给出修复后立即写 `feedback.outcome: pending` 和 `feedback_pending_since`，告知如何回报。结论用 `hit`、`miss` 或 `tier3`，收尾走 `scripts/trace_transition.py`，如实传入 `--to`、`--severity`、`--fix-emitted`、`--stop-reason`。收尾不代表现场已解决。收到回报再更新反馈，改摘要用 `--field content` 保留修订历史。

**Async Trace 已启用**　不运行手工写入命令。用 `trace_note` 记录关键判断和反馈，首条用 `scope: "lite"`，步骤号按动作实际含义填。用 `evidence_refs` 指向证据，收尾写 `summary` 和 `transition`（状态、风险、是否给修复、停止原因），给出修复后，在反馈事件中带上收尾状态，未回报先记 pending。记录缺失时检查 `gaps`，补齐依据后重新提交收尾事件。后台保存操作记录。旧插件不接受 lite 时先更新插件，不得静默丢弃记录。

**续接**　读原记录和新增反馈，核对引用是否仍可访问。先概括已知事实、风险、已试办法和未决问题，再从当前证据继续，不重复提问。手工模式沿用原会话。外置模式新会话首条用 `action: "resume"`、`resume_from: "<原 session_id>"`、`scope: "lite"` 和实际步骤。

日常只交付对话和记录。正式交接时按 [报告模板](report-template.md) 从最新记录生成，注明依据的记录时间。新反馈以记录为准，旧报告过期后按需重生成。外置模式可在对话交付报告，不直接改插件文件。独立运行 `python3 scripts/sediment_batch.py` 查看待复核会话，整理知识另走 `/to-postmortem` 和人审。只有发现流程问题才记录改进信号，不在诊断中启动演进实验。
