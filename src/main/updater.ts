import { app } from 'electron'
import { execFile, spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { accessSync, constants, createWriteStream, existsSync } from 'node:fs'
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { basename, dirname, join } from 'node:path'
import { Readable, Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { promisify } from 'node:util'
import { REPO, UPDATE_PUBLIC_KEY } from '../shared/project'
import { decide, type Platform } from './updateCore'

const run = promisify(execFile)
const FIRST_CHECK_MS = 90_000
/** Test only: a local folder served over http://127.0.0.1 that stands in for the GitHub release. Its updates still have to pass
 *  every check (signature, checksum, same signer). With it set, FRIDAY checks after 5 s and installs as soon as one is ready. */
const TEST_FEED = /^http:\/\/127\.0\.0\.1:\d+\/$/.test(process.env.FRIDAY_UPDATE_FEED ?? '') ? process.env.FRIDAY_UPDATE_FEED! : null
const EVERY_MS = 6 * 60 * 60_000
const WIN = process.platform === 'win32'
const PLATFORM: Platform = WIN ? 'win' : 'mac'
/** What a release zip unpacks to: the .app bundle on a Mac, the app folder on Windows. */
const UNPACKED = WIN ? 'FRIDAY' : 'FRIDAY.app'
const MANIFEST = `latest-${PLATFORM}.json`

export type UpdateState =
  | { phase: 'idle'; detail: string }
  | { phase: 'checking' }
  | { phase: 'downloading'; version: string }
  | { phase: 'ready'; version: string; notes: string }
  | { phase: 'error'; detail: string }
  | { phase: 'off'; detail: string }

/** Checks GitHub Releases, verifies, downloads and stages an update; installs it only when the owner chooses to restart.
 *  Every step that could let in someone else's code refuses instead: unsigned or badly signed manifest, older or same version,
 *  wrong checksum, wrong code-signing certificate, wrong bundle id. */
export class Updater {
  state: UpdateState = { phase: 'idle', detail: 'Not checked yet' }
  private timer: NodeJS.Timeout | null = null
  private busy = false
  private readonly dir = join(app.getPath('userData'), 'updates')

  constructor(
    private readonly enabled: () => boolean,
    private readonly onChange: (s: UpdateState) => void
  ) {}

  /** The running .app bundle (Mac) or app folder (Windows), or null when running from a dev checkout. */
  static bundlePath(): string | null {
    if (!app.isPackaged) return null
    if (WIN) return basename(app.getPath('exe')).toLowerCase() === 'friday.exe' ? dirname(app.getPath('exe')) : null
    const b = dirname(dirname(dirname(app.getPath('exe'))))
    return b.endsWith('.app') ? b : null
  }

  start(): void {
    const bundle = Updater.bundlePath()
    if (!bundle) return this.set({ phase: 'off', detail: 'Updates work only in the packaged app' })
    if (WIN && !writable(dirname(bundle))) return this.set({ phase: 'off', detail: 'FRIDAY can only update itself from a folder you can write to (not Program Files)' })
    void rm(this.dir, { recursive: true, force: true }).catch(() => {}) // leftovers of an update that was already installed
    this.timer = setTimeout(() => void this.check(false), TEST_FEED ? 5000 : FIRST_CHECK_MS)
  }

  stop(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
  }

  private set(s: UpdateState): void {
    this.state = s
    this.onChange(s)
  }

  private schedule(): void {
    this.stop()
    this.timer = setTimeout(() => void this.check(false), EVERY_MS)
  }

  /** `manual`: the owner pressed "Check for updates", so check even if automatic updates are off. */
  async check(manual: boolean): Promise<void> {
    if (this.busy || this.state.phase === 'ready') return
    const bundle = Updater.bundlePath()
    if (!bundle) return this.set({ phase: 'off', detail: 'Updates work only in the packaged app' })
    if (!manual && !this.enabled()) {
      this.set({ phase: 'off', detail: 'Automatic updates are off' })
      return this.schedule()
    }
    this.busy = true
    this.set({ phase: 'checking' })
    try {
      const assets = TEST_FEED
        ? new Map<string, string>([MANIFEST, `${MANIFEST}.sig`].map((n) => [n, TEST_FEED + n]))
        : new Map<string, string>(((await getJson(`https://api.github.com/repos/${REPO}/releases/latest`)).assets as Array<{ name: string; browser_download_url: string }>).map((a) => [a.name, a.browser_download_url]))
      const mUrl = assets.get(MANIFEST)
      const sUrl = assets.get(`${MANIFEST}.sig`)
      if (!mUrl || !sUrl) throw new Error('the latest release has no signed update description')
      const manifestBytes = await getBytes(mUrl)
      const sig = (await getBytes(sUrl)).toString('utf8')
      const d = decide(manifestBytes, sig, UPDATE_PUBLIC_KEY, app.getVersion(), process.arch, PLATFORM)
      if (!d.update) {
        this.set({ phase: 'idle', detail: d.reason })
        return
      }
      const zipUrl = TEST_FEED ? TEST_FEED + d.file.name : assets.get(d.file.name)
      if (!zipUrl) throw new Error(`release is missing ${d.file.name}`)
      this.set({ phase: 'downloading', version: d.manifest.version })
      await rm(this.dir, { recursive: true, force: true })
      await mkdir(this.dir, { recursive: true })
      const zip = join(this.dir, d.file.name)
      const sha = await download(zipUrl, zip, d.file.size)
      if (sha !== d.file.sha256) throw new Error('the download does not match its signed checksum')
      const staging = stagingDir(bundle, this.dir)
      await rm(staging, { recursive: true, force: true })
      await mkdir(staging, { recursive: true })
      if (WIN) await run('tar.exe', ['-xf', zip, '-C', staging]) // Windows 10 and later ship bsdtar, which reads zips
      else await run('/usr/bin/ditto', ['-x', '-k', zip, staging])
      await rm(zip, { force: true })
      const next = join(staging, UNPACKED)
      if (WIN) await sameWindowsApp(next, d.manifest.version)
      else await sameSigner(bundle, next)
      await writeFile(join(this.dir, 'staged.json'), JSON.stringify({ version: d.manifest.version }))
      this.set({ phase: 'ready', version: d.manifest.version, notes: d.manifest.notes })
      if (TEST_FEED) this.installAndRestart()
    } catch (e) {
      await rm(this.dir, { recursive: true, force: true }).catch(() => {})
      const b = Updater.bundlePath()
      if (WIN && b) await rm(stagingDir(b, this.dir), { recursive: true, force: true }).catch(() => {})
      this.set({ phase: 'error', detail: (e as Error).message })
    } finally {
      this.busy = false
      if ((this.state as UpdateState).phase !== 'ready') this.schedule()
    }
  }

  /** Swap in the staged version after FRIDAY quits, keeping the current one as the rollback copy, then reopen. */
  installAndRestart(): boolean {
    const bundle = Updater.bundlePath()
    if (this.state.phase !== 'ready' || !bundle) return false
    const next = join(stagingDir(bundle, this.dir), UNPACKED)
    if (!existsSync(next)) return false
    swapAfterExit(bundle, next, previousPath())
    app.quit()
    return true
  }

  /** Version kept from before the last update, if any. */
  static async previousVersion(): Promise<string | null> {
    try {
      if (WIN) return (JSON.parse(await readFile(join(previousPath(), 'resources', 'app', 'package.json'), 'utf8')) as { version?: string }).version ?? null
      const plist = await readFile(join(previousPath(), 'Contents', 'Info.plist'), 'utf8')
      return /<key>CFBundleShortVersionString<\/key>\s*<string>([^<]+)<\/string>/.exec(plist)?.[1] ?? null
    } catch {
      return null
    }
  }

  /** Put the previous version back (the current one becomes the rollback copy). */
  static rollback(): boolean {
    const bundle = Updater.bundlePath()
    const prev = previousPath()
    if (!bundle || !existsSync(prev)) return false
    const tmp = `${prev}.swap`
    swapAfterExit(bundle, prev, tmp, prev)
    app.quit()
    return true
  }
}

/** The copy kept from before the last update. On Windows it sits next to the app folder: folders cannot be moved across drives. */
function previousPath(): string {
  const bundle = Updater.bundlePath()
  if (WIN && bundle) return join(dirname(bundle), 'FRIDAY.previous')
  return join(app.getPath('userData'), 'previous', 'FRIDAY.app')
}

/** Where a downloaded update is unpacked before it is swapped in (on Windows, beside the app folder, on the same drive). */
function stagingDir(bundle: string, updatesDir: string): string {
  return WIN ? join(dirname(bundle), 'FRIDAY.update') : join(updatesDir, 'staged')
}

function writable(dir: string): boolean {
  try {
    accessSync(dir, constants.W_OK)
    return true
  } catch {
    return false
  }
}

/** A detached shell waits for this process to exit, moves `current` to `keep`, moves `incoming` into place, and reopens it.
 *  If the move fails, the original is put back. `finalKeep` lets a rollback end with the copies swapped. */
function swapAfterExit(current: string, incoming: string, keep: string, finalKeep?: string): void {
  if (WIN) return swapAfterExitWindows(current, incoming, keep, finalKeep)
  const script = `
set -u
PID="$1"; CUR="$2"; NEW="$3"; KEEP="$4"; FINAL="$5"; DATADIR="$6"
relaunch() { if [ -n "$DATADIR" ]; then open --env "JARVIS_DATA_DIR=$DATADIR" "$CUR"; else open "$CUR"; fi; }
while kill -0 "$PID" 2>/dev/null; do sleep 0.2; done
mkdir -p "$(dirname "$KEEP")"
rm -rf "$KEEP"
if ! mv "$CUR" "$KEEP"; then relaunch; exit 1; fi
if mv "$NEW" "$CUR"; then
  if [ -n "$FINAL" ]; then rm -rf "$FINAL"; mv "$KEEP" "$FINAL"; fi
  relaunch
else
  mv "$KEEP" "$CUR"; relaunch; exit 1
fi`
  // A custom data folder (used for clean test runs) is carried over to the relaunched copy.
  const args = [String(process.pid), current, incoming, keep, finalKeep ?? '', process.env.JARVIS_DATA_DIR ?? '']
  const child = spawn('/bin/sh', ['-c', script, 'friday-update', ...args], { detached: true, stdio: 'ignore' })
  child.unref()
}

/** Windows version of the swap: PowerShell waits for FRIDAY to exit, then moves folders (retrying while files are still in use).
 *  Paths travel as environment variables, never pasted into the script. */
function swapAfterExitWindows(current: string, incoming: string, keep: string, finalKeep?: string): void {
  const script = `
$ErrorActionPreference = 'Stop'
while (Get-Process -Id ([int]$env:F_PID) -ErrorAction SilentlyContinue) { Start-Sleep -Milliseconds 200 }
function Move-Retry($from, $to) {
  for ($i = 0; $i -lt 40; $i++) { try { Move-Item -LiteralPath $from -Destination $to -Force; return $true } catch { Start-Sleep -Milliseconds 500 } }
  return $false
}
function Relaunch { if ($env:F_DATADIR) { $env:JARVIS_DATA_DIR = $env:F_DATADIR }; Start-Process -FilePath (Join-Path $env:F_CUR 'FRIDAY.exe') }
if (Test-Path -LiteralPath $env:F_KEEP) { Remove-Item -LiteralPath $env:F_KEEP -Recurse -Force }
if (-not (Move-Retry $env:F_CUR $env:F_KEEP)) { Relaunch; exit 1 }
if (Move-Retry $env:F_NEW $env:F_CUR) {
  if ($env:F_FINAL) {
    if (Test-Path -LiteralPath $env:F_FINAL) { Remove-Item -LiteralPath $env:F_FINAL -Recurse -Force }
    Move-Item -LiteralPath $env:F_KEEP -Destination $env:F_FINAL
  }
  Relaunch
} else { Move-Retry $env:F_KEEP $env:F_CUR | Out-Null; Relaunch; exit 1 }
`
  const env = {
    ...process.env,
    F_PID: String(process.pid),
    F_CUR: current,
    F_NEW: incoming,
    F_KEEP: keep,
    F_FINAL: finalKeep ?? '',
    F_DATADIR: process.env.JARVIS_DATA_DIR ?? ''
  }
  const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-Command', script], {
    detached: true,
    stdio: 'ignore',
    windowsHide: true,
    cwd: dirname(current), // not inside the folder being moved
    env
  })
  child.unref()
}

