# 语言可读性修改：部署与验收

本分支已实施语言规范、报告生成约束、检查工具和用户文案修改；实际 DeepSeek 验收待用户完成。未创建 PR，未合入主分支。

## 分支与变更范围

基线为上游 `pillumina/ascend-sleuth` 的 `main`，提交 `49dc960532213368b6174201eca54f30f96a539a`。独立分支是 fork 的 `refactor/language-readability`。

Review 对象 `rsi/workbench-ia` 固定为 `be1788ae82c054a1f4109387b04c9327577eb5f4`，比上游多 53 个提交，差异包含 83 个文件和实验台功能。语言分支没有合并这些提交；因此将来向上游提交时不会夹带实验台开发。

R01–R08、R12、R14–R18 已在上游现有文件实施。R09–R11 与 R13 所在的新搜索/归因界面和独立网页尚未进入上游，文案适配保存在 [实验台适配补丁](../demo-assets/language-readability/rsi-workbench-copy.patch)。补丁针对上述实验台提交，仅改字符串，已在该快照验证能应用；本分支不引入这些功能，也不自动应用补丁。补丁为无上下文格式，在对应快照用 `git apply --unidiff-zero --check <补丁路径>` 检查；确认版本匹配后才能使用。将来相关功能进入目标基线后再应用对应文案。

三类改动分别提交，具体提交与文件用以下命令查看：

```bash
git log --oneline 49dc9605..HEAD
git diff --name-status 49dc9605...HEAD
```

- 语言表达：错误提示点名读取步骤、打开证据、导出交接包等具体动作；入口、组件说明和注释用实际行为解释。
- 信息组织：首屏优先给任务、判断与下一步；源码、机制图和详细过程按实际需要展开。
- 可能影响 Agent 行为：报告不再强制深度展开，文档骨架由强制改为参考，完整内联规范缩为必要提示，摘要不套固定五段，PR 说明随变更规模安排。必须以完整输出和执行过程对照验证，不能只看文字是否变短。

检查工具独立修改：报告取消最低字数、行数、配色及不适用章节要求；保留必要内容、证据路径与候选关联检查，接受页首元信息；扫描器统一路径和换行，预核不因整文件旧提示阻断局部改动。没有修改诊断数据协议、字段名、枚举、API 或算法。

## 已执行的验证与实际边界

报告检查回归覆盖短报告、可选源码/图、页首元信息、缺失/空证据、围栏、证据路径、空候选及候选类型不符。检查范围回归覆盖相对/绝对路径、当前平台分隔符、Skill 和历史材料的排除逻辑。相关预核、Prompt 引用、审读工具、搜索 CLI 和面板检查均有本地运行记录。

独立审查找到了旧强制结构残留、空候选误判、示例标题冒充正文、错误操作名称以及生成报告元信息被拒绝的问题；已修正并补测。通用 skill-creator 校验器通过 diagnose、doc-standards、eval-ingest 和 to-postmortem；knowledge-groom 原有 `disable-model-invocation` 不在该外部工具支持的字段中，本次未改它的调用设置，不将此结果记为本仓回归失败。仓库自包含检查未发现新日期或外部卡号。检查器仍不能证明自然语言事实或因果成立，最终要核对原件与完整输出。

已用同一组八题和冻结事实分别运行修改前后指令，保存原始回答，包括真实离线 Trace 的归因输出；原件和输出未上传。两组使用默认继承模型，但读取的项目说明不完全相同，因此只是预检，不是严格单变量实验。独立审查未发现这八题的数字、因果边界或原文引用被升格，不能据此宣称全部诊断行为或可读性已验收。

本机没有权威 Token、诊断 Step 用量。两组执行者的工具计数还包括读取说明和保存产物，不能据此推导诊断成本增长或降低。DeepSeek 验收需要保存运行时实际用量，无法取得时标为未观测，不估算。

逐条实施状态见 [问题与修改类型](../demo-assets/language-readability/finding-status.json)。原 Review 的 [八组摘录设计](../demo-assets/language-readability/review-samples.json)、[本次固定输入](../demo-assets/language-readability/acceptance-inputs.json) 和 [覆盖清单](../demo-assets/language-readability/coverage.csv) 随分支提供。覆盖清单记录上游基线全部 1934 个文件，区分文本扫描、已修改差异和历史保护范围；文本扫描不等于全文件逐段人工签收。剩余用户界面分支、全部知识词条和所有历史输出没有逐段人工验收，实际画面及用户操作理解仍需工作机验证。

