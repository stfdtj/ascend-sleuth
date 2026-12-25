---
name: diagnose
description: >
  根据现场证据定位昇腾训练或推理的中断、精度和性能问题。支持 /diagnose lite 轻量诊断。
  仅提供核验办法和安全建议，由工程师执行。
---

# Diagnose

只咨询排查方法时直接回答，不建诊断记录。续接旧单用 `/resume-diagnosis`。

- 用户明确指定 `/diagnose lite` 或轻量诊断时，读 [轻量诊断](references/lite.md)。
- 其余情况读 [标准诊断](references/standard.md)，沿用原流程。

只读所选入口。两份指南里的 `references/` 都相对于本技能目录，脚本命令从仓库根目录运行。不要访问客户环境或代为实施修复。有数据丢失风险时只建议先停训练、保留现场、通知 owner。