/** Windows has no free code signing, so the Ed25519-signed checksum is the proof. On top of it, the unpacked copy must be a whole
 *  FRIDAY of exactly the version the signed description names. */
async function sameWindowsApp(next: string, version: string): Promise<void> {
  if (!existsSync(join(next, 'FRIDAY.exe'))) throw new Error('the update has no FRIDAY.exe inside')
  let pkg: { name?: string; version?: string }
  try {
    pkg = JSON.parse(await readFile(join(next, 'resources', 'app', 'package.json'), 'utf8')) as typeof pkg
  } catch {
    throw new Error('the update is incomplete')
  }
  if (pkg.name !== app.getName() && pkg.name !== (JSON.parse(await readFile(join(app.getAppPath(), 'package.json'), 'utf8')) as { name?: string }).name)
    throw new Error('the update is not FRIDAY')
  if (pkg.version !== version) throw new Error('the update is not the version it claims to be')
}

/** Refuse the new copy unless it is intact and signed by the same certificate, with the same bundle id, as the running one.
 *  The same certificate also keeps the owner's macOS permissions working after the update. */
async function sameSigner(current: string, next: string): Promise<void> {
  if (!existsSync(next)) throw new Error('the update has no FRIDAY.app inside')
  try {
    await run('/usr/bin/codesign', ['--verify', '--deep', '--strict', next])
  } catch {
    throw new Error('the update is damaged or its code signature is broken')
  }
  const info = async (p: string): Promise<{ id: string; auth: string }> => {
    const { stderr } = await run('/usr/bin/codesign', ['-dvv', p])
    return { id: /^Identifier=(.+)$/m.exec(stderr)?.[1] ?? '', auth: /^Authority=(.+)$/m.exec(stderr)?.[1] ?? '' }
  }
  const [a, b] = await Promise.all([info(current), info(next)])
  if (!a.auth) throw new Error('this copy of FRIDAY is not signed, so it cannot check updates safely')
  if (a.id !== b.id || a.auth !== b.auth) throw new Error('the update is signed by someone else')
}

