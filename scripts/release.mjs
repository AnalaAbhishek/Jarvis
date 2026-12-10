// Publishes a new FRIDAY version that every installed copy picks up by itself.
//
//   npm run release -- patch "Fixed the clap detector"      (or minor / major / an exact version like 1.2.0-beta.1)
//   npm run release -- patch "notes" --dry-run              builds and signs everything, publishes nothing
//
// Order: safety checks → leak check → tests → version bump → build both Mac chips → sign the apps with the local certificate →
// sign the update description with the private update key → commit, tag, push → GitHub Release. Any failure stops everything.
// The private update key and the signing certificate never leave this Mac.

import { execFileSync, execSync } from 'node:child_process'
import { createHash, createPrivateKey, createPublicKey, sign, verify } from 'node:crypto'
import { existsSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'

const KEY = join(homedir(), '.friday-release', 'update-key.pem')
const args = process.argv.slice(2).filter((a) => !a.startsWith('--'))
const dry = process.argv.includes('--dry-run')
const [level, notes] = args

const sh = (cmd, opts = {}) => execSync(cmd, { stdio: 'inherit', ...opts })
const out = (cmd) => execSync(cmd, { encoding: 'utf8' }).trim()
function stop(msg) {
  console.error(`\n[release] STOPPED: ${msg}`)
  process.exit(1)
}
const step = (msg) => console.log(`\n[release] ${msg}`)

if (!level || !notes) stop('usage: npm run release -- <patch|minor|major|x.y.z> "what changed" [--dry-run]')
if (!/^(patch|minor|major|\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?)$/.test(level)) stop(`"${level}" is not patch, minor, major or a version`)

// ------------------------------------------------------------------ safety checks
step('Checking keys, git and GitHub')
if (!existsSync(KEY)) stop(`no update key at ${KEY}. Without it no copy of FRIDAY will accept the update.`)
const privateKey = createPrivateKey(readFileSync(KEY))
const embedded = /`(-----BEGIN PUBLIC KEY-----[\s\S]+?-----END PUBLIC KEY-----\n?)`/.exec(readFileSync('src/shared/project.ts', 'utf8'))?.[1]
if (!embedded) stop('could not read UPDATE_PUBLIC_KEY from src/shared/project.ts')
const probe = Buffer.from('friday-key-check')
if (!verify(null, probe, createPublicKey(embedded), sign(null, probe, privateKey))) stop('the update key on this Mac does not match the public key built into the app')

const repo = /github\.com\/([\w.-]+\/[\w.-]+?)(?:\.git)?$/.exec(JSON.parse(readFileSync('package.json', 'utf8')).repository?.url ?? '')?.[1]
if (!repo) stop('package.json has no GitHub repository')
if (!dry) {
  if (out('git rev-parse --abbrev-ref HEAD') !== 'main') stop('release from the main branch only')
  if (out('git status --porcelain')) stop('there are uncommitted changes: commit or stash them first')
  const origin = out('git remote get-url origin')
  if (!origin.includes(repo)) stop(`git remote "origin" is ${origin}, not ${repo}`)
  try {
    execFileSync('gh', ['auth', 'status'], { stdio: 'ignore' })
  } catch {
    stop('the GitHub CLI is not signed in (run: gh auth login)')
  }
}

// ------------------------------------------------------------------ leaks and tests
step('Leak check (secrets, personal paths, names and numbers from your Contacts)')
try {
  sh('node scripts/leakcheck.mjs')
} catch {
  stop('possible personal data in the files above')
}
step('Type check and tests')
try {
  sh('npm run typecheck --silent')
  sh('npm test --silent')
  sh('npm run brain:test --silent')
} catch {
  stop('a check or test failed')
}

// ------------------------------------------------------------------ version and build
const before = JSON.parse(readFileSync('package.json', 'utf8')).version
sh(`npm version ${level} --no-git-tag-version --allow-same-version`, { stdio: 'ignore' }) // an exact version equal to the current one publishes it as is (first release)
const version = JSON.parse(readFileSync('package.json', 'utf8')).version
step(`Version ${before} → ${version}`)
const restore = () => sh(`npm version ${before} --no-git-tag-version --allow-same-version`, { stdio: 'ignore' })

const files = {}
try {
  sh('npm run build --silent')
  sh('npm run build:native --silent')
  for (const arch of ['arm64', 'x64']) {
    sh(`node scripts/package.mjs ${arch} --require-signing`)
    const name = `FRIDAY-${version}-mac-${arch}.zip`
    const p = join('dist', name)
    const sha256 = createHash('sha256').update(readFileSync(p)).digest('hex')
    files[arch] = { name, sha256, size: statSync(p).size }
  }
} catch (e) {
  restore()
  stop(`build failed: ${e.message}`)
}

// ------------------------------------------------------------------ signed update description
const manifest = Buffer.from(JSON.stringify({ app: 'FRIDAY', version, date: new Date().toISOString(), notes, files }, null, 2) + '\n')
const sig = sign(null, manifest, privateKey).toString('base64')
if (!verify(null, manifest, createPublicKey(embedded), Buffer.from(sig, 'base64'))) {
  restore()
  stop('signature self-check failed')
}
writeFileSync('dist/latest-mac.json', manifest)
writeFileSync('dist/latest-mac.json.sig', sig + '\n')
step('Update description signed')

if (dry) {
  restore()
  console.log('\n[release] dry run finished. Built and signed in dist/; version left at', before, '; nothing published.')
  process.exit(0)
}

// ------------------------------------------------------------------ publish
step('Commit, tag and push (the pre-push hook runs the leak check again)')
sh('git add package.json package-lock.json')
if (out('git diff --cached --name-only')) sh(`git commit -m "Release v${version}" -m ${JSON.stringify(notes)}`)
if (out(`git tag -l v${version}`)) stop(`tag v${version} already exists`)
sh(`git tag -a v${version} -m "FRIDAY ${version}"`)
sh('git push origin main --follow-tags')

step('Creating the GitHub Release')
const assets = [...Object.values(files).map((f) => join('dist', f.name)), 'dist/latest-mac.json', 'dist/latest-mac.json.sig']
execFileSync('gh', ['release', 'create', `v${version}`, ...assets, '--repo', repo, '--title', `FRIDAY ${version}`, '--notes', notes], { stdio: 'inherit' })
console.log(`\n[release] FRIDAY ${version} is out. Installed copies pick it up within 6 hours, or at once via "Check for updates".`)
