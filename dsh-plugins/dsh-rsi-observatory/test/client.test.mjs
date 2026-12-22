// client 半测试：模块形态、主导航、纯展示工具与各页首屏。
// 用 vm + mock React，不依赖 DSH、不碰浏览器；真实交互仍在宿主或本地替身里验收。

import assert from 'node:assert/strict'
import test from 'node:test'
import vm from 'node:vm'
import { readFileSync } from 'node:fs'

const src = readFileSync(new URL('../lib/client.js', import.meta.url), 'utf8')

const BOOT = {
  ok: true,
  root: '/repo',
  base: '/repo/.s2-replay/evolve',
  defaults: { target: 'skill', loop: 'gepa', recipe: '' },
  targets: [
    { id: 'skill', description: '诊断说明' },
    { id: 'knowledge', description: '知识条目' },
  ],
  regions: [
    { id: 'diagnose.routing_hints', targetKind: 'skill', description: 'triage 提示、追问顺序、路由提示；不改 phase' },
    { id: 'diagnose.knowledge_usage', targetKind: 'skill', description: '知识检索顺序与候选数' },
  ],
  loops: [
    { id: 'gepa', kind: 'search', targets: ['skill'], roles: ['eval'], params: { population: 4 }, description: '多改法与不同样本优势' },
    { id: 'baseline', kind: 'control', targets: ['skill'], roles: ['eval'], params: {}, description: '对照组' },
  ],
  recipes: [
    { id: 'gepa-default', loop: 'gepa', description: 'GEPA 默认配方', params: { population: 4 } },
  ],
  proposalPolicies: [{ id: 'alphaevolve', description: '按场景选择提案' }],
  samples: [
    { id: 'S-EVAL', purpose: 'evaluation', status: 'active', path: 'samples/S-EVAL.yaml', title: '评估样本' },
    { id: 'S-TEST', purpose: 'test', status: 'active', path: 'samples/S-TEST.yaml', title: '测试样本' },
  ],
  configDefaults: {
    global: { evolution: { role: 'maintainer', policy: { decision: { alpha: 0.1 } } } },
    recipes: { 'gepa-default': { params: { population: 4, seed: 0 } } },
  },
  policy: {
    objective: { primary: 'case_hit', hard_constraints: ['safety', 'fix'] },
    decision: { method: 'paired_binary', alpha: 0.1 },
    samples: { field_eval: 9 },
    rubrics: { case_version: 'case-v1', threshold: 0.7 },
  },
}

const PROPOSALS = [
  {
    proposalId: 'P-1', name: '路由提示按现象分组', summary: '路由提示按现象分组', problem: '工程师找不到对应现象',
    target: 'skill', component: 'diagnose.routing_hints', status: 'candidate',
    decision: 'insufficient', at: '2026-12-01T02:00:00Z', latestEventId: 'E-2',
    baselineEventId: 'E-1', versionCount: 2, headline: '改动 skills/diagnose/SKILL.md，1 处：新增 2 行，删除 1 行',
    files: ['skills/diagnose/SKILL.md'], hasCandidate: true, evidence: ['trace-1'],
    versions: [
      {
        eventId: 'E-1', at: '2026-12-01T01:00:00Z', kind: 'proposal', experimentId: '',
        name: '路由提示按现象分组', summary: '路由提示按现象分组', decision: '',
        headline: '改动 skills/diagnose/SKILL.md，1 处：新增 1 行，删除 0 行',
        hasCandidate: true, parent: null, diff: '--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1,2 @@\n+路由提示\n',
      },
      {
        eventId: 'E-2', at: '2026-12-01T02:00:00Z', kind: 'experiment', experimentId: 'EX-1',
        name: '路由提示按现象分组', summary: '路由提示按现象分组', decision: 'insufficient',
        headline: '改动 skills/diagnose/SKILL.md，1 处：新增 2 行，删除 1 行',
        hasCandidate: true, parent: 'E-1', diff: '--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1,2 @@\n-旧\n+路由提示\n+补充\n',
      },
    ],
    records: [],
    validations: [],
  },
]

function makeReact() {
  return {
    createElement(type, props, ...children) {
      return { type, props: props || {}, children }
    },
    useState(value) { return [value, () => {}] },
    useEffect() {},
    useMemo(fn) { return fn() },
  }
}

function loadPlugin(services = {}, reactOverride = null, globals = {}) {
  let definition = null
  const documentStub = {
    head: { appendChild() {} },
    createElement() {
      return { dataset: {}, textContent: '', remove() {}, setAttribute() {} }
    },
  }
  const context = vm.createContext({
    ...globals,
    window: { __ModuleLoader__: { load(value) { definition = value } } },
    document: documentStub,
    navigator: { clipboard: { writeText() { return Promise.resolve() } } },
    console,
    setInterval() { return 1 },
    clearInterval() {},
  })
  vm.runInContext(src, context, { filename: 'client.js' })
  assert.ok(definition, 'client.js 应调用 window.__ModuleLoader__.load')
  assert.equal(definition.id, 'dsh-rsi-observatory')
  const React = reactOverride || makeReact()
  const plugin = definition.factory((name) => {
    assert.equal(name, 'react')
    return React
  })
  const slots = {
    inject(name, register) { register(); return () => {} },
    register(options, component) { return Object.assign({}, options, { component }) },
  }
  const ctx = {
    get(name) {
      return services[name] !== undefined ? services[name] : (name === 'slots' ? slots : undefined)
    },
    effect(fn) { const dispose = fn(); return () => { if (typeof dispose === 'function') dispose() } },
  }
  plugin.apply(ctx)
  return { plugin, documentStub }
}

function makeStatefulRuntime(delayMs = 8) {
  const components = new Map()
  let counters = new Map()
  let currentStore = null
  function begin(key) {
    if (!components.has(key)) components.set(key, { hooks: [], deps: [], effects: [], cursor: 0 })
    currentStore = components.get(key)
    currentStore.cursor = 0
  }
  const React = {
    createElement(type, props, ...children) {
      const merged = Object.assign({}, props || {})
      if (children.length === 1) merged.children = children[0]
      else if (children.length > 1) merged.children = children
      if (typeof type === 'function') {
        const name = (type.name || 'anon') + ':' + String(counters.get(type) || 0)
        counters.set(type, (counters.get(type) || 0) + 1)
        const parent = currentStore
        begin(name)
        const tree = type(merged)
        currentStore = parent
        return tree
      }
      return { $$el: true, type, props: merged }
    },
    useState(initial) {
      const store = currentStore
      const index = store.cursor++
      if (!(index in store.hooks)) store.hooks[index] = typeof initial === 'function' ? initial() : initial
      return [store.hooks[index], (next) => {
        store.hooks[index] = typeof next === 'function' ? next(store.hooks[index]) : next
      }]
    },
    useMemo(fn) {
      const store = currentStore
      const index = store.cursor++
      if (!(index in store.hooks)) store.hooks[index] = fn()
      return store.hooks[index]
    },
    useEffect(fn, deps) {
      const store = currentStore
      const index = store.cursor++
      const prev = store.deps[index]
      const same = prev && Array.isArray(deps) && deps.length === prev.length
        && deps.every((item, offset) => Object.is(item, prev[offset]))
      if (same) return
      store.deps[index] = deps
      store.effects.push(fn)
    },
    useCallback(fn, deps) {
      const store = currentStore
      const index = store.cursor++
      const prev = store.deps[index]
      if (prev && Array.isArray(deps) && deps.length === prev.deps.length
        && deps.every((item, offset) => Object.is(item, prev.deps[offset]))) {
        return prev.fn
      }
      store.deps[index] = { fn, deps }
      return fn
    },
  }
  function runEffects() {
    for (const store of components.values()) {
      const queue = store.effects.splice(0)
      for (const fn of queue) fn()
    }
  }
  async function render(component, props, rounds = 4) {
    let tree = null
    for (let round = 0; round < rounds; round += 1) {
      counters = new Map()
      begin('Page:0')
      tree = component(props)
      currentStore = null
      runEffects()
      await new Promise((resolve) => setTimeout(resolve, round === 0 ? delayMs * 3 : delayMs))
    }
    counters = new Map()
    begin('Page:0')
    tree = component(props)
    currentStore = null
    return tree
  }
  return { React, render }
}

function walkRuntime(node, visit) {
  if (node === null || node === undefined) return
  if (Array.isArray(node)) { node.forEach((item) => walkRuntime(item, visit)); return }
  if (typeof node === 'string' || typeof node === 'number') return
  if (!node.$$el && !node.props) return
  visit(node)
  walkRuntime(node.props && node.props.children, visit)
}

function findRuntimeInput(tree, predicate) {
  let found = null
  walkRuntime(tree, (node) => {
    if (found || !node.$$el) return
    if ((node.type === 'input' || node.type === 'textarea' || node.type === 'select')
      && predicate(node)) found = node
  })
  return found
}

function findRuntimeButton(tree, text) {
  let found = null
  walkRuntime(tree, (node) => {
    if (found || !node.$$el || node.type !== 'button') return
    if (runtimeText(node).indexOf(text) >= 0) found = node
  })
  return found
}

function runtimeText(node) {
  if (node === null || node === undefined) return ''
  if (Array.isArray(node)) return node.map(runtimeText).join(' ')
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (node.$$el) return runtimeText(node.props && node.props.children)
  return ''
}

function setRuntimeValue(node, value) {
  assert.ok(node && typeof node.props.onChange === 'function', '应找到可修改的输入')
  node.props.onChange({ target: { value } })
}

function toggleRuntimeCheckbox(node, checked) {
  assert.ok(node && typeof node.props.onChange === 'function', '应找到可切换的复选框')
  node.props.onChange({ target: { checked: checked !== false } })
}

function render(node) {
  if (node === null || node === undefined || node === false) return []
  if (typeof node === 'string' || typeof node === 'number') return [String(node)]
  if (Array.isArray(node)) return node.flatMap(render)
  const props = Object.assign({}, node.props || {})
  if (node.children && node.children.length) {
    props.children = node.children.length === 1 ? node.children[0] : node.children
  }
  if (typeof node.type === 'function') return render(node.type(props))
  if (typeof node.type === 'string' && Object.prototype.hasOwnProperty.call(props, 'value')) {
    return [String(props.value)]
  }
  return render(node.children || [])
}

function textOf(node) {
  return render(node).join(' ')
}

function visibleTextOf(node) {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(visibleTextOf).join(' ')
  if (typeof node.type === 'function') {
    const props = Object.assign({}, node.props || {})
    if (node.children && node.children.length) {
      props.children = node.children.length === 1 ? node.children[0] : node.children
    }
    return visibleTextOf(node.type(props))
  }
  if (node.type === 'details' && !node.props.open) {
    return visibleTextOf(node.children.find((child) => child && child.type === 'summary'))
  }
  return visibleTextOf(node.children || [])
}

function panel(name, props) {
  const { plugin } = loadPlugin()
  return plugin.__test[name](Object.assign({}, props))
}

test('模块形态与三个注册面', () => {
  const { plugin } = loadPlugin()
  assert.equal(plugin.name, 'dsh-rsi-observatory')
  assert.ok(plugin.inject.includes('slots'))
  assert.ok(plugin.inject.includes('connection'))
  assert.ok(plugin.inject.includes('uiWorkspace'))

  const registered = []
  const slots = {
    inject(name, register) { registered.push({ name, entry: register() }); return () => {} },
    register(options, component) { return Object.assign({}, options, { component }) },
  }
  const ctx = {
    get(name) { return name === 'slots' ? slots : undefined },
    effect(fn) { const dispose = fn(); return () => { if (typeof dispose === 'function') dispose() } },
  }
  const dispose = plugin.apply(ctx)
  assert.equal(typeof dispose, 'function')
  const main = registered.find((item) => item.name === 'main')
  const side = registered.find((item) => item.name === 'sidebar.panellist')
  const composer = registered.find((item) => item.name === 'conversation.input.right')
  assert.ok(main)
  assert.equal(main.entry.key, 'rsi-observatory')
  assert.ok(side)
  assert.equal(side.entry.label, '实验台')
  assert.ok(composer)
  dispose()
})

test('分析归入实验监控，不保留独立入口', () => {
  const { plugin } = loadPlugin()
  const labels = plugin.__test.TABS.map((item) => item.label)
  assert.equal(JSON.stringify(labels),
    JSON.stringify(['实验', '实验监控', '资源']))
  const text = visibleTextOf(panel('Page', { sessionId: '' }))
  for (const label of labels) assert.ok(text.includes(label), label)
  assert.ok(!text.includes('开始页'))
  assert.ok(!text.includes('首页'))
})

test('实验监控显示真实运行状态并调用运行控制', async () => {
  const runtime = makeStatefulRuntime()
  const calls = []
  const monitor = {
    ok: true, experimentId: 'EX-1', runId: 'EX-1', prepId: 'EX-1', name: 'EX-1',
    status: 'waiting_approval', phase: 'evaluate', stage: 'arm',
    automationMode: 'assisted', loop: 'gepa', arm: 'gepa',
    waitingApproval: true, actionKey: 'key-1', paused: false,
    agentSessionId: 'sess-1',
    agentSession: { active: true, running: true, pendingInput: ['question'] },
    updatedAt: '2026-12-18T02:00:00+00:00', secondsSinceUpdate: 5, stale: false,
    bestScore: 0.5, stopReason: null, algorithmStopReason: null,
    budget: { totals: { target_runs: { used: 1, limit: 4 }, tokens: { used: 50, limit: 1000 },
      worker_calls: { used: 0, limit: null } } },
    candidates: [
      { arm: 'gepa', candidateId: 'seed', parentIds: [], meanScore: 0.5,
        evaluated: 1, total: 1, status: 'evaluated', isInitial: true, isBest: true,
        textDigest: 'a'.repeat(64) },
    ],
    evaluations: [{ evaluationId: 'gepa:seed:s1', candidateId: 'seed', sampleId: 's1',
      score: 0.5, tokens: 50, at: '2026-12-18T02:00:00+00:00', source: 'decision_log' }],
    events: [{ seq: 1, kind: 'evaluate', candidateId: 'seed', sampleId: 's1', score: 0.5,
      at: '2026-12-18T02:00:00+00:00' }],
    currentAction: { kind: 'evaluate', candidateId: 'seed', sampleId: 's1' },
    nextCursor: '1', full: true, cursorReset: false,
  }
  const services = {
    connection: { rpc: { call: async (_channel, endpoint, payload) => {
      if (endpoint !== 'rsi-prep') return { ok: true, value: {} }
      calls.push(payload)
      if (payload.action === 'mount') return { ok: true, value: {
        ok: true, bootstrap: BOOT, pluginVersion: '9.9.9', proposals: [], preps: [], validationPackages: [],
        runs: [{ prepId: 'EX-1', name: 'EX-1', automationMode: 'assisted', phase: 'arm',
          waitingApproval: true, actionKey: 'key-1', pendingKind: 'evaluate',
          agentSessionId: 'sess-1' }],
        list: { experiments: [], searches: [] },
      } }
      if (payload.action === 'run-monitor') return { ok: true, value: monitor }
      if (payload.action === 'run-control') return { ok: true, value: { ok: true, run: {} } }
      return { ok: true, value: { ok: true } }
    } } },
    uiWorkspace: { openSession(id) { calls.push({ type: 'open', id }) } },
  }
  const { plugin } = loadPlugin(services, runtime.React)
  let tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  assert.ok(runtimeText(tree).includes('v9.9.9'))
  findRuntimeButton(tree, '实验监控').props.onClick()
  tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 8)
  assert.ok(runtimeText(tree).includes('等待对话确认'))
  assert.ok(runtimeText(tree).includes('EX-1'))
  assert.ok(runtimeText(tree).includes('Agent 会话活跃'))
  assert.ok(runtimeText(tree).includes('等待回答'))
  assert.equal(findRuntimeButton(tree, '批准当前动作'), null)
  findRuntimeButton(tree, '暂停').props.onClick()
  tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  assert.ok(calls.some((entry) => entry.action === 'run-control'
    && entry.payload.command === 'pause' && entry.payload.actionKey === 'key-1'))
  findRuntimeButton(tree, '打开会话').props.onClick()
  assert.ok(calls.some((entry) => entry.type === 'open' && entry.id === 'sess-1'))
})

test('会话状态文本区分待处理事项与读取失败', () => {
  const { plugin } = loadPlugin()
  const agentSessionText = plugin.__test.agentSessionText
  assert.equal(agentSessionText({
    agentSessionId: 's1', agentSession: { active: true, running: false, pendingInput: ['approval'] },
  }), '会话空闲 · 待人工处理：等待审批')
  assert.equal(agentSessionText({
    agentSessionId: 's1', agentSession: { active: false, running: false, pendingInput: [] },
  }), '会话未加载')
  assert.equal(agentSessionText({ agentSessionId: 's1', agentSessionError: '未提供状态接口' }),
    '会话状态不可读：未提供状态接口')
})

test('候选树只按记录中的父节点建树，缺失关系不推断', () => {
  const { plugin } = loadPlugin()
  const t = plugin.__test
  const tree = t.buildCandidateTree([
    { arm: 'gepa', candidateId: 'seed', parentIds: [], isInitial: true, status: 'evaluated' },
    { arm: 'gepa', candidateId: 'c1', parentIds: ['seed'], status: 'evaluated' },
    { arm: 'gepa', candidateId: 'c5', parentIds: ['c3'], status: 'evaluating' },
    { arm: 'gepa', candidateId: 'c6', parentIds: ['c3', 'c5'], status: 'pending' },
    { arm: 'other', candidateId: 'c1', parentIds: ['seed'], status: 'pending' },
  ])
  assert.equal(tree.roots.length, 3)
  assert.equal(tree.byKey['gepa:seed'].children[0].key, 'gepa:c1')
  assert.equal(tree.byKey['gepa:c5'].inheritance, 'missing')
  assert.equal(tree.byKey['gepa:c6'].children.length, 0)
  assert.equal(tree.byKey['other:c1'].inheritance, 'missing')
  assert.equal(t.monitorDisplayStatus({ status: 'running', stale: true }), 'running')
  assert.equal(t.monitorDisplayStatus({
    status: 'running', stale: false, agentSession: { active: false, running: false },
  }), 'waiting_agent')
  assert.equal(t.monitorDisplayStatus({
    status: 'running', stale: false, agentSession: { active: true, running: true },
  }), 'running')
  assert.equal(t.monitorDisplayStatus({
    status: 'waiting_result', stale: true, secondsSinceUpdate: 1400,
    currentAction: { kind: 'evaluate' }, agentSession: { active: true, running: true },
  }), 'waiting_result')
  assert.equal(t.monitorDisplayStatus({
    status: 'waiting_result', stale: true, secondsSinceUpdate: 1801,
    currentAction: { kind: 'evaluate' }, agentSession: { active: true, running: false },
  }), 'lost')
  assert.equal(t.monitorStatusLabel('waiting_approval'), '等待对话确认')
  assert.equal(t.monitorEventText({
    seq: 1, kind: 'evaluate', candidateId: 'c1', sampleId: 's1', score: 0.5,
  }), '评估完成：c1 · 样本 s1 · 评分 0.5')
  assert.equal(t.monitorEventText({
    seq: 2, kind: 'evaluate', eval: true, candidateId: 'seed', score: 1,
  }), '复评完成：seed · 评分 1')
})

