import { useEffect, useState } from 'react'
import type { BrainStatus, PrivacyPane } from '@shared/types'
import type { Controller, HudView } from '../core/controller'
import './setup.css'

type Step = 'welcome' | 'keys' | 'safety' | 'permissions' | 'finish'
const STEPS: Step[] = ['welcome', 'keys', 'safety', 'permissions', 'finish']
const TITLES: Record<Step, string> = { welcome: 'Welcome', keys: 'Voice and brain', safety: 'Emergency stop', permissions: 'Permissions', finish: 'Last choices' }

/** The latest brain answer for one key, if it arrived in the last minute. */
function result(view: HudView, key: string): { ok: boolean; reason: string } | null {
  const r = view.settingsResult
  return r && r.key === key && Date.now() - r.at < 60_000 ? r : null
}

function Note({ r }: { r: { ok: boolean; reason: string } | null }): React.JSX.Element | null {
  if (!r) return null
  return <p className={`su-note ${r.ok ? 'ok' : 'bad'}`} role="status">{r.ok ? '✓' : '✕'} {r.reason}</p>
}

function BrainLine({ status, online }: { status: BrainStatus | null; online: boolean }): React.JSX.Element {
  if (online) return <p className="su-brain ok">● Brain running</p>
  if (status?.phase === 'failed')
    return (
      <p className="su-brain bad">
        ● Brain could not start: {status.detail}{' '}
        <button className="su-link" onClick={() => window.jarvis.retryBrain()}>Try again</button>
      </p>
    )
  if (status?.phase === 'setup') return <p className="su-brain wait">● First launch: preparing FRIDAY's brain (about a minute, needs internet once). {status.detail}</p>
  return <p className="su-brain wait">● Starting the brain…</p>
}

