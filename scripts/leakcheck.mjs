#!/usr/bin/env node
// Leak guard: refuses to let private data reach the public repository.
//
// Scans every file git would publish (tracked + untracked-but-not-ignored) for:
//   - secrets (API keys, tokens, private keys)
//   - personal paths (/Users/<name>/…) and email addresses (except clearly fake ones)
//   - phone numbers
//   - names and phone numbers from this Mac's Contacts, read at run time and never written anywhere
//   - extra private words from a list kept OUTSIDE the repo:
//       ~/Library/Application Support/JARVIS/leakcheck-words.txt  (one word or phrase per line, # comments)
//
// A line that is a deliberate fake (a test fixture) can carry the marker  leakcheck: allow  to be skipped.
// Exit code 1 (and nothing pushed or released) on any hit. Run: node scripts/leakcheck.mjs [--no-contacts] [--explain]
// --explain also prints which contact names / private words matched and how often (on your screen only).

import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'

const ALLOW_MARK = 'leakcheck: allow'
const MAX_BYTES = 2_000_000
const BINARY = /\.(png|jpe?g|gif|webp|ico|icns|pdf|zip|gz|woff2?|ttf|otf|mp3|wav|m4a|mp4|mov|wasm|bin|db|lock)$/i

const SECRET_PATTERNS = [
  ['Google API key', /AIza[0-9A-Za-z_-]{30,}/],
  ['Anthropic key', /sk-ant-[0-9A-Za-z_-]{20,}/],
  ['OpenAI-style key', /\bsk-[0-9A-Za-z]{32,}\b/],
  ['GitHub token', /\b(ghp|gho|ghu|ghs|ghr|github_pat)_[0-9A-Za-z_]{20,}/],
  ['Slack token', /\bxox[abpors]-[0-9A-Za-z-]{10,}/],
  ['Telegram bot token', /\b\d{8,10}:[0-9A-Za-z_-]{35}\b/],
  ['AWS key', /\bAKIA[0-9A-Z]{16}\b/],
  ['Private key', /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  ['Fish Audio / generic hex key', /\b(api[_-]?key|token|secret)\s*[:=]\s*['"][0-9a-f]{32,}['"]/i]
]
const PATH_PATTERN = /\/Users\/(?!Shared\b)[A-Za-z0-9._-]+/
const EMAIL_PATTERN = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g
const FAKE_EMAIL = /@(example\.(com|org|net)|test|localhost|users\.noreply\.github\.com|anthropic\.com)$/i
// +91 98765 43210, 98765-43210, (555) 123-4567 … : 10+ digits with optional separators.
const PHONE_PATTERN = /(?<![\w.])\+?\d[\d \-().]{8,}\d(?![\w.])/g
// Obviously fake numbers the tests use. Anything else that looks like an Indian mobile is blocked.
const FAKE_NUMBERS = new Set(['9876543210', '9123456789', '9000000000', '9876500000', '9000011111'])

// Contact name words that are also ordinary words would flag half the code base. They are still checked as full names.
const COMMON = new Set(`home work mobile office main other iphone phone mom dad mum mama papa amma nanna maa bro sis friend doctor
  school college class group team support service info help admin test user owner the and for with from new old big small
  friday jarvis sir madam king queen star sun moon rose lily joy hope grace faith john number password daddy mummy discord wifi
  bank code`.split(/\s+/))

function publishedFiles() {
  const out = execFileSync('git', ['ls-files', '-z', '--cached', '--others', '--exclude-standard'], { encoding: 'utf8' })
  return out.split('\0').filter(Boolean).filter((f) => existsSync(f) && !BINARY.test(f))
}

function contacts() {
  if (process.argv.includes('--no-contacts') || process.platform !== 'darwin') return { names: [], numbers: [] }
  const script = `tell application "Contacts"
    set out to ""
    repeat with p in people
      set nm to ""
      try
        set nm to (first name of p as text) & "|" & (last name of p as text)
      end try
      set nums to ""
      repeat with ph in phones of p
        set nums to nums & (value of ph) & ","
      end repeat
      set out to out & nm & "|" & nums & linefeed
    end repeat
    return out
  end tell`
  try {
    const raw = execFileSync('osascript', ['-e', script], { encoding: 'utf8', timeout: 60_000, stdio: ['ignore', 'pipe', 'ignore'] })
    const names = new Set()
    const numbers = new Set()
    for (const line of raw.split('\n')) {
      const [first = '', last = '', nums = ''] = line.split('|')
      for (const w of [first, last]) {
        const t = w.trim()
        if (t && t !== 'missing value' && t.length >= 4 && !COMMON.has(t.toLowerCase())) names.add(t)
      }
      for (const n of nums.split(',')) {
        const d = n.replace(/\D/g, '')
        if (d.length >= 10) numbers.add(d.slice(-10))
      }
    }
    return { names: [...names], numbers: [...numbers] }
  } catch {
    console.error('[leakcheck] could not read Contacts (allow FRIDAY/Terminal in Privacy → Contacts, or pass --no-contacts). Refusing to pass blind.')
    process.exit(2)
  }
}

function privateWords() {
  const p = join(homedir(), 'Library', 'Application Support', 'JARVIS', 'leakcheck-words.txt')
  if (!existsSync(p)) return []
  return readFileSync(p, 'utf8').split('\n').map((l) => l.replace(/#.*/, '').trim()).filter(Boolean)
}

/** owner/repo of the public repository, read from package.json "repository". */
const REPO = (() => {
  try {
    const url = JSON.parse(readFileSync('package.json', 'utf8')).repository?.url ?? ''
    return /github\.com\/([\w.-]+\/[\w.-]+?)(?:\.git)?$/.exec(url)?.[1] ?? ''
  } catch {
    return ''
  }
})()

const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

function main() {
  const files = publishedFiles()
  const { names, numbers } = contacts()
  const words = privateWords()
  const wordRe = [...names, ...words].map((w) => [w, new RegExp(`(?<![A-Za-z0-9])${escape(w)}(?![A-Za-z0-9])`, 'i')])
  const numberSet = new Set(numbers)
  const hits = []
  const wordCounts = new Map()
  for (const f of files) {
    if (f === 'scripts/leakcheck.mjs') continue // holds the patterns themselves
    if (statSync(f).size > MAX_BYTES) {
      hits.push([f, 0, 'file larger than 2 MB (check it by hand)'])
      continue
    }
    const lines = readFileSync(f, 'utf8').split('\n')
    lines.forEach((raw, i) => {
      if (raw.includes(ALLOW_MARK)) return
      // The project's own public address (owner/repo from package.json) is meant to be public: take it out before checking.
      const line = REPO ? raw.split(REPO).join('owner/repo') : raw
      const at = i + 1
      for (const [what, re] of SECRET_PATTERNS) if (re.test(line)) hits.push([f, at, what])
      if (PATH_PATTERN.test(line)) hits.push([f, at, 'personal path (/Users/…)'])
      for (const m of line.match(EMAIL_PATTERN) ?? []) if (!FAKE_EMAIL.test(m)) hits.push([f, at, 'email address'])
      for (const m of line.match(PHONE_PATTERN) ?? []) {
        const d = m.replace(/\D/g, '')
        if (d.length < 10 || d.length > 13) continue
        if (numberSet.has(d.slice(-10))) hits.push([f, at, 'phone number from your Contacts'])
        else if (FAKE_NUMBERS.has(d.slice(-10))) continue
        else if (/^(\+?91)?[6-9]\d{9}$/.test(m.replace(/[\s\-().]/g, ''))) hits.push([f, at, 'phone number'])
      }
      for (const [w, re] of wordRe) {
        if (!re.test(line)) continue
        hits.push([f, at, names.includes(w) ? 'a name from your Contacts' : 'a word from your private list'])
        wordCounts.set(w, (wordCounts.get(w) ?? 0) + 1)
      }
    })
  }
  if (hits.length) {
    // Never print the matched text itself: only where it is and what kind it is.
    console.error(`[leakcheck] ${hits.length} possible leak${hits.length === 1 ? '' : 's'} — nothing may be published until fixed:`)
    for (const [f, at, what] of hits) console.error(`  ${f}:${at}  ${what}`)
    if (process.argv.includes('--explain')) {
      console.error('[leakcheck] matched words (most first):')
      for (const [w, n] of [...wordCounts].sort((a, b) => b[1] - a[1])) console.error(`  ${n}x  ${w}`)
    }
    process.exit(1)
  }
  console.log(`[leakcheck] clean: ${files.length} files checked against ${names.length} contact names, ${numbers.length} contact numbers and ${words.length} private words.`)
}

main()