test('监控增量按事件序号与评估编号去重合并', () => {
  const { plugin } = loadPlugin()
  const t = plugin.__test
  const events = t.mergeMonitorEvents(
    [{ seq: 1, kind: 'evaluate' }, { seq: 2, kind: 'action_issued' }],
    [{ seq: 2, kind: 'evaluate' }, { seq: 3, kind: 'reflect' }])
  assert.equal(JSON.stringify(events.map((item) => item.seq)), JSON.stringify([1, 2, 3]))
  assert.equal(events[1].kind, 'evaluate')
  const evaluations = t.mergeMonitorEvaluations(
    [{ evaluationId: 'x', source: 'candidate_scores', score: 0.1 }],
    [{ evaluationId: 'x', source: 'decision_log', score: 0.2 }])
  assert.equal(evaluations.length, 1)
  assert.equal(evaluations[0].score, 0.2)
})

test('实验监控展示候选树、缺失指标与候选正文', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const monitor = {
    ok: true, experimentId: 'EX-1', runId: 'EX-1', prepId: 'EX-1', name: 'EX-1',
    status: 'running', phase: 'evaluate', stage: 'arm', automationMode: 'assisted',
    loop: 'gepa', arm: 'gepa', agentSessionId: 'sess-1',
    agentSession: { active: true, running: true, pendingInput: [] },
    updatedAt: '2026-12-18T02:00:00+00:00', secondsSinceUpdate: 3, stale: false,
    waitingApproval: false, paused: false, bestScore: 0.75,
    budget: { totals: {
      target_runs: { used: 2, limit: 4 },
      tokens: { used: null, limit: 1000 },
      worker_calls: { used: 1, limit: null },
    } },
    candidates: [
      { arm: 'gepa', candidateId: 'seed', parentIds: [], meanScore: 0.5,
        evaluated: 1, total: 1, status: 'evaluated', isInitial: true, isBest: false,
        textDigest: 'a'.repeat(64) },
      { arm: 'gepa', candidateId: 'c1', parentIds: ['seed'], meanScore: 0.75,
        evaluated: 1, total: 1, status: 'evaluated', isInitial: false, isBest: true,
        textDigest: 'b'.repeat(64) },
    ],
    evaluations: [{ evaluationId: 'gepa:c1:s1', candidateId: 'c1', sampleId: 's1',
      score: 0.75, tokens: null, at: '2026-12-18T02:00:00+00:00', source: 'decision_log' }],
    events: [{ seq: 1, kind: 'evaluate', candidateId: 'c1', sampleId: 's1',
      score: 0.75, at: '2026-12-18T02:00:00+00:00' }],
    currentAction: { kind: 'evaluate', candidateId: 'c1', sampleId: 's1' },
    nextCursor: '1', full: true, cursorReset: false,
  }
  const prep = async (action, payload) => {
    calls.push({ action, payload })
    if (action === 'run-monitor') return monitor
    if (action === 'candidate-read') {
      return { ok: true, text: '候选正文', textLength: 4 }
    }
    return { ok: true }
  }
  let tree = await runtime.render(plugin.__test.MonitorPanel, {
    sessionId: 's-1', prep, runs: [{ prepId: 'EX-1', name: 'EX-1' }], initialRun: 'EX-1',
  }, 5)
  const text = runtimeText(tree)
  assert.ok(text.includes('等待评估结果'))
  assert.ok(text.includes('Agent 会话活跃'))
  assert.ok(text.includes('当前最优评分'))
  assert.ok(text.includes('c1'))
  assert.ok(text.includes('评估完成：c1 · 样本 s1 · 评分 0.75'))
  assert.ok(text.includes('未记录'))
  assert.ok(!text.includes('低功耗 ·'))
  const candidate = findRuntimeInput(tree,node=>node.props['aria-label']==='候选')
  assert.ok(candidate)
  candidate.props.onChange({target:{value:'gepa:c1'}})
  tree = await runtime.render(plugin.__test.MonitorPanel, {
    sessionId: 's-1', prep, runs: [{ prepId: 'EX-1', name: 'EX-1' }], initialRun: 'EX-1',
  }, 5)
  assert.ok(!calls.some(call=>call.action==='candidate-read'))
  findRuntimeButton(tree,'查看修改').props.onClick()
  tree = await runtime.render(plugin.__test.MonitorPanel, {
    sessionId: 's-1', prep, runs: [{ prepId: 'EX-1', name: 'EX-1' }], initialRun: 'EX-1',
  }, 5)
  assert.ok(calls.some((call) => call.action === 'candidate-read'
    && call.payload.candidateId === 'c1' && call.payload.arm === 'gepa'))
  assert.ok(runtimeText(tree).includes('修改内容'))
})

test('一键启动在保存会话关联失败后可以只修复关联', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const monitorOpened = []
  let sessionAttempt = 0
  const prep = async (action, payload) => {
    calls.push({ action, payload })
    if (action === 'explore-state') {
      return { ok: true, seedFiles: [],
        effective: { ok: true, params: {}, budget: { target_runs: 4 } } }
    }
    if (action === 'generate') {
      return { ok: true, id: 'prep-1', traceName: '实验',
        dir: '.s2-replay/evolve/workspace/prep/prep-1',
        task: '运行 arms init，再循环 arms next/apply。' }
    }
    if (action === 'run-start') return { ok: true, run: { prepId: 'prep-1' } }
    if (action === 'run-session') {
      sessionAttempt += 1
      if (sessionAttempt === 1) {
        const failure = new Error('关联写入失败')
        failure.code = 'E_SESSION_BIND'
        failure.details = { sessionId: 'sess-1', stage: 'bind' }
        throw failure
      }
      return { ok: true, sessionId: 'sess-1' }
    }
    return { ok: true }
  }
  const props = { boot: BOOT, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' },
    onOpenMonitor: function (id) { monitorOpened.push(id) } }
  props.initialView = 'new'
  let tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  toggleRuntimeCheckbox(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints'))
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  toggleRuntimeCheckbox(findRuntimeInput(tree, (node) => node.type === 'input'
    && node.props.type === 'checkbox' && node.props['aria-label'] === '选择样本 评估样本'))
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  setRuntimeValue(findRuntimeInput(tree, (node) => node.type === 'textarea'
    && node.props['aria-label'] === '初始版本'), '初始正文')
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  findRuntimeButton(tree, '开始实验').props.onClick()
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 6)
  assert.ok(runtimeText(tree).includes('修复会话关联'))
  assert.equal(monitorOpened.length, 0)
  findRuntimeButton(tree, '修复会话关联').props.onClick()
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 6)
  const sessions = calls.filter((call) => call.action === 'run-session')
  assert.equal(sessions.length, 2)
  assert.equal(sessions[1].payload.sessionId, 'sess-1')
  assert.equal(sessions[1].payload.resume, 'bind')
  assert.deepEqual(monitorOpened, ['prep-1'])
})

test('文案映射保留未知枚举原值', () => {
  const { plugin } = loadPlugin()
  const t = plugin.__test
  assert.equal(t.decisionLabel('accept'), '通过')
  assert.equal(t.decisionLabel('reject'), '拒绝')
  assert.equal(t.decisionLabel('insufficient'), '证据不足')
  assert.equal(t.decisionLabel(''), '未记录')
  assert.equal(t.decisionLabel('rejected'), '拒绝')
  assert.equal(t.decisionLabel('odd_value'), 'odd_value')
  assert.equal(t.statusLabel('new'), '未运行')
  assert.equal(t.statusLabel('unconfirmed'), '未确认')
  assert.equal(t.statusLabel('broken'), '已损坏')
  assert.equal(t.statusLabel('weird'), 'weird')
  assert.equal(t.targetLabel('skill'), '诊断说明与流程')
  assert.equal(t.roleLabel('eval'), '评估样本')
  assert.equal(t.purposeLabel('evaluation'), '评估')
  assert.equal(t.gapLabel('no_conclusion'), '缺少结论')
})

test('Trace 短名与改动摘要来自记录', () => {
  const { plugin } = loadPlugin()
  const t = plugin.__test
  assert.equal(t.traceTitle({ traceName: '路由提示 · GEPA', runId: 'x' }), '路由提示 · GEPA')
  assert.equal(t.traceTitle({ title: '旧标题' }), '旧标题')
  assert.equal(t.traceTitle({}), '(未命名)')
  assert.equal(t.changeHeadline({ headline: '改动 a，1 处' }), '改动 a，1 处')
  assert.equal(t.changeHeadline(null), '未记录改动')
  assert.equal(t.versionLabel(0), 'v1')
  assert.equal(t.versionLabel(2), 'v3')
})

test('版本按记录编号，父子关系只在记录里出现', () => {
  const { plugin } = loadPlugin()
  const rows = plugin.__test.versionRows(PROPOSALS[0].versions)
  assert.equal(rows[0].label, 'v1')
  assert.equal(rows[0].parentText, '未记录父子关系')
  assert.equal(rows[1].label, 'v2')
  assert.ok(rows[1].parentText.includes('E-1'))
})

test('差异行按 hunk 计算新旧行号', () => {
  const { plugin } = loadPlugin()
  const rows = plugin.__test.diffRows('--- a/a\n+++ b/a\n@@ -1,2 +1,2 @@\n-old\n+new\n same\n')
  assert.equal(rows.filter((row) => row.kind === 'add').length, 1)
  assert.equal(rows.filter((row) => row.kind === 'del').length, 1)
  assert.equal(rows.filter((row) => row.kind === 'context').length, 1)
  assert.equal(rows.find((row) => row.kind === 'del').old, 1)
  assert.equal(rows.find((row) => row.kind === 'add').new, 1)
})

test('配置说明都包含是什么、作用、修改影响', () => {
  const { plugin } = loadPlugin()
  const t = plugin.__test
  for (const path of ['evolution.role', 'evolution.policy.decision.alpha']) {
    const text = t.configHelp(path)
    assert.ok(text.includes('是什么'), path)
    assert.ok(text.includes('作用'), path)
    assert.ok(text.includes('修改影响'), path)
  }
})

test('算法和预算提示解释具体行为，未登记字段不显示空泛说明', () => {
  const { plugin } = loadPlugin()
  const help = plugin.__test.configHelp
  const loops = ['甲', '乙'].map(id => ({ id, paramHelp: {
    rate: { label: '比例', description: id + '的用途', impact: '调整影响', example: '示例' },
  } }))
  for (const loop of loops) {
    assert.equal(help('evolution.policy.experiment.loops.' + loop.id + '.params.rate', loops),
      loop.id + '的用途\n示例\n调整影响')
  }
  assert.match(help('budget.target_runs'), /一条样本/)
  assert.match(help('budget.worker_calls'), /反思与合并/)
  assert.match(help('budget.tokens'), /累计/)
  assert.equal(help('unknown.field'), '')
})

test('默认草稿取自原生注册表，评估角色始终可用', () => {
  const { plugin } = loadPlugin()
  const draft = plugin.__test.defaultRecipeDraft(BOOT)
  assert.equal(draft.target, 'skill')
  assert.equal(draft.loop, 'gepa')
  assert.equal(draft.evalRole, 'eval')
  assert.deepEqual(plugin.__test.rolesForDraft(BOOT, draft), ['eval'])
})

test('主算法采用配置的搜索配方，不提供无法生成的 control 配方', () => {
  const { plugin } = loadPlugin()
  const boot = Object.assign({}, BOOT, {
    loops: BOOT.loops.concat([
      { id: 'skillopt', kind: 'search', targets: ['skill'], roles: ['train', 'dev'], params: {}, description: '批次反思' },
    ]),
    recipes: BOOT.recipes.concat([
      { id: 'control', loop: 'baseline', description: '只评 seed', params: {} },
      { id: 'skillopt-fast', loop: 'skillopt', description: '快速配方', params: {} },
    ]),
    defaults: { target: 'skill', loop: '', recipe: 'skillopt-fast' },
  })
  const draft = plugin.__test.defaultRecipeDraft(boot)
  assert.equal(draft.loop, 'skillopt')
  assert.equal(draft.recipe, 'skillopt-fast')
  const ids = plugin.__test.searchRecipesForTarget(boot, 'skill').map((item) => item.id)
  assert.ok(ids.includes('skillopt-fast'))
  assert.ok(ids.includes('gepa-default'))
  assert.ok(!ids.includes('control'))
  const explicitLoop = plugin.__test.defaultRecipeDraft(Object.assign({}, boot, {
    defaults: { target: 'skill', loop: 'gepa', recipe: '' },
  }))
  assert.equal(explicitLoop.loop, 'gepa')
  assert.equal(explicitLoop.recipe, '')
  const fallback = plugin.__test.defaultRecipeDraft(Object.assign({}, boot, {
    defaults: { target: 'skill', loop: '', recipe: '' },
  }))
  assert.equal(fallback.loop, 'gepa')
  assert.equal(fallback.recipe, 'gepa-default')
})

test('首次异步加载配置后保留默认配方，直接生成会带上算法和样本', async () => {
  const runtime = makeStatefulRuntime()
  const sessions = []
  const { plugin } = loadPlugin({
    uiWorkspace: { startSession(id, options) { sessions.push({ id, options }) } },
    workspaces: { list: { getSnapshot() { return { items: [{ workspaceId: 'w1', path: '/repo' }] } } } },
  }, runtime.React)
  const boot = Object.assign({}, BOOT, {
    defaults: { target: 'skill', loop: '', recipe: 'gepa-alt' },
    recipes: BOOT.recipes.concat([
      { id: 'gepa-alt', loop: 'gepa', description: '配置的默认配方', params: { population: 2 } },
    ]),
  })
  const calls = []
  const prep = async (action, payload) => {
    if (action === 'explore-state') {
      return { ok: true, seedFiles: [], effective: { ok: true, params: { population: 2 }, budget: { target_runs: 4 } } }
    }
    if (action === 'generate') {
      calls.push(payload)
      return { ok: true, id: 'skill-routing-hints-gepa', traceName: '路由提示 · GEPA', dir: '.s2-replay/evolve/workspace/prep/skill-routing-hints-gepa', task: '运行 arms init，再循环 arms next/apply，最后写回搜索记录。' }
    }
    return { ok: true }
  }
  const props = { boot: null, prep, preps: [], list: { searches: [] }, source: { root: '/repo', base: '/repo/.s2-replay/evolve' } }
  props.initialView = 'new'
  await runtime.render(plugin.__test.ExplorePanel, props, 2)
  let tree = await runtime.render(plugin.__test.ExplorePanel, Object.assign({}, props, { boot }), 3)
  toggleRuntimeCheckbox(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints'))
  tree = await runtime.render(plugin.__test.ExplorePanel, Object.assign({}, props, { boot }), 3)
  const sample = findRuntimeInput(tree, (node) => node.type === 'input'
    && node.props.type === 'checkbox' && node.props['aria-label'] === '选择样本 评估样本')
  assert.ok(sample)
  sample.props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.ExplorePanel, Object.assign({}, props, { boot }), 3)
  const seed = findRuntimeInput(tree, (node) => node.type === 'textarea'
    && node.props['aria-label'] === '初始版本')
  setRuntimeValue(seed, '初始正文')
  tree = await runtime.render(plugin.__test.ExplorePanel, Object.assign({}, props, { boot }), 2)
  const algorithm = findRuntimeInput(tree, (node) => node.props['aria-label'] === '搜索算法')
  assert.equal(algorithm.props.value, 'gepa')
  const recipe = findRuntimeInput(tree, (node) => node.props['aria-label'] === '运行配方')
  assert.equal(recipe.props.value, 'gepa-alt')
  const generate = findRuntimeButton(tree, '生成执行包')
  assert.ok(generate)
  generate.props.onClick()
  tree = await runtime.render(plugin.__test.ExplorePanel, Object.assign({}, props, { boot }), 2)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].draft.loop, 'gepa')
  assert.equal(calls[0].draft.recipe, 'gepa-alt')
  assert.deepEqual(Array.from(calls[0].draft.samples.eval), ['S-EVAL'])
  assert.equal(calls[0].draft.seed.text, '初始正文')
  assert.ok(runtimeText(tree).includes('执行包已生成'))
  const start = findRuntimeButton(tree, '新建对话并填入指令')
  assert.ok(start, '生成后应直接显示新建对话入口，无需切换到执行包列表')
  assert.ok(findRuntimeButton(tree, '复制指令'))
  assert.ok(runtimeText(tree).includes('查看完整指令'))
  start.props.onClick()
  assert.equal(sessions.length, 1)
  assert.equal(sessions[0].id, 'w1')
  assert.ok(sessions[0].options.prompt.includes('.s2-replay/evolve/workspace/prep/skill-routing-hints-gepa'))
  assert.ok(sessions[0].options.prompt.includes('运行 arms init，再循环 arms next/apply，最后写回搜索记录。'))
})

test('半自动一键生成执行包、建立状态并提交会话指令', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const prep = async (action, payload) => {
    calls.push({ action, payload })
    if (action === 'explore-state') {
      return { ok: true, seedFiles: [], effective: { ok: true, params: {}, budget: { target_runs: 4 } } }
    }
    if (action === 'generate') {
      return { ok: true, id: 'prep-1', traceName: '实验',
        dir: '.s2-replay/evolve/workspace/prep/prep-1',
        task: '运行 arms init，再循环 arms next/apply。' }
    }
    if (action === 'run-start') return { ok: true, run: { prepId: 'prep-1' } }
    if (action === 'run-session') return { ok: true, sessionId: 'sess-1' }
    if (action === 'runs') return { ok: true, runs: [] }
    return { ok: true }
  }
  const props = { boot: BOOT, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' } }
  props.initialView = 'new'
  let tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  toggleRuntimeCheckbox(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints'))
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  const sample = findRuntimeInput(tree, (node) => node.type === 'input'
    && node.props.type === 'checkbox' && node.props['aria-label'] === '选择样本 评估样本')
  sample.props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  setRuntimeValue(findRuntimeInput(tree, (node) => node.type === 'textarea'
    && node.props['aria-label'] === '初始版本'), '初始正文')
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  findRuntimeButton(tree, '开始实验').props.onClick()
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 6)
  const start = calls.find((call) => call.action === 'run-start')
  const session = calls.find((call) => call.action === 'run-session')
  assert.ok(start)
  assert.equal(start.payload.mode, 'assisted')
  assert.equal(start.payload.approvals.length, 0)
  assert.ok(session)
  assert.equal(session.payload.prepId, 'prep-1')
  assert.ok(session.payload.instruction.includes('arms next'))
  assert.ok(session.payload.instruction.includes('不要为了开始实验'))
  assert.ok(runtimeText(tree).includes('已创建 Agent 会话并提交运行指令'))
})

