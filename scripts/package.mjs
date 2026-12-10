// Builds dist/FRIDAY-<version>-mac-<arch>.zip: a self-contained FRIDAY.app (the brain's code, the Swift helpers and a
// checksum-verified uv inside). The Python environment itself is built on the user's Mac at first launch.
//
// Signed with the "JARVIS Local Signing" certificate (scripts/setup-signing.sh), so macOS sees the same app after every update
// and keeps its permissions. Without that certificate it falls back to ad-hoc signing (fine for testing, not for releases).
//
// Usage: node scripts/package.mjs [arm64|x64] [--require-signing]       Mac build
//        node scripts/package.mjs win32 [x64]                           Windows build: dist/FRIDAY-<version>-win-x64.zip
// Windows builds can be made on a Mac or on Windows. They are not code-signed (no free option); updates are protected by the
// Ed25519-signed checksum in latest-win.json instead.
import { packager } from '@electron/packager'
import { execFileSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync } from 'node:fs'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import { fetchUv } from './fetch-uv.mjs'

const KEYCHAIN = join(homedir(), 'Library/Keychains/jarvis-signing.keychain-db')
const IDENTITY = 'JARVIS Local Signing'
export const BUNDLE_ID = 'io.github.analaabhishek.friday'
const win = process.argv.includes('win32')
const arch = process.argv.find((a) => a === 'arm64' || a === 'x64') ?? (win ? 'x64' : process.arch === 'arm64' ? 'arm64' : 'x64')
const requireSigning = process.argv.includes('--require-signing')
const { version } = JSON.parse(readFileSync('package.json', 'utf8'))

/** The certificate's SHA-1 in the signing keychain, unlocked for signing; null if signing hasn't been set up. */
function signingIdentity() {
  if (!existsSync(KEYCHAIN)) return null
  try {
    const pw = execFileSync('security', ['find-generic-password', '-s', 'JARVIS signing keychain', '-a', 'jarvis', '-w'], { encoding: 'utf8' }).trim()
    execFileSync('security', ['unlock-keychain', '-p', pw, KEYCHAIN])
    const out = execFileSync('security', ['find-identity', '-p', 'codesigning', KEYCHAIN], { encoding: 'utf8' })
    return out.match(new RegExp(`([0-9A-F]{40}) "${IDENTITY}"`))?.[1] ?? null
  } catch {
    return null
  }
}

// Only what the app needs at run time goes in: the built app, the helpers, and the brain's source + lock file.
const KEEP = [/^\/package\.json$/, /^\/out(\/|$)/, /^\/bin(\/|$)/, /^\/brain$/, /^\/brain\/pyproject\.toml$/, /^\/brain\/uv\.lock$/, /^\/brain\/src(\/|$)/, /^\/resources(\/|$)/, /^\/LICENSE$/]
const ignore = (p) => p !== '' && (!KEEP.some((re) => re.test(p)) || /__pycache__|\.pyc$|\.DS_Store$/.test(p))

if (win) await packageWindows()

for (const f of ['out/main/index.js', 'bin/jarvis-listen', 'bin/jarvis-auth', 'bin/jarvis-transcribe', 'bin/jarvis-ax', 'brain/uv.lock']) {
  if (!existsSync(f)) {
    console.error(`[package] missing ${f}. Run: npm run build && npm run build:native`)
    process.exit(1)
  }
}
const uv = await fetchUv(arch)


