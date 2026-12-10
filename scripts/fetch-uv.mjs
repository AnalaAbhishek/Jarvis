// Downloads the pinned uv release (the tool that builds FRIDAY's Python environment on first launch) and checks it against
// the checksum written here. A download that does not match is refused. Output: vendor/uv/<arch>/uv
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const UV_VERSION = '0.13.13'
const SHA256 = {
  arm64: ['aarch64', '9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5'],
  x64: ['x86_64', '3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5']
}

export async function fetchUv(arch) {
  const [triple, want] = SHA256[arch] ?? []
  if (!triple) throw new Error(`no uv build for ${arch}`)
  const dir = join('vendor', 'uv', UV_VERSION, arch)
  const bin = join(dir, 'uv')
  if (existsSync(bin)) return bin
  const name = `uv-${triple}-apple-darwin.tar.gz`
  const url = `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${name}`
  const res = await fetch(url)
  if (!res.ok) throw new Error(`download failed: ${res.status} ${url}`)
  const buf = Buffer.from(await res.arrayBuffer())
  const got = createHash('sha256').update(buf).digest('hex')
  if (got !== want) throw new Error(`checksum mismatch for ${name}: refusing to use it`)
  mkdirSync(dir, { recursive: true })
  const tgz = join(dir, name)
  writeFileSync(tgz, buf)
  execFileSync('tar', ['-xzf', tgz, '-C', dir, '--strip-components', '1'])
  rmSync(tgz)
  chmodSync(bin, 0o755)
  readFileSync(bin) // exists
  console.log(`[uv] ${UV_VERSION} for ${arch}, checksum verified`)
  return bin
}

if (import.meta.url === `file://${process.argv[1]}`) {
  for (const a of process.argv.slice(2).length ? process.argv.slice(2) : ['arm64']) await fetchUv(a)
}