test.skip('从搜索候选生成提案无需填写修改方案，且保留完整来源和补充要求', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const search = { eventId: 'E-search', experimentId: 'EX', title: '分析器实验', target: 'tooling', component: 'tooling.analyzers',
    candidateRows: [{ run_id: 'run-1', arm: 'gepa', candidate_id: 'c1', text_digest: 'a'.repeat(64) },
      { run_id: 'run-2', arm: 'gepa', candidate_id: 'c1', text_digest: 'b'.repeat(64) },
      { run_id: 'run-3', candidate_id: 'c2' }] }
  const props = { initialMode: 'generate', searches: [search], boot: BOOT, proposals: [],
    prep: async (action, payload) => {
      calls.push({ action, payload })
      return action === 'candidate-proposal' ? { ok: true, taskId: 't1', proposalId: 'p1', instruction: '按原始候选实施修改' } : { ok: true, tasks: [], results: [], refs: [] }
    } }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeButton(tree, '生成提案任务').props.disabled, true)
  const choose = findRuntimeInput(tree, n => n.props['aria-label'] === '搜索候选')
  const options = choose.props.children.flat(Infinity).filter(n => n && n.type === 'option')
  assert.notEqual(options[1].props.value, options[2].props.value, '同名候选按运行区分')
  assert.equal(options[3].props.disabled, true, '缺少哈希的候选不可选')
  setRuntimeValue(choose, options[2].props.value)
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '提案修改范围'), null)
  assert.ok(runtimeText(tree).includes('tooling.analyzers'))
  assert.ok(runtimeText(tree).includes('补充要求（选填）'))
  findRuntimeButton(tree, '生成提案任务').props.onClick()
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  const call = calls.find(c => c.action === 'candidate-proposal')
  assert.equal(call.payload.requirement, '')
  assert.equal(call.payload.runId, 'run-2')
  assert.equal(call.payload.textDigest, 'b'.repeat(64))
  assert.equal(call.payload.searchEventId, 'E-search')
  assert.equal(call.payload.candidateId, 'c1')
  assert.equal(call.payload.experimentId, 'EX')
  assert.ok(findRuntimeButton(tree, '新建对话并填入指令'))
  const extra = findRuntimeInput(tree, n => n.props['aria-label'] === '改动要求')
  setRuntimeValue(extra, '保留现有接口')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  findRuntimeButton(tree, '生成提案任务').props.onClick()
  await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(calls.filter(c => c.action === 'candidate-proposal')[1].payload.requirement, '保留现有接口')
  assert.equal(calls.filter(c => c.action === 'proposal-task').length, 0)
})

test.skip('没有搜索记录时显示登记缺口并保留手工入口', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const props = { initialMode: 'generate', boot: BOOT, prep: async () => ({ ok: true }) }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.ok(runtimeText(tree).includes('需要先补齐搜索记录'))
  assert.equal(findRuntimeButton(tree, '生成提案任务').props.disabled, true)
  setRuntimeValue(findRuntimeInput(tree, n => n.props['aria-label'] === '提案来源'), 'manual')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.ok(findRuntimeInput(tree, n => n.props['aria-label'] === '提案修改范围'))
})

test.skip('创建PR使用本地检测与Agent指令，目标可修改且无需填写标题正文', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const props = { initialMode: 'detail', initialProposalId: 'P-1', boot: BOOT, proposals: PROPOSALS,
    rpc: async () => PROPOSALS[0],
    prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'proposal-pr-agent-defaults') return { ok: true, targetRepo: 'git@example.com:team/repo.git', targetRemote: 'origin', targetBranch: 'release', sourceRemote: 'fork',
        remotes: { fork: 'git@example.com:me/repo.git', origin: 'git@example.com:team/repo.git', company: 'https://git.company.com/team/repo.git' },
        remoteOptions: [
          { name: 'fork', fetchUrls: ['git@example.com:me/repo.git'], pushUrls: ['git@example.com:me/repo.git'], branches: [] },
          { name: 'origin', fetchUrls: ['git@example.com:team/repo.git'], pushUrls: ['git@example.com:team/repo.git'], branches: ['release'], defaultBranch: 'release' },
          { name: 'company', fetchUrls: ['https://git.company.com/team/repo.git'], pushUrls: ['ssh://git@push.company.com/team/repo.git'], branches: ['trunk', 'hotfix'], defaultBranch: 'trunk' },
        ] }
      if (action === 'proposal-pr-agent-task') return { ok: true, request: { targetRepo: payload.targetRepo }, instruction: '根据实际diff自动生成PR标题和正文' }
      if (action === 'proposal-pr-preview' || action === 'proposal-pr-create') throw new Error('不应直接调用GitHub')
      return { ok: true, tasks: [], refs: [], results: [] }
    } }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props)
  findRuntimeButton(tree, '创建 PR').props.onClick()
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  const target = findRuntimeInput(tree, n => n.props['aria-label'] === '目标仓库')
  assert.equal(target.props.value, 'git@example.com:team/repo.git')
  const remoteSelect = findRuntimeInput(tree, n => n.props['aria-label'] === '目标远端')
  assert.equal(remoteSelect.props.children.flat(Infinity).filter(n => n && n.type === 'option').length, 4)
  setRuntimeValue(remoteSelect, 'company')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '目标仓库').props.value, 'https://git.company.com/team/repo.git')
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '目标分支').props.value, 'trunk')
  assert.ok(runtimeText(tree).includes('ssh://git@push.company.com/team/repo.git'))
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '来源远端').props.value, 'fork')
  setRuntimeValue(findRuntimeInput(tree, n => n.props['aria-label'] === '目标远端'), 'fork')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '目标分支').props.value, '')
  assert.equal(findRuntimeButton(tree, '生成 PR 指令').props.disabled, true)
  setRuntimeValue(findRuntimeInput(tree, n => n.props['aria-label'] === '目标远端'), 'company')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.ok(!runtimeText(tree).includes('PR 标题'))
  setRuntimeValue(findRuntimeInput(tree, n => n.props['aria-label'] === '目标仓库'), 'https://gitlab.example.com/another/project.git')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  findRuntimeButton(tree, '生成 PR 指令').props.onClick()
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  const task = calls.find(c => c.action === 'proposal-pr-agent-task')
  assert.equal(task.payload.proposalId, 'P-1')
  assert.equal(task.payload.targetRepo, 'https://gitlab.example.com/another/project.git')
  assert.equal(task.payload.targetBranch, 'trunk')
  assert.ok(findRuntimeButton(tree, '新建对话并填入指令'))
  assert.ok(findRuntimeButton(tree, '复制指令'))
  assert.equal(calls.filter(c => ['proposal-pr-preview', 'proposal-pr-create', 'proposal-pr-defaults'].includes(c.action)).length, 0)
})

test.skip('创建PR在选择目标后显示平台能力与缺失原因，仍保留Agent交付入口', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const defaultForm = {
    ok: true, targetRepo: 'https://gitlab.example.com/team/repo.git', targetRemote: 'company',
    targetBranch: 'main', sourceRemote: 'fork',
    remotes: { fork: 'git@example.com:me/repo.git', company: 'https://gitlab.example.com/team/repo.git' },
    remoteOptions: [
      { name: 'fork', fetchUrls: ['git@example.com:me/repo.git'], pushUrls: [], branches: [], defaultBranch: '' },
      { name: 'company', fetchUrls: ['https://gitlab.example.com/team/repo.git'], pushUrls: [], branches: ['main'], defaultBranch: 'main' },
    ],
    capabilities: {
      fork: { platform: '', platform_name: '', status_supported: false, status_ready: false,
        native_delivery_supported: false, agent_delivery_supported: true,
        reason: '本机没有对应平台的 PR 适配器', install_hint: '' },
      company: { platform: 'gitlab', platform_name: 'GitLab', status_supported: true, status_ready: false,
        native_delivery_supported: false, agent_delivery_supported: true,
        reason: '缺少命令：glab', install_hint: '安装并登录 glab' },
    },
    platforms: [{ id: 'gitlab', name: 'GitLab', hosts: ['gitlab.com'], status_supported: true,
      status_ready: false, native_delivery_supported: false, agent_delivery_supported: true,
      reason: '缺少命令：glab', install_hint: '安装并登录 glab' }],
  }
  const props = { initialMode: 'detail', initialProposalId: 'P-1', boot: BOOT, proposals: PROPOSALS,
    rpc: async () => PROPOSALS[0],
    prep: async (action, payload) => {
      if (action === 'proposal-pr-agent-defaults') return defaultForm
      if (action === 'proposal-pr-agent-task') return { ok: true, request: { targetRepo: payload.targetRepo }, instruction: '生成 PR' }
      return { ok: true, tasks: [], refs: [], results: [] }
    } }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props)
  findRuntimeButton(tree, '创建 PR').props.onClick()
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  let text = runtimeText(tree)
  assert.ok(text.includes('GitLab：状态暂不可自动查询（缺少命令：glab）'), text)
  assert.ok(text.includes('该平台不支持原生 PR 创建，交付使用 Agent 任务'), text)
  assert.equal(findRuntimeButton(tree, '生成 PR 指令').props.disabled, false)
  setRuntimeValue(findRuntimeInput(tree, n => n.props['aria-label'] === '目标仓库'),
    'https://forge.example.invalid/team/repo.git')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  text = runtimeText(tree)
  assert.ok(text.includes('状态暂不可自动查询（本机没有对应平台的 PR 适配器）'), text)
  assert.ok(text.includes('仍可生成 Agent 任务'), text)
})

test.skip('提案详情派生新提案可留空要求，自动沿用父提案范围', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const props = { initialMode: 'detail', initialProposalId: 'P-1', boot: BOOT, proposals: PROPOSALS,
    rpc: async () => PROPOSALS[0],
    prep: async (action, payload) => {
      calls.push({ action, payload })
      return action === 'proposal-task' ? { ok: true, taskId: 'derived', proposalId: 'P-1', instruction: '读取父提案并确定方案' } : { ok: true, tasks: [], refs: [], results: [] }
    } }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props)
  findRuntimeButton(tree, '派生新提案').props.onClick()
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '提案来源').props.value, 'proposal')
  assert.ok(runtimeText(tree).includes('补充要求（选填）'))
  assert.ok(runtimeText(tree).includes('diagnose.routing_hints'))
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '提案修改范围'), null)
  assert.equal(findRuntimeInput(tree, n => n.props['aria-label'] === '改动要求').props.value, '')
  findRuntimeButton(tree, '生成提案任务').props.onClick()
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  const task = calls.find(c => c.action === 'proposal-task')
  assert.equal(task.payload.derive, true)
  assert.equal(task.payload.proposalId, 'P-1')
  assert.equal(task.payload.requirement, '')
  assert.ok(findRuntimeButton(tree, '新建对话并填入指令'))
})

test.skip('改选候选后不展示上一次请求晚到的执行指令', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  let finish
  const props = { initialMode: 'generate', boot: BOOT,
    searches: [{ eventId: 'E', experimentId: 'EX', candidateRows: [
      { run_id: 'A', candidate_id: 'c1', text_digest: 'a'.repeat(64) },
      { run_id: 'B', candidate_id: 'c1', text_digest: 'b'.repeat(64) },
    ] }], prep: async action => action === 'candidate-proposal'
      ? new Promise(resolve => { finish = resolve }) : { ok: true, refs: [], tasks: [], results: [] } }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props)
  let select = findRuntimeInput(tree, n => n.props['aria-label'] === '搜索候选')
  const options = select.props.children.flat(Infinity).filter(n => n && n.type === 'option')
  setRuntimeValue(select, options[1].props.value)
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  findRuntimeButton(tree, '生成提案任务').props.onClick()
  select = findRuntimeInput(tree, n => n.props['aria-label'] === '搜索候选')
  setRuntimeValue(select, options[2].props.value)
  await runtime.render(plugin.__test.ProposalPanel, props)
  finish({ ok: true, taskId: 'A-task', instruction: '候选 A 的指令' })
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeButton(tree, '新建对话并填入指令'), null)
  assert.ok(!runtimeText(tree).includes('候选 A 的指令'))
  assert.equal(findRuntimeButton(tree, '生成提案任务').props.disabled, false)
  findRuntimeButton(tree, '生成提案任务').props.onClick()
  finish({ ok: true, taskId: 'B-task', instruction: '候选 B 的指令' })
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.ok(findRuntimeButton(tree, '新建对话并填入指令'))
  setRuntimeValue(findRuntimeInput(tree, n => n.props['aria-label'] === '改动要求'), '保留接口')
  tree = await runtime.render(plugin.__test.ProposalPanel, props)
  assert.equal(findRuntimeButton(tree, '新建对话并填入指令'), null)
})

test('从资源管理恢复验证包时保留模型、环境、重复次数与验收说明', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const form = {
    id: 'from-resources', proposalId: 'P-1', proposalEventId: 'E-2',
    sampleIds: ['S-EVAL'], model: 'specific-model', environment: 'target-env',
    repetitions: 3, acceptance: { note: 'my-policy' },
  }
  const tree = await runtime.render(plugin.__test.ValidationPanel, {
    sessionId: '', boot: BOOT, prep: async () => ({ ok: true }),
    rpc: async () => ({ proposalId: 'P-1', versions: [], hasCandidate: true }),
    proposals: PROPOSALS, validationPackages: [], initialForm: form,
    initialPackage: { instruction: '执行包指令' },
  }, 3)
  const values = {}
  for (const label of ['模型与版本', '运行环境', '重复次数', '验收说明']) {
    const input = findRuntimeInput(tree, (node) => node.props['aria-label'] === label)
    assert.ok(input, label)
    values[label] = input.props.value
  }
  assert.equal(values['模型与版本'], 'specific-model')
  assert.equal(values['运行环境'], 'target-env')
  assert.equal(values['重复次数'], 3)
  assert.equal(values['验收说明'], 'my-policy')
})

test('默认自主优化，手动配置和历史记录分开', () => {
  const text = visibleTextOf(panel('ExplorePanel', {
    boot: BOOT, prep: async () => ({}), list: { searches: [] }, source: {},
  }))
  for (const label of ['自主优化','自定义实验','实验记录']) assert.ok(text.includes(label))
  assert.ok(!text.includes('高级算法设置'))
  assert.ok(!text.includes('最近产出的 Trace'))
})

test('自定义实验保留单次配置能力', () => {
  const text = visibleTextOf(panel('ExplorePanel', {
    initialView: 'new', boot: BOOT, prep: async () => ({}), preps: [], list: { searches: [] }, source: {},
  }))
  assert.ok(text.includes('新建探索实验'))
  assert.ok(text.includes('优化对象'))
  assert.ok(text.includes('允许修改的范围'))
  assert.ok(text.includes('03 搜索与评估'))
  assert.ok(text.includes('04 运行方式'))
  assert.ok(text.includes('05 运行预算'))
  assert.ok(text.includes('高级算法设置'))
  assert.ok(text.includes('其他操作'))
  assert.ok(!text.includes('最近产出的 Trace'))
  assert.ok(text.includes('开始实验'))
})

test('归因分析要求至少一条 Trace，且不生成 Proposal', () => {
  const text = visibleTextOf(panel('AttributionPanel', {
    prep: async () => ({ ok: true, traces: [], results: [], pending: [] }),
  }))
  assert.ok(text.includes('选择 Trace'))
  assert.ok(text.includes('生成归因任务'))
  assert.ok(text.includes('不在这里生成提案'))
  assert.ok(!text.includes('生成提案任务'))
})

test('提案管理以列表为首页，不再显示待提交与生成提案页', () => {
  const text = visibleTextOf(panel('ProposalPanel', {
    rpc: async () => ({}), prep: async () => ({ ok: true, tasks: [] }),
    proposals: PROPOSALS, boot: BOOT,
  }))
  for (const label of ['提案列表', '改动对比', '提案详情']) {
    assert.ok(text.includes(label), label)
  }
  assert.ok(!text.includes('待提交与组合验证'))
  assert.ok(text.includes('路由提示按现象分组'))
  assert.ok(text.includes('2 个版本'))
  assert.ok(!text.includes('低功耗 ·'))
})

test('版本树展开后仍不画虚构父子线', () => {
  const text = textOf(pluginVersionTree())
  assert.ok(text.includes('v1'))
  assert.ok(text.includes('v2'))
  assert.ok(text.includes('版本按记录顺序编号'))
  assert.ok(text.includes('未记录父子关系') || text.includes('记录父版本'))
  assert.ok(!text.includes('根据时间推断'))
})

function pluginVersionTree() {
  const { plugin } = loadPlugin()
  return plugin.__test.VersionTree({
    versions: PROPOSALS[0].versions, selectedEventId: 'E-2', onSelect() {},
  })
}

test('对比两侧可独立切换提案、历史快照、main，并交换方向',async()=>{
  const runtime=makeStatefulRuntime()
  const {plugin}=loadPlugin({},runtime.React)
  const calls=[]
  const props={proposals:[PROPOSALS[0],{proposalId:'P-2',name:'第二项',latestEventId:'E-4',
    versions:[{eventId:'E-3'},{eventId:'E-4'}]}],refs:[{id:'local-main',label:'本地 main',sha:'abcd'}],
    initial:{kind:'proposal',proposal:'P-1'},prep:async(action,data)=>{
      assert.equal(action,'proposal-compare')
      calls.push(data)
      return {ok:true,diff:'',identical:true}
    }}
  const draw=()=>runtime.render(plugin.__test.ProposalComparison,props,3)
  let tree=await draw()
  assert.equal(calls.at(-1).left.kind,'baseline')
  assert.equal(calls.at(-1).right.event,'E-2')
  async function choose(label,value){
    findRuntimeInput(tree,n=>n.props['aria-label']===label).props.onChange({target:{value}})
    tree=await draw()
  }
  await choose('对比对象 A','proposal:P-2')
  assert.equal(calls.at(-1).left.event,'E-4')
  await choose('历史版本 A','E-3')
  await choose('历史版本 B','E-1')
  findRuntimeButton(tree,'⇄').props.onClick()
  tree=await draw()
  assert.equal(calls.at(-1).left.event,'E-1')
  assert.equal(calls.at(-1).right.event,'E-3')
  await choose('对比对象 B','main:local-main')
  assert.equal(calls.at(-1).right.ref,'local-main')
  await choose('对比对象 A','baseline')
  assert.equal(calls.at(-1).left.event,'E-2')
})