const [outDir] = await packager({
  dir: '.',
  out: 'dist',
  overwrite: true,
  name: 'FRIDAY',
  executableName: 'FRIDAY',
  appBundleId: BUNDLE_ID,
  appVersion: version,
  buildVersion: version,
  appCategoryType: 'public.app-category.productivity',
  platform: 'darwin',
  arch,
  asar: false, // helper binaries and the brain must be real files on disk
  prune: true,
  derefSymlinks: true,
  ignore,
  afterCopy: [async ({ buildPath }) => copyFileSync(uv, join(buildPath, 'bin', 'uv'))],
  extendInfo: {
    LSUIElement: true, // menu-bar app: no Dock icon
    LSMinimumSystemVersion: '14.0',
    CFBundleDisplayName: 'FRIDAY',
    NSMicrophoneUsageDescription: 'FRIDAY listens for your double-clap, "Hey Friday" and your spoken commands.',
    NSSpeechRecognitionUsageDescription: 'FRIDAY turns "Hey Friday" and your spoken commands into text on this Mac.',
    NSAppleEventsUsageDescription: 'FRIDAY controls apps such as Music, Calendar, Reminders, Contacts and WhatsApp when you ask it to.'
  }
})
const app = resolve(outDir, 'FRIDAY.app')
const id = signingIdentity()
if (id) {
  execFileSync('codesign', ['--force', '--deep', '--keychain', KEYCHAIN, '--sign', id, app], { stdio: 'inherit' })
  console.log(`[package] signed with "${IDENTITY}"`)
} else if (requireSigning) {
  console.error('[package] the signing certificate is missing (scripts/setup-signing.sh). Releases must be signed: stopping.')
  process.exit(1)
} else {
  execFileSync('codesign', ['--force', '--deep', '--sign', '-', app], { stdio: 'inherit' })
  console.warn('[package] AD-HOC signed (testing only): macOS will ask for permissions again after every build.')
}
execFileSync('codesign', ['--verify', '--deep', '--strict', app], { stdio: 'inherit' })
const zip = resolve('dist', `FRIDAY-${version}-mac-${arch}.zip`)
rmSync(zip, { force: true })
execFileSync('ditto', ['-c', '-k', '--sequesterRsrc', '--keepParent', app, zip])
console.log(`[package] ${zip}`)

/** Windows: the app folder with the brain, the Windows uv and the speech helper inside, zipped as FRIDAY/ (then exits). */
async function packageWindows() {
  for (const f of ['out/main/index.js', 'brain/uv.lock', 'native/win/jarvis-listen.ps1', 'resources/icon.ico']) {
    if (!existsSync(f)) {
      console.error(`[package] missing ${f}. Run: npm run build`)
      process.exit(1)
    }
  }
  const uvExe = await fetchUv(arch, 'win32')
  // The Mac helpers in bin/ are left out; bin/ is rebuilt with the Windows pieces only.
  const keepWin = KEEP.filter((re) => !re.test('/bin'))
  const ignoreWin = (p) => p !== '' && (!keepWin.some((re) => re.test(p)) || /__pycache__|\.pyc$|\.DS_Store$/.test(p))
  const [outDir] = await packager({
    dir: '.',
    out: 'dist',
    overwrite: true,
    name: 'FRIDAY',
    executableName: 'FRIDAY',
    appVersion: version,
    buildVersion: version,
    platform: 'win32',
    arch,
    asar: false,
    prune: true,
    derefSymlinks: true,
    ignore: ignoreWin,
    icon: 'resources/icon.ico',
    win32Metadata: { ProductName: 'FRIDAY', FileDescription: 'FRIDAY voice assistant', CompanyName: 'FRIDAY contributors', InternalName: 'FRIDAY', OriginalFilename: 'FRIDAY.exe' },
    afterCopy: [
      async ({ buildPath }) => {
        mkdirSync(join(buildPath, 'bin'), { recursive: true })
        copyFileSync(uvExe, join(buildPath, 'bin', 'uv.exe'))
        copyFileSync('native/win/jarvis-listen.ps1', join(buildPath, 'bin', 'jarvis-listen.ps1'))
      }
    ]
  })
  // Zip it with a plain top folder named FRIDAY, which is what the updater and the install steps expect.
  const stage = resolve('dist', `win-${arch}`)
  rmSync(stage, { recursive: true, force: true })
  mkdirSync(stage, { recursive: true })
  renameSync(outDir, join(stage, 'FRIDAY'))
  const zip = resolve('dist', `FRIDAY-${version}-win-${arch}.zip`)
  rmSync(zip, { force: true })
  if (process.platform === 'win32') execFileSync('tar.exe', ['-a', '-c', '-f', zip, '-C', stage, 'FRIDAY'], { stdio: 'inherit' })
  else execFileSync('zip', ['-r', '-q', '-X', '-y', zip, 'FRIDAY'], { cwd: stage, stdio: 'inherit' })
  console.log(`[package] ${zip}`)
  process.exit(0)
}
