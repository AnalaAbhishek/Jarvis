import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { app } from 'electron'

export type VoiceEvent = Record<string, unknown> & { type: string }

/** Runs the on-device speech recognizer helper (bin/jarvis-listen) and forwards its JSON events. */
export class Listener {
  private proc: ChildProcessWithoutNullStreams | null = null

  constructor(private readonly onEvent: (e: VoiceEvent) => void) {}

  private ensure(): boolean {
    if (this.proc) return true
    const win = process.platform === 'win32'
    // Windows: a PowerShell script around Windows' own offline recognizer (bin/ when packaged, native/win/ in development).
    const bin = win
      ? [join(app.getAppPath(), 'bin', 'jarvis-listen.ps1'), join(app.getAppPath(), 'native', 'win', 'jarvis-listen.ps1')].find(existsSync) ?? ''
      : join(app.getAppPath(), 'bin', 'jarvis-listen')
    if (!bin || !existsSync(bin)) {
      this.onEvent({ type: 'error', message: 'speech helper not built (npm run build:native)' })
      return false
    }
    const proc = win
      ? spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', bin], { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true })
      : spawn(bin, [], { stdio: ['pipe', 'pipe', 'pipe'] })
    this.proc = proc
    createInterface({ input: proc.stdout }).on('line', (line) => {
      try {
        this.onEvent(JSON.parse(line) as VoiceEvent)
      } catch {
        /* ignore non-JSON */
      }
    })
    proc.stderr.on('data', (d) => console.error('[listen]', String(d).trim()))
    proc.on('exit', () => {
      this.proc = null
      this.onEvent({ type: 'exit' })
    })
    proc.on('error', (e) => {
      this.proc = null
      this.onEvent({ type: 'error', message: e.message })
    })
    proc.stdin.on('error', () => {})
    return true
  }

  command(cmd: 'start' | 'spot' | 'stop' | 'status'): void {
    if (cmd === 'stop' && !this.proc) return
    if (this.ensure()) this.proc?.stdin.write(cmd + '\n')
  }

  stop(): void {
    this.proc?.stdin.write('quit\n')
    this.proc?.kill('SIGTERM')
    this.proc = null
  }
}
