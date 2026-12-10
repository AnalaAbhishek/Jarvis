import { generateKeyPairSync, sign } from 'node:crypto'
import { describe, expect, it } from 'vitest'
import { compareVersions, decide, parseManifest, signatureValid } from '../src/main/updateCore'

const ours = generateKeyPairSync('ed25519')
const theirs = generateKeyPairSync('ed25519')
const PUB = ours.publicKey.export({ type: 'spki', format: 'pem' }).toString()
const sha = 'a'.repeat(64)

function manifest(over: Record<string, unknown> = {}): Buffer {
  return Buffer.from(
    JSON.stringify({
      app: 'FRIDAY',
      version: '1.0.1',
      date: '2026-12-10',
      notes: 'fixes',
      files: { arm64: { name: 'FRIDAY-1.0.1-mac-arm64.zip', sha256: sha, size: 10 }, x64: { name: 'FRIDAY-1.0.1-mac-x64.zip', sha256: sha, size: 10 } },
      ...over
    })
  )
}
const signWith = (k: typeof ours, b: Buffer): string => sign(null, b, k.privateKey).toString('base64')

describe('compareVersions', () => {
  it('orders releases and pre-releases', () => {
    expect(compareVersions('1.0.1', '1.0.0')).toBe(1)
    expect(compareVersions('1.0.0', '1.0.0')).toBe(0)
    expect(compareVersions('1.9.0', '1.10.0')).toBe(-1)
    expect(compareVersions('2.0.0-beta.1', '2.0.0')).toBe(-1)
    expect(compareVersions('2.0.0-beta.2', '2.0.0-beta.10')).toBe(-1)
    expect(compareVersions('2.0.0', '1.99.99')).toBe(1)
  })
  it('refuses things that are not versions', () => {
    expect(() => compareVersions('1.0', '1.0.0')).toThrow()
    expect(() => compareVersions('1.0.0; rm -rf /', '1.0.0')).toThrow()
  })
})

describe('signatures', () => {
  it('accepts our key and rejects any other', () => {
    const m = manifest()
    expect(signatureValid(m, signWith(ours, m), PUB)).toBe(true)
    expect(signatureValid(m, signWith(theirs, m), PUB)).toBe(false)
    expect(signatureValid(m, 'not base64 at all', PUB)).toBe(false)
    expect(signatureValid(m, '', PUB)).toBe(false)
  })
  it('rejects a manifest changed after signing', () => {
    const m = manifest()
    const sig = signWith(ours, m)
    const changed = manifest({ files: { arm64: { name: 'FRIDAY-1.0.1-mac-arm64.zip', sha256: 'b'.repeat(64), size: 10 } } })
    expect(signatureValid(changed, sig, PUB)).toBe(false)
  })
})

describe('decide', () => {
  it('installs a newer, correctly signed version for this Mac', () => {
    const m = manifest()
    const d = decide(m, signWith(ours, m), PUB, '1.0.0', 'arm64')
    expect(d.update).toBe(true)
    if (d.update) expect(d.file.name).toBe('FRIDAY-1.0.1-mac-arm64.zip')
  })
  it('ignores a forged update even if it is newer', () => {
    const m = manifest({ version: '9.9.9' })
    expect(decide(m, signWith(theirs, m), PUB, '1.0.0', 'arm64')).toMatchObject({ update: false, reason: expect.stringContaining('not signed') })
  })
  it('never goes backwards or reinstalls the same version', () => {
    const m = manifest({ version: '1.0.0' })
    expect(decide(m, signWith(ours, m), PUB, '1.0.0', 'arm64').update).toBe(false)
    const old = manifest({ version: '0.9.0' })
    expect(decide(old, signWith(ours, old), PUB, '1.0.0', 'arm64').update).toBe(false)
  })
  it('skips a release without a build for this Mac', () => {
    const m = manifest({ files: { x64: { name: 'FRIDAY-1.0.1-mac-x64.zip', sha256: sha, size: 10 } } })
    expect(decide(m, signWith(ours, m), PUB, '1.0.0', 'arm64').update).toBe(false)
  })
})

describe('parseManifest', () => {
  it('refuses odd file names, checksums and apps', () => {
    expect(() => parseManifest(manifest({ app: 'Other' }))).toThrow()
    expect(() => parseManifest(manifest({ files: { arm64: { name: '../../evil.zip', sha256: sha, size: 1 } } }))).toThrow()
    expect(() => parseManifest(manifest({ files: { arm64: { name: 'FRIDAY-1.0.1-mac-arm64.zip', sha256: 'xyz', size: 1 } } }))).toThrow()
    expect(() => parseManifest(manifest({ files: { win: { name: 'FRIDAY-1.0.1-mac-arm64.zip', sha256: sha, size: 1 } } }))).toThrow()
  })
  it('keeps Mac and Windows downloads apart', () => {
    const win = manifest({ files: { x64: { name: 'FRIDAY-1.0.1-win-x64.zip', sha256: sha, size: 1 } } })
    expect(parseManifest(win, 'win').files.x64?.name).toBe('FRIDAY-1.0.1-win-x64.zip')
    expect(() => parseManifest(win, 'mac')).toThrow() // a Mac never takes a Windows zip
    expect(() => parseManifest(manifest(), 'win')).toThrow() // and the other way round
    expect(() => parseManifest(manifest({ files: { x64: { name: 'FRIDAY-1.0.1-win-arm64.zip', sha256: sha, size: 1 } } }), 'win')).toThrow()
    const d = decide(win, signWith(ours, win), PUB, '1.0.0', 'x64', 'win')
    expect(d.update && d.file.name).toBe('FRIDAY-1.0.1-win-x64.zip')
  })
})