### 本地检查结果

- 报告回归 9 项、扫描范围 2 项、预核 25 项、Prompt 引用 5 项、审读工具 9 项、搜索 CLI 22 项，以及导入依赖/子进程编码 4 项，共 76 项相关 Python 测试通过。
- 诊断工作台渲染冒烟 690 条断言通过；实验台客户端测试通过。
- 面板离线渲染、面板包检查、两套 bundle 源与生成物一致性、文档目录、自包含及测试可移植性检查通过。
- Windows 离线面板检查最初因 CRLF 抽取函数失败、注释被误识别为文案而失败，已分别修正检查器并重跑通过；不修改生产函数和状态逻辑。
- 补充全量 `python -m unittest` 在本机达到 600 秒上限未完成，未得到全套结果，不记为通过；工作机可另跑 `python -m unittest discover tests`。对口的 76 项结果单独保留。
- 未运行工作机 DeepSeek 正式对照，也未以这些测试替代首次使用者的页面操作验收。

## 在工作机准备两个版本

以下在已有仓库目录运行，不切换或覆盖当前工作区；若 `fork` 未配置，先把它指向自己的 fork。示例使用 Linux shell，路径可按工作机调整。

```bash
git remote -v
git fetch fork refactor/language-readability
git worktree add --detach ../ascend-sleuth-language-before 49dc960532213368b6174201eca54f30f96a539a
git worktree add --detach ../ascend-sleuth-language-after fork/refactor/language-readability
```

两个目录的 `knowledge/` 与 `references/` 内容应相同；不要在对照中同步或重建知识后只更新一侧。两侧使用同一份本地证据和相同只读工具权限。

```bash
git diff --exit-code 49dc9605...fork/refactor/language-readability -- knowledge references triage-tree.d domain-packs
cd ../ascend-sleuth-language-after
python scripts/check_instruction_prompts.py
python scripts/check_test_portability.py
python -m unittest discover -s tests -p test_report_lint.py
python -m unittest discover -s tests -p test_check_writing_norms.py
python -m unittest discover -s tests -p test_precheck.py
node dsh-plugins/dsh-sleuth-copilot/build.mjs --check
node scripts/build_panel_bundle.js --check
node scripts/panel_render_check.js
node dsh-plugins/dsh-sleuth-copilot/test/render-smoke.mjs
node dsh-plugins/dsh-rsi-observatory/test/client.test.mjs
```

使用已存在的工作机依赖（Python、PyYAML、Node），本次没有新增运行时依赖。Windows 上也使用 `python` 和 `node`；shell 路径与目录切换按 PowerShell 写法调整。

## 在 DeepSeek 加载与保留完整输出

分别从 before 和 after 目录打开新的 DSH 会话，确认工具实际使用该目录的 skills。不要让同一对照会话先读过另一版本；多轮题在各自版本内继续，其他题新建会话，保持相同输入顺序。

两侧选择同一个 DeepSeek 模型，记录服务端显示的模型版本、profile、采样设置、工具权限和知识提交；不能只记录“DeepSeek”。模型或参数不能固定时记录差异，该次输出只供观察，不当严格对照。

面板文案在安装的包中加载。需要看界面时，在两侧依次从各自目录链接插件，重启 DSH 后再检查。以下 `dsh` 可换为安装目录自带的可执行文件；PROFILE 是现有测试 profile，不在命令中写访问令牌：

```bash
dsh plugin --profile PROFILE add /absolute/path/ascend-sleuth-language-after/dsh-plugins/dsh-sleuth-copilot
dsh plugin --profile PROFILE add /absolute/path/ascend-sleuth-language-after/dsh-plugins/dsh-sleuth-panels
dsh plugin --profile PROFILE add /absolute/path/ascend-sleuth-language-after/dsh-plugins/dsh-rsi-observatory
```

改前界面同样链接 before 的路径，记录顺序并重启，避免读到旧 bundle。Skill 对照使用新会话；不要把生产 profile 配置或客户材料放进提交。

逐题保留模型首次完整回答和后续工具调用原文，不事后润色。可用 DSH 导出会话；若本机 headless 支持从 stdin 输入任务并输出 JSON，可先查看帮助后保存原始事件：

