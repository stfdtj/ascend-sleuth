// 临时脚本用 Node 充当 CLI，实现两个 JSON 接口，不启动 DSH 或接触网络。
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtemp, mkdir, writeFile, readFile, rm } from 'node:fs/promises'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'
import { apply } from '../lib/index.js'
import { untilStopped } from '../lib/weekly.js'

const abort = new AbortController()
let complete, cancelled = false
const pending = new Promise(resolve => { complete = resolve })
const hung = untilStopped(pending, abort.signal, () => pending.then(task => task.cancel()))
abort.abort()
await assert.rejects(hung, /已停止/)
complete({ cancel() { cancelled = true } })
await pending
assert.ok(cancelled, '取消后才拿到的任务也要停止')

const repo = await mkdtemp(join(tmpdir(), 'weekly-'))
const inbox = join(repo, 'postmortems', 'inbox')
const dir = join(inbox, '.groom')
const config = join(dir, 'autoclose-config.json')
const weekly = { id: '17', sessionId: 'owner', target: { root: repo, repo: 'team/test', login: 'alice', remote: 'origin', base: 'main' },
  model: 'test', provider: 'local' }
const enable = () => writeFile(config, JSON.stringify({ enabled: true, weekly, intervalMinutes: 1 }))
const calls = []
const cleanup = []
const record = { session_id: 'local', fingerprint: 'abc', draft_key: 'auto-' + 'b'.repeat(24) }
let agentMode = 'ok'
let sweepResult
let model = weekly
let mode = 'workspace-write'
const ctx = {
  get(name) {
    if (name === 'agentDefaultModel') return { currentSelection: () => model }
    if (name === 'sessions') return {
      list: () => [{ id: 'other', cwd: repo }, { id: 'owner', cwd: repo }],
      get: id => id === 'owner' ? { id, cwd: repo } : undefined,
    }
    if (name === 'sandboxPolicy') return { resolve: arg => ({
      mode: arg?.session?.id === 'owner' ? mode : 'danger-full-access',
    }) }
    if (name === 'shell') return { async run(spec) {
      assert.ok(spec.signal)
      assert.equal(spec.sandboxPolicy.mode, mode)
      if (spec.command.includes('search_postmortems.py')) {
        assert.match(spec.command, /--quarterly-only/)
        const hit = { quarterly: [{ path: 'example.md', line: 1 }], local_unreviewed: [], unreadable: [] }
        const partial = { ...hit, unreadable: [{ path: 'bad.md' }] }
        // PowerShell 5.1 经 DSH 包装会把退出码 2 压成 1，所以用例按实际返回码造。
        const replies = {
          normal: { exitCode: 0, text: JSON.stringify(hit) },
          partial: { exitCode: 1, text: JSON.stringify(partial) },
          only: { exitCode: 1, text: JSON.stringify({ ...partial, quarterly: [] }) },
          legacy: { exitCode: 2, text: JSON.stringify(partial) },
          denied: { exitCode: 1, text: JSON.stringify(partial) },
          failure: { exitCode: 1, text: 'Traceback (most recent call last):' },
          crashed: { exitCode: 3, text: JSON.stringify(partial) },
          shape: { exitCode: 2, text: JSON.stringify({ quarterly: [], unreadable: [{ path: 'bad.md' }] }) },
        }
        const key = Object.keys(replies).find(name => spec.command.includes('"' + name + '"'))
        const reply = replies[key]
        return { exitCode: reply.exitCode, sandbox: { denied: key === 'denied' },
          stdout: { text: reply.text } }
      }
      if (!spec.command.includes('groom_sweep.py')) {
        const [, script, ...args] = spec.command.match(/"[^"]*"|\S+/g)
        if (args.includes('"--target"')) assert.equal(args.includes('"--local-only"'), !!weekly.target.localOnly)
        if (args.includes('"--save-draft"')) {
          const [sid, fp, tmp, sha, peerSha] = args.slice(-5).map(a => a.slice(1, -1))
          const md = tmp.endsWith('.md')
          const path = join(inbox, record.draft_key + (md ? '.md' : '.case.yaml'))
          if (agentMode === 'resume') {
            const peer = join(inbox, record.draft_key + (md ? '.case.yaml' : '.md'))
            assert.equal(peerSha, createHash('sha256').update(await readFile(peer)).digest('hex'))
          }
          assert.equal(sid, record.session_id)
          assert.equal(fp, record.fingerprint)
          if (sha !== 'new' && sha !== createHash('sha256').update(await readFile(path)).digest('hex')) {
            return { exitCode: 2, stdout: { text: '{"message":"草稿已变化"}' } }
          }
          await writeFile(path, await readFile(tmp), { flag: sha === 'new' ? 'wx' : 'w' })
          return { exitCode: 0 }
        }
        const { stdout } = await promisify(execFile)(process.execPath, [script, ...args.map(s => s.slice(1, -1))],
          { cwd: repo, signal: spec.signal, windowsHide: true })
        return { exitCode: 0, stdout: { text: stdout } }
      }
      calls.push(spec.command)
      if (sweepResult) return sweepResult
      return { exitCode: 0, stdout: { text: '{"ok":true,"results":[]}' } }
    } }
    if (name === 'agents') return { async create(spec) {
      assert.equal(spec.meta.cwd, repo)
      assert.equal(spec.agentOptions.model, weekly.model)
      let tool
      spec.setup({ get: () => ({
        restrict: mask => assert.deepEqual(mask.allow, []),
        guard: fn => assert.ok(fn({ name: 'bash' })),
        register: value => { tool = value },
      }) })
      return {
        agent: {
          session: { snapshotEvents: () => [{ type: 'turn/end', data: {
            reason: { kind: agentMode === 'error' ? 'error' : 'completed' },
          } }] },
          followup: input => calls.push(input.content[0].text),
          async whenIdle() {
            await assert.rejects(tool.execute({ action: 'write', path: '../x.md', text: 'oops' }))
            await assert.rejects(tool.execute({ action: 'read', path: config }))
            await assert.rejects(tool.execute({ action: 'push' }))
            await assert.rejects(tool.execute({ action: 'write', path: 'manual.md', text: 'oops' }))
            await assert.rejects(tool.execute({ action: 'auto', args: ['--record', 'foreign', 'abc'] }))
            const path = record.draft_key + '.case.yaml'
            if (agentMode === 'ok') {
              assert.match(await tool.execute({ action: 'search', text: 'normal' }), /"quarterly":\[/)
              assert.match(await tool.execute({ action: 'search', text: 'partial' }), /unreadable/)
              assert.match(await tool.execute({ action: 'search', text: 'only' }), /"quarterly":\[\]/)
              assert.match(await tool.execute({ action: 'search', text: 'legacy' }), /unreadable/)
              for (const text of ['denied', 'failure', 'crashed', 'shape']) {
                await assert.rejects(tool.execute({ action: 'search', text }), /未能执行/)
              }
              assert.equal(await tool.execute({ action: 'read', path: 'postmortems/2026-Q1/example.md' }), 'example')
              const text = '# sediment-auto/v1 abc\ncases: [{source_session: local, title: old}]'
              await assert.rejects(tool.execute({ action: 'write', path, text: text + ' traces/x.yaml' }), /本机路径/)
              await tool.execute({ action: 'write', path, text })
              assert.equal(await tool.execute({ action: 'read', path: join(inbox, path) }), text)
              assert.match(await tool.execute({ action: 'candidates', path }), /truncated/)
              const decision = { action: 'record', path, text: '{"final_decision":{"action":"new_pattern"}}' }
              await assert.rejects(tool.execute(decision), /补读快照原文/)
              await tool.execute({ action: 'read', path: 'knowledge/demo.yaml' })
              assert.match(await tool.execute(decision), /recorded/)
            } else if (agentMode === 'resume') {
              const text = '# sediment-auto/v1 abc\ncases: [{source_session: local}]'
              await tool.execute({ action: 'write', path, text })
              assert.equal(await readFile(join(inbox, path), 'utf8'), text)
              await tool.execute({ action: 'write', path: record.draft_key + '.md', text: '<!-- sediment-auto/v1 abc -->\nsource_session: local\nupdated' })
              await writeFile(join(inbox, path), text + '\n# 手工修订')
              await assert.rejects(tool.execute({ action: 'write', path, text }), /已变化/)
            } else {
              // 中断后的自动草稿可以原样重评，不能新建同名手稿或覆盖已有内容。
              assert.match(await tool.execute({ action: 'candidates', path }), /truncated/)
              await assert.rejects(tool.execute({ action: 'write', path: record.draft_key + '.md', text: 'overlap' }))
            }
            if (agentMode === 'revoke') await writeFile(config, '{"enabled":false}')
          },
        },
        dispose: () => calls.push('disposed'),
      }
    } }
  },
  effect(fn) { cleanup.push(fn()) },
}

const log = join(repo, 'log')
async function stub(scan, ready) {
  const scripts = join(repo, 'scripts')
  await mkdir(scripts, { recursive: true })
  await writeFile(log, '')
  await writeFile(join(scripts, 'groom_snapshot.py'),
    "console.log(JSON.stringify({ok:true,authoritative:true,worktree:process.cwd()}))")
  await writeFile(join(scripts, 'groom_candidates.py'),
    "const pos = process.argv.indexOf('--run-id');"
    + "if(pos<0||process.argv[pos+1]!=='sediment-auto/v1')process.exit(2);"
    + "const batch={orders:[{candidates:[{file:'knowledge/demo.yaml',truncated:['fix']}]}]};"
    + "require('node:fs').writeFileSync(process.argv[process.argv.indexOf('--out')+1], JSON.stringify(batch))")
  await writeFile(join(scripts, 'groom_record.py'), "console.log('recorded')")
  const prelude = "const args = process.argv.slice(2);const fs = require('node:fs');"
    + "if(!args.includes('--json')||!args.includes('--repo')) process.exit(2);"
  await writeFile(join(scripts, 'sediment_auto.py'), prelude
    + "const again = fs.readFileSync('log','utf8').includes('S');fs.appendFileSync('log','S');"
    + "console.log(JSON.stringify({ready_count:" + ready.length + ",items:again?[]:"
    + JSON.stringify(scan) + ",prompt:'整理本地'}))")
  await writeFile(join(scripts, 'sediment_publish.py'), prelude
    + "if(args.includes('--target')) console.log(JSON.stringify({ok:true,target:"
    + JSON.stringify(weekly.target) + "}));else { if(!args.includes('17'))process.exit(2);"
    + "fs.appendFileSync('log','P');console.log(JSON.stringify({ok:true,summary:'已登记'})) }")
}

try {
  await mkdir(dir, { recursive: true })
  await mkdir(join(repo, 'knowledge'))
  await writeFile(join(repo, 'knowledge', 'demo.yaml'), 'fix: full')
  await mkdir(join(repo, 'postmortems', '2026-Q1'))
  await writeFile(join(repo, 'postmortems', '2026-Q1', 'example.md'), 'example')
  await enable()
  await stub([], [])
  const plugin = apply(ctx, { repo, python: 'node', enabled: false, runOnStart: true })
  for (let i = 0; i < 200 && !plugin.state.weekly?.ok; i++) await wait(50)
  assert.equal(plugin.state.weekly?.ok, true, plugin.state.lastSummary)
  assert.equal(plugin.state.intervalMinutes, 10080)
  assert.match(calls[0], /groom_sweep\.py.*--fetch.*--apply/)
  assert.equal(calls.length, 1)
  assert.equal(await readFile(log, 'utf8'), 'S')
  assert.ok(Date.parse(plugin.state.nextRun) - Date.now() > 6 * 86400_000)
  await wait(100)
  cleanup.pop()()
  const stateFile = join(dir, 'autoclose-state.json')
  const saved = JSON.parse(await readFile(stateFile, 'utf8'))
  saved.nextRun = new Date(Date.parse(saved.nextRun) + 7200000).toISOString()
  await writeFile(stateFile, JSON.stringify(saved))
  const restarted = apply(ctx, { repo, python: 'node', runOnStart: true })
  for (let i = 0; i < 100 && !restarted.isRunning(); i++) await wait(50)
  assert.equal(restarted.isRunning(), true)
  assert.equal(restarted.state.nextRun, saved.nextRun)
  assert.equal(calls.length, 1, '未到下周，重启不补跑')
  const item = { ...record, draft_key: 'new' }
  await stub([], [item])
  model = { ...weekly, model: 'other' }
  assert.equal((await restarted.sweep()).ok, false)
  model = weekly
  mode = 'read-only'
  const before = await readFile(stateFile, 'utf8')
  assert.equal((await restarted.sweep()).ok, false)
  assert.equal(await readFile(stateFile, 'utf8'), before)
  mode = 'workspace-write'
  await restarted.configTick()
  assert.match(JSON.parse(await readFile(stateFile, 'utf8')).lastSummary, /授权会话/)
  assert.equal(calls.length, 1, '模型变化和只读模式都应在首次收尾前停止')
  mode = 'danger-full-access'
  assert.equal((await restarted.sweep({force:true})).ok, false, '旧授权不能自动获得完全权限')
  assert.equal(calls.length, 1)
  weekly.sandboxMode = mode
  await enable()
  await restarted.loadConfig()
  await restarted.resume()
  assert.equal((await restarted.sweep()).ok, true)
  mode = 'workspace-write'
  weekly.sandboxMode = mode
  await enable()
  await restarted.loadConfig()
  assert.equal(await readFile(log, 'utf8'), 'SP')
  assert.equal(calls.length, 2, '只有待发布清单时不启动模型')
  await stub([record], [item])
  assert.equal((await restarted.sweep()).ok, true)
  assert.match(calls.at(-2), /整理本地/)
  assert.equal(calls.at(-1), 'disposed')
  assert.equal(await readFile(log, 'utf8'), 'SSP')
  const originalTarget = weekly.target
  const missingStatus = { exitCode: 0, stdout: { text: JSON.stringify({
    ok: true, applied: true, checked: { ok: false, code: 'E_CHECK_PARTIAL' }, results: [],
  }) } }
  sweepResult = missingStatus
  weekly.target = { remote: 'corp', base: 'next', repo: 'codehub.example/team/kb', localOnly: true }
  await enable()
  await restarted.loadConfig()
  agentMode = 'resume'
  const file = record.draft_key + '.case.yaml'
  const sha = createHash('sha256').update(await readFile(join(inbox, file))).digest('hex')
  const companion = '<!-- sediment-auto/v1 abc -->\nsource_session: local'
  await writeFile(join(inbox, record.draft_key + '.md'), companion)
  await stub([{ ...record, step: 'resume', file, resume_sha256: sha,
    companion_sha256: createHash('sha256').update(companion).digest('hex') }], [item])
  assert.equal((await restarted.sweep()).ok, true, restarted.state.lastSummary)
  assert.equal(await readFile(log, 'utf8'), 'SS', '本地整理完成后不调用发布')
  assert.match(restarted.state.weekly.summary, /1 份草稿待手动提交/)
  assert.match(restarted.state.weekly.summary, /部分旧 PR 状态未查到/)
  weekly.target = originalTarget
  await enable()
  await restarted.loadConfig()
  agentMode = 'ok'
  // 本人修改过 PR，已合入但不能归档旧稿。周任务仍能发布其他就绪案例。
  sweepResult = { exitCode: 2, stdout: { text: JSON.stringify({
    ok: false, applied: true, checked: { ok: true }, summary: { failed: 1 },
    results: [{ draft: 'edited', status: 'head-mismatch', reason: 'PR head 已变化' }],
  }) } }
  await stub([], [item])
  const partial = await restarted.sweep()
  assert.equal(partial.resultSummary.failed, 1)
  assert.equal(partial.failures, 0)
  assert.equal(restarted.state.weekly.ok, true)
  assert.equal(await readFile(log, 'utf8'), 'SP')
  sweepResult = missingStatus
  await stub([], [item])
  assert.equal((await restarted.sweep()).ok, false)
  assert.equal(await readFile(log, 'utf8'), '')
  sweepResult = undefined
  for (agentMode of ['error', 'revoke']) {
    await stub([record], [item])
    assert.equal((await restarted.sweep()).ok, false)
    assert.equal(await readFile(log, 'utf8'), 'S')
  }
  console.log('weekly-smoke: ok')
} finally {
  cleanup.forEach(stop => stop())
  await rm(repo, { recursive: true, force: true })
}
