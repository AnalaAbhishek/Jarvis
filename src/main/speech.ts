import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

/**
 * Stopgap text-to-speech using macOS `say` until the neural voice (Phase 4).
 * Text goes in via stdin, never the command line, so it can't be parsed as flags.
 */
export class Speech {
  private proc: ChildProcess | null = null

  constructor(
    private voice: string,
    private readonly onEnd: () => void
  ) {}

  setVoice(v: string): void {
    this.voice = v
  }

  /** Synthesises speech to a WAV so the renderer can play it through Web Audio and read the real output level. */
  async render(text: string): Promise<Buffer> {
    const dir = await mkdtemp(join(tmpdir(), 'jarvis-tts-'))
    const file = join(dir, 'speech.wav')
    try {
      await new Promise<void>((resolve, reject) => {
        // Windows: the built-in voice (System.Speech) writes the WAV; the text still arrives on stdin, never as an argument.
        const p =
          process.platform === 'win32'
            ? spawn(
                'powershell.exe',
                ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command',
                  "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile($env:J_OUT); $s.Speak([Console]::In.ReadToEnd()); $s.Dispose()"],
                { stdio: ['pipe', 'ignore', 'ignore'], windowsHide: true, env: { ...process.env, J_OUT: file } }
              )
            : spawn('say', ['-v', this.voice, '-o', file, '--file-format=WAVE', '--data-format=LEI16@22050', '-f', '-'], { stdio: ['pipe', 'ignore', 'ignore'] })
        p.on('error', reject)
        p.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`say exited ${code}`))))
        p.stdin?.on('error', () => {})
        p.stdin?.end(text)
      })
      return await readFile(file)
    } finally {
      void rm(dir, { recursive: true, force: true })
    }
  }

  speak(text: string): void {
    this.stop()
    const proc =
      process.platform === 'win32'
        ? spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command',
            'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Speak([Console]::In.ReadToEnd())'],
            { stdio: ['pipe', 'ignore', 'ignore'], windowsHide: true })
        : spawn('say', ['-v', this.voice, '-f', '-'], { stdio: ['pipe', 'ignore', 'ignore'] })
    this.proc = proc
    proc.on('error', () => {
      if (this.proc === proc) this.proc = null
      this.onEnd()
    })
    proc.on('exit', () => {
      if (this.proc !== proc) return // superseded by a newer utterance
      this.proc = null
      this.onEnd()
    })
    proc.stdin?.on('error', () => {})
    proc.stdin?.end(text)
  }

  stop(): void {
    const p = this.proc
    this.proc = null
    p?.kill('SIGTERM')
  }
}
