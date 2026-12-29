// 保留旧插件名和共享配置位置。收到本地 ZIP 授权后才运行整理任务。
import { execFile } from 'node:child_process'
import { access, mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { basename, dirname, isAbsolute, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { untilStopped, weeklyAccess, weeklyRun } from './weekly.js'

const MAX_FAILURES = 3
const intervalMinutes = 7 * 24 * 60
const weekMs = intervalMinutes * 60_000
const execFileAsync = promisify(execFile)

async function readJson(path) {
  try { return JSON.parse(await readFile(path, 'utf8')) } catch { return null }
}

// 主检出：worktree 的 `.git` 是文件，git-common-dir 指向主检出的 .git；
// 运行时件（inbox / traces）与 git 元数据都在主检出，shell 的写入根也应落在那里。
async function gitCommonRoot(dir) {
  try {
    const result = await execFileAsync('git', ['-C', dir, 'rev-parse', '--git-common-dir'],
      { timeout: 5000, windowsHide: true })
    const common = String(result.stdout || '').trim()
    if (!common) return dir
    const absolute = isAbsolute(common) ? common : resolve(dir, common)
    return basename(absolute) === '.git' ? dirname(absolute) : dir
  } catch {
    return dir
  }
}

export const name = 'dsh-sleuth-autoclose'

export function apply(ctx, config = {}) {
  const repo = String(config.repo || '').trim()
  const timeoutMs = Math.max(60_000, Number(config.timeoutMs) || 600_000)
  const state = {
    repo, repoSource: repo ? 'config' : '', python: String(config.python || '').trim(),
    intervalMinutes, enabled: false, failures: 0, paused: false, nextRun: '', weekly: null,
  }
  let mainRoot, inboxPath, statePath, configPath, repoSession, weekly, controller
  let disposed = false
  let unsaved = false
  let atomicSeq = 0

  function sessionsList() {
    try { return ctx.get('sessions')?.list?.() || [] } catch { return [] }
  }

  function sessionCwd(session) {
    return session?.header?.cwd || session?.cwd
  }

  async function loadState() {
    if (!statePath) return
    const doc = await readJson(statePath)
    if (!doc) return
    state.weekly = doc.weekly || null
    state.requestId = doc.requestId
    state.failures = Number(doc.failures) || 0
    state.paused = doc.paused === true
    state.nextRun = doc.needsRun || state.paused ? '' : String(doc.nextRun || '')
  }

  async function locate() {
    if (statePath) return true
    if (!repo && config.discover === false) return false
    const candidates = repo ? [{ path: repo, source: 'config' }] : [
      ...sessionsList().map(session => ({ path: sessionCwd(session), source: 'session', session })),
      { path: resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..'), source: 'plugin' },
      { path: process.cwd(), source: 'cwd' },
    ]
    for (const { path, source, session } of candidates) {
      if (!path) continue
      const root = await gitCommonRoot(path)
      let found = repo
      if (!found) {
        for (const dir of new Set([root, path])) {
          try {
            await access(join(dir, 'scripts', 'sediment_auto.py'))
            found = dir
            break
          } catch { /* 尝试下一个候选 */ }
        }
      }
      if (!found) continue
      state.repo = found
      state.repoSource = source
      repoSession = session
      mainRoot = root
      // 与 shared_dir.py 一样，配置和运行记录始终从主检出取。
      inboxPath = join(root, 'postmortems', 'inbox')
      configPath = join(inboxPath, '.groom', 'autoclose-config.json')
      statePath = join(inboxPath, '.groom', 'autoclose-state.json')
      await loadState()
      return true
    }
    return false
  }

  function policyFor(session) {
    try {
      const policy = ctx.get('sandboxPolicy')?.resolve(session ? { session } : undefined)
      if (typeof policy?.mode !== 'string') return null
      return policy.mode === 'workspace-write' && (mainRoot || repo)
        ? { ...policy, workspaceRoot: mainRoot || repo } : policy
    } catch { return null }
  }

  function deploymentPolicy() {
    const workspace = { mode: 'workspace-write', workspaceRoot: mainRoot || repo }
    if (weekly) {
      // 整页面板明确保存 null，使用部署默认。旧授权缺少来源时不能借用其他会话。
      const id = weekly.sessionId
      let session
      try { if (id) session = ctx.get('sessions')?.get?.(id) } catch {}
      const policy = id === null || session ? policyFor(session) : null
      // 旧授权只允许工作区写。完全权限必须在开启时明确选定，运行时仍须匹配。
      const mode = weekly.sandboxMode ?? 'workspace-write'
      return policy?.mode === mode && ['workspace-write', 'danger-full-access'].includes(mode)
        ? policy : { mode: 'read-only' }
    }
    // 关闭任务时只需保存停用状态。
    const found = repoSession && policyFor(repoSession)
    if (found) return found
    for (const session of sessionsList()) {
      const cwd = sessionCwd(session)
      if (!cwd || ![state.repo, mainRoot].some(root => root && resolve(cwd) === resolve(root))) continue
      const policy = policyFor(session)
      if (policy) return policy
    }
    return policyFor(null) || workspace
  }

  let probeDelay = 0
  async function probePython() {
    let detail = ''
    for (const cmd of ['python3', 'python', 'py -3']) {
      try {
        const result = await runShell(cmd + ' -c "import sys, yaml; print(sys.version)"')
        const text = String(result?.stdout?.text || result?.stderr?.text || '').trim()
        if (result?.exitCode === 0 && !result.sandbox?.denied && /^3\./m.test(text)) return cmd
        detail = text
      } catch (error) {
        detail = String(error?.message || error)
      }
    }
    probeDelay = Math.min(300_000, probeDelay * 2 || 30_000)
    throw new Error('未找到可用的 Python 3 和 PyYAML。' + detail.slice(0, 160))
  }

  async function loadConfig() {
    if (!await locate()) return {}
    const doc = await readJson(configPath)
    const grant = doc?.weekly
    const old = weekly
    weekly = doc?.enabled === true && grant?.id && grant.target?.exportDir && grant.provider && grant.model
      ? grant : null
    state.enabled = !!weekly
    const changed = old?.id !== weekly?.id
    if (changed) {
      probeDelay = 0
      controller?.abort()
      if (!weekly) state.nextRun = ''
      else if (weekly.id !== state.weekly?.id) {
        state.paused = false
        state.failures = 0
        state.nextRun = ''
      }
    }
    // 运行中的请求留在配置文件里，下次轮询再消费，不能覆盖本轮结果。
    const request = weekly && doc.requestId && doc.requestId !== state.requestId ? doc : null
    return { changed, request }
  }

  async function saveState() {
    if (!statePath || disposed) return
    unsaved = true
    if (deploymentPolicy().mode === 'read-only') return
    try {
      const tmp = `${statePath}.${process.pid}.${++atomicSeq}.tmp`
      await mkdir(dirname(statePath), { recursive: true })
      await writeFile(tmp, JSON.stringify(state, null, 2) + '\n', 'utf8')
      await rename(tmp, statePath)
      unsaved = false
    } catch { /* 下次轮询重试 */ }
  }

  async function runShell(command, workdir = mainRoot || repo) {
    const shell = ctx.get('shell')
    if (!shell) throw new Error('shell 服务不可用')
    const signal = controller?.signal
    signal?.throwIfAborted()
    const request = {
      command, signal,
      workdir,
      timeoutMs,
      stdoutMaxBytes: 8 * 1024 * 1024,
      env: { PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', GIT_TERMINAL_PROMPT: '0' },
      // 插件没有会话上下文，必须显式给沙箱策略；写入根用主检出，
      // 让 shared_dir.py 解析出的 inbox / traces 与临时 checkout 都落在可写范围内。
      sandboxPolicy: deploymentPolicy(),
    }
    if (weekly && request.sandboxPolicy.mode === 'read-only') throw new Error('请检查授权会话的写权限并重新开启自动沉淀')
    // 与面板的 shell.run(shell.resolve({...})) 保持同一条通路；直接传裸 spec
    // 在部分 DSH 版本上不会补全请求字段，沙箱与命令都可能没按预期生效。
    const spec = typeof shell.resolve === 'function' ? shell.resolve(request) : request
    if (typeof shell.run === 'function' && (!signal || !shell.execute)) return untilStopped(shell.run(spec), signal)
    if (typeof shell.execute !== 'function') throw new Error('shell 服务既没有 run 也没有 execute')
    const pending = Promise.resolve(shell.execute(spec))
    const execution = await untilStopped(pending, signal, () => pending.then(task => task.cancel?.()))
    const result = typeof execution.result === 'function' ? execution.result() : execution
    return untilStopped(result, signal, () => execution.cancel?.())
  }

  async function runDirectory(grant) {
    const target = grant.target.root
    if (!target || resolve(target) === resolve(mainRoot)) return mainRoot
    // 路径必须来自配置或当前会话，且属于同一克隆。
    const known = [state.repo, ...sessionsList().filter(s => !grant.sessionId || s.id === grant.sessionId).map(sessionCwd)]
    const cwd = known.find(dir => dir && resolve(dir) === resolve(target))
    if (!cwd || resolve(await gitCommonRoot(cwd)) !== resolve(mainRoot)) {
      throw new Error('找不到授权时的知识库工作树，请在原工作树重新打开会话')
    }
    return resolve(cwd)
  }

  async function sweep({ force = false } = {}) {
    if (!weekly || disposed) return { ok: false, skipped: true, reason: 'disabled' }
    if (state.paused && !force) return { ok: false, skipped: true, reason: 'paused' }
    if (controller) return { ok: false, skipped: true, reason: 'in-flight' }
    const grant = weekly
    const run = { id: grant.id, at: new Date().toISOString() }
    controller = new AbortController()
    const { signal } = controller
    const timeout = setTimeout(() => controller.abort(), timeoutMs)
    try {
      const root = await runDirectory(grant)
      if (!state.python) {
        signal.throwIfAborted()
        if (deploymentPolicy().mode === 'read-only') throw new Error('请检查授权会话的写权限并重新开启自动沉淀')
        state.python = await probePython()
      }
      const access = weeklyAccess(ctx, root, inboxPath, grant, state.python, signal,
        command => runShell(command, root), deploymentPolicy)
      const outcome = await weeklyRun(ctx, root, inboxPath, grant, access, signal)
      run.ok = true
      run.summary = outcome.summary
    } catch (error) {
      run.ok = false
      run.summary = signal.aborted ? '已停止或运行超时' : String(error?.message || error).slice(0, 300)
    } finally {
      clearTimeout(timeout)
      controller = null
    }
    if (disposed || weekly?.id !== grant.id) return { ok: false, reason: 'disabled' }
    state.weekly = run
    if (!state.python && probeDelay) {
      state.nextRun = state.paused ? '' : new Date(Date.now() + probeDelay).toISOString()
    } else {
      if (!run.ok) state.failures++
      else if (!state.paused) state.failures = 0
      if (state.failures >= MAX_FAILURES) state.paused = true
      state.nextRun = state.paused ? '' : new Date(Date.parse(run.at) + weekMs).toISOString()
    }
    await saveState()
    return { ok: run.ok, summary: run.summary, failures: state.failures }
  }

  async function resume() {
    state.paused = false
    state.failures = 0
    state.nextRun = weekly ? new Date().toISOString() : ''
    await saveState()
    return { paused: false, failures: 0, nextRun: state.nextRun }
  }

  // 只用配置轮询判断是否到期，重启补跑和手动请求也走同一个入口。
  async function configTick(startup = false) {
    const { changed, request } = await loadConfig()
    if (disposed) return
    if (!weekly) {
      if (changed || unsaved) await saveState()
      return
    }
    if (controller) return
    if (request) state.requestId = request.requestId
    const retry = request?.resume || (startup && config.resume === true)
    if (retry) {
      state.failures = 0
      state.paused = false
    }
    const due = !state.paused && !(Date.parse(state.nextRun) > Date.now())
    if (request?.runNow || retry || (due && (!startup || config.checkOnStart !== false))) {
      return sweep({ force: !!request?.runNow })
    }
    if (changed || request || unsaved) await saveState()
  }

  const timer = setInterval(configTick, 30_000)
  ctx.effect(() => () => {
    disposed = true
    controller?.abort()
    clearInterval(timer)
  }, 'dsh-sleuth-autoclose: weekly')
  queueMicrotask(() => { if (!disposed) return configTick(true) })

  return { sweep, state, loadState, loadConfig, saveState, resume, configTick,
           isRunning: () => !disposed && !!weekly && !state.paused && !!state.nextRun }
}