test('改动对比默认与 Baseline 对比', () => {
  const text = visibleTextOf(panel('ProposalPanel', {
    rpc: async () => ({}), prep: async () => ({ ok: true, tasks: [] }),
    proposals: PROPOSALS, boot: BOOT,
    initialMode: 'compare', initialProposalId: 'P-1', initialEventId: 'E-2',
  }))
  assert.ok(text.includes('Baseline（提案原始版本）'))
  assert.ok(text.includes('改动对比'))
})

test('验证实验不要求 Seed 与搜索算法，展示评分和约束', () => {
  const text = visibleTextOf(panel('ValidationPanel', {
    boot: BOOT, proposals: PROPOSALS, validationPackages: [], prep: async () => ({}),
  }))
  assert.ok(text.includes('选择已有 Proposal'))
  assert.ok(text.includes('评估样本'))
  assert.ok(text.includes('评分与约束'))
  assert.ok(text.includes('主指标'))
  assert.ok(text.includes('硬约束'))
  assert.ok(text.includes('不配置随机种子或搜索算法'))
  assert.ok(!text.includes('随机种子（'))
  assert.ok(!text.includes('搜索算法（'))
})

test('验证实验 bootstrap 失败仍可查看记录、详情、样本版本与判定文件状态', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const detail = {
    experiment: { eventId: 'E-val', experimentId: 'EX-1', phase: 'validation',
      at: '2026-12-01T02:00:00Z', proposalId: 'P-1', exploratory: false },
    record: { decision: 'accept', baseline: { score: 0.5 }, candidate: { score: 0.7 },
      paired: { b: 2, c: 0, n: 2 } },
    conclusion: { reason: '达到门槛' },
    proposal: { id: 'P-1', summary: '改进检索', expected: '更快', risk: '低',
      rollback: '恢复原说明', source: {} },
    scoring: { id: 'subagent_judge', version: 'v1', scale: 'binary_0_1',
      direction: 'higher_is_better' },
    judge: { sha256: 'j'.repeat(64), agent: 'judge-x',
      calibration: { passed: true }, location: 'judge.json' },
    missing: ['model'], gaps: ['rolled_back'],
    sourceRefs: { source_candidate_id: 'c1' },
    samples: ['S-1'], sampleDigests: { 'S-1': 'old-digest' },
    stages: [{ id: 'judge', label: '评分', state: 'recorded', summary: '逐样本评分', fields: [] }],
    history: [{ eventId: 'E-val', kind: 'experiment', at: '2026-12-01T02:00:00Z',
      summary: '实验记录 · accept', data: { experiment: { decision: 'accept' } } }],
    trust: { level: 'high', items: [{ key: 'samples', label: '实验材料',
      value: '2 个样本', state: 'recorded', note: '' }], warnings: [] },
    notes: ['验证记录按记录里的阶段顺序排列'],
    metricGuide: {},
  }
  const props = {
    sessionId: 's1', boot: null, bootError: 'bootstrap failed',
    proposals: [], validationPackages: [], runs: [{ prepId: 'run-1', phase: 'evaluate', target: 'skill', startedAt: '2026-12-01T00:00:00Z' }],
    list: {
      experiments: [{ eventId: 'E-val', experimentId: 'EX-1', phase: 'validation',
        title: '验证 A', at: '2026-12-01T02:00:00Z', decision: 'accept', target: 'skill',
        component: 'diagnose.knowledge_usage' }],
      searches: [{ eventId: 'E-search', experimentId: 'EX-S', phase: 'search',
        title: '探索 B', at: '2026-12-01T01:00:00Z', stopReason: 'population',
        target: 'skill', component: 'diagnose.routing_hints' }],
    },
    rpc: async (endpoint, payload) => {
      calls.push({ endpoint, payload })
      if (endpoint === 'rsi-detail') return detail
      return {}
    },
    prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'read' && payload.kind === 'sample') {
        return { ok: true, sample: { id: 'S-1', purpose: 'evaluation',
          input: { title: '样本标题' }, expected: { resolution: '修复' }, rubric: null,
          contentDigest: 'new-digest', currentDigest: 'new-digest', fileSha256: 'f'.repeat(64),
          answerAccess: '可查看', version: '未记录' } }
      }
      if (action === 'judge-preview') {
        return { ok: true, status: 'digest_mismatch', reason: '判定文件摘要与实验记录不一致', text: null }
      }
      return { ok: true }
    },
  }
  let tree = await runtime.render(plugin.__test.ValidationPanel, props)
  let text = runtimeText(tree)
  assert.ok(text.includes('bootstrap failed'))
  assert.ok(text.includes('实验记录 2'))
  assert.ok(!text.includes('实验对比'))
  findRuntimeButton(tree, '实验记录 2').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  text = runtimeText(tree)
  assert.ok(text.includes('验证 A'))
  assert.ok(text.includes('探索 B'))
  assert.ok(text.includes('运行中的实验'))
  findRuntimeButton(tree, '探索记录').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  assert.ok(runtimeText(tree).includes('探索 B'))
  assert.ok(!runtimeText(tree).includes('验证 A'))
  findRuntimeButton(tree, '验证记录').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  findRuntimeButton(tree, '验证 A').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  text = runtimeText(tree)
  for (const label of ['预期：更快', '风险：低', '回滚：恢复原说明', '判定：通过',
    'baseline 0.5 / candidate 0.7', '判定文件', '查看样本']) {
    assert.ok(text.includes(label), label)
  }
  findRuntimeButton(tree, '查看样本').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  text = runtimeText(tree)
  assert.ok(text.includes('内容已变化'))
  assert.ok(text.includes('当前内容摘要：new-digest'))
  findRuntimeButton(tree, '按摘要校验并查看判定文件').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  assert.ok(runtimeText(tree).includes('判定文件摘要与实验记录不一致'))
  findRuntimeButton(tree, '返回实验记录').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  const filter = findRuntimeButton(tree, '验证记录')
  assert.equal(filter.props['aria-pressed'], 'true')
  assert.ok(runtimeText(tree).includes('验证 A'))
  assert.ok(!runtimeText(tree).includes('探索 B'))
})

function analysisFixture(prepId,loop='gepa'){
  return {prepId,loop,arm:'main',name:prepId,policy:'p',executor:'e',config:'cfg',component:'c',target:'skill',best:'winner',
    comparison:{models:['m1'],base:'v1',roles:{eval:['q']},seed:7,samplesDigest:{q:'hash'},params:'p',scope:['s'],limits:{runs:4},searchTokens:400},
    verification:{status:'passed',binding:{status:'verified',candidate:{id:'winner',digest:prepId},baseline:{digest:'original'}},
      results:[{candidate:{q:1},baseline:{q:0},measurements:{candidate:{q:{tokens:12,steps:3,time:20}}}}]}}
}
test('分析按当前实验匹配历史，缺失模型或复测证据不排名',async()=>{
  const runtime=makeStatefulRuntime()
  const {plugin}=loadPlugin({},runtime.React)
  const items=[analysisFixture('A'),analysisFixture('B','reapo'),analysisFixture('C'),analysisFixture('D')]
  items[3].comparison.models=[]
  const actions=[]
  const prep=async(action)=>{actions.push(action);return {ok:true,items}}
  const tree=await runtime.render(plugin.__test.AnalysisPanel,{selected:'A',arm:'main',prep},4)
  const text=runtimeText(tree)
  for(const label of ['严格可比 2','不可比 1','模型不同或未记录','修改方案对比','优化算法对比','历史实验效果与成本','仅一次'])assert.ok(text.includes(label),label)
  assert.deepEqual(actions,['report-history'])
  const {analysisRecord,compareRuns}=plugin.__test
  const a=analysisRecord(items[0])
  const b=analysisRecord(items[1])
  assert.equal(compareRuns(a,b).strict,true)
  b.config='different'
  assert.equal(compareRuns(a,b).strict,false)
  assert.ok(compareRuns(a,analysisRecord({...items[1],verification:null})).reasons.length)
  assert.ok(compareRuns(a,analysisRecord({...items[1],best:'wrong'})).reasons.length)
})
test('只有部分样本相同时只比较摘要相同的题，排除不同基线',()=>{
  const {analysisRecord,compareRuns}=loadPlugin().plugin.__test
  const a=analysisRecord(analysisFixture('A'))
  const b=analysisRecord(analysisFixture('B'))
  b.ids.push('extra')
  const result=compareRuns(a,b)
  assert.equal(result.strict,false)
  assert.equal(result.shared.join(','),'q')
  b.comparison.base='v2'
  assert.ok(compareRuns(a,b).reasons.length)
})

test('实验详情的迟到响应不会覆盖后选中的记录', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  let resolveFirst
  const first = new Promise((resolve) => { resolveFirst = resolve })
  let detailCalls = 0
  function detailFor(name) {
    return {
      experiment: { eventId: 'E-' + name, experimentId: 'EX-' + name,
        phase: 'validation', at: '2026-12-01T02:00:00Z', proposalId: 'P-' + name },
      record: { decision: 'accept', baseline: { score: 0.5 },
        candidate: { score: 0.7 }, paired: { b: 1, c: 0, n: 1 } },
      conclusion: { reason: name },
      proposal: { summary: '实验' + name, source: {} },
      scoring: { id: 's', version: 'v1', scale: 'binary_0_1', direction: 'higher_is_better' },
      judge: {}, missing: [], gaps: [], sourceRefs: {}, samples: [],
      sampleDigests: {}, stages: [], history: [], trust: { level: 'high', items: [], warnings: [] },
      notes: [], metricGuide: {},
    }
  }
  const props = {
    sessionId: 's1', boot: null, bootError: 'bootstrap failed',
    proposals: [], validationPackages: [],
    list: {
      experiments: [
        { eventId: 'E-one', experimentId: 'EX-one', phase: 'validation',
          title: '记录一', at: '2026-12-01T02:00:00Z', decision: 'accept', target: 'skill' },
        { eventId: 'E-two', experimentId: 'EX-two', phase: 'validation',
          title: '记录二', at: '2026-12-01T03:00:00Z', decision: 'reject', target: 'skill' },
      ],
      searches: [],
    },
    rpc: async (endpoint, payload) => {
      if (endpoint !== 'rsi-detail') return {}
      detailCalls += 1
      if (detailCalls === 1) return first
      return detailFor('二')
    },
    prep: async () => ({ ok: true }),
  }
  let tree = await runtime.render(plugin.__test.ValidationPanel, props)
  findRuntimeButton(tree, '实验记录 2').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  findRuntimeButton(tree, '记录一').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  assert.ok(runtimeText(tree).includes('正在读取实验详情'))
  findRuntimeButton(tree, '返回实验记录').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  findRuntimeButton(tree, '记录二').props.onClick()
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  assert.ok(runtimeText(tree).includes('实验二'))
  resolveFirst(detailFor('一'))
  tree = await runtime.render(plugin.__test.ValidationPanel, props)
  assert.ok(runtimeText(tree).includes('实验二'))
  assert.ok(!runtimeText(tree).includes('实验一'))
})

test('资源管理列出样本、算法、执行包且不重复入口', () => {
  const text = visibleTextOf(panel('ResourcesPanel', {
    boot: BOOT, preps: [], validationPackages: [], prep: async () => ({}),
  }))
  assert.ok(text.includes('样本'))
  assert.ok(text.includes('算法'))
  assert.ok(text.includes('本地执行包'))
  assert.ok(text.includes('gepa'))
  assert.ok(text.includes('alphaevolve'))
})

test('配置字段展示实际值与默认值', () => {
  const { plugin } = loadPlugin()
  const tree = plugin.__test.ConfigFields({
    node: { evolution: { role: 'signal-only', policy: { decision: { alpha: 0.2 } } } },
    path: [], root: { evolution: { role: 'signal-only', policy: { decision: { alpha: 0.2 } } } },
    defaults: BOOT.configDefaults.global,
    onChange() {},
  })
  const text = textOf(tree)
  assert.ok(text.includes('role'))
  assert.ok(text.includes('signal-only'))
  assert.ok(text.includes('默认：maintainer') || text.includes('默认'))
  assert.ok(text.includes('alpha'))
})

test('所有面板的 style 传对象，不传字符串', () => {
  const cases = [
    ['ExplorePanel', { boot: BOOT, prep: async () => ({}), preps: [], list: { searches: [] }, source: {} }],
    ['AttributionPanel', { prep: async () => ({ ok: true, traces: [], results: [], pending: [] }) }],
    ['ProposalPanel', { rpc: async () => ({}), prep: async () => ({ ok: true, tasks: [] }), proposals: PROPOSALS, boot: BOOT }],
    ['ValidationPanel', { boot: BOOT, proposals: PROPOSALS, validationPackages: [], prep: async () => ({}) }],
    ['ResourcesPanel', { boot: BOOT, preps: [], validationPackages: [], prep: async () => ({}) }],
    ['ConfigPanel', { boot: BOOT, prep: async () => ({}) }],
    ['Page', { sessionId: '' }],
  ]
  for (const [name, props] of cases) {
    const tree = panel(name, props)
    const nodes = []
    function walk(node) {
      if (node === null || node === undefined) return
      if (Array.isArray(node)) { node.forEach(walk); return }
      if (typeof node !== 'object') return
      if (typeof node.type === 'function') {
        const next = Object.assign({}, node.props || {})
        if (node.children && node.children.length) {
          next.children = node.children.length === 1 ? node.children[0] : node.children
        }
        walk(node.type(next))
        return
      }
      nodes.push(node)
      walk(node.children)
    }
    walk(tree)
    for (const node of nodes) {
      if (node.props && Object.prototype.hasOwnProperty.call(node.props, 'style')) {
        assert.equal(typeof node.props.style, 'object', name + ' 的 style 必须是对象')
      }
    }
  }
})

test('配置字段编辑只落一次路径', () => {
  const { plugin } = loadPlugin()
  const changes = []
  const root = { evolution: { role: 'signal-only', policy: { decision: { alpha: 0.2 } } }, sync: { mode: 'auto' } }
  const tree = plugin.__test.ConfigFields({
    node: root, path: [], root, defaults: BOOT.configDefaults.global,
    onChange: (next) => changes.push(next),
  })
  let roleInput = null
  function walk(node) {
    if (node === null || node === undefined) return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (typeof node !== 'object') return
    if (typeof node.type === 'function') {
      const props = Object.assign({}, node.props || {})
      if (node.children && node.children.length) {
        props.children = node.children.length === 1 ? node.children[0] : node.children
      }
      walk(node.type(props))
      return
    }
    if (node.type === 'input' && node.props && node.props.value === 'signal-only') roleInput = node
    walk(node.children)
  }
  walk(tree)
  assert.ok(roleInput, '应渲染 role 输入框')
  roleInput.props.onChange({ target: { value: 'maintainer' } })
  assert.equal(changes.length, 1)
  assert.equal(changes[0].evolution.role, 'maintainer')
  assert.equal(changes[0].evolution.policy.decision.alpha, 0.2)
  assert.equal(changes[0].sync.mode, 'auto')
})

test('执行指令会按执行包目录新建会话并写入输入框', () => {
  const calls = []
  const { plugin } = loadPlugin({
    uiWorkspace: { startSession(id, options) { calls.push({ id, options }) } },
    workspaces: { list: { getSnapshot() { return { items: [{ workspaceId: 'w1', path: '/repo' }] } } } },
  })
  const result = plugin.__test.startAgentSession('执行这个任务', '/repo')
  assert.equal(result, 'session')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].id, 'w1')
  assert.equal(calls[0].options.prompt, '执行这个任务')
})

test('没有对应工作区时只复制，不在错误目录新建会话', () => {
  const calls = []
  const { plugin } = loadPlugin({
    uiWorkspace: { startSession() { calls.push('session') } },
    workspaces: { list: { getSnapshot() { return { items: [{ workspaceId: 'other', path: '/other' }] } } } },
  })
  const result = plugin.__test.startAgentSession('x', '/repo')
  assert.equal(result, 'copy-no-workspace')
  assert.equal(calls.length, 0)
})

test('AgentAction 渲染完整指令入口', () => {
  const text = textOf(pluginAgentAction())
  assert.ok(text.includes('新建对话并填入指令'))
  assert.ok(text.includes('复制指令'))
  assert.ok(text.includes('查看完整指令'))
  assert.ok(text.includes('执行任务'))
})

function pluginAgentAction() {
  const { plugin } = loadPlugin()
  return plugin.__test.AgentAction({ instruction: '执行任务' })
}

test('配置页可以按原文编辑', () => {
  const text = visibleTextOf(panel('ConfigPanel', { boot: BOOT, prep: async () => ({}) }))
  assert.ok(text.includes('全局配置'))
  assert.ok(!text.includes('本次实验配置'))
  assert.ok(text.includes('按原文编辑'))
  assert.ok(text.includes('校验'))
  assert.ok(text.includes('保存'))
})

test('空数据不伪造内容', () => {
  const text = visibleTextOf(panel('ProposalPanel', {
    rpc: async () => ({}), prep: async () => ({ ok: true, tasks: [] }),
    proposals: [], boot: BOOT,
  }))
  assert.ok(text.includes('还没有提案'))
})


test('多文件 Diff 保留正文、逐文件统计及重命名路径', () => {
  const { plugin } = loadPlugin()
  const diff = 'diff --git a/old.py b/new.py\nrename from old.py\nrename to new.py\n--- a/old.py\n+++ b/new.py\n@@ -1 +1 @@\n-    old()\n+    新方法()\ndiff --git a/new.yaml b/new.yaml\nnew file mode 100644\n--- /dev/null\n+++ b/new.yaml\n@@ -0,0 +1 @@\n+name: 中文\n'
  const files = plugin.__test.diffFiles(diff)
  assert.equal(files.length, 2)
  assert.equal(files[0].added, 1)
  assert.equal(files[0].deleted, 1)
  assert.ok(files[0].path.includes('new.py'))
  assert.equal(files[0].rows.find(r => r.kind === 'add').text, '    新方法()')
  assert.equal(files[1].path, 'new.yaml')
  const source = src
  assert.ok(source.includes("h('colgroup'"))
  assert.ok(source.includes('table-layout:auto'))
  assert.ok(source.includes('自动换行'))
})