export function Setup({ ctl, view }: { ctl: Controller; view: HudView }): React.JSX.Element {
  const [step, setStep] = useState<Step>('welcome')
  const [status, setStatus] = useState<BrainStatus | null>(null)
  const [name, setName] = useState(view.settings.address === 'sir' ? '' : view.settings.address)
  const [gemini, setGemini] = useState('')
  const [fish, setFish] = useState('')
  const [phrase, setPhrase] = useState('')
  const [again, setAgain] = useState('')
  const [mic, setMic] = useState<'unknown' | 'yes' | 'no'>('unknown')
  const [opened, setOpened] = useState<Partial<Record<PrivacyPane, boolean>>>({})
  const [app, setApp] = useState<{ version: string; packaged: boolean; inApplications: boolean; platform: string } | null>(null)
  const online = view.brain === 'ONLINE'
  const isWin = app?.platform === 'win32'
  const data = view.settingsData

  useEffect(() => {
    void window.jarvis.brainStatus().then(setStatus)
    void window.jarvis.appInfo().then(setApp)
    return window.jarvis.onBrainStatus(setStatus)
  }, [])
  useEffect(() => {
    if (online) ctl.refreshSettings()
  }, [online, ctl])
  // Clear typed secrets once the brain has accepted them: they are never kept in the page longer than needed.
  useEffect(() => {
    const r = view.settingsResult
    if (r?.ok && r.key === 'key_gemini') setGemini('')
    if (r?.ok && r.key === 'key_fish') setFish('')
    if (r?.ok && r.key === 'kill') {
      setPhrase('')
      setAgain('')
    }
  }, [view.settingsResult])

  const geminiReady = !!data?.model.available.gemini
  const idx = STEPS.indexOf(step)
  const canNext = step !== 'keys' || geminiReady
  const next = (): void => setStep(STEPS[Math.min(idx + 1, STEPS.length - 1)])
  const back = (): void => setStep(STEPS[Math.max(idx - 1, 0)])

  const saveName = (): void => {
    const n = name.trim()
    if (n) {
      void ctl.setHudSetting('address', { address: n })
      ctl.setBrainSetting('address', n)
    }
    next()
  }
  const finish = (): void => void ctl.setHudSetting('setupDone', { setupDone: true })

  return (
    <div className="su-root">
      <header className="su-head">
        <div className="su-logo" aria-hidden />
        <div>
          <h1>FRIDAY</h1>
          <p className="su-sub">Set up · step {idx + 1} of {STEPS.length}: {TITLES[step]}</p>
        </div>
      </header>
      <BrainLine status={status} online={online} />

      <main className="su-body">
        {step === 'welcome' && (
          <>
            <h2>Hi. I'm FRIDAY, a voice assistant that runs on your {isWin ? 'PC' : 'Mac'}.</h2>
            <p>This takes about three minutes. Your keys and data stay on this {isWin ? 'PC: keys go into Windows Credential Manager' : 'Mac: keys go into the macOS Keychain'}, nothing is uploaded to the project.</p>
            <label className="su-field">
              What should I call you?
              <input autoFocus value={name} maxLength={24} placeholder="Your name, or leave empty for “sir”" onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && saveName()} />
            </label>
          </>
        )}

        {step === 'keys' && (
          <>
            <h2>Connect a brain</h2>
            <p>
              FRIDAY thinks and talks with Google Gemini. The key is free:{' '}
              <button className="su-link" onClick={() => window.jarvis.openLink('gemini')}>get one at Google AI Studio</button>, then paste it here.
            </p>
            <div className="su-row">
              <input type="password" autoComplete="off" spellCheck={false} placeholder={geminiReady ? 'Gemini key saved ✓ (paste a new one to replace it)' : 'Gemini API key'} value={gemini} disabled={!online} onChange={(e) => setGemini(e.target.value)} />
              <button className="su-btn" disabled={!online || gemini.trim().length < 20} onClick={() => ctl.setKey('gemini', gemini)}>Check and save</button>
            </div>
            <Note r={result(view, 'key_gemini')} />
            <p className="su-dim">
              Optional, a nicer voice: a Fish Audio key (<button className="su-link" onClick={() => window.jarvis.openLink('fish')}>fish.audio</button>). Without it FRIDAY still talks with Gemini's voice.
            </p>
            <div className="su-row">
              <input type="password" autoComplete="off" spellCheck={false} placeholder="Fish Audio key (optional)" value={fish} disabled={!online} onChange={(e) => setFish(e.target.value)} />
              <button className="su-btn ghost" disabled={!online || fish.trim().length < 20} onClick={() => ctl.setKey('fish', fish)}>Check and save</button>
            </div>
            <Note r={result(view, 'key_fish')} />
            {!online && <p className="su-dim">The key boxes unlock when the brain is running.</p>}
          </>
        )}

        {step === 'safety' && (
          <>
            <h2>Pick an emergency stop phrase</h2>
            <p>Saying this phrase stops everything FRIDAY is doing and cuts its internet access until you reset it. Pick something you would never say by accident.</p>
            {data?.kill.configured && <p className="su-note ok">✓ A stop phrase is already set. You can replace it or skip.</p>}
            <input type="password" autoComplete="off" placeholder="Stop phrase" value={phrase} disabled={!online} onChange={(e) => setPhrase(e.target.value)} />
            <input type="password" autoComplete="off" placeholder="Same phrase again" value={again} disabled={!online} onChange={(e) => setAgain(e.target.value)} />
            <button className="su-btn" disabled={!online || phrase.length < 3 || !again} onClick={() => ctl.setKillPhrase(phrase, again)}>Save phrase</button>
            <Note r={result(view, 'kill')} />
          </>
        )}

        {step === 'permissions' && isWin && (
          <>
            <h2>Let FRIDAY hear you, and find your contacts</h2>
            <ul className="su-perms">
              <li>
                <div><b>Microphone</b><span>to hear you and the double clap</span></div>
                <button className="su-btn" onClick={() => window.jarvis.openPrivacy('microphone')}>Open settings</button>
              </li>
              <li>
                <div><b>Contacts</b><span>to message people on WhatsApp by name. Export them from Google Contacts as a vCard (.vcf) file.</span></div>
                <button className="su-btn" disabled={!online} onClick={() => void ctl.importContacts()}>Import a .vcf file</button>
              </li>
            </ul>
            <Note r={result(view, 'contacts')} />
            <p className="su-dim">In microphone settings, make sure “Let desktop apps access your microphone” is on. For WhatsApp, install WhatsApp from the Microsoft Store and sign in. You can import contacts later in Settings too.</p>
          </>
        )}

        {step === 'permissions' && !isWin && (
          <>
            <h2>Let FRIDAY hear and act</h2>
            <p>macOS asks for each one separately. FRIDAY only uses them when you ask it to do something.</p>
            <ul className="su-perms">
              <li>
                <div><b>Microphone</b><span>to hear you and the double clap</span></div>
                {mic === 'yes' ? <span className="su-ok">✓ Allowed</span> : <button className="su-btn" onClick={() => void ctl.askMic().then((g) => setMic(g ? 'yes' : 'no'))}>{mic === 'no' ? 'Open settings' : 'Allow'}</button>}
              </li>
              {(
                [
                  ['speech', 'Speech Recognition', 'for “Hey Friday” without sending audio anywhere'],
                  ['accessibility', 'Accessibility', 'to click, type and press keys in other apps'],
                  ['automation', 'Automation', 'to control apps like Music, Safari and WhatsApp'],
                  ['contacts', 'Contacts', 'to message people by name']
                ] as Array<[PrivacyPane, string, string]>
              ).map(([pane, label, why]) => (
                <li key={pane}>
                  <div><b>{label}</b><span>{why}</span></div>
                  <button className={`su-btn ${opened[pane] ? 'ghost' : ''}`} onClick={() => { window.jarvis.openPrivacy(pane); setOpened((o) => ({ ...o, [pane]: true })) }}>
                    {opened[pane] ? 'Opened ✓' : 'Open'}
                  </button>
                </li>
              ))}
            </ul>
            {mic === 'no' && <p className="su-note bad">✕ Microphone was refused. Turn on FRIDAY under Privacy &amp; Security → Microphone.</p>}
            <p className="su-dim">Accessibility and Automation: switch FRIDAY on in the list. Automation entries appear the first time FRIDAY uses an app. You can do this later too.</p>
          </>
        )}

        {step === 'finish' && (
          <>
            <h2>Almost done</h2>
            <label className="su-check"><input type="checkbox" checked={view.settings.startAtLogin} onChange={(e) => void ctl.setHudSetting('startAtLogin', { startAtLogin: e.target.checked })} /> Start FRIDAY when I log in</label>
            <label className="su-check"><input type="checkbox" checked={view.settings.talkOnOpen} onChange={(e) => void ctl.setHudSetting('talkOnOpen', { talkOnOpen: e.target.checked })} /> Greet me when I open the laptop</label>
            <label className="su-check"><input type="checkbox" checked={view.settings.autoUpdate} onChange={(e) => void ctl.setHudSetting('autoUpdate', { autoUpdate: e.target.checked })} /> Install updates automatically (checked against a signature first)</label>
            {app?.packaged && !app.inApplications && !isWin && (
              <div className="su-move">
                <p>FRIDAY isn't in your Applications folder. Updates only work from there.</p>
                <button className="su-btn" onClick={() => void window.jarvis.moveToApplications()}>Move to Applications</button>
              </div>
            )}
            <p className="su-dim">Wake FRIDAY by saying “Hey Friday”, double clapping, or pressing {isWin ? 'Ctrl+Alt+J' : '⌘⌥J'}. The kill switch is {isWin ? 'Ctrl+Alt+Shift+K' : '⌘⌥⇧K'}. Big actions, like sending a message or deleting a file, always ask you first.</p>
          </>
        )}
      </main>

      <footer className="su-foot">
        {idx > 0 ? <button className="su-btn ghost" onClick={back}>Back</button> : <span />}
        {step === 'welcome' && <button className="su-btn" onClick={saveName}>Continue</button>}
        {step === 'keys' && <button className="su-btn" disabled={!canNext} title={canNext ? '' : 'A Gemini key is needed'} onClick={next}>Continue</button>}
        {(step === 'safety' || step === 'permissions') && <button className="su-btn" onClick={next}>{step === 'safety' && !data?.kill.configured ? 'Skip for now' : 'Continue'}</button>}
        {step === 'finish' && <button className="su-btn" onClick={finish}>Start FRIDAY</button>}
      </footer>
    </div>
  )
}
