# 每周整理到本地 ZIP

在 DSH 的「自动沉淀」页核对整理远端、分支、模型服务、执行权限和 ZIP 目录，点「开启本地整理」。默认关闭。第一次扫描包括历史诊断，此后每七天运行一次。DSH 退出时不运行，重启后补跑过期任务。「立即运行一次」可以手动触发。连续失败三次会暂停，排除原因后点「恢复调度」。

## 工作范围

1. 插件用 `python scripts/sediment_auto.py --export` 扫描主检出的诊断。已解决的记录仍要核对本轮反馈、复核状态和撤销记录。普通手稿、已关联 PR 的草稿和未核清的旧提交留给人工处理。
2. 只把待处理项交给开启时选定的模型。受限会话按 to-postmortem 规则整理证据和复盘，再按 Groom 规则与知识库快照比对。模型只用本轮的本地工具。首次获取快照需要读取整理远端，模型服务会收到选中的材料。开启前请确认可以向该服务提供这些材料。
3. 有模型工作时，插件再调用一次同一命令，登记已完成的评估。只有就绪的新增或更新案例可打包，须有工程师验证或上游确认。仅复盘、跳过、待答复和待补证的内容保留在本机。登记后的 trace 保持 `submitted`，不表示已建 PR 或已入库。

每份就绪草稿对应一个 `<draft_key>.zip`。其中 `case.yaml` 是待审案例，`manifest.json` 只记录草稿键、评估编号和动作。用草稿键找回本机 inbox 中的原稿和来源。包内不复制原始 trace、配套复盘、评估文件或 PR 记录。交给别人前，请人工核对根因、验证来源和脱敏结果。

相同输入重跑会复用现有 ZIP。拿走文件后下次可重新生成，需要留存时请复制。同名包内容有差异时保留原包，核对草稿和评估后把旧包移到备份目录再重试。写入目录须支持硬链接。新增诊断事实会得到新的草稿键，旧包不删除。

## 目录与手动运行

默认写到主检出的 `postmortems/inbox/.groom/exports/`。要更改周任务的目录，先关闭任务，在主检出 `postmortems/inbox/.groom/autoclose-config.json` 的顶层增加 `"exportDir": ".local/groom"`，保留其他字段，刷新面板并核对后重新开启。目录必须在主检出内、由 Git 忽略，不能经过目录链接。

只读预览用第一条命令。第二条会登记已有的有效评估并写 ZIP，返回的 `items` 是仍需模型整理的诊断。单独运行脚本不会调用模型。

```bash
python scripts/sediment_auto.py --json
python scripts/sediment_auto.py --export .local/groom
```

「整理远端」列出本机 Git 远端和已知分支，也能手填分支名。点「保存远端」只更改整理来源。选「自动选择」时优先沿用已保存的提交目标，其次用知识库同步源。更换模型、执行权限、目录或来源后请重新开启。只读会话不能开启，工作区写权限不会自动升级为完全权限。

## 旧版升级

1. 先关闭旧自动任务。更新仓库、面板包和本插件，完全退出并重开 DSH。旧的收尾或发布授权不启动 ZIP 任务。无需搬动草稿或改写 trace。
2. 若面板提示有未完成的旧发布，按显示的仓库和提交核查原 PR。已有 PR 时手动登记链接，确认没有 PR 时保留草稿。核对完 `weekly-attempt.json` 里的全部条目后，将这个文件改名备份。核对前会跳过其中的草稿。
3. 已登记的旧 PR 可以在面板点「手动核对旧 PR 并预览收尾」，核清后再执行。面板只会处理本次预览中列出的提交。也可在仓库根运行 `python scripts/groom_sweep.py --fetch --json` 预览，另加 `--apply` 会处理全部匹配的已合入草稿，可用 `--submission-id <提交记录编号>` 限定范围。仅有旧正文标记时按 knowledge-groom 的旧 PR 说明核对原文。无需清空 `.groom/`。
4. 核对模型和目录后开启本地整理。周任务不会推送、查询 PR、自动归档或清理。手动提 PR 继续按 knowledge-groom 的提交清单核对。

## 安装

需要 Python、PyYAML、Git 及支持受限会话的 DSH。在仓库根执行 `node scripts/panel_install.js --all` 更新默认插件，完成后重启 DSH。单独安装时需同时更新 `dsh-sleuth-panels` 和 `dsh-sleuth-autoclose`。

### 单独换装（开发）

下面两条在单独换装或调试时用：

```
plugin_manager install_bundle(target: '<本目录绝对路径>')
```

或：

```
<安装目录>/runtime/cli/bin/dsh plugin --profile <profile> add "<本目录绝对路径>"
```

`dsh plugin add` 只把包装进 profile 依赖，不会登记成 bundle；只走这条路时，还要在
profile 的 `dsh.profile.bundles` 里补 `dsh-sleuth-autoclose`，否则 DSH 启动时不会加载它。
`plugin_manager install_bundle` 会同时完成依赖与 bundle 登记。

装完重启 DSH 生效。

卸：

```
plugin_manager remove_bundle(target: 'dsh-sleuth-autoclose')
```

卸载后重启 DSH；插件的 `ctx.effect` 清理函数会停掉定时器与 30 秒配置轮询。

## 自动发现

| 项 | 规则 |
|---|---|
| 检出 | 依次看：当前会话的 `cwd`、插件自身所在检出（link 安装时就是仓库）、进程 `cwd`；每个候选先用 `git rev-parse --git-common-dir` 归到主检出，再找 `scripts/sediment_auto.py` |
| 解释器 | 依次探测 `python3`、`python`、`py -3`，只选能 `import yaml` 且版本为 3.x 的；宿主能跑但沙箱里跑不起来的候选会被跳过 |

启动时没找到检出的，30 秒后再找一次；用户打开一个检出后不需要重启 DSH。

## 自测

```bash
python -m unittest tests.test_sediment_auto
node dsh-plugins/dsh-sleuth-autoclose/test/host-smoke.mjs
node dsh-plugins/dsh-sleuth-autoclose/test/weekly-smoke.mjs
```