test('Diff hunk 内的 --- 与 +++ 正文不被当成文件头', () => {
  const { plugin } = loadPlugin()
  const diff = 'diff --git a/doc.md b/doc.md\n--- a/doc.md\n+++ b/doc.md\n@@ -1 +1 @@\n----\n++++\n'
  const rows = plugin.__test.diffFiles(diff)[0].rows
  assert.equal(rows.find(r => r.kind === 'del').text, '---')
  assert.equal(rows.find(r => r.kind === 'add').text, '+++')
})


test('交付验证标签区分未验证、新基线与代码变化', () => {
  const { plugin } = loadPlugin()
  const text = plugin.__test.deliveryValidationText
  assert.equal(text({ match: true, validation_applicable: false, proposal_ref: { base_rev: 'a' }, base_sha: 'a' }), '尚未实验验证')
  assert.equal(text({ match: true, validation_applicable: false, proposal_ref: { base_rev: 'a' }, base_sha: 'b' }), '新基线尚未重新验证')
  assert.equal(text({ match: false, validation_applicable: false }), 'PR 代码已变化，原验证不再适用')
  assert.equal(text({ match: true, validation_applicable: true }), '')
  assert.equal(text({ match: true, validation_applicable: false }), '验证状态未记录')
  assert.equal(text({ match: true }), '验证状态未记录')
})

test('Candidate 原文与生成入口传递固定来源，关联入口打开对应 Proposal', async () => {
  const calls = []
  let opened = ''
  let n = 0
  const React = { ...makeReact(), useState(value) { return [n++ === 0 ? 'E-search-1' : value, () => {}] } }
  const { plugin } = loadPlugin({}, React)
  const item = { run_id: 'EX/gepa', candidate_id: 'c1', text_digest: 'a'.repeat(64), mean_score: 0.8,
    linkedProposals: [{ id: 'P-version', summary: '缓存修改' }] }
  const tree = plugin.__test.SearchCandidates({ searches: [{ eventId: 'E-search-1', experimentId: 'EX', candidateRows: [item] }],
    prep: async (action, payload) => { calls.push({ action, payload }); return { ok: true, instruction: '任务' } },
    onOpenProposal: id => { opened = id } })
  const buttons = []
  function walk(node) {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (node.type === 'button') buttons.push(node)
    walk(node.children)
  }
  walk(tree)
  buttons.find(b => textOf(b) === '查看修改').props.onClick()
  buttons.find(b => textOf(b) === '生成 Proposal').props.onClick()
  buttons.find(b => textOf(b).includes('查看已关联提案')).props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(opened, 'P-version')
  assert.deepEqual(calls.map(c => c.action), ['candidate-read', 'candidate-proposal'])
  for (const label of ['查看修改', '生成 Proposal', '查看已关联提案']) {
    const target = buttons.find(b => textOf(b).startsWith(label))
    assert.ok(target.props.class.split(' ').includes('rsi-btn-sm'), label)
  }
  for (const call of calls) {
    assert.equal(call.payload.runId, 'EX/gepa')
    assert.equal(call.payload.candidateId, 'c1')
    assert.equal(call.payload.searchEventId, 'E-search-1')
    assert.equal(call.payload.textDigest, item.text_digest)
  }
  assert.ok(textOf(tree).includes('算法搜索评分不等于正式 Proposal 验证结果'))
})

test('搜索记录行的按钮用小号，且与记录名之间留出间距', () => {
  const { plugin } = loadPlugin()
  const tree = plugin.__test.SearchCandidates({
    searches: [{ eventId: 'E-search-1', experimentId: 'EX', component: 'diagnose.routing_hints' }],
  })
  const rows = []
  function walk(node) {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (node.type === 'li') rows.push(node)
    walk(node.children)
  }
  walk(tree)
  assert.equal(rows.length, 1)
  const [row] = rows
  const line = row.children[0]
  assert.equal(line.type, 'div')
  assert.equal(line.props.class, 'rsi-inline')
  const [label, button] = line.children
  assert.equal(label.type, 'strong')
  assert.ok(button.props.class.split(' ').includes('rsi-btn-sm'))
})

test('Proposal 来源入口携带完整来源，人工与归因无需搜索 Candidate', () => {
  const { plugin } = loadPlugin()
  const source = { kind: 'algorithm', experiment_id: 'EX', run_id: 'EX/gepa', candidate_id: 'c1',
    text_digest: 'a'.repeat(64), search_event_id: 'E-source' }
  let opened
  const tree = plugin.__test.CandidateSource({ item: { proposalId: 'P-fixed', source }, onOpenCandidate: value => { opened = value } })
  tree.children.find(child => child && child.type === 'button').props.onClick()
  assert.equal(opened, source)
  const manual = plugin.__test.CandidateSource({ item: { source: { kind: 'manual' } } })
  const attribution = plugin.__test.CandidateSource({ item: { source: { kind: 'attribution' } } })
  assert.ok(textOf(manual).includes('没有关联 candidate'))
  assert.ok(textOf(attribution).includes('来源：归因建议'))
})

test('Trace 版本区分轻量模式、报告过期与失败，引用只按历史摘要打开', async () => {
  const { plugin } = loadPlugin()
  const { traceReportText, traceVersionMeta } = plugin.__test
  assert.ok(traceReportText({ reportMode: 'off' }).includes('轻量模式'))
  assert.ok(traceReportText({ reportStatus: 'stale' }).includes('过期'))
  assert.ok(traceReportText({ reportStatus: 'failed' }).includes('失败'))
  const meta = traceVersionMeta({ traceProducer: 'offload', traceSchema: 'v2',
    topSession: 'top', sessions: ['session-1', 'session-2'], revisionCount: 2, factsCount: 3 })
  assert.ok(meta.includes('offload') && meta.includes('session-1') && meta.includes('事实旁路'))

  const runtime = makeStatefulRuntime()
  const loaded = loadPlugin({}, runtime.React)
  const calls = []
  const result = {
    summary: '归因结果',
    materials: [{ id: 't1', title: '诊断', sha256: 'old-digest', reportMode: 'off' }],
    regions: [{
      region: 'diagnose.routing_hints',
      citationVerification: { checks: [{ traceId: 't1', step: 2, matched: true }] },
      evidence: [],
    }],
  }
  const props = {
    result,
    prep: async (action, payload) => {
      calls.push({ action, payload })
      throw new Error('诊断记录已变化或缺少历史摘要，请重新分析后核对')
    },
  }
  let tree = await runtime.render(loaded.plugin.__test.AttributionResult, props)
  assert.ok(runtimeText(tree).includes('轻量模式'))
  findRuntimeButton(tree, '查看 Trace 第 2 条上下文').props.onClick()
  tree = await runtime.render(loaded.plugin.__test.AttributionResult, props)
  assert.ok(runtimeText(tree).includes('诊断记录已变化'))
  assert.equal(calls[0].action, 'trace-step')
  assert.equal(calls[0].payload.sha256, 'old-digest')
  assert.equal(calls[0].payload.step, 2)
})

test('归因建议带入来源、目标和初始版本，不把 Trace 当评估样本', async () => {
  const { plugin } = loadPlugin()
  const result = {
    id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1',
    regions: [
      {
        region: 'diagnose.routing_hints', target_kind: 'skill',
        files: ['skills/diagnose/SKILL.md'],
        explanation: {
          title: '路由提示', problem: '工程师找不到对应现象',
          suggestion: '按现象分组路由提示', expectedBenefit: '减少追问',
        },
      },
      {
        region: 'diagnose.verification_checklist', target_kind: 'skill',
        files: ['skills/diagnose/SKILL.md'],
        explanation: { problem: '验证候选过少', suggestion: '先检查证据' },
      },
    ],
  }
  const draft = plugin.__test.attributionExploreDraft(result, result.regions[0])
  assert.equal(JSON.stringify(draft.attribution),
    JSON.stringify({ id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1' }))
  assert.equal(draft.target, 'skill')
  assert.equal(draft.component, 'diagnose.routing_hints')
  assert.ok(draft.goal.includes('问题：工程师找不到对应现象'))
  assert.ok(draft.goal.includes('建议：按现象分组路由提示'))
  assert.ok(draft.goal.includes('预期影响：减少追问（未验证）'))
  assert.equal(draft.seed, undefined)
  assert.equal(draft.samples, undefined)
  assert.ok(!JSON.stringify(draft).includes('T-trace'))

  const { validateAttributionSuggestion } = plugin.__test
  assert.ok(validateAttributionSuggestion({}, result.regions[0], BOOT).includes('来源标识'))
  assert.ok(validateAttributionSuggestion(result, {
    region: 'diagnose.routing_hints', target_kind: 'unknown',
  }, BOOT).includes('目标对象不可用'))
  assert.ok(validateAttributionSuggestion(result, {
    region: 'diagnose.missing', target_kind: 'skill',
  }, BOOT).includes('修改范围不可用'))
  assert.ok(validateAttributionSuggestion(result, result.regions[0], null).includes('准备数据不可用'))
  assert.equal(validateAttributionSuggestion(result, result.regions[0], BOOT), '')

  const clicked = []
  const runtime = makeStatefulRuntime()
  const loaded = loadPlugin({}, runtime.React)
  const tree = await runtime.render(loaded.plugin.__test.AttributionResult, {
    result,
    onUseSuggestion: (value, region) => { clicked.push([value.id, region.region]) },
  })
  const buttons = []
  walkRuntime(tree, (node) => {
    if (node.$$el && node.type === 'button'
      && runtimeText(node).includes('按建议创建探索实验')) buttons.push(node)
  })
  assert.equal(buttons.length, 2)
  buttons[0].props.onClick()
  buttons[1].props.onClick()
  assert.deepEqual(clicked, [
    ['A-1', 'diagnose.routing_hints'],
    ['A-1', 'diagnose.verification_checklist'],
  ])

  const prepared = Object.assign({}, draft, {
    seed: { kind: 'file', path: 'skills/diagnose/SKILL.md', text: '初始版本正文' },
  })
  const calls = []
  let explore = await runtime.render(loaded.plugin.__test.ExplorePanel, {
    initialView: 'new',
    boot: BOOT, prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'explore-state') {
        return {
          ok: true,
          seedFiles: [{ path: 'skills/diagnose/SKILL.md', bytes: 20, allowed: true, why: '' }],
          effective: { ok: true, params: { population: 4 }, budget: { target_runs: 4 } },
        }
      }
      if (action === 'generate') {
        return { ok: true, id: 'prep-1', dir: '.s2-replay/evolve/workspace/prep/prep-1', task: '执行' }
      }
      return { ok: true }
    },
    preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' },
    initialDraft: prepared,
  }, 6)
  assert.equal(findRuntimeInput(explore, (node) => node.props['aria-label'] === '优化对象').props.value, 'skill')
  const exploreRegion = findRuntimeInput(explore,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints')
  assert.equal(exploreRegion.props.checked, true)
  assert.equal(exploreRegion.props.disabled, true)
  assert.ok(findRuntimeInput(explore, (node) => node.type === 'textarea'
    && String(node.props.value || '').includes('问题：工程师找不到对应现象')))
  assert.equal(findRuntimeInput(explore, (node) => node.props['aria-label'] === '初始版本').props.value,
    '初始版本正文')
  assert.ok(runtimeText(explore).includes('来自归因建议'))
  assert.ok(runtimeText(explore).includes('Trace 只作归因证据'))
  assert.ok(runtimeText(explore).includes('搜索得分不能替代独立验证'))
  assert.equal(findRuntimeInput(explore, (node) => node.props['aria-label'] === '选择样本 评估样本')
    .props.checked, false)
  assert.ok(!calls.some((call) => call.action === 'seed-slice'))
  toggleRuntimeCheckbox(findRuntimeInput(explore,
    (node) => node.props['aria-label'] === '选择样本 评估样本'))
  explore = await runtime.render(loaded.plugin.__test.ExplorePanel, {
    initialView: 'new',
    boot: BOOT, prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'explore-state') {
        return {
          ok: true,
          seedFiles: [{ path: 'skills/diagnose/SKILL.md', bytes: 20, allowed: true, why: '' }],
          effective: { ok: true, params: { population: 4 }, budget: { target_runs: 4 } },
        }
      }
      return { ok: true }
    },
    preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' },
    initialDraft: prepared,
  }, 4)
  findRuntimeButton(explore, '生成执行包').props.onClick()
  const generated = await runtime.render(loaded.plugin.__test.ExplorePanel, {
    initialView: 'new',
    boot: BOOT, prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'explore-state') {
        return {
          ok: true,
          seedFiles: [{ path: 'skills/diagnose/SKILL.md', bytes: 20, allowed: true, why: '' }],
          effective: { ok: true, params: { population: 4 }, budget: { target_runs: 4 } },
        }
      }
      if (action === 'generate') {
        return { ok: true, id: 'prep-1', dir: '.s2-replay/evolve/workspace/prep/prep-1', task: '执行' }
      }
      return { ok: true }
    },
    preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' },
    initialDraft: prepared,
  }, 4)
  const generateCall = calls.find((call) => call.action === 'generate')
  assert.ok(generateCall)
  assert.equal(generateCall.payload.draft.attribution.snapshotId, 'snap-1')
  assert.equal(generateCall.payload.draft.attribution.sourceId, 'source-1')
  assert.equal(generateCall.payload.draft.target, 'skill')
  assert.equal(generateCall.payload.draft.component, 'diagnose.routing_hints')
  assert.equal(generateCall.payload.draft.seed.text, '初始版本正文')
})

test('Trace 选择每页 5 条，翻页保留勾选并提交全部已选', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const traces = Array.from({ length: 11 }, (_, index) => ({
    id: 'T-' + String(index), sha256: 'sha-' + String(index),
    title: 'Trace ' + String(index), createdAt: '2026-12-01T00:00:00Z',
    recordedAttributions: 0,
  }))
  const taskCalls = []
  const props = {
    prep: async (action, payload) => {
      if (action === 'traces') return { ok: true, traces, errors: [] }
      if (action === 'attributions') return { ok: true, results: [], pending: [], errors: [] }
      if (action === 'attribution-task') {
        taskCalls.push(payload)
        return { ok: true, task: { id: 'TASK-1' }, instruction: '读取 Trace' }
      }
      return { ok: true }
    },
  }
  function checkboxes(tree) {
    const found = []
    walkRuntime(tree, (node) => {
      if (node.$$el && node.type === 'input' && node.props.type === 'checkbox') found.push(node)
    })
    return found
  }
  let tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.ok(runtimeText(tree).includes('第 1 / 3 页 · 共 11 条'))
  assert.equal(checkboxes(tree).length, 5)
  checkboxes(tree)[0].props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  findRuntimeButton(tree, '下一页').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.ok(runtimeText(tree).includes('第 2 / 3 页 · 共 11 条'))
  assert.equal(checkboxes(tree).length, 5)
  checkboxes(tree)[0].props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  findRuntimeButton(tree, '下一页').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.ok(runtimeText(tree).includes('第 3 / 3 页 · 共 11 条'))
  assert.equal(checkboxes(tree).length, 1)
  checkboxes(tree)[0].props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.ok(runtimeText(tree).includes('已选 3 条（全部页面）'))
  findRuntimeButton(tree, '生成归因任务').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.equal(taskCalls.length, 1)
  assert.equal(JSON.stringify(taskCalls[0].traces), JSON.stringify([
    { id: 'T-0', sha256: 'sha-0' },
    { id: 'T-5', sha256: 'sha-5' },
    { id: 'T-10', sha256: 'sha-10' },
  ]))
})

test('刷新 Trace 后取消已删除或摘要变化的选择并回落页码', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  let traces = Array.from({ length: 11 }, (_, index) => ({
    id: 'T-' + String(index), sha256: 'sha-' + String(index),
    title: 'Trace ' + String(index), createdAt: '2026-12-01T00:00:00Z',
    recordedAttributions: 0,
  }))
  const props = {
    prep: async (action) => {
      if (action === 'traces') return { ok: true, traces, errors: [] }
      if (action === 'attributions') return { ok: true, results: [], pending: [], errors: [] }
      return { ok: true }
    },
  }
  function checkboxes(tree) {
    const found = []
    walkRuntime(tree, (node) => {
      if (node.$$el && node.type === 'input' && node.props.type === 'checkbox') found.push(node)
    })
    return found
  }
  let tree = await runtime.render(plugin.__test.AttributionPanel, props)
  checkboxes(tree)[1].props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  checkboxes(tree)[2].props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  findRuntimeButton(tree, '下一页').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  findRuntimeButton(tree, '下一页').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  checkboxes(tree)[0].props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.ok(runtimeText(tree).includes('已选 3 条（全部页面）'))
  traces = traces.filter((item) => item.id !== 'T-2').map((item) => (
    item.id === 'T-10' ? Object.assign({}, item, { sha256: 'sha-10-new' }) : item
  ))
  findRuntimeButton(tree, '刷新 Trace').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  const notice = runtimeText(tree)
  assert.ok(notice.includes('已删除的 Trace：T-2'))
  assert.ok(notice.includes('摘要变化的 Trace：T-10'))
  assert.ok(notice.includes('重新确认版本'))
  assert.ok(notice.includes('已选 1 条（全部页面）'))
  assert.ok(notice.includes('第 2 / 2 页 · 共 10 条'))
  findRuntimeButton(tree, '上一页').props.onClick()
  tree = await runtime.render(plugin.__test.AttributionPanel, props)
  assert.equal(checkboxes(tree)[1].props.checked, true)
  assert.equal(checkboxes(tree)[4].props.checked, false)
})