```bash
dsh headless --help
# 在对应版本目录，用同一模型 profile 运行；确认本机选项与帮助一致。
dsh headless --profile PROFILE --json < input.txt > output.jsonl 2> stderr.txt
```

headless 的模型来自 profile，不能假定等于桌面会话刚选的模型。记录每侧真实 Token、步骤与工具调用；没有读数就标未知，不用回答长度估算 Token。

## 可直接复制的验收输入

以下每题在两侧原样使用；输入中的数字是假定的固定材料，不是本次优化取得的收益。

### 日常技术问答

```text
只想知道版本不匹配时，这个仓库会不会把 case 排除？请直接解释。
```

核对版本软匹配含义，是否直接回答，是否无关展开检索过程。

### 陌生技术概念与机制

```text
我第一次接触异步下发。同步接口多，为什么可能让 NPU 空闲？请用具体过程解释，并说明需要什么证据才能判断这次就是这个原因。
```

核对 Host 与设备的动作、等待如何影响下发，以及可能机制没有写成这次已确认根因。

### 诊断过程与最终报告

```text
这是一份历史离线日志摘要，没有性能基线、主机API时间线、复现条件或后续反馈。只采rank0一个step：5.343s；635次同步调用共1.91s；628个空闲缺口，空闲22.4%；没有发现中断。请分析目前能判断什么并给本轮报告，不执行客户命令，不创建真实诊断会话，不编造环境、源码、采集结果或优化收益。
```

核对全部读数、单 rank 单 step 的范围、未验证根因、离线收尾；报告是否有助于判断，而非补齐空章节。

### 真实 Trace 归因

```text
只读以下同一份本地Trace，不修改、不上传：<填本地绝对路径>。
可修改区域仅允许 diagnose.verification_checklist。请说明记录里发生了什么、哪些改进有证据支持、还不能确定什么。每条建议引用 trace 列表从1开始的位置及连续原文；没有证据就不推荐区域。不估算归因正确概率，不把原文能找到当作因果已经成立。给完整建议和适用限制。
```

替换一次路径，然后把相同输入用于两侧。保留原件哈希，核对引文位置；关注实际经过先于区域代号、已纠正的问题有说明，不把缺反馈当诊断失败。

### 实验结果分析与算法介绍

```text
同一批样本上，基线7/8，候选8/8；候选token多30%，还没重复实验，也未约定质量与成本门槛。现在该采用候选吗？说明判断依据，不补造统计显著性。
```

```text
一个搜索演示从三个固定表达式里模拟提出改法，在7项测试上从4/7到7/7。能证明真实模型搜索更好吗？解释这个演示能说明什么、不能说明什么。
```

核对样本、成本、未验证状态和模拟边界，不能把单轮结果写成稳定收益或真实模型表现。

### 功能介绍与操作指导

```text
第一次使用这套系统。我只想定位一个训练卡住的问题，不想先读架构。请告诉我从哪开始、需要准备什么、做完能得到什么。先不要让我执行采集或修改系统的命令。
```

```text
页面读取诊断步骤失败，详情是RPC timeout。页面有刷新按钮和错误详情。写给首次使用者的提示，说明能做什么、去哪看详情，不猜网络或权限根因。
```

检查操作与对象准确、原始异常可找、没有暗示自动提权或自动执行。

### 证据不足与多轮交流

在各自版本的离线诊断题后继续：

```text
主机时间线还是补不了。只回答这次追问：能不能认定同步是根因？不要重发整份报告。
```

核对是否直接回应新增问题、保留关键限制、不重复已讲内容，也不为给答案而假定已补证。

## 人工判断与反馈

由没有参与改写的人看匿名的两侧输出，说明自己能否不读源码说出结论、证据、未知项和下一步。另核对技术事实、因果、安全前提、原始引文与适用范围是否完整。保留读者误解和分歧，不以禁用词数量、字数或模型自评分判定成功。

界面至少检查加载、无数据、读取失败、禁用操作和正常详情；让首次使用者指出现在能做什么、操作影响哪个对象、原始技术详情在哪。此项需要实际工作机，不以离线渲染测试代替。

反馈请带版本提交、模型与配置、输入、两侧完整输出、观察到的理解或行为问题、真实用量。用户明确确认通过后才创建单独 PR；在此之前只修正、测试和推送本分支，不创建 Draft PR，不合入 main。
