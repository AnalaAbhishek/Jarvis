// Builds the Swift helpers as universal binaries (Apple Silicon + Intel) that run on macOS 14 or newer.
import { execFileSync } from 'node:child_process'
import { mkdirSync, rmSync } from 'node:fs'

const MIN_MACOS = '14.0'
const PLIST = ['-Xlinker', '-sectcreate', '-Xlinker', '__TEXT', '-Xlinker', '__info_plist', '-Xlinker', 'native/jarvis-listen.plist']
const HELPERS = [
  ['jarvis-auth', []],
  ['jarvis-listen', PLIST],
  ['jarvis-transcribe', PLIST],
  ['jarvis-ax', []]
]

mkdirSync('bin', { recursive: true })
for (const [name, extra] of HELPERS) {
  const parts = []
  for (const arch of ['arm64', 'x86_64']) {
    const out = `bin/.${name}-${arch}`
    execFileSync('xcrun', ['swiftc', '-O', '-target', `${arch}-apple-macos${MIN_MACOS}`, `native/${name}.swift`, '-o', out, ...extra], { stdio: 'inherit' })
    parts.push(out)
  }
  execFileSync('lipo', ['-create', ...parts, '-output', `bin/${name}`])
  for (const p of parts) rmSync(p)
  console.log(`[native] bin/${name} (arm64 + x86_64, macOS ${MIN_MACOS}+)`)
}
