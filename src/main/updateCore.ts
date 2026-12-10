import { createPublicKey, verify } from 'node:crypto'

/** Which download a copy of FRIDAY takes: Mac zips are described by `latest-mac.json`, Windows zips by `latest-win.json`. */
export type Platform = 'mac' | 'win'

/** The signed description of one release, published as `latest-mac.json` / `latest-win.json` next to the zips. */
export interface Manifest {
  app: 'FRIDAY'
  version: string
  date: string
  notes: string
  files: Partial<Record<'arm64' | 'x64', { name: string; sha256: string; size: number }>>
}

const VERSION_RE = /^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.]+))?$/

/** Compares two versions like 1.2.3 or 1.2.3-beta.1. A pre-release sorts before its release. Throws on anything else. */
export function compareVersions(a: string, b: string): number {
  const pa = VERSION_RE.exec(a)
  const pb = VERSION_RE.exec(b)
  if (!pa || !pb) throw new Error(`not a version: ${pa ? b : a}`)
  for (let i = 1; i <= 3; i++) {
    const d = Number(pa[i]) - Number(pb[i])
    if (d) return Math.sign(d)
  }
  if (pa[4] === pb[4]) return 0
  if (!pa[4]) return 1
  if (!pb[4]) return -1
  const xa = pa[4].split('.')
  const xb = pb[4].split('.')
  for (let i = 0; i < Math.max(xa.length, xb.length); i++) {
    if (xa[i] === undefined) return -1
    if (xb[i] === undefined) return 1
    const na = /^\d+$/.test(xa[i]) ? Number(xa[i]) : NaN
    const nb = /^\d+$/.test(xb[i]) ? Number(xb[i]) : NaN
    const d = !isNaN(na) && !isNaN(nb) ? na - nb : xa[i].localeCompare(xb[i])
    if (d) return Math.sign(d)
  }
  return 0
}

/** True only if `signatureB64` is a valid Ed25519 signature of exactly these manifest bytes under `publicKeyPem`. */
export function signatureValid(manifestBytes: Buffer, signatureB64: string, publicKeyPem: string): boolean {
  try {
    const sig = Buffer.from(signatureB64.trim(), 'base64')
    if (sig.length !== 64) return false
    return verify(null, manifestBytes, createPublicKey(publicKeyPem), sig)
  } catch {
    return false
  }
}

/** Parses and checks a manifest. Anything unexpected is refused rather than guessed at. */
export function parseManifest(bytes: Buffer, platform: Platform = 'mac'): Manifest {
  const m = JSON.parse(bytes.toString('utf8')) as Manifest
  if (m?.app !== 'FRIDAY') throw new Error('manifest is not for FRIDAY')
  if (typeof m.version !== 'string' || !VERSION_RE.test(m.version)) throw new Error('manifest has no valid version')
  if (typeof m.files !== 'object' || !m.files) throw new Error('manifest lists no files')
  for (const [arch, f] of Object.entries(m.files)) {
    if (arch !== 'arm64' && arch !== 'x64') throw new Error(`unknown architecture ${arch}`)
    const name = new RegExp(`^FRIDAY-[0-9A-Za-z.-]+-${platform}-${arch}\\.zip$`)
    if (!f || !name.test(f.name) || !/^[0-9a-f]{64}$/.test(f.sha256) || !(f.size > 0)) throw new Error(`bad file entry for ${arch}`)
  }
  return m
}

export type Decision = { update: false; reason: string } | { update: true; manifest: Manifest; file: { name: string; sha256: string; size: number } }

/** Given the downloaded manifest and its signature, decide whether this copy of FRIDAY should install it. */
export function decide(manifestBytes: Buffer, signatureB64: string, publicKeyPem: string, current: string, arch: string, platform: Platform = 'mac'): Decision {
  if (!signatureValid(manifestBytes, signatureB64, publicKeyPem)) return { update: false, reason: 'The update is not signed with the FRIDAY key. Ignored.' }
  let m: Manifest
  try {
    m = parseManifest(manifestBytes, platform)
  } catch (e) {
    return { update: false, reason: `The update description is broken: ${(e as Error).message}` }
  }
  if (compareVersions(m.version, current) <= 0) return { update: false, reason: `Up to date (${current}).` }
  const file = m.files[arch as 'arm64' | 'x64']
  if (!file) return { update: false, reason: `Version ${m.version} has no build for this ${platform === 'win' ? 'PC' : 'Mac'} (${arch}).` }
  return { update: true, manifest: m, file }
}