test('Page 把归因建议送入探索表单并保留归因绑定', async () => {
  const runtime = makeStatefulRuntime()
  const result = {
    id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1',
    summary: '归因结果', createdAt: '2026-12-01T00:00:00Z', trust: 'recorded-evidence',
    regions: [{
      region: 'diagnose.routing_hints', target_kind: 'skill',
      files: ['skills/diagnose/SKILL.md'],
      explanation: {
        title: '路由提示', problem: '工程师找不到对应现象',
        suggestion: '按现象分组路由提示', expectedBenefit: '减少追问',
      },
    }],
  }
  const calls = []
  const services = {
    connection: { rpc: { call: async (channel, endpoint, payload) => {
      if (endpoint !== 'rsi-prep') return { ok: true, value: {} }
      calls.push({ action: payload.action, payload: payload.payload })
      if (payload.action === 'mount') {
        return { ok: true, value: {
          ok: true, bootstrap: BOOT, proposals: [], preps: [], validationPackages: [], runs: [],
          list: { experiments: [], searches: [] },
        } }
      }
      if (payload.action === 'traces') {
        return { ok: true, value: { ok: true, traces: [], errors: [] } }
      }
      if (payload.action === 'attributions') {
        return { ok: true, value: { ok: true, results: [result], pending: [], errors: [] } }
      }
      if (payload.action === 'explore-state') {
        return { ok: true, value: {
          ok: true,
          seedFiles: [{ path: 'skills/diagnose/SKILL.md', bytes: 20, allowed: true, why: '' }],
          effective: { ok: true, params: { population: 4 }, budget: { target_runs: 4 } },
        } }
      }
      if (payload.action === 'attribution-prepare') {
        return { ok: true, value: {
          ok: true,
          draftPatch: {
            target: 'skill', component: 'diagnose.routing_hints',
            attribution: { id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1' },
            goal: '完整修改建议',
            seed: {
              kind: 'file', path: 'skills/diagnose/SKILL.md',
              text: '初始版本正文',
            },
          },
          files: [{ path: 'skills/diagnose/SKILL.md', bytes: 20, allowed: true, why: '' }],
          needsFileSelection: false,
          notice: '已读取当前检出文件作为种子，可在种子步骤调整。',
        } }
      }
      return { ok: true, value: { ok: true } }
    } } },
  }
  const { plugin } = loadPlugin(services, runtime.React)
  let tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  findRuntimeButton(tree, 'Trace 归因').props.onClick()
  tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  assert.ok(runtimeText(tree).includes('按建议创建探索实验'))
  findRuntimeButton(tree, '按建议创建探索实验').props.onClick()
  tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 8)
  const attributedTarget = findRuntimeInput(tree, (node) => node.props['aria-label'] === '优化对象')
  const attributedRegion = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints')
  assert.equal(attributedTarget.props.value, 'skill')
  assert.equal(attributedTarget.props.disabled, true)
  assert.equal(attributedRegion.props.checked, true)
  assert.equal(attributedRegion.props.disabled, true)
  assert.ok(findRuntimeInput(tree, (node) => node.type === 'textarea'
    && String(node.props.value || '').includes('问题：工程师找不到对应现象')))
  assert.equal(findRuntimeInput(tree, (node) => node.props['aria-label'] === '初始版本').props.value,
    '初始版本正文')
  assert.ok(runtimeText(tree).includes('来自归因建议'))
  assert.ok(runtimeText(tree).includes('来源 source-1'))
  assert.equal(findRuntimeInput(tree, (node) => node.props['aria-label'] === '选择样本 评估样本')
    .props.checked, false)
  const prepareCall = calls.find((call) => call.action === 'attribution-prepare')
  assert.ok(prepareCall)
  assert.equal(prepareCall.payload.target, 'skill')
  assert.equal(prepareCall.payload.component, 'diagnose.routing_hints')
  assert.equal(prepareCall.payload.attribution.id, 'A-1')
  assert.equal(prepareCall.payload.attribution.snapshotId, 'snap-1')
  assert.equal(prepareCall.payload.attribution.sourceId, 'source-1')
})

test('归因建议的初始版本可留空由固定基线建立，不自动套用文件', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const boot = Object.assign({}, BOOT, {
    regions: BOOT.regions.concat([{
      id: 'knowledge.case_content', targetKind: 'knowledge', description: '单条 case 内容',
    }]),
  })
  const result = {
    id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1',
    regions: [{ region: 'knowledge.case_content', target_kind: 'knowledge',
      files: ['knowledge/'] }],
  }
  const region = result.regions[0]
  assert.equal(plugin.__test.validateAttributionSuggestion(result, region, boot), '')
  assert.equal(plugin.__test.attributionExploreDraft(result, region).target, 'knowledge')
  assert.equal(plugin.__test.attributionExploreDraft(result, region).seed, undefined)
  const draft = {
    attribution: { id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1' },
    target: 'knowledge', component: 'knowledge.case_content',
    goal: '问题：x',
  }
  const calls = []
  const tree = await runtime.render(plugin.__test.ExplorePanel, {
    initialView: 'new',
    boot, prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'explore-state') {
        return {
          ok: true,
          seedFiles: [
            { path: 'knowledge/case-a.yaml', bytes: 20, allowed: true, why: '' },
            { path: 'knowledge/case-b.yaml', bytes: 20, allowed: true, why: '' },
          ],
          effective: { ok: true, params: { population: 4 }, budget: { target_runs: 4 } },
        }
      }
      return { ok: true }
    },
    preps: [], list: { searches: [] }, source: {}, initialDraft: draft,
  }, 6)
  assert.ok(runtimeText(tree).includes('初始版本可以留空'))
  assert.ok(runtimeText(tree).includes('自动建立 C0'))
  assert.equal(findRuntimeInput(tree, (node) => node.props['aria-label'] === '初始版本').props.value, '')
  assert.ok(!calls.some((call) => call.action === 'seed-slice'))
})

test('Page 在归因绑定准备失败时留在归因分析并显示原因', async () => {
  const runtime = makeStatefulRuntime()
  const result = {
    id: 'A-1', snapshotId: 'snap-1', sourceId: 'source-1',
    summary: '归因结果', createdAt: '2026-12-01T00:00:00Z', trust: 'recorded-evidence',
    regions: [{
      region: 'diagnose.routing_hints', target_kind: 'skill',
      explanation: { problem: '工程师找不到对应现象' },
    }],
  }
  const services = {
    connection: { rpc: { call: async (channel, endpoint, payload) => {
      if (endpoint !== 'rsi-prep') return { ok: true, value: {} }
      if (payload.action === 'mount') {
        return { ok: true, value: {
          ok: true, bootstrap: BOOT, proposals: [], preps: [], validationPackages: [], runs: [],
          list: { experiments: [], searches: [] },
        } }
      }
      if (payload.action === 'traces') return { ok: true, value: { ok: true, traces: [], errors: [] } }
      if (payload.action === 'attributions') {
        return { ok: true, value: { ok: true, results: [result], pending: [], errors: [] } }
      }
      if (payload.action === 'attribution-prepare') {
        return { ok: true, value: {
          ok: false, errors: ['Attribution history does not match the selected reference'],
        } }
      }
      return { ok: true, value: { ok: true } }
    } } },
  }
  const { plugin } = loadPlugin(services, runtime.React)
  let tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  findRuntimeButton(tree, 'Trace 归因').props.onClick()
  tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  findRuntimeButton(tree, '按建议创建探索实验').props.onClick()
  tree = await runtime.render(plugin.__test.Page, { sessionId: 's-1' }, 6)
  assert.ok(runtimeText(tree).includes('归因建议准备失败'))
  assert.ok(runtimeText(tree).includes('Attribution history does not match'))
  assert.equal(findRuntimeButton(tree, '生成执行包'), null)
})

test('PR 追踪展示平台状态、独立验证结论和反查入口，刷新携带固定关联', async () => {
  const { plugin } = loadPlugin()
  const calls = []
  let opened = ''
  const tree = plugin.__test.PRTracking({ item: { proposalId: 'P-fixed', deliveries: [{
    pr_key: 'PR-shared', url: 'https://github.com/test/repo/pull/7', number: 7, title: '缓存修改',
    repo: 'test/repo', target_branch: 'main', state: 'merged', draft: false,
    review: 'APPROVED', ci: 'success', conflict: false, match: true, validation_applicable: false,
    base_sha: 'new-base', head_sha: 'fixed-head', proposal_ref: { base_rev: 'old-base' },
    references: [{ kind: 'proposal', id: 'P-fixed', store: '/repo/runtime' }],
    last_success_at: '2026-12-13T12:00:00Z', checked_at: '2026-12-13T12:00:00Z',
  }] }, prep: async (action, payload) => { calls.push({ action, payload }); return { ok: true, deliveries: [] } },
    onOpenProposal: id => { opened = id } })
  const text = textOf(tree)
  for (const label of ['缓存修改 #7', 'Merged', 'Ready for Review', 'APPROVED', 'CI：通过', '新基线尚未重新验证']) assert.ok(text.includes(label), label)
  assert.ok(!text.includes('实验验证通过'))
  const buttons = []
  function walk(node) {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (node.type === 'button') buttons.push(node)
    walk(node.children)
  }
  walk(tree)
  buttons.find(b => textOf(b) === '刷新此 PR').props.onClick()
  buttons.find(b => textOf(b) === '查看 Proposal：P-fixed').props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(opened, 'P-fixed')
  assert.equal(calls[0].action, 'proposal-prs')
  assert.equal(calls[0].payload.proposalId, 'P-fixed')
  assert.equal(calls[0].payload.prKey, 'PR-shared')
  assert.equal(calls[0].payload.refresh, true)
})

test('PR 查询失败保留平台状态并显示最后成功时间，缺失的扩展状态不推断', () => {
  const { plugin } = loadPlugin()
  const tree = plugin.__test.PRTracking({ item: { proposalId: 'P', deliveries: [{
    url: 'https://gitlab.com/test/repo/-/merge_requests/1', number: 1, repo: 'test/repo', state: 'open',
    match: null, validation_applicable: null, last_error: { message: 'permission denied' },
    last_success_at: '2026-12-13T12:00:00Z',
  }] } })
  const text = textOf(tree)
  for (const label of ['Open', 'Draft 状态未知', 'Review：未知', 'CI：未知', 'permission denied', '最后成功查询', '尚未确认']) assert.ok(text.includes(label), label)
})

test('PR 追踪显示适配器能力与缺失原因，保留链接和历史状态', () => {
  const { plugin } = loadPlugin()
  const tree = plugin.__test.PRTracking({ item: { proposalId: 'P', deliveries: [{
    url: 'https://forge.example.invalid/team/repo/-/merge_requests/1', number: 1,
    repo: 'team/repo', state: 'open',
    capability: { platform: 'forge', platform_name: 'Forge', status_supported: true,
      status_ready: false, native_delivery_supported: false, agent_delivery_supported: true,
      reason: '未配置 token 环境变量：FORGE_TOKEN',
      install_hint: '导出只读 token 为 FORGE_TOKEN' },
    last_error: { code: 'E_NO_AUTH', message: '未配置 token 环境变量：FORGE_TOKEN' },
  }] } })
  const text = textOf(tree)
  for (const label of ['状态查询不可用', '未配置 token 环境变量：FORGE_TOKEN',
    '导出只读 token 为 FORGE_TOKEN', '链接与历史状态会保留']) assert.ok(text.includes(label), label)
})

test.skip('从 PR 返回当前 Proposal 保留版本选择，过滤无匹配时给出准确说明', () => {
  let index = 0
  const writes = []
  const item = PROPOSALS[0]
  const React = { ...makeReact(), useState(value) {
    const slot = index++
    const overrides = { 0: 'detail', 8: item.proposalId, 9: 'E-2', 13: item }
    return [Object.hasOwn(overrides, slot) ? overrides[slot] : value, next => writes.push([slot, next])]
  } }
  const { plugin } = loadPlugin({}, React)
  const tree = plugin.__test.ProposalPanel({ proposals: [item] })
  let tracking
  function walk(node) {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (node.type === plugin.__test.PRTracking) tracking = node
    walk(node.children)
  }
  walk(tree)
  assert.ok(tracking)
  tracking.props.onOpenProposal(item.proposalId)
  assert.ok(!writes.some(([slot, value]) => slot === 9 && value === ''))
  const empty = plugin.__test.ProposalList({ proposals: [], emptyText: '没有符合所选 PR 状态的提案。' })
  assert.ok(textOf(empty).includes('没有符合所选 PR 状态'))
})

test('提示气泡按视口定位：贴边不出屏，靠近底部翻到上方', () => {
  const { plugin } = loadPlugin()
  const { tipPlacement } = plugin.__test
  const middle = tipPlacement({ left: 600, top: 300, width: 14, height: 14, bottom: 314 }, { width: 1200, height: 800 }, 300)
  assert.equal(middle.above, false)
  assert.equal(middle.left, 457)
  assert.equal(middle.top, 322)
  const edge = tipPlacement({ left: 10, top: 300, width: 14, height: 14, bottom: 314 }, { width: 1200, height: 800 }, 300)
  assert.equal(edge.left, 8)
  const low = tipPlacement({ left: 600, top: 740, width: 14, height: 14, bottom: 754 }, { width: 1200, height: 800 }, 300)
  assert.equal(low.above, true)
  assert.equal(low.top, 732)
})

test('关联归因下拉只放短名，选中后字段提示补回完整摘要', () => {
  const { plugin } = loadPlugin()
  const { shortLabel, attributionHint } = plugin.__test
  const summary = '这份材料只给了一次跑满 12 步、没有任何报错的历史日志，没有说明现象。诊断把单步 5.343 秒拆成计算 3.535 秒。'
  assert.equal(shortLabel(summary, 24), summary.slice(0, 24) + '…')
  assert.equal(shortLabel('短摘要\n第二行', 24), '短摘要')
  assert.ok(attributionHint([{ id: 'a', summary }], 'a').includes(summary))
  assert.equal(attributionHint([{ id: 'a', summary }], ''), '可选；只列出已导入的历史结果。')
})

test('列表每页十条，页数越界回落到最后一页', () => {
  const { plugin } = loadPlugin()
  const { pageSlice, Paginator, PAGE_SIZE } = plugin.__test
  const items = Array.from({ length: 23 }, (_, i) => 'item-' + i)
  assert.equal(PAGE_SIZE, 10)
  const first = pageSlice(items, 0, PAGE_SIZE)
  assert.equal(first.items.length, 10)
  assert.equal(first.pages, 3)
  assert.equal(first.total, 23)
  const last = pageSlice(items, 9, PAGE_SIZE)
  assert.equal(last.page, 2)
  assert.deepEqual(last.items, ['item-20', 'item-21', 'item-22'])
  const pager = Paginator({ page: 0, pages: 3, total: 23, setPage() {} })
  assert.ok(textOf(pager).includes('第 1 / 3 页 · 共 23 条'))
  assert.equal(pager.children[0].props.disabled, true)
  assert.equal(pager.children[2].props.disabled, false)
  assert.equal(Paginator({ page: 0, pages: 1, total: 4, setPage() {} }), null)
})

test('提案一览只渲染当前页，翻页按钮带出页数', () => {
  const { plugin } = loadPlugin()
  const proposals = Array.from({ length: 12 }, (_, i) => ({
    proposalId: 'P-' + i, name: '提案 ' + i, versionCount: 0, head: '', files: [],
  }))
  const tree = plugin.__test.ProposalList({ proposals })
  const rows = []
  function walk(node) {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (node.props && node.props.class === 'rsi-proposal-block') rows.push(node)
    walk(node.children)
  }
  walk(tree)
  assert.equal(rows.length, 10)
  assert.ok(textOf(tree).includes('第 1 / 2 页 · 共 12 条'))
})

test('历史归因结果两卡一页，后面的卡片不提前渲染', () => {
  let index = 0
  const results = Array.from({ length: 5 }, (_, i) => ({
    id: 'A-' + i, summary: '归因 ' + i, createdAt: '2026-12-01T00:00:00Z', regions: [],
  }))
  const React = { ...makeReact(), useState(value) {
    return [index++ === 2 ? { results, pending: [], errors: [] } : value, () => {}]
  } }
  const { plugin } = loadPlugin({}, React)
  const tree = plugin.__test.AttributionPanel({ prep: async () => ({ ok: true, traces: [], results: [], pending: [] }) })
  const text = textOf(tree)
  assert.ok(text.includes('第 1 / 3 页 · 共 5 条'))
  assert.ok(text.includes('归因 0'))
  assert.ok(text.includes('归因 1'))
  assert.ok(!text.includes('归因 2'))
})

test('资源管理恢复接入算法与样本入口，样本每页五条', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const samples = Array.from({ length: 7 }, (_, index) => ({
    id: 'S-' + String(index + 1), purpose: 'evaluation', status: 'active',
    sourceKind: 'core', path: 'samples/S-' + String(index + 1) + '.yaml',
    title: '样本 ' + String(index + 1),
  }))
  const boot = Object.assign({}, BOOT, { samples })
  const props = { boot, preps: [], validationPackages: [], prep: async () => ({ ok: true }) }
  let tree = await runtime.render(plugin.__test.ResourcesPanel, props, 2)
  let text = runtimeText(tree)
  assert.ok(text.includes('接入样本'))
  assert.ok(text.includes('接入算法'))
  assert.ok(text.includes('python scripts/evolve.py sample new'))
  assert.ok(text.includes('第 1 / 2 页 · 共 7 条'))
  assert.ok(text.includes('S-1'))
  assert.ok(!text.includes('S-6'))
  findRuntimeButton(tree, '下一页').props.onClick()
  tree = await runtime.render(plugin.__test.ResourcesPanel, props, 3)
  text = runtimeText(tree)
  assert.ok(text.includes('第 2 / 2 页 · 共 7 条'))
  assert.ok(text.includes('S-6'))
  assert.ok(text.includes('S-7'))
  assert.ok(!text.includes('S-1'))
  const algorithmInput = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '接入算法')
  assert.ok(algorithmInput)
  setRuntimeValue(algorithmInput, 'GEPA')
  tree = await runtime.render(plugin.__test.ResourcesPanel, props, 2)
  assert.ok(runtimeText(tree).includes('GEPA'))
})

test('Candidate Diff 默认父候选对比，支持初始版本与完整原文', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const diffA = [
    'diff --git a/skills/diagnose/SKILL.md b/skills/diagnose/SKILL.md',
    '--- a/skills/diagnose/SKILL.md',
    '+++ b/skills/diagnose/SKILL.md',
    '@@ -1 +1 @@',
    '-old route',
    '+new route',
    '',
  ].join('\n')
  const diffB = [
    'diff --git a/scripts/src_fetch.py b/scripts/src_fetch.py',
    '--- a/scripts/src_fetch.py',
    '+++ b/scripts/src_fetch.py',
    '@@ -1 +1 @@',
    '-timeout = 30',
    '+timeout = 10',
    '',
  ].join('\n')
  const data = {
    candidateId: 'c1', searchScore: 0.8,
    snapshot: { id: 'c1', parentIds: ['seed'], files: ['skills/diagnose/SKILL.md', 'scripts/src_fetch.py'] },
    content: { text: '', files: {
      'skills/diagnose/SKILL.md': 'new route\n',
      'scripts/src_fetch.py': 'timeout = 10\n',
    } },
    diffs: {
      basis: 'files', label: '文件差异',
      parent: { available: true, candidateId: 'seed', fileCount: 2, added: 2, deleted: 2,
        files: [
          { path: 'skills/diagnose/SKILL.md', added: 1, deleted: 1, diff: diffA },
          { path: 'scripts/src_fetch.py', added: 1, deleted: 1, diff: diffB },
        ] },
      initial: { available: true, candidateId: 'seed', fileCount: 2, added: 2, deleted: 2,
        files: [
          { path: 'skills/diagnose/SKILL.md', added: 1, deleted: 1, diff: diffA },
        ] },
    },
  }
  let tree = await runtime.render(plugin.__test.CandidateChanges, { data }, 2)
  let text = runtimeText(tree)
  assert.ok(text.includes('共修改 2 个文件'))
  assert.ok(text.includes('+2 -2'))
  assert.ok(text.includes('放大查看'))
  assert.ok(text.includes('复制差异'))
  assert.ok(text.includes('查看完整原文'))
  const version = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '对比版本')
  assert.equal(version.props.value, 'parent')
  setRuntimeValue(version, 'initial')
  tree = await runtime.render(plugin.__test.CandidateChanges, { data }, 2)
  const selection = findRuntimeInput(tree, (node) => node.props['aria-label'] === '对比版本')
  selection.props.onChange({ target: { value: 'initial' } })
  tree = await runtime.render(plugin.__test.CandidateChanges, { data }, 2)
  assert.ok(runtimeText(tree).includes('初始版本 seed'))
})

