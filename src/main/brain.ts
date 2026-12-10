import { spawn, type ChildProcess } from 'node:child_process'
import { createHash } from 'node:crypto'
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { app } from 'electron'
import type { BrainStatus } from '../shared/types'

const PORT = 8765
const BASE = `http://127.0.0.1:${PORT}`
/** Same folder the brain uses (brain/src/jarvis_brain/paths.py); JARVIS_DATA_DIR moves both, e.g. for a clean test run. */
const WIN = process.platform === 'win32'
const DATA =
  process.env.JARVIS_DATA_DIR ||
  (WIN ? join(process.env.APPDATA || join(homedir(), 'AppData', 'Roaming'), 'JARVIS') : join(homedir(), 'Library', 'Application Support', 'JARVIS'))
const RUNTIME = join(DATA, 'runtime')
const PY_VERSION = '3.12'
const tokenFile = (): string => join(DATA, 'brain.token')

export type { BrainStatus } from '../shared/types'

/** Per-run secret the brain publishes (mode 0600). The HUD needs it to open the WebSocket. */
export function readToken(): string | null {
  try {
    return readFileSync(tokenFile(), 'utf8').trim() || null
  } catch {
    return null
  }
}

async function reachable(): Promise<boolean> {
  try {
    const r = await fetch(`${BASE}/health`, { signal: AbortSignal.timeout(800) })
    return r.ok
  } catch {
    return false
  }
}

/** Where the app's own files are: inside the .app when installed, the project folder in development. */
export function appRoot(): string {
  return app.getAppPath()
}

function uvPath(root: string): string | null {
  const arch = process.arch === 'arm64' ? 'arm64' : 'x64'
  const exe = WIN ? 'uv.exe' : 'uv'
  const vendored = join(root, 'vendor', 'uv', '0.13.13', WIN ? `win-${arch}` : arch, exe)
  const candidates = [join(root, 'bin', exe), vendored, ...(WIN ? [] : ['/opt/homebrew/bin/uv', '/usr/local/bin/uv'])]
  return candidates.find(existsSync) ?? null
}

/** Changes whenever the brain's dependencies change: then the Python environment is rebuilt once. */
function envStamp(brainDir: string, uv: string): string {
  const h = createHash('sha256')
  for (const f of ['uv.lock', 'pyproject.toml']) h.update(readFileSync(join(brainDir, f)))
  h.update(uv)
  h.update(PY_VERSION)
  return h.digest('hex')
}

/**
 * Starts the Python brain if one is not already running, and can kill it.
 * First launch (and after an update that changes the brain's dependencies) builds a private Python environment in
 * the data folder's runtime/ (~/Library/Application Support/JARVIS on a Mac, %APPDATA%\\JARVIS on Windows) with the bundled uv. That needs the internet once (about 60 MB).
 */
export class BrainSupervisor {
  private child: ChildProcess | null = null
  private starting: Promise<void> | null = null
  private stopping = false
  private restarts: number[] = []

  constructor(private readonly onStatus: (s: BrainStatus) => void = () => {}) {}

  ensure(): Promise<void> {
    this.starting ??= this.start().finally(() => (this.starting = null))
    return this.starting
  }

