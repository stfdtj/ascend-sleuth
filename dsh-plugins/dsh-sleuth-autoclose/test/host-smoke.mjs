// 旧授权不能开启新的周任务。全程使用临时目录和假宿主。
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'
import { apply } from '../lib/index.js'

const repo = await mkdtemp(join(tmpdir(), 'groom-host-'))
const dir = join(repo, 'postmortems', 'inbox', '.groom')
const config = join(dir, 'autoclose-config.json')
const save = doc => writeFile(config, JSON.stringify({ enabled: true, ...doc }))
const grant = { id: '1', sessionId: null, provider: 'fake', model: 'test', target: { root: repo, exportDir: join(dir, 'exports') } }
const calls = []
let dispose, release
let fail = false
const ctx = {
  get(name) {
    if (name === 'sandboxPolicy') return { resolve: () => ({ mode: 'workspace-write' }) }
    if (name === 'agentDefaultModel') return { currentSelection: () => grant }
    if (name === 'shell') return { async run({ command, sandboxPolicy }) {
      assert.equal(sandboxPolicy.workspaceRoot, repo)
      calls.push(command)
      assert.match(command, /sediment_auto\.py/)
      if (fail) throw new Error('synthetic failure')
      if (command.includes('--target')) return { exitCode: 0, stdout: { text: JSON.stringify({ target: grant.target }) } }
      assert.ok(command.includes('--export'))
      await new Promise(resolve => { release = resolve })
      return { exitCode: 0, stdout: { text: '{"items":[],"exported":[],"directory":"local"}' } }
    } }
  },
  effect(make) { dispose = make() },
}
try {
  await mkdir(dir, { recursive: true })
  await save({ runNow: true, confirmFirstRun: true })
  const plugin = apply(ctx, { repo, python: 'python', enabled: true, runOnStart: true })
  await wait(100)
  assert.equal(plugin.isRunning(), false)
  assert.equal((await plugin.sweep()).reason, 'disabled')
  await save({ weekly: { ...grant, target: { login: 'old' } }, requestId: 'old', runNow: true })
  await plugin.configTick()
  assert.equal(plugin.isRunning(), false)
  assert.deepEqual(calls, [])
  await save({ weekly: grant })
  await plugin.loadConfig()
  const running = plugin.sweep()
  for (let i = 0; i < 100 && !release; i++) await wait(20)
  assert.ok(release)
  assert.equal((await plugin.sweep()).reason, 'in-flight')
  release()
  assert.ok((await running).ok)
  fail = true
  for (let i = 1; i <= 3; i++) assert.equal((await plugin.sweep()).failures, i)
  assert.equal((await plugin.sweep()).reason, 'paused')
  const state = JSON.parse(await readFile(join(dir, 'autoclose-state.json'), 'utf8'))
  assert.ok(state.paused)
  assert.equal(state.nextRun, '')
  assert.match(state.lastSummary, /synthetic failure/)
  await plugin.resume()
  assert.equal(plugin.state.failures, 0)
  assert.ok(plugin.isRunning())
  await save({ enabled: false })
  await plugin.configTick()
  assert.equal(plugin.isRunning(), false)
  assert.equal(plugin.state.nextRun, '')
  console.log('host-smoke: ok')
} finally {
  dispose?.()
  await rm(repo, { recursive: true, force: true })
}