test('最长运行时间按分钟小时换算，空值不产生上限', async () => {
  const { plugin } = loadPlugin()
  assert.equal(plugin.__test.budgetSeconds('2', 'hours'), 7200)
  assert.equal(plugin.__test.budgetSeconds('1.5', 'minutes'), 90)
  assert.equal(plugin.__test.budgetSeconds('', 'minutes'), '')
  assert.equal(plugin.__test.budgetSeconds('0', 'minutes'), '')
  const runtime = makeStatefulRuntime()
  const { plugin: hooked } = loadPlugin({}, runtime.React)
  const tree = await runtime.render(hooked.__test.ExplorePanel, {
    initialView: 'new',
    boot: BOOT, preps: [], list: { searches: [] },
    prep: async () => ({ ok: true, seedFiles: [], effective: { ok: true, params: {}, budget: {} } }),
  }, 4)
  const input = findRuntimeInput(tree, (node) => node.props['aria-label'] === '最长运行时间')
  const unit = findRuntimeInput(tree, (node) => node.props['aria-label'] === '最长运行时间单位')
  assert.ok(input)
  assert.equal(unit.props.value, 'minutes')
})

test('探索实验按资产类别跨类别选择，算法与配方分层', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const boot = Object.assign({}, BOOT, {
    loops: BOOT.loops.map(loop => ({ ...loop, paramHelp: {
      population: { label: '候选总数上限', description: '包含初始版本', impact: '调大可增加尝试次数' },
    } })),
    targets: BOOT.targets.concat([{ id: 'tooling', description: '分析工具' }]),
    regions: BOOT.regions.concat([{
      id: 'tooling.source_fetch', targetKind: 'tooling', description: '源码抓取工具',
    }]),
  })
  const props = {
    boot, preps: [], list: { searches: [] },
    prep: async (action) => action === 'explore-state'
      ? { ok: true, seedFiles: [], effective: { ok: true, params: { population: 4 }, budget: {} } }
      : { ok: true },
  }
  props.initialView = 'new'
  let tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  assert.ok(!runtimeText(tree).includes('Analyzers'))
  assert.ok(runtimeText(tree).includes('工具脚本、分析器与数据处理逻辑'))
  const tooling = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择资产类别 Tooling')
  tooling.props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 tooling.source_fetch').props.checked, true)
  assert.ok(runtimeText(tree).includes('候选总数上限（population）'))
  assert.ok(JSON.stringify(tree).includes('包含初始版本\\n调大可增加尝试次数'))
  const population = () => findRuntimeInput(tree, (node) => node.props['aria-label'] === 'population')
  assert.equal(population().props.value, 4)
  population().props.onChange({ target: { value: '8' } })
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  assert.equal(population().props.value, 8)
  const recipe = findRuntimeInput(tree, (node) => node.props['aria-label'] === '运行配方')
  recipe.props.onChange({ target: { value: recipe.props.value ? '' : 'gepa-default' } })
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  assert.equal(population().props.value, 4)
  const skills = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择资产类别 Skills')
  skills.props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints').props.checked, true)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 tooling.source_fetch').props.checked, true)
  assert.ok(findRuntimeInput(tree, (node) => node.props['aria-label'] === '搜索算法'))
  assert.ok(findRuntimeInput(tree, (node) => node.props['aria-label'] === '运行配方'))
})

test('监控长时间无更新仍显示阶段，不变成状态未知', () => {
  const { plugin } = loadPlugin()
  const display = plugin.__test.monitorDisplayStatus
  const base = {
    status: 'running', stale: true, secondsSinceUpdate: 9000,
    agentSession: { running: true, active: true },
  }
  assert.equal(display(Object.assign({}, base, { currentAction: { kind: 'evaluate' } })), 'waiting_result')
  assert.equal(display(Object.assign({}, base, { currentAction: { kind: 'reflect' } })), 'running')
  assert.equal(display(Object.assign({}, base, {
    secondsSinceUpdate: 100, agentSession: { running: false, active: true },
    currentAction: { kind: 'reflect' },
  })), 'waiting_agent')
  assert.notEqual(display(Object.assign({}, base, {
    stale: true, active: false, agentSession: { running: false, active: false },
    currentAction: { kind: 'evaluate' },
  })), 'unknown')
})

test('已登记的本地设计会话不再出现在找回列表', async () => {
  const makeStorage = (initial) => {
    const data = Object.assign({}, initial)
    return {
      data,
      getItem(key) { return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null },
      setItem(key, value) { data[key] = String(value) },
      removeItem(key) { delete data[key] },
    }
  }
  const storage = makeStorage({ 'rsi.design.v1:/repo': JSON.stringify(['session-a', 'session-b']) })
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React, { localStorage: storage })
  const tree = await runtime.render(plugin.__test.DesignExperiment, {
    boot: BOOT, runs: [{ prepId: 'EX-1', agentSessionId: 'session-a' }],
    hidden: false, prep: async () => ({ ok: true, runs: [] }),
  }, 5)
  const text = runtimeText(tree)
  assert.ok(text.includes('找回未登记的设计会话 · 1'))
  assert.ok(text.includes('session-b'))
  assert.ok(!text.includes('session-a'))
  assert.deepEqual(JSON.parse(storage.data['rsi.design.v1:/repo']), ['session-b'])

  const allStorage = makeStorage({
    'rsi.design.v1:/repo': JSON.stringify(['session-a', 'session-c']),
  })
  const runtime2 = makeStatefulRuntime()
  const loaded2 = loadPlugin({}, runtime2.React, { localStorage: allStorage })
  const tree2 = await runtime2.render(loaded2.plugin.__test.DesignExperiment, {
    boot: BOOT,
    runs: [{ prepId: 'EX-1', agentSessionId: 'session-a' },
      { prepId: 'EX-2', agentSessionId: 'session-c' }],
    hidden: false, prep: async () => ({ ok: true, runs: [] }),
  }, 5)
  assert.ok(!runtimeText(tree2).includes('找回未登记'))
  assert.deepEqual(JSON.parse(allStorage.data['rsi.design.v1:/repo']), [])
})

test('样本选择按用途、状态与算法固定角色过滤，默认范围按目标预选', async () => {
  const { plugin } = loadPlugin()
  const samples = [
    { id: 'A', purpose: 'evaluation', status: 'active' },
    { id: 'T', purpose: 'test', status: 'active' },
    { id: 'H', purpose: 'holdout', status: 'active' },
    { id: 'C', purpose: 'evaluation', status: 'candidate' },
    { id: 'R', purpose: 'regression', status: 'active' },
    { id: 'X', purpose: 'evaluation', status: 'retired' },
  ]
  assert.deepEqual(samples.filter((item) => plugin.__test.canUseSample(item, { fixedRoles: false }))
    .map((item) => item.id), ['A', 'R'])
  assert.deepEqual(samples.filter((item) => plugin.__test.canUseSample(item, { fixedRoles: true }))
    .map((item) => item.id), ['A'])

  const runtime = makeStatefulRuntime()
  const { plugin: hooked } = loadPlugin({}, runtime.React)
  const boot = Object.assign({}, BOOT, {
    samples: samples.map((item) => Object.assign({
      title: item.id, path: 'samples/' + item.id,
    }, item)),
  })
  const props = {
    initialView: 'new', boot, preps: [], list: { searches: [] }, source: {},
    prep: async (action) => action === 'explore-state'
      ? { ok: true, seedFiles: [],
        scope: { ok: true, count: 1, bytes: 123, limitFiles: 100, limitBytes: 524288 },
        effective: { ok: true, params: {}, budget: {} } }
      : { ok: true },
  }
  const tree = await runtime.render(hooked.__test.ExplorePanel, props, 4)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.routing_hints').props.checked, true)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择修改范围 diagnose.knowledge_usage').props.checked, true)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择样本 T'), null)
  assert.ok(runtimeText(tree).includes('将纳入 1 个文件，共 123 字节'))
  assert.equal(findRuntimeButton(tree, '开始实验').props.disabled, true)
  toggleRuntimeCheckbox(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择样本 A'))
  const ready = await runtime.render(hooked.__test.ExplorePanel, props, 3)
  assert.equal(findRuntimeButton(ready, '开始实验').props.disabled, false)
})

test('跨实验组继承关系进入候选树', () => {
  const { plugin } = loadPlugin()
  const tree = plugin.__test.buildCandidateTree([
    { arm: 'first', candidateId: 'seed', parentIds: [], isInitial: true },
    { arm: 'first', candidateId: 'c1', parentIds: ['seed'] },
    { arm: 'second', candidateId: 'seed', parentIds: [], isInitial: true,
      inheritedFrom: { arm: 'first', candidateId: 'c1' } },
    { arm: 'second', candidateId: 'c1', parentIds: ['seed'] },
  ])
  assert.ok(!tree.roots.some((node) => node.key === 'second:seed'))
  assert.ok(tree.byKey['first:c1'].children.some((node) => node.key === 'second:seed'))
  assert.equal(tree.byKey['second:seed'].inheritance, 'inherited')
  assert.equal(tree.byKey['second:seed'].inheritedFromKey, 'first:c1')
})

test('监控展示残缺日志提示、开始时间与包含搜索后复评的 Token', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const monitor = {
    ok: true, experimentId: 'EX-1', runId: 'EX-1', prepId: 'EX-1', name: 'EX-1',
    status: 'completed', phase: 'done', stage: 'done', automationMode: 'manual',
    loop: 'gepa', arm: 'gepa', startedAt: '2026-12-18T01:02:03+00:00',
    updatedAt: '2026-12-18T02:00:00+00:00', secondsSinceUpdate: 5,
    budget: { totals: {
      target_runs: { used: 1, limit: 4 },
      tokens: { used: 1960, limit: 10000 },
      worker_calls: { used: 0, limit: null },
    }, missing: [] },
    candidates: [], evaluations: [], events: [], nextCursor: '0', full: true,
    cursorReset: false, incomplete: true, skipped: 2, warnings: ['读取时跳过了坏行'],
  }
  const tree = await runtime.render(plugin.__test.MonitorPanel, {
    sessionId: 's-1', initialRun: 'EX-1', runs: [{ prepId: 'EX-1', name: 'EX-1' }],
    prep: async (action) => action === 'run-monitor' ? monitor : { ok: true },
  }, 5)
  const text = runtimeText(tree)
  assert.ok(text.includes('开始 2026-12-18'))
  assert.ok(text.includes('尚未写完'))
  assert.ok(text.includes('已跳过 2 条'))
  assert.ok(text.includes('读取警告：读取时跳过了坏行'))
  assert.ok(text.includes('累计 Token（搜索与搜索后复评）'))
  assert.ok(text.includes('2K'))
})

test('配置表单切到原文保留未保存编辑，并可载入备份', async () => {
  const runtime = makeStatefulRuntime()
  const calls = []
  const prep = async (action, payload) => {
    calls.push({ action, payload })
    if (action === 'read') {
      return { ok: true, path: 'sleuth.config.yaml', sha256: 'sha-1',
        text: 'a: 1\n', document: { a: 1 } }
    }
    if (action === 'config-backups') {
      return { ok: true, backups: [
        { name: '20261220T000000-sleuth.config.yaml', modifiedAt: '2026-12-20T00:00:00+00:00' },
      ] }
    }
    if (action === 'config-render') {
      const document = payload.document || { a: 2 }
      return { ok: true, text: JSON.stringify(document), document }
    }
    if (action === 'config-restore') return { ok: true, text: 'a: 9\n', document: { a: 9 } }
    return { ok: true }
  }
  const { plugin } = loadPlugin({}, runtime.React)
  let tree = await runtime.render(plugin.__test.ConfigPanel, { boot: BOOT, prep }, 4)
  const field = findRuntimeInput(tree,
    (node) => node.type === 'input' && String(node.props.value) === '1')
  assert.ok(field)
  setRuntimeValue(field, '2')
  tree = await runtime.render(plugin.__test.ConfigPanel, { boot: BOOT, prep }, 3)
  assert.ok(runtimeText(tree).includes('配置备份 · 1'))
  findRuntimeButton(tree, '按原文编辑').props.onClick()
  tree = await runtime.render(plugin.__test.ConfigPanel, { boot: BOOT, prep }, 4)
  const textarea = findRuntimeInput(tree, (node) => node.type === 'textarea')
  assert.ok(textarea)
  assert.ok(String(textarea.props.value).includes('2'))
  findRuntimeButton(tree, '载入备份').props.onClick()
  tree = await runtime.render(plugin.__test.ConfigPanel, { boot: BOOT, prep }, 4)
  assert.ok(calls.some((call) => call.action === 'config-restore'
    && call.payload.name === '20261220T000000-sleuth.config.yaml'))
  assert.ok(findRuntimeInput(tree,
    (node) => node.type === 'input' && String(node.props.value) === '9'))
})

test('连续触发开始实验只发出一次生成请求', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const prep = async (action) => {
    calls.push(action)
    if (action === 'explore-state') {
      return { ok: true, seedFiles: [], effective: { ok: true, params: {}, budget: {} } }
    }
    if (action === 'generate') return new Promise(() => {})
    return { ok: true }
  }
  const initialDraft = {
    experimentName: 'x', target: 'skill', component: 'diagnose.routing_hints',
    scopeRegions: ['diagnose.routing_hints'], loop: 'gepa', recipe: '',
    evalRole: 'eval', goal: 'g', samples: { eval: ['S-EVAL'] },
    seed: { kind: 'inline', text: 'abc' },
    override: { params: {}, budget: {}, seed: 0 },
  }
  const props = {
    initialView: 'new', boot: BOOT, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' }, initialDraft,
  }
  const tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  const start = findRuntimeButton(tree, '开始实验')
  assert.equal(start.props.disabled, false)
  start.props.onClick()
  start.props.onClick()
  start.props.onClick()
  assert.equal(calls.filter((action) => action === 'generate').length, 1)
})

test('最长运行时间填入非法值不清空已有上限', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const prep = async (action) => action === 'explore-state'
    ? { ok: true, seedFiles: [], effective: { ok: true, params: {}, budget: {} } }
    : { ok: true }
  const initialDraft = {
    experimentName: 'x', target: 'skill', component: 'diagnose.routing_hints',
    scopeRegions: ['diagnose.routing_hints'], loop: 'gepa', recipe: '',
    evalRole: 'eval', goal: 'g', samples: { eval: ['S-EVAL'] },
    seed: { kind: 'inline', text: 'abc' }, maxSeconds: 60,
    override: { params: {}, budget: {}, seed: 0 },
  }
  const props = {
    initialView: 'new', boot: BOOT, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' }, initialDraft,
  }
  let tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  const input = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '最长运行时间')
  assert.equal(input.props.value, 1)
  setRuntimeValue(input, '0')
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 2)
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '最长运行时间').props.value, 1)
  assert.ok(runtimeText(tree).includes('最长运行时间必须是正数'))
  assert.equal(findRuntimeButton(tree, '开始实验').props.disabled, true)
})

test('非法目标分数与预算在提交前禁用开始', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const prep = async (action) => action === 'explore-state'
    ? { ok: true, seedFiles: [], effective: { ok: true, params: {}, budget: {} } }
    : { ok: true }
  const initialDraft = {
    experimentName: 'x', target: 'skill', component: 'diagnose.routing_hints',
    scopeRegions: ['diagnose.routing_hints'], loop: 'gepa', recipe: '',
    evalRole: 'eval', goal: 'g', samples: { eval: ['S-EVAL'] },
    seed: { kind: 'inline', text: 'abc' }, targetScore: '2',
    override: { params: {}, budget: { target_runs: 0 }, seed: 0 },
  }
  const tree = await runtime.render(plugin.__test.ExplorePanel, {
    initialView: 'new', boot: BOOT, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' }, initialDraft,
  }, 4)
  const text = runtimeText(tree)
  assert.ok(text.includes('探索目标分数必须在 0 到 1 之间'))
  assert.ok(text.includes('budget.target_runs 必须是正整数或留空'))
  assert.equal(findRuntimeButton(tree, '开始实验').props.disabled, true)
})

test('多文件范围在单文本算法下提交前阻止', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const prep = async (action) => action === 'explore-state'
    ? {
      ok: true, seedFiles: [],
      scope: { ok: true, count: 2, bytes: 40, limitFiles: 100, limitBytes: 524288 },
      effective: { ok: true, params: {}, budget: {} },
    }
    : { ok: true }
  const initialDraft = {
    experimentName: 'x', target: 'skill', component: 'diagnose.routing_hints',
    scopeRegions: ['diagnose.routing_hints'], loop: 'gepa', recipe: '',
    evalRole: 'eval', goal: 'g', samples: { eval: ['S-EVAL'] },
    seed: { kind: 'inline', text: 'abc' },
    override: { params: {}, budget: {}, seed: 0 },
  }
  const tree = await runtime.render(plugin.__test.ExplorePanel, {
    initialView: 'new', boot: BOOT, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' }, initialDraft,
  }, 4)
  assert.ok(runtimeText(tree).includes('所选算法仅支持单文本候选'))
  assert.equal(findRuntimeButton(tree, '开始实验').props.disabled, true)
})