  private async start(): Promise<void> {
    if (await reachable()) {
      this.onStatus({ phase: 'running' })
      return
    }
    const root = appRoot()
    const brainDir = join(root, 'brain')
    const uv = uvPath(root)
    if (!uv || !existsSync(join(brainDir, 'uv.lock'))) {
      this.onStatus({ phase: 'failed', detail: 'The app is incomplete (its brain files are missing). Download FRIDAY again.' })
      return
    }
    const venv = join(RUNTIME, 'venv')
    const python = WIN ? join(venv, 'Scripts', 'python.exe') : join(venv, 'bin', 'python')
    try {
      mkdirSync(RUNTIME, { recursive: true, mode: 0o700 })
      const stamp = envStamp(brainDir, uv)
      const stampFile = join(RUNTIME, 'env.stamp')
      const current = existsSync(stampFile) ? readFileSync(stampFile, 'utf8').trim() : ''
      if (current !== stamp || !existsSync(python)) {
        this.onStatus({ phase: 'setup', detail: 'Setting up FRIDAY (first launch only, needs the internet)…' })
        await this.sync(uv, brainDir, venv)
        writeFileSync(stampFile, stamp)
      }
    } catch (e) {
      this.onStatus({ phase: 'failed', detail: `Setup failed: ${(e as Error).message}. Check the internet connection and reopen FRIDAY.` })
      return
    }
    this.onStatus({ phase: 'starting' })
    this.spawnBrain(python, brainDir)
  }

  private sync(uv: string, brainDir: string, venv: string): Promise<void> {
    const log = join(RUNTIME, 'setup.log')
    appendFileSync(log, `\n--- ${new Date().toISOString()} setup\n`)
    return new Promise((resolve, reject) => {
      const p = spawn(uv, ['sync', '--frozen', '--no-dev', '--no-install-project', '--managed-python', '--python', PY_VERSION], {
        cwd: brainDir,
        env: {
          ...process.env,
          UV_PROJECT_ENVIRONMENT: venv,
          UV_PYTHON_INSTALL_DIR: join(RUNTIME, 'python'),
          UV_CACHE_DIR: join(RUNTIME, 'cache'),
          UV_NO_CONFIG: '1'
        },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true
      })
      const out = (d: Buffer): void => appendFileSync(log, d)
      p.stdout?.on('data', out)
      p.stderr?.on('data', out)
      p.on('error', reject)
      p.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`uv exited with ${code} (details in ${log})`))))
    })
  }

  private spawnBrain(python: string, brainDir: string): void {
    this.stopping = false
    const child = spawn(python, ['-m', 'jarvis_brain'], {
      cwd: brainDir,
      env: { ...process.env, PYTHONPATH: join(brainDir, 'src'), PYTHONDONTWRITEBYTECODE: '1', PYTHONUTF8: '1', JARVIS_DEMO_TOOLS: '0' },
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true
    })
    this.child = child
    let announced = false
    child.stdout?.on('data', (d) => console.log('[brain]', String(d).trim()))
    child.stderr?.on('data', (d) => console.error('[brain]', String(d).trim()))
    const poll = setInterval(async () => {
      if (announced || this.child !== child) return clearInterval(poll)
      if (await reachable()) {
        announced = true
        clearInterval(poll)
        this.onStatus({ phase: 'running' })
      }
    }, 500)
    child.on('exit', (code) => {
      clearInterval(poll)
      console.log('[brain] exited', code)
      if (this.child !== child) return
      this.child = null
      if (this.stopping) return
      // Crashed: try again a few times, then say so instead of looping forever.
      const now = Date.now()
      this.restarts = this.restarts.filter((t) => now - t < 10 * 60_000)
      if (this.restarts.length < 3) {
        this.restarts.push(now)
        setTimeout(() => void this.ensure(), 3000)
      } else {
        this.onStatus({ phase: 'failed', detail: 'The brain keeps stopping. Quit and reopen FRIDAY; if it happens again, report it.' })
      }
    })
  }

  /** Emergency stop: tell the brain to trigger its kill switch, then terminate the process we started. */
  async kill(): Promise<void> {
    const token = readToken()
    if (token) {
      try {
        await fetch(`${BASE}/kill`, { method: 'POST', headers: { 'x-token': token }, signal: AbortSignal.timeout(1500) })
      } catch {
        /* brain unreachable: fall through to terminating it */
      }
    }
    const c = this.child
    this.stopping = true
    if (c) setTimeout(() => c.kill('SIGTERM'), 1200)
  }

  stop(): void {
    this.stopping = true
    this.child?.kill('SIGTERM')
    this.child = null
  }
}
