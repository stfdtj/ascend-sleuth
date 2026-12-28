// 保留插件名和共享配置位置。只有明确授权的本地 ZIP 任务能启动定时器。
import { execFile } from 'node:child_process'
import { access, mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { basename, dirname, isAbsolute, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { untilStopped, weeklyAccess, weeklyRun } from './weekly.js'

const MAX_FAILURES = 3
const STATE_FILE = 'autoclose-state.json'
const intervalMinutes = 7 * 24 * 60
const execFileAsync = promisify(execFile)

async function usableFile(path) {
  try {
    await access(path)
    return true
  } catch {
    return false
  }
}

// Python 候选：Windows 上 python3 常是 Store 占位程序，python / py -3 才是真解释器。
// 这是宿主进程里的兜底探测；正式路径在 apply() 里通过 DSH shell 探测，
// 因为宿主能跑的解释器不一定能在沙箱里跑（面板的 resolvePython 同因）。
async function probePythonHost() {
  for (const [cmd, args] of [['python3', []], ['python', []], ['py', ['-3']]]) {
    try {
      const result = await execFileAsync(cmd,
        [...args, '-c', 'import sys, yaml; print(sys.version)'],
        { timeout: 5000, windowsHide: true })
      const text = `${result.stdout || ''}${result.stderr || ''}`
      if (/^3\./m.test(text)) return { cmd, args }
    } catch {
      // 候选不可执行：试下一个。
    }
  }
  return null
}

function infoOfConfigured(value) {
  const parts = String(value || '').trim().split(/\s+/).filter(Boolean)
  if (!parts.length) return null
  return { cmd: parts[0], args: parts.slice(1) }
}

function commandOf(info) {
  return [info.cmd, ...info.args].join(' ')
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

async function looksLikeSleuthRoot(dir) {
  if (!dir) return false
  return usableFile(join(dir, 'scripts', 'sediment_auto.py'))
}

export const name = 'dsh-sleuth-autoclose'

export function apply(ctx, config = {}) {
  let repo = String(config.repo || '').trim()
  let repoSource = repo ? 'config' : ''
  let repoSession = null
  let mainRoot = ''
  let pythonInfo = null
  let requested = false
  let runNow = false
  let inboxPath = ''
  let inboxSource = ''
  let statePath = ''
  let configPath = ''
  let weekly = null
  let controller = null
  const timeoutMs = Math.max(60_000, Number(config.timeoutMs) || 600_000)
  let enabled = false

  const state = {
    enabled,
    repo,
    repoSource,
    python: '',
    intervalMinutes,
    intervalHours: 168,
    lastRun: '',
    lastOk: null,
    lastSummary: '',
    lastFailure: null,
    failures: 0,
    paused: false,
    nextRun: '',
    needsRun: false,
    weekly: null,
  }

  // 配了 repo 时先放一个同步回退值，让 loadConfig/loadState 在启动微任务之前也能读到；
  // 异步解析到主检出后再换成共享 inbox。
  if (repo) setInbox(join(repo, 'postmortems', 'inbox'))

  function nextFrom(last) {
    const base = last ? Date.parse(last) : NaN
    const from = Number.isFinite(base) ? base : Date.now()
    return new Date(from + intervalMinutes * 60_000).toISOString()
  }

  function setInbox(path) {
    inboxPath = path
    statePath = path ? join(path, '.groom', STATE_FILE) : ''
    configPath = path ? join(path, '.groom', 'autoclose-config.json') : ''
  }

  async function resolveInbox() {
    const root = mainRoot || repo
    if (!root) return false
    // 先放主检出回退值：python 缺失时后续分支仍能读写状态与配置。
    if (!inboxPath) setInbox(join(root, 'postmortems', 'inbox'))
    if (!repo || !pythonInfo || deploymentPolicy().mode === 'read-only') return false
    const script = join(repo, 'scripts', 'shared_dir.py')
    if (!(await usableFile(script))) return false
    try {
      const result = await execFileAsync(pythonInfo.cmd,
        [...pythonInfo.args, script, 'inbox'],
        { cwd: repo, timeout: 15_000, windowsHide: true })
      inboxSource = repo
      const lines = String(result.stdout || '').trim().split(/\r?\n/).filter(Boolean)
      const resolved = lines.length ? lines[lines.length - 1].trim() : ''
      if (resolved && resolved !== inboxPath) {
        setInbox(resolved)
        return true
      }
    } catch {
      state.lastSummary = '共享 inbox 解析失败，回退到主检出'
    }
    return false
  }

  function sessionsList() {
    try { return ctx.get('sessions')?.list?.() || [] } catch { return [] }
  }

  function sessionCwd(session) {
    return session?.header?.cwd || session?.cwd
  }

  async function discoverRepo() {
    const candidates = sessionsList().map(session => ({ path: sessionCwd(session), source: 'session', session }))
    candidates.push({ path: resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..'), source: 'plugin' },
      { path: process.cwd(), source: 'cwd' })
    for (const { path, source, session } of candidates) {
      if (!path) continue
      const main = await gitCommonRoot(path)
      if (await looksLikeSleuthRoot(main)) return { repo: main, source, session }
      if (main !== path && await looksLikeSleuthRoot(path)) return { repo: path, source, session }
    }
    return {}
  }

  let pythonProbeError = ''
  let pythonProbeAt = 0
  let pythonProbeMisses = 0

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
    // 授权前只用会话权限探测解释器与共享目录。
    const found = repoSession && policyFor(repoSession)
    if (found) return found
    for (const session of sessionsList()) {
      const cwd = sessionCwd(session)
      if (!cwd || ![repo, mainRoot].some(root => root && resolve(cwd) === resolve(root))) continue
      const policy = policyFor(session)
      if (policy) return policy
    }
    return policyFor(null) || workspace
  }

  async function probePython() {
    if (!repo) return null
    const shell = ctx.get('shell')
    const workdir = mainRoot || repo
    if (shell) {
      const policy = deploymentPolicy()
      for (const candidate of ['python3', 'python', 'py -3']) {
        try {
          const request = {
            command: candidate + ' -c "import sys, yaml; print(sys.version)"',
            workdir,
            stdoutMaxBytes: 4096,
            env: { PYTHONIOENCODING: 'utf-8' },
            sandboxPolicy: policy,
          }
          const spec = typeof shell.resolve === 'function' ? shell.resolve(request) : request
          let result
          if (typeof shell.run === 'function') result = await shell.run(spec)
          else if (typeof shell.execute === 'function') {
            const execution = await shell.execute(spec)
            result = typeof execution.result === 'function' ? await execution.result() : execution
          }
          const text = `${result?.stdout?.text || ''}${result?.stderr?.text || ''}`.trim()
          if (result && result.exitCode === 0 && /^3\./m.test(text)) {
            pythonProbeError = ''
            return infoOfConfigured(candidate)
          }
          pythonProbeError = `${candidate} 退出码 ${result?.exitCode}：${text.slice(0, 160) || '（无输出）'}`
        } catch (error) {
          pythonProbeError = `${candidate} 执行失败：${String(error?.message || error).slice(0, 160)}`
        }
      }
      return null
    }
    const host = await probePythonHost()
    if (host) pythonProbeError = ''
    return host
  }

  async function resolveRuntime() {
    let changed = false
    if (!repo && config.discover !== false) {
      const found = await discoverRepo()
      if (found.repo) {
        repo = found.repo
        repoSource = found.source
        repoSession = found.session || null
        state.repo = repo
        state.repoSource = repoSource
        changed = true
      }
    } else if (repo && !repoSource) {
      repoSource = 'config'
      state.repoSource = repoSource
    }
    if (repo && !mainRoot) mainRoot = await gitCommonRoot(repo)
    if (mainRoot && repo && mainRoot !== repo
        && inboxPath === join(repo, 'postmortems', 'inbox')) {
      // 配的是 worktree 时，回退值也要落到主检出的 inbox。
      setInbox(join(mainRoot, 'postmortems', 'inbox'))
      changed = true
    }
    if (!pythonInfo) {
      const configured = infoOfConfigured(config.python)
      // 探测失败后逐次退避（30 秒 → 5 分钟封顶），避免每个 30 秒 tick 都起子进程。
      // 还没找到检出时 probePython 直接返回 null：不算失败，也不计入退避。
      const wait = pythonProbeMisses ? Math.min(5 * 60_000, 30_000 * 2 ** (pythonProbeMisses - 1)) : 0
      if (configured) pythonInfo = configured
      else if (repo && Date.now() - pythonProbeAt >= wait) {
        pythonProbeAt = Date.now()
        pythonInfo = await probePython()
        pythonProbeMisses = pythonInfo ? 0 : pythonProbeMisses + 1
      }
      if (pythonInfo) {
        state.python = commandOf(pythonInfo)
        changed = true
      }
    }
    if (repo || mainRoot) {
      if (!inboxPath) setInbox(join(mainRoot || repo, 'postmortems', 'inbox'))
      if (repo && pythonInfo && inboxSource !== repo) {
        // 共享 inbox 只在换检出时解析一次；每轮为读一次路径起个 python 不值。
        if (await resolveInbox()) changed = true
      }
    }
    return changed
  }

  async function loadConfig() {
    if (!configPath) return false
    const old = weekly
    let doc
    try { doc = JSON.parse(await readFile(configPath, 'utf8')) } catch {}
    const grant = doc?.weekly
    weekly = doc?.enabled === true && grant?.id && grant.target?.exportDir && grant.provider && grant.model
      ? grant : null
    enabled = state.enabled = !!weekly
    if (old?.id !== weekly?.id) {
      controller?.abort()
      requested = runNow = false
      if (weekly && weekly.id !== state.weekly?.id) {
        state.paused = false
        state.failures = 0
      }
    }
    if (weekly && doc.requestId && doc.requestId !== state.requestId) {
      state.requestId = doc.requestId
      if (doc.resume) {
        state.paused = false
        state.failures = 0
      }
      runNow = doc.runNow === true
      requested = runNow || doc.resume === true
    }
    return old?.id !== weekly?.id || requested
  }

  async function loadState() {
    if (!statePath) return
    try {
      const doc = JSON.parse(await readFile(statePath, 'utf8'))
      if (!doc || typeof doc !== 'object') return
      state.lastRun = String(doc.lastRun || '')
      state.weekly = doc.weekly || null
      state.requestId = doc.requestId
      state.lastOk = doc.lastOk === true ? true : (doc.lastOk === false ? false : null)
      state.lastSummary = String(doc.lastSummary || '')
      state.lastFailure = doc.lastFailure && typeof doc.lastFailure === 'object'
        ? doc.lastFailure : null
      state.failures = Number(doc.failures) || 0
      state.paused = doc.paused === true
      state.needsRun = doc.needsRun === true
      state.nextRun = state.paused ? '' : String(doc.nextRun || '')
    } catch {
      // 首次运行没有状态文件。
    }
  }

  // 半写的 JSON 会被 loadState 读成「首次运行」，丢掉暂停与 lastRun：写临时文件再换名。
  let atomicSeq = 0
  async function writeJsonAtomic(file, value) {
    const tmp = `${file}.${process.pid}.${++atomicSeq}.tmp`
    await writeFile(tmp, JSON.stringify(value, null, 2) + '\n', 'utf8')
    await rename(tmp, file)
  }

  let unsaved = false
  async function saveState() {
    if (!statePath) return
    unsaved = true
    if (deploymentPolicy().mode === 'read-only') return
    // 停用或暂停时不留下次运行时间，否则面板会显示一个永远不会发生的计划。
    // 暂停分支覆盖 sweep 置 paused 后、scheduleNext 清空前退出宿主的竞态窗口。
    state.nextRun = state.enabled && !state.paused
      ? (state.nextRun || nextFrom(state.lastRun)) : ''
    try {
      await mkdir(dirname(statePath), { recursive: true })
      await writeJsonAtomic(statePath, state)
      unsaved = false
    } catch {
      // 状态写不了时下次轮询再试。
    }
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

  let sweeping = false

  async function sweep(options = {}) {
    if (!enabled) return { ok: false, skipped: true, reason: 'disabled' }
    // 面板的「立即运行一次」可以在暂停状态下强制执行一轮；它不改暂停状态。
    if (state.paused && !options.force) return { ok: false, skipped: true, reason: 'paused' }
    // 改间隔、周期触发、手动调用共用这一道在途保护：同一插件同时只跑一轮 sweep。
    if (sweeping) return { ok: false, skipped: true, reason: 'in-flight' }
    sweeping = true
    let timeout
    // 暂停中的「立即运行一次」只跑这一轮，成功也不能抹掉暂停时的连续失败计数；
    // 清零留给恢复调度/resume。
    const keepPausedCount = state.paused && options.force
    try {
      await resolveRuntime()
      state.lastRun = new Date().toISOString()
      if (!repo || !pythonInfo) {
        const status = repo ? 'no-python' : 'no-repo'
        state.lastOk = false
        state.lastSummary = !repo ? '未找到 ascend-sleuth 检出'
          : '未找到 Python 3' + (pythonProbeError ? '：' + pythonProbeError : '')
        state.lastFailure = { draft: '', status, reason: state.lastSummary, merge: '', at: state.lastRun }
        state.needsRun = true
        await saveState()
        return { ok: false, skipped: true, reason: status }
      }
      const grant = weekly
      let runRoot = mainRoot || repo
      state.weekly = { id: grant.id, at: state.lastRun, summary: '正在整理' }
      try {
        // 只使用同一克隆中由会话或插件指定的工作树，不能直接执行配置文件里的路径。
        if (grant.target.root && resolve(grant.target.root) !== resolve(runRoot)) {
          const known = [repo, ...sessionsList().filter(s => !grant.sessionId || s.id === grant.sessionId).map(sessionCwd)]
          const cwd = known.find(dir => dir && resolve(dir) === resolve(grant.target.root))
          if (!cwd || resolve(await gitCommonRoot(cwd)) !== resolve(runRoot)) {
            throw new Error('找不到授权时的知识库工作树，请在原工作树重新打开会话')
          }
          runRoot = resolve(cwd)
        }
        controller = new AbortController()
        timeout = setTimeout(() => controller.abort(), timeoutMs)
        const access = weeklyAccess(ctx, runRoot, inboxPath, grant, commandOf(pythonInfo),
          controller.signal, command => runShell(command, runRoot), deploymentPolicy)
        const outcome = await weeklyRun(ctx, runRoot, inboxPath, grant, access, controller.signal)
        state.lastOk = true
        state.lastSummary = outcome.summary
        state.lastFailure = null
        if (!keepPausedCount) state.failures = 0
      } catch (error) {
        state.lastOk = false
        state.lastSummary = controller?.signal.aborted
          ? '已停止或运行超时' : String(error?.message || error).slice(0, 300)
        state.lastFailure = { status: 'weekly', reason: state.lastSummary, at: state.lastRun }
        state.failures += 1
      }
      Object.assign(state.weekly, { ok: state.lastOk, summary: state.lastSummary })
      state.needsRun = false
      if (state.failures >= MAX_FAILURES) state.paused = true
      // 周期运行后 nextRun 跟着走，面板不会停在首次计划时间。
      state.nextRun = nextFrom(state.lastRun)
      await saveState()
      return { ok: state.lastOk, summary: state.lastSummary, failures: state.failures }
    } finally {
      clearTimeout(timeout)
      controller = null
      sweeping = false
    }
  }

  // 恢复：清掉暂停与失败计数，重新安排执行并写回状态文件。
  async function resume() {
    state.paused = false
    state.failures = 0
    state.needsRun = false
    await resolveRuntime()
    scheduleNext()
    await saveState()
    return { paused: false, failures: 0, nextRun: state.nextRun }
  }

  function dueAt() {
    if (!weekly) return NaN
    if (weekly.id !== state.weekly?.id || typeof state.weekly.ok !== 'boolean') return NaN
    // 旧版按完成时间排期。首次升级沿用较晚的时间，下一轮按开始时间计算。
    return Math.max(Date.parse(state.weekly.at) + intervalMinutes * 60_000, Date.parse(state.nextRun) || 0)
  }

  let timer = null
  let disposed = false

  // 同时只保留一次唤醒。旧回调结束时若已改期或卸载，不再续排。
  function scheduleNext(due = dueAt()) {
    clearTimeout(timer)
    timer = null
    if (disposed || !enabled || state.paused) {
      state.nextRun = ''
      return
    }
    const next = Math.max(Date.now(), due || 0)
    state.nextRun = new Date(next).toISOString()
    const current = timer = setTimeout(async () => {
      await sweep()
      if (timer !== current || disposed) return
      const weeklyDue = weekly && dueAt()
      scheduleNext(weeklyDue > Date.now() ? weeklyDue : Date.now() + intervalMinutes * 60_000)
      await saveState()
    }, next - Date.now())
  }

  // 启动与每 30 秒的配置检查共用同一套请求消费、补跑和排期规则。
  async function configTick(startup = false) {
    const runtime = await resolveRuntime()
    if (startup) await loadState()
    const changed = await loadConfig()
    if (disposed) return
    if (!enabled) {
      if (changed) { scheduleNext(); await saveState() }
      return
    }
    if (startup && config.resume === true) {
      state.paused = false
      state.failures = 0
      state.needsRun = true
    }
    const due = dueAt()
    const catchUp = startup && !state.paused && (state.needsRun
      || (config.checkOnStart !== false && !(due > Date.now())))
    if (requested || catchUp || (runtime && state.needsRun)) {
      // 等待期间另一次检查可能收到新请求，当前轮结束不能抹掉它。
      const force = runNow
      requested = runNow = false
      const result = await sweep({ force })
      if (result.reason === 'in-flight') {
        requested = true
        runNow ||= force
        return
      }
    } else if (!startup && !changed && !runtime) {
      if (unsaved) await saveState()
      return
    }
    scheduleNext()
    await saveState()
  }

  const configTimer = setInterval(configTick, 30_000)
  ctx.effect(() => () => {
    disposed = true
    controller?.abort()
    clearInterval(configTimer)
    clearTimeout(timer)
    timer = null
  }, 'dsh-sleuth-autoclose: sweep timer')
  queueMicrotask(() => { if (!disposed) return configTick(true) })

  return { sweep, state, loadState, loadConfig, saveState, resume, scheduleNext, configTick,
           isRunning: () => timer !== null }
}