test('切换算法会清空不兼容样本与本次覆盖并说明', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const boot = Object.assign({}, BOOT, {
    loops: BOOT.loops.concat([
      { id: 'reapo', kind: 'search', targets: ['skill'], roles: ['train', 'eval'],
        fixedRoles: ['train'], params: {}, description: '固定训练角色' },
    ]),
    samples: BOOT.samples.concat([
      { id: 'S-REG', purpose: 'regression', status: 'active', title: '回归样本' },
    ]),
  })
  const prep = async (action) => action === 'explore-state'
    ? { ok: true, seedFiles: [], effective: { ok: true, params: {}, budget: {} } }
    : { ok: true }
  const initialDraft = {
    experimentName: 'x', target: 'skill', component: 'diagnose.routing_hints',
    scopeRegions: ['diagnose.routing_hints'], loop: 'gepa', recipe: '',
    evalRole: 'eval', goal: 'g', samples: { eval: ['S-EVAL'], train: ['S-REG'] },
    seed: { kind: 'inline', text: 'abc' },
    override: { params: { population: 2 }, budget: {}, seed: 0 },
  }
  const props = {
    initialView: 'new', boot, prep, preps: [], list: { searches: [] },
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' }, initialDraft,
  }
  let tree = await runtime.render(plugin.__test.ExplorePanel, props, 4)
  const algorithm = findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '搜索算法')
  algorithm.props.onChange({ target: { value: 'reapo' } })
  tree = await runtime.render(plugin.__test.ExplorePanel, props, 3)
  const text = runtimeText(tree)
  assert.ok(text.includes('已切换算法'))
  assert.ok(text.includes('本次参数与预算覆盖已清空'))
  assert.ok(text.includes('不兼容的 1 条样本选择已移除'))
  assert.equal(findRuntimeInput(tree,
    (node) => node.props['aria-label'] === '选择样本 S-REG'), null)
})

test('自主优化将轮数和手选样本传入设计会话，空目标可启动', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const props = {boot: BOOT, runs: [], prep: async (action, payload) => {
    calls.push({action,payload}); return {ok:true, sessionId:'new-session'}
  }}
  let tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  assert.equal(findRuntimeButton(tree,'开始优化').props.disabled, true)
  findRuntimeButton(tree,'选择样本 · 已选 0 条').props.onClick()
  tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  findRuntimeButton(tree,'全选当前结果').props.onClick()
  tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  assert.equal(findRuntimeButton(tree,'开始优化').props.disabled, false)
  await Promise.all([findRuntimeButton(tree,'开始优化').props.onClick(),findRuntimeButton(tree,'开始优化').props.onClick()])
  assert.equal(calls.filter(x=>x.action==='design-session').length,1)
  const request = calls.find(x=>x.action==='design-session')
  assert.ok(request)
  const input = JSON.parse(request.payload.instruction.split('\n').at(-1))
  assert.deepEqual(input.exploreSampleIds,['S-EVAL'])
  assert.deepEqual(input.validationSampleIds,[])
  assert.equal(input.optimization.maxRounds,5)
  assert.equal(input.optimization.tokenTolerance,5)
  assert.equal('loop' in input,false)
  assert.match(request.payload.instruction,/不预设 GEPA/)
  for(const name of ['ReAPO','SkillOpt','LOO','AlphaEvolve','Baseline 仅作自动对照'])
    assert.ok(request.payload.instruction.includes(name))
  assert.match(request.payload.instruction,/plan/)
})

test('批量取消当前筛选结果保留其他已选样本', async () => {
  const runtime = makeStatefulRuntime()
  const {plugin} = loadPlugin({},runtime.React)
  let result
  const tree = await runtime.render(plugin.__test.SampleChecks, {
    items:BOOT.samples,selected:['S-EVAL','OTHER'],onChange:ids=>{result=Array.from(ids)},
  },2)
  findRuntimeButton(tree,'取消当前结果').props.onClick()
  assert.deepEqual(result,['OTHER'])
})

test('证据状态保留未知，按实际缺口生成说明', () => {
  const {plugin} = loadPlugin()
  const status=plugin.__test.evidenceStatus
  assert.equal(status({}).label,'验证记录缺失')
  assert.equal(status({decision:'insufficient',records:[{evaluation:{reason:'未测量实际耗时或峰值内存'}}]}).label,'缺少成本数据')
  assert.equal(status({decision:'insufficient',records:[{evaluation:{reason:'离线小样本对照'}}]}).label,'验证样本不足')
  assert.equal(status({decision:'accept'}).label,'验证通过')
  assert.equal(status({records:[{evaluation:{decision:'accept',reason:'不退化'}}]}).label,'验证通过')
  assert.notEqual(status({decision:'insufficient',
    records:[{evaluation:{decision:'insufficient',reason:'不退化但收益未达标'}}]}).label,'存在退化，需要检查')
  assert.equal(status({decision:'accept',versions:[{baseRev:'new-base'}],
    records:[{baseRev:'old-base',at:'2026-12-01',evaluation:{decision:'accept'}}]}).label,
  '基线或补丁已变化，旧验证不适用')
})

test('最近实验先显示归档摘要和决策，用户主动查看过程后才打开监控', async () => {
  const runtime = makeStatefulRuntime()
  const {plugin} = loadPlugin({},runtime.React)
  const monitors=[]
  const props={boot:BOOT,runs:[{prepId:'case-a',name:'降低检索成本'}],
    onMonitor:id=>monitors.push(id),
    prep:async()=>({items:[{prepId:'case-a',versions:2,delta:0,improved:0,declined:0,
      rounds:[{number:1,accepted:true,change:'去掉重复读取',reason:'成本下降',gain:8,cumulative:{tokens:16,steps:0}}]}]})}
  let tree=await runtime.render(plugin.__test.DesignExperiment,props,4)
  assert.ok(runtimeText(tree).includes('Token ↓16.0%'))
  findRuntimeButton(tree,'降低检索成本').props.onClick()
  tree=await runtime.render(plugin.__test.DesignExperiment,props,4)
  assert.deepEqual(monitors,[])
  assert.ok(runtimeText(tree).includes('去掉重复读取'))
  findRuntimeButton(tree,'查看运行过程').props.onClick()
  assert.deepEqual(monitors,['case-a'])
})

test('候选树按逐轮结果切换回退线和拒绝节点，去重日志且保留未判定节点', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const t = plugin.__test
  const { rows, byKey } = t.buildCandidateTree(['seed','c1','c2'].map(candidateId => ({
    arm:'a', candidateId, parentIds:candidateId === 'seed' ? [] : ['seed'],
  })))
  const rounds = [{ candidate:'c1', previous:'seed', accepted:false }]
  const rollback = { kind:'rollback', fromCandidateId:'c1', candidateId:'seed' }
  assert.equal(t.graphHistory(rows, [rollback], rounds).length, 1)
  const props = { rows, byKey, selected:rows[0], pick:()=>{}, wide:true,
    rollbacks:t.graphHistory(rows, [], rounds) }
  const draw = () => runtime.render(t.MonitorGraph, props, 1)
  let tree = await draw()
  const click = async label => {
    const button = findRuntimeButton(tree, label)
    assert.ok(button && !button.props.disabled, label)
    button.props.onClick()
    tree = await draw()
  }
  assert.match(runtimeText(tree), /回退 c1 → seed/)
  await click('回退线')
  assert.doesNotMatch(runtimeText(tree), /回退 c1 → seed/)
  await click('回退线')
  assert.match(runtimeText(tree), /回退 c1 → seed/)
  await click('隐藏拒绝')
  assert.doesNotMatch(runtimeText(tree), /c1/)
  assert.match(runtimeText(tree), /c2/)
  assert.ok(findRuntimeButton(tree,'回退线').props.disabled)
  await click('显示拒绝')
  assert.match(runtimeText(tree), /已拒绝/)
  setRuntimeValue(findRuntimeInput(tree, node=>node.props['aria-label']==='布局'), 'git')
  tree = await draw()
  assert.match(runtimeText(tree), /回退至/)
  await click('回退记录')
  assert.doesNotMatch(runtimeText(tree), /回退至/)
  props.rollbacks = []
  rows[1].decision = {}
  tree = await draw()
  assert.ok(findRuntimeButton(tree,'隐藏拒绝').props.disabled)
  assert.ok(findRuntimeButton(tree,'回退记录').props.disabled)
})

test('样本弹窗关闭撤销勾选，单独粘贴网址和路径可请求查找样本', async () => {
  const runtime = makeStatefulRuntime()
  const {plugin} = loadPlugin({},runtime.React)
  let sent
  const props = {boot:BOOT, runs:[], prep:async (action,payload)=>{
    if(action==='material-request')return {ok:true}
    if(action==='design-session')sent=payload.instruction
    return {ok:false}
  }}
  const draw = ()=>runtime.render(plugin.__test.DesignExperiment,props,1)
  let tree=await draw()
  assert.match(runtimeText(tree),/综合收益 =/)
  for(const label of ['选择样本 · 已选 0 条','全选当前结果','关闭 ×']){
    findRuntimeButton(tree,label).props.onClick()
    tree=await draw()
  }
  assert.ok(findRuntimeButton(tree,'选择样本 · 已选 0 条'))
  assert.equal(findRuntimeButton(tree,'关闭 ×'),null)
  const materials='logs/trace.json\nhttps://example.org/issue'
  setRuntimeValue(findRuntimeInput(tree,n=>n.props['aria-label']==='参考材料'),materials)
  tree=await draw()
  const button=findRuntimeButton(tree,'查找样本')
  assert.equal(button.props.disabled,false)
  await button.props.onClick()
  assert.match(sent,/禁止读取 Memory/)
  assert.match(sent,/等待选择/)
  assert.match(sent,/material-matches/)
  assert.match(sent,/"requestId":"[0-9a-f]{32}"/)
  assert.equal(JSON.parse(sent.split('\n').at(-1)).materials,materials)
})

test('按已有评分筛选提案时不强制先查找诊断样本',async()=>{
  const runtime=makeStatefulRuntime()
  const {plugin}=loadPlugin({},runtime.React)
  const requests=[]
  const props={boot:BOOT,runs:[],prep:async(action,payload)=>{
    requests.push([action,payload])
    return {ok:true,sessionId:'S'}
  }}
  const draw=()=>runtime.render(plugin.__test.DesignExperiment,props,1)
  let tree=await draw()
  setRuntimeValue(findRuntimeInput(tree,n=>n.props['aria-label']==='优化目标'),'按现有评分筛选提案')
  setRuntimeValue(findRuntimeInput(tree,n=>n.props['aria-label']==='参考材料'),'scenario.json')
  tree=await draw()
  await findRuntimeButton(tree,'开始优化').props.onClick()
  assert.equal(requests[0][0],'design-session')
  assert.match(requests[0][1].instruction,/commands.run/)
  assert.match(requests[0][1].instruction,/scenario.json/)
})

test('材料匹配回填只显示可探索样本，保持未勾选',async()=>{
  const runtime=makeStatefulRuntime()
  let tick,requestId
  const {plugin}=loadPlugin({},runtime.React,{setTimeout:fn=>{tick=fn},clearTimeout(){}})
  const props={boot:BOOT,runs:[],intent:{materials:'trace-A'},prep:async(action,payload)=>{
    if(action==='design-session'){
      requestId=payload.instruction.match(/"requestId":"([^"]+)"/)[1]
      return {ok:true,sessionId:'session-a'}
    }
    if(action==='material-matches'&&payload.requestId===requestId)return {ok:true,ready:true,matches:[
      {id:'S-EVAL',source:'trace-A',reason:'命中日志'},
      {id:'S-TEST',source:'trace-B',reason:'禁止回填'}]}
    return {ok:true,runs:[]}
  }}
  const draw=()=>runtime.render(plugin.__test.DesignExperiment,props,1)
  let tree=await draw()
  await findRuntimeButton(tree,'查找样本').props.onClick()
  await draw()
  await tick()
  tree=await draw()
  assert.match(runtimeText(tree),/命中日志/)
  assert.doesNotMatch(runtimeText(tree),/禁止回填/)
  assert.ok(findRuntimeButton(tree,'选择样本 · 已选 0 条'))
})

test('候选图保留重合点，使用历史权重解释当轮决策',async()=>{
  const runtime=makeStatefulRuntime()
  const {plugin}=loadPlugin({},runtime.React)
  const arm={bestId:'c1',chart:[{id:'seed',tokens:100,quality:1},{id:'c1',tokens:100,quality:1}],
    rounds:[{number:1,candidate:'c1',change:'优化日志',reason:'步骤降低',
      policy:{steps:true,weights:{steps:3}},incremental:{steps:20},cumulative:{steps:20}}]}
  const tree=await runtime.render(plugin.__test.OptimizationChart,{arm,policy:{tokens:true}},1)
  assert.match(runtimeText(tree),/20.000 × 3/)
  assert.match(runtimeText(tree),/原版、第 1 轮/)
  assert.match(runtimeText(tree),/部分点重叠/)
  assert.match(runtimeText(tree),/平均 Token 100/)
})

test('切换比较指标更新前沿和读数，缺测时提示原因',async()=>{
  const runtime=makeStatefulRuntime()
  const {plugin}=loadPlugin({},runtime.React)
  const props={arm:{chart:[{id:'seed',tokens:10,steps:4,quality:1},{id:'c1',tokens:20,steps:2,quality:1}]},policy:{tokens:true}}
  const render=()=>runtime.render(plugin.__test.OptimizationChart,props,1)
  let tree=await render()
  const select=value=>findRuntimeInput(tree,n=>n.props['aria-label']==='比较坐标').props.onChange({target:{value}})
  assert.match(runtimeText(tree),/原版 · 优势方案/)
  select('steps quality')
  tree=await render()
  assert.match(runtimeText(tree),/c1 · 优势方案/)
  assert.doesNotMatch(runtimeText(tree),/原版 · 优势方案/)
  assert.match(runtimeText(tree),/平均步骤 4/)
  select('time quality')
  tree=await render()
  assert.match(runtimeText(tree),/没有版本同时记录/)
})

test('AlphaEvolve 用场景文件生成提案选择任务',async()=>{
  const runtime=makeStatefulRuntime()
  const {plugin}=loadPlugin({},runtime.React)
  let request
  const props={policy:BOOT.proposalPolicies[0],prep:async(action,payload)=>{
    request={action,...payload};return {ok:true,task:'execute'}
  }}
  const draw=()=>runtime.render(plugin.__test.PolicyExperiment,props,1)
  let tree=await draw()
  setRuntimeValue(findRuntimeInput(tree,n=>n.props['aria-label']==='场景文件路径'),'sample.yaml')
  tree=await draw()
  await findRuntimeButton(tree,'生成提案选择任务').props.onClick()
  assert.equal(request.action,'generate')
  assert.equal(request.draft.algorithmKind,'policy')
  assert.equal(request.draft.policyId,'alphaevolve')
  assert.equal(request.draft.scenarioPath,'sample.yaml')
})

test('自主优化首页不提供算法入口，自定义实验保留 SkillOpt、原版对照和 LOO', async () => {
  const runtimeAuto = makeStatefulRuntime()
  const autoLoaded = loadPlugin({}, runtimeAuto.React)
  const boot = Object.assign({}, BOOT, {
    loops: [
      ...BOOT.loops,
      { id: 'skillopt', kind: 'search', targets: ['skill'], roles: ['train', 'dev'], params: {}, description: 'SkillOpt' },
      { id: 'loo', kind: 'audit', targets: ['skill'], roles: ['audit'], params: {}, description: 'LOO' },
    ],
  })
  const auto = await runtimeAuto.render(autoLoaded.plugin.__test.DesignExperiment, {
    boot, runs: [], prep: async () => ({ ok: true }), root: '/repo',
  }, 4)
  const autoText = runtimeText(auto)
  assert.ok(!autoText.includes('自主优化算法'))
  assert.ok(!autoText.includes('Baseline · 添加原始版本对照'))
  assert.ok(!autoText.includes('LOO · 逐条检查规则贡献'))
  const runtimeCustom = makeStatefulRuntime()
  const customLoaded = loadPlugin({}, runtimeCustom.React)
  const customTree = await runtimeCustom.render(customLoaded.plugin.__test.ExplorePanel, {
    boot, initialView: 'new', prep: async () => ({ ok: true }),
    source: { root: '/repo', base: '/repo/.s2-replay/evolve' }, runs: [],
  }, 2)
  const custom = runtimeText(customTree)
  assert.ok(custom.includes('搜索算法'))
  assert.ok(custom.includes('逐条规则分析（LOO）'))
  assert.ok(custom.includes('SkillOpt'))
})

test('启动前先看方案会传入 preview 标记', async () => {
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const props = {
    boot: BOOT, runs: [], root: '/repo',
    prep: async (action, payload) => {
      calls.push({ action, payload })
      return { ok: true, sessionId: 's-new' }
    },
  }
  let tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  findRuntimeButton(tree, '选择样本 · 已选 0 条').props.onClick()
  tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  findRuntimeButton(tree, '全选当前结果').props.onClick()
  tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  let preview = null
  walkRuntime(tree, (node) => {
    if (node.$$el && node.type === 'label'
        && runtimeText(node).includes('启动前先看方案')) {
      walkRuntime(node, (child) => {
        if (child.$$el && child.type === 'input'
            && child.props.type === 'checkbox') preview = child
      })
    }
  })
  preview.props.onChange({ target: { checked: true } })
  tree = await runtime.render(plugin.__test.DesignExperiment, props, 3)
  await findRuntimeButton(tree, '生成方案').props.onClick()
  const request = calls.find((entry) => entry.action === 'design-session')
  const input = JSON.parse(request.payload.instruction.split('\n').at(-1))
  assert.equal(input.preview, true)
})

test('提案卡片按是否已提 PR 显示状态，提 PR 通过新会话处理', async () => {
  const submitted = Object.assign({}, PROPOSALS[0], {
    proposalId: 'P-2', name: '已提交提案',
    deliveries: [{ number: 12, url: 'https://example.invalid/pr/12' }],
  })
  const text = visibleTextOf(panel('ProposalList', {
    proposals: [PROPOSALS[0], submitted], selectedId: '', detail: null,
    selection: {}, onSelect() {}, onToggle() {}, onSubmit() {},
  }))
  assert.ok(text.includes('未提 PR'))
  assert.ok(text.includes('已提 PR'))
  const runtime = makeStatefulRuntime()
  const { plugin } = loadPlugin({}, runtime.React)
  const calls = []
  const props = {
    rpc: async () => ({}), boot: BOOT,
    prep: async (action, payload) => {
      calls.push({ action, payload })
      if (action === 'proposal-pr-session') return { ok: true, sessionId: 's-pr' }
      return { ok: true, tasks: [] }
    },
    proposals: [PROPOSALS[0]],
  }
  let tree = await runtime.render(plugin.__test.ProposalPanel, props, 2)
  let cardButton = null
  walkRuntime(tree, (node) => {
    if (!cardButton && node.$$el && node.type === 'button'
        && runtimeText(node) === '提 PR') cardButton = node
  })
  cardButton.props.onClick({ stopPropagation() {} })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const request = calls.find((call) => call.action === 'proposal-pr-session')
  assert.ok(request)
  assert.deepEqual(JSON.parse(JSON.stringify(request.payload.items)), [{
    proposalEventId: 'E-2', proposalId: 'P-1',
  }])
})
