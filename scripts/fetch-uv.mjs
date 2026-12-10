// Downloads the pinned uv release (the tool that builds FRIDAY's Python environment on first launch) and checks it against
// the checksum written here. A download that does not match is refused.
// Output: vendor/uv/<version>/<arch>/uv (Mac) or vendor/uv/<version>/win-<arch>/uv.exe (Windows).
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const UV_VERSION = '0.13.13'
// Checksums published with the uv release (GitHub release asset digests).
const BUILDS = {
  'darwin-arm64': ['uv-aarch64-apple-darwin.tar.gz', '9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5'],
  'darwin-x64': ['uv-x86_64-apple-darwin.tar.gz', '3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5'],
  'win32-x64': ['uv-x86_64-pc-windows-msvc.zip', 'b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a'],
  'win32-arm64': ['uv-aarch64-pc-windows-msvc.zip', 'c01879cbb34ff21add63abe9a3ff44ce164eebf630b559b9a0fc3776604a86b9']
}

export async function fetchUv(arch, platform = 'darwin') {
  const [name, want] = BUILDS[`${platform}-${arch}`] ?? []
  if (!name) throw new Error(`no uv build for ${platform} ${arch}`)
  const win = platform === 'win32'
  const dir = join('vendor', 'uv', UV_VERSION, win ? `win-${arch}` : arch)
  const bin = join(dir, win ? 'uv.exe' : 'uv')
  if (existsSync(bin)) return bin
  const url = `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${name}`
  const res = await fetch(url)
  if (!res.ok) throw new Error(`download failed: ${res.status} ${url}`)
  const buf = Buffer.from(await res.arrayBuffer())
  const got = createHash('sha256').update(buf).digest('hex')
  if (got !== want) throw new Error(`checksum mismatch for ${name}: refusing to use it`)
  mkdirSync(dir, { recursive: true })
  const archive = join(dir, name)
  writeFileSync(archive, buf)
  if (win) execFileSync(process.platform === 'win32' ? 'tar.exe' : 'unzip', process.platform === 'win32' ? ['-xf', archive, '-C', dir, 'uv.exe'] : ['-o', '-q', archive, 'uv.exe', '-d', dir])
  else execFileSync('tar', ['-xzf', archive, '-C', dir, '--strip-components', '1'])
  rmSync(archive)
  if (!existsSync(bin)) throw new Error(`${name} did not contain ${win ? 'uv.exe' : 'uv'}`)
  if (!win) chmodSync(bin, 0o755)
  console.log(`[uv] ${UV_VERSION} for ${platform} ${arch}, checksum verified`)
  return bin
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const platform = process.argv.includes('win32') ? 'win32' : 'darwin'
  const arches = process.argv.slice(2).filter((a) => a === 'arm64' || a === 'x64')
  for (const a of arches.length ? arches : ['arm64']) await fetchUv(a, platform)
}