const HEADERS = { 'User-Agent': 'FRIDAY-updater', Accept: 'application/vnd.github+json' }

async function getJson(url: string): Promise<Record<string, unknown>> {
  const r = await fetch(url, { headers: HEADERS, signal: AbortSignal.timeout(20_000) })
  if (!r.ok) throw new Error(r.status === 404 ? 'no releases published yet' : `GitHub answered ${r.status}`)
  return (await r.json()) as Record<string, unknown>
}

function checkUrl(url: string): void {
  if (TEST_FEED && url.startsWith(TEST_FEED)) return
  if (!url.startsWith(`https://github.com/${REPO}/releases/download/`)) throw new Error('refused a download from outside the FRIDAY releases')
}

async function getBytes(url: string): Promise<Buffer> {
  checkUrl(url)
  const r = await fetch(url, { headers: { 'User-Agent': HEADERS['User-Agent'] }, signal: AbortSignal.timeout(30_000) })
  if (!r.ok) throw new Error(`download failed (${r.status})`)
  const b = Buffer.from(await r.arrayBuffer())
  if (b.length > 1_000_000) throw new Error('update description is too large')
  return b
}

/** Streams to disk while hashing; refuses anything larger than the signed size. Returns the SHA-256 in hex. */
async function download(url: string, to: string, size: number): Promise<string> {
  checkUrl(url)
  const r = await fetch(url, { headers: { 'User-Agent': HEADERS['User-Agent'] }, signal: AbortSignal.timeout(30 * 60_000) })
  if (!r.ok || !r.body) throw new Error(`download failed (${r.status})`)
  const hash = createHash('sha256')
  let seen = 0
  const meter = new Transform({
    transform(chunk: Buffer, _enc, cb) {
      seen += chunk.length
      if (seen > size) return cb(new Error('the download is larger than its signed size'))
      hash.update(chunk)
      cb(null, chunk)
    }
  })
  await pipeline(Readable.fromWeb(r.body as never), meter, createWriteStream(to))
  if (seen !== size) throw new Error('the download is incomplete')
  return hash.digest('hex')
}
