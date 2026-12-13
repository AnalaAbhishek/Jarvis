import { useEffect, useRef, useState } from 'react'
import type { Controller, HudView } from '../core/controller'
import type { SettingsData } from '../core/centreTypes'
import { ago } from './format'
import { IS_WIN, keys } from '../ui/keys'

// ---------------------------------------------------------------- small building blocks

/** Runs one action at a time per key: the control stays disabled until the outcome arrives (or 8 s pass), so nothing is sent twice. */
function useBusy(view: HudView): { busy: string | null; run: (key: string, fn: () => void | Promise<void>) => void } {
  const [busy, setBusy] = useState<string | null>(null)
  const timer = useRef(0)
  useEffect(() => {
    if (view.settingsResult && view.settingsResult.key === busy) setBusy(null)
  }, [view.settingsResult, busy])
  return {
    busy,
    run: (key, fn) => {
      if (busy) return
      setBusy(key)
      window.clearTimeout(timer.current)
      timer.current = window.setTimeout(() => setBusy(null), 8000)
      void Promise.resolve(fn()).catch(() => setBusy(null))
    }
  }
}

function Feedback({ view, k }: { view: HudView; k: string }): React.JSX.Element | null {
  const r = view.settingsResult
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])
  if (!r || r.key !== k || now - r.at > 7000) return null
  return <span className={`st-fb ${r.ok ? 'ok' : 'bad'}`} role="status">{r.ok ? '✓' : '✕'} {r.reason}</span>
}

function Section({ title, children }: { title: string; children: React.ReactNode }): React.JSX.Element {
  return (
    <section className="st-set-sec">
      <h4>{title}</h4>
      {children}
    </section>
  )
}

function Line({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }): React.JSX.Element {
  return (
    <div className="st-set-row">
      <div className="st-lab">
        <b>{label}</b>
        {hint && <em>{hint}</em>}
      </div>
      <div className="st-ctl">{children}</div>
    </div>
  )
}

function Seg<T extends string>({ value, options, onPick, disabled, label }: { value: T; options: Array<{ id: T; label: string; off?: boolean; why?: string }>; onPick: (v: T) => void; disabled?: boolean; label: string }): React.JSX.Element {
  return (
    <div className="st-seg" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button key={o.id} role="radio" aria-checked={value === o.id} className={value === o.id ? 'on' : ''} disabled={disabled || o.off} title={o.off ? o.why : o.label} onClick={() => value !== o.id && onPick(o.id)}>
          {o.label}
        </button>
      ))}
    </div>
  )
}

function Toggle({ on, onChange, disabled, label }: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean; label: string }): React.JSX.Element {
  return (
    <button role="switch" aria-checked={on} aria-label={label} className={`st-toggle ${on ? 'on' : ''}`} disabled={disabled} onClick={() => onChange(!on)}>
      <i />
      <span>{on ? 'ON' : 'OFF'}</span>
    </button>
  )
}

/** A delete that needs a second click: the first turns the button into CONFIRM, a few seconds later it relaxes back. */
function Confirmable({ label, confirm, onDo, disabled }: { label: string; confirm: string; onDo: () => void; disabled?: boolean }): React.JSX.Element {
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    if (!armed) return
    const id = window.setTimeout(() => setArmed(false), 4000)
    return () => clearTimeout(id)
  }, [armed])
  return (
    <button className={`cc-btn ${armed ? 'go' : ''}`} disabled={disabled} onClick={() => (armed ? (setArmed(false), onDo()) : setArmed(true))}>
      {armed ? confirm : label}
    </button>
  )
}

// ---------------------------------------------------------------- sections

function Interface({ view, ctl, busy, run }: Ctx): React.JSX.Element {
  const s = view.settings
  const [address, setAddress] = useState(s.address)
  const [sens, setSens] = useState(Math.round(s.clapSensitivity * 100))
  useEffect(() => setAddress(s.address), [s.address])
  useEffect(() => setSens(Math.round(s.clapSensitivity * 100)), [s.clapSensitivity])
  return (
    <Section title="INTERFACE">
      <Line label="Look when awake" hint="Changing it resizes the window at once. You can switch back from the menu-bar icon.">
        <Seg label="Look when awake" value={s.hudStyle} disabled={busy === 'hudStyle'} onPick={(v) => run('hudStyle', () => ctl.setHudSetting('hudStyle', { hudStyle: v }))} options={[{ id: 'glass', label: 'GLASS PANEL' }, { id: 'centre', label: 'COMMAND CENTRE' }, { id: 'reactor', label: 'CLASSIC REACTOR' }]} />
        <Feedback view={view} k="hudStyle" />
      </Line>
      <Line label="Accent colour" hint="Panels and text. The reactor keeps its own blue.">
        <Seg label="Accent colour" value={s.accent} disabled={busy === 'accent'} onPick={(v) => run('accent', () => ctl.setHudSetting('accent', { accent: v }))} options={[{ id: 'cyan', label: 'CYAN' }, { id: 'orange', label: 'ORANGE' }, { id: 'green', label: 'GREEN' }]} />
        <Feedback view={view} k="accent" />
      </Line>
      <Line label="Density">
        <Seg label="Density" value={s.density} disabled={busy === 'density'} onPick={(v) => run('density', () => ctl.setHudSetting('density', { density: v }))} options={[{ id: 'comfortable', label: 'COMFORTABLE' }, { id: 'compact', label: 'COMPACT' }]} />
        <Feedback view={view} k="density" />
      </Line>
      <Line label="Animation" hint="Reduced slows the reactor and stops decorative motion.">
        <Seg label="Animation" value={s.animation} disabled={busy === 'animation'} onPick={(v) => run('animation', () => ctl.setHudSetting('animation', { animation: v }))} options={[{ id: 'full', label: 'FULL' }, { id: 'reduced', label: 'REDUCED' }]} />
        <Feedback view={view} k="animation" />
      </Line>
      <Line label="How FRIDAY addresses you">
        <input className="st-txt" value={address} maxLength={24} aria-label="Address" onChange={(e) => setAddress(e.target.value)} />
        <button className="cc-btn" disabled={busy === 'address' || address.trim() === s.address || !address.trim()} onClick={() => run('address', () => ctl.setHudSetting('address', { address }))}>SAVE</button>
        <Feedback view={view} k="address" />
      </Line>
      <Line label="Wake by voice" hint={view.voiceWake === 'denied' ? 'Speech Recognition is not allowed for FRIDAY: System Settings → Privacy & Security → Speech Recognition.' : view.voiceWake === 'unavailable' ? 'The speech listener could not start; see the activity log.' : 'Say “Friday” or “Hey Friday” while FRIDAY sleeps. On-device speech recognition; nothing is recorded or sent anywhere. Needs the microphone.'}>
        <Toggle label="Wake by voice" on={s.voiceWake} disabled={busy === 'voiceWake'} onChange={(v) => run('voiceWake', () => ctl.setHudSetting('voiceWake', { voiceWake: v }))} />
        <Feedback view={view} k="voiceWake" />
      </Line>
      <Line label="Real conversation" hint="Talk back and forth without repeating the wake word; interrupt FRIDAY any time. Uses Gemini Live (your Gemini key; audio goes to Google only while a conversation is open). Off: one command at a time.">
        <Toggle label="Real conversation" on={s.liveConversation} disabled={busy === 'liveConversation'} onChange={(v) => run('liveConversation', () => ctl.setHudSetting('liveConversation', { liveConversation: v }))} />
        <Feedback view={view} k="liveConversation" />
      </Line>
      <Line label="Talk when I open the laptop" hint="Every time you open or unlock the Mac, FRIDAY greets you and says what matters right now.">
        <Toggle label="Talk when I open the laptop" on={s.talkOnOpen} disabled={busy === 'talkOnOpen'} onChange={(v) => run('talkOnOpen', () => ctl.setHudSetting('talkOnOpen', { talkOnOpen: v }))} />
        <Feedback view={view} k="talkOnOpen" />
      </Line>
      {view.settingsData?.nudges && (
        <Line label="Speak up on its own" hint={`When something needs you (battery running low, hours without a break, a ready brief), FRIDAY says it out loud. Only while you're at the computer, never during quiet hours (${view.settingsData.nudges.quiet[0]} to ${view.settingsData.nudges.quiet[1]}), at most once every 20 minutes and ${view.settingsData.nudges.cap} times a day.`}>
          <Toggle label="Speak up on its own" on={view.settingsData.nudges.on} disabled={busy === 'nudges_on'} onChange={(v) => run('nudges_on', () => ctl.setBrainSetting('nudges_on', v))} />
          <Feedback view={view} k="nudges_on" />
        </Line>
      )}
      <Line label="Start at login" hint="FRIDAY (and its brain) start by themselves when you log in.">
        <Toggle label="Start at login" on={s.startAtLogin} disabled={busy === 'startAtLogin'} onChange={(v) => run('startAtLogin', () => ctl.setHudSetting('startAtLogin', { startAtLogin: v }))} />
        <Feedback view={view} k="startAtLogin" />
      </Line>
      <Line label="Double-clap to wake" hint="Needs the microphone while FRIDAY sleeps.">
        <Toggle label="Double-clap to wake" on={s.clapWake} disabled={busy === 'clapWake'} onChange={(v) => run('clapWake', () => ctl.setHudSetting('clapWake', { clapWake: v }))} />
        <Feedback view={view} k="clapWake" />
      </Line>
      <Line label="Clap sensitivity" hint="Higher triggers more easily.">
        <input type="range" min={0} max={100} value={sens} aria-label="Clap sensitivity" onChange={(e) => setSens(Number(e.target.value))} onPointerUp={() => run('clapSensitivity', () => ctl.setHudSetting('clapSensitivity', { clapSensitivity: sens / 100 }))} onKeyUp={() => run('clapSensitivity', () => ctl.setHudSetting('clapSensitivity', { clapSensitivity: sens / 100 }))} />
        <span className="st-num">{sens}</span>
        <Feedback view={view} k="clapSensitivity" />
      </Line>
      <Line label="When asleep, show">
        <Seg label="When asleep" value={s.sleepSize} disabled={busy === 'sleepSize'} onPick={(v) => run('sleepSize', () => ctl.setHudSetting('sleepSize', { sleepSize: v }))} options={[{ id: 'orb', label: 'SMALL ORB' }, { id: 'full', label: 'FULL SCREEN' }]} />
        <Feedback view={view} k="sleepSize" />
      </Line>
    </Section>
  )
}

function Assistant({ view, ctl, d, busy, run }: Ctx & { d: SettingsData }): React.JSX.Element {
  const [vid, setVid] = useState(d.voice.voice_id ?? '')
  useEffect(() => setVid(d.voice.voice_id ?? ''), [d.voice.voice_id])
  const m = d.model
  const avail = (id: string): { off: boolean; why: string } => (id === 'auto' ? { off: false, why: '' } : m.available[id as 'gemini' | 'anthropic' | 'ollama'] ? { off: false, why: '' } : { off: true, why: id === 'gemini' ? 'No Gemini key stored (npm run brain:gemini-key)' : id === 'anthropic' ? 'No Anthropic key stored (npm run brain:api-key)' : 'Ollama is not running' })
  return (
    <Section title="MODEL AND VOICE">
      <Line label="Model in use">
        <b className={m.current ? 'st-okc' : 'st-warnc'}>{m.current ?? 'none connected'}</b>
      </Line>
      <Line label="Provider" hint={m.env_override ? 'An environment variable overrides this while the brain runs.' : 'Auto prefers Gemini, then Claude, then local Ollama.'}>
        <Seg label="Provider" value={m.provider} disabled={busy === 'provider'} onPick={(v) => run('provider', () => ctl.setBrainSetting('provider', v))} options={[{ id: 'auto', label: 'AUTO' }, { id: 'gemini', label: 'GEMINI', ...avail('gemini') }, { id: 'anthropic', label: 'CLAUDE', ...avail('anthropic') }, { id: 'ollama', label: 'LOCAL', ...avail('ollama') }]} />
        <Feedback view={view} k="provider" />
      </Line>
      <Line label="Gemini model" hint="Lite is fastest. The full Flash model was far slower on the free key.">
        <select className="st-sel" value={m.gemini_model} disabled={busy === 'gemini_model' || !m.available.gemini} aria-label="Gemini model" onChange={(e) => run('gemini_model', () => ctl.setBrainSetting('gemini_model', e.target.value))}>
          {m.gemini_models.map((g) => <option key={g} value={g}>{g}</option>)}
        </select>
        <Feedback view={view} k="gemini_model" />
      </Line>
      <Line label="Spoken voice" hint={d.voice.available ? 'FRIDAY speaks results aloud on this Mac.' : 'No Fish Audio key stored (npm run brain:voice -- key).'}>
        <Toggle label="Spoken voice" on={d.voice.enabled} disabled={!d.voice.available || busy === 'voice'} onChange={(v) => run('voice', () => ctl.setVoice(v))} />
        <button className="cc-btn" disabled={!d.voice.enabled || busy === 'voice'} onClick={() => run('voice', () => ctl.playVoiceSample())}>PLAY SAMPLE</button>
        <Feedback view={view} k="voice" />
      </Line>
      <Line label="Fish voice id" hint="32 letters and digits from a Fish Audio voice page. Empty uses the default.">
        <input className="st-txt st-wide" value={vid} placeholder="default voice" spellCheck={false} aria-label="Fish voice id" onChange={(e) => setVid(e.target.value.trim())} />
        <button className="cc-btn" disabled={busy === 'voice_id' || vid === (d.voice.voice_id ?? '')} onClick={() => run('voice_id', () => ctl.setBrainSetting('voice_id', vid))}>{vid ? 'SAVE' : 'RESET'}</button>
        <Feedback view={view} k="voice_id" />
      </Line>
    </Section>
  )
}

function TelegramSetup({ view, ctl, d, busy, run }: Ctx & { d: SettingsData }): React.JSX.Element {
  const [tok, setTok] = useState('')
  const r = view.settingsResult
  useEffect(() => {
    if (r?.ok && r.key === 'key_telegram') setTok('')
  }, [r])
  // The link code stays on screen for its whole 5-minute life, not just the usual few seconds.
  const code = r && r.key === 'telegram_link' && Date.now() - r.at < 5 * 60_000 ? r : null
  return (
    <>
      <Line label="Bot token" hint="From @BotFather. Checked with Telegram, then kept only in your Keychain.">
        <input className="st-txt st-wide" type="password" autoComplete="off" spellCheck={false} value={tok} placeholder={d.telegram.token ? 'saved ✓ (paste to replace)' : '123456:ABC…'} aria-label="Telegram bot token" onChange={(e) => setTok(e.target.value)} />
        <button className="cc-btn" disabled={busy === 'key_telegram' || tok.trim().length < 20} onClick={() => run('key_telegram', () => ctl.setKey('telegram', tok))}>SAVE</button>
        <Feedback view={view} k="key_telegram" />
      </Line>
      {d.telegram.token && (
        <Line label="Link your account" hint="Only the Telegram account that sends the code will be obeyed.">
          <button className="cc-btn" disabled={busy === 'telegram_link'} onClick={() => run('telegram_link', () => ctl.telegram('telegram_link'))}>GET A LINK CODE</button>
          {d.telegram.linked && <button className="cc-btn" disabled={busy === 'telegram_test'} onClick={() => run('telegram_test', () => ctl.telegram('telegram_test'))}>SEND TEST</button>}
          {code && <span className={`st-fb ${code.ok ? 'ok' : 'bad'}`} role="status" style={{ userSelect: 'text' }}>{code.reason}</span>}
          <Feedback view={view} k="telegram_test" />
        </Line>
      )}
    </>
  )
}

function Connected({ view, ctl, d, busy, run }: Ctx & { d: SettingsData }): React.JSX.Element {
  return (
    <Section title="CONNECTED">
      <Line label="Telegram" hint={d.telegram.linked ? `Linked to ${d.telegram.user}. Replies to your own commands always arrive.` : d.telegram.token ? 'Bot ready. Get a link code and send it to your bot from your own Telegram account.' : 'Make a bot with @BotFather in Telegram, then paste its token below.'}>
        <b className={d.telegram.linked ? 'st-okc' : 'st-offc'}>{d.telegram.linked ? 'LINKED' : d.telegram.token ? 'TOKEN ONLY' : 'NOT SET UP'}</b>
      </Line>
      <TelegramSetup view={view} ctl={ctl} d={d} busy={busy} run={run} />
      {IS_WIN && (
        <Line label="Contacts" hint="Windows has no shared address book: export your contacts from Google Contacts as a vCard (.vcf) file and import it here, so FRIDAY can message people by name.">
          <button className="cc-btn" onClick={() => void ctl.importContacts()}>IMPORT .VCF FILE</button>
          <Feedback view={view} k="contacts" />
        </Line>
      )}
      <Line label="Telegram task alerts" hint="Messages about tasks you sent from Telegram or this Mac. Off keeps them on screen only.">
        <Toggle label="Telegram task alerts" on={d.telegram.alerts} disabled={busy === 'telegram_alerts'} onChange={(v) => run('telegram_alerts', () => ctl.setBrainSetting('telegram_alerts', v))} />
        <Feedback view={view} k="telegram_alerts" />
      </Line>
      <Line label="Linked remote control" hint="Telegram accounts allowed to command FRIDAY. Removing one means it has to link again.">
        <div className="st-devs">
          {d.devices.length === 0 && <em>none</em>}
          {d.devices.map((dev) => (
            <div key={dev.id} className="st-dev">
              <span>{dev.name} <i>{dev.id} · seen {ago(dev.last_seen)}</i></span>
              <Confirmable label="REMOVE" confirm="CONFIRM REMOVE" disabled={busy === 'device'} onDo={() => run('device', () => ctl.revokeDevice(dev.id))} />
            </div>
          ))}
          <Feedback view={view} k="device" />
        </div>
      </Line>
    </Section>
  )
}

function Memory({ view, ctl, d, busy, run }: Ctx & { d: SettingsData }): React.JSX.Element {
  return (
    <Section title="MEMORY AND PRIVACY">
      <Line label="What FRIDAY remembers" hint={`${d.memory.count} saved. Stored encrypted on this Mac; you can delete any of it.`}>
        <div className="st-mems">
          {view.memories.length === 0 && <em>Nothing saved.</em>}
          {view.memories.map((mm) => (
            <div key={mm.id} className="st-mem">
              <span>{mm.text} <i>{ago(mm.ts)}</i></span>
              <Confirmable label="DELETE" confirm="CONFIRM DELETE" disabled={busy === 'memory'} onDo={() => run('memory', () => ctl.forgetMemory(mm.id))} />
            </div>
          ))}
          <Feedback view={view} k="memory" />
        </div>
      </Line>
      <Line label="What leaves this Mac" hint="Prompts go to the model provider (secrets are redacted first). Spoken replies go to Fish Audio.">
        <div className="st-hosts">{d.egress_hosts.length === 0 ? <em>no hosts allowed yet</em> : d.egress_hosts.map((h) => <code key={h}>{h}</code>)}</div>
      </Line>
    </Section>
  )
}

function Security({ view, ctl, d, busy, run }: Ctx & { d: SettingsData }): React.JSX.Element {
  const [a, setA] = useState('')
  const [b, setB] = useState('')
  const [q, setQ] = useState('')
  useEffect(() => {
    if (view.settingsResult?.key === 'kill' && view.settingsResult.ok) {
      setA('')
      setB('')
    }
  }, [view.settingsResult])
  const tiers = d.tiers.filter((t) => !q || t.name.includes(q.toLowerCase()) || t.tier.toLowerCase().includes(q.toLowerCase()))
  return (
    <Section title="SECURITY">
      <Line label="Emergency kill phrase" hint={`${d.kill.configured ? 'A phrase is set.' : 'NOT SET: the emergency stop by voice is not armed.'} Say it near FRIDAY to cut the network and clear memory. At least 3 words; stored only as a salted hash.`}>
        <div className="st-kill">
          <input className="st-txt st-wide" type="password" autoComplete="off" placeholder="new phrase (3+ words)" value={a} onChange={(e) => setA(e.target.value)} aria-label="Kill phrase" />
          <input className="st-txt st-wide" type="password" autoComplete="off" placeholder="repeat it" value={b} onChange={(e) => setB(e.target.value)} aria-label="Repeat kill phrase" />
          <button className="cc-btn go" disabled={busy === 'kill' || !a || !b} onClick={() => run('kill', () => ctl.setKillPhrase(a, b))}>{d.kill.configured ? 'REPLACE PHRASE' : 'SET PHRASE'}</button>
          <Feedback view={view} k="kill" />
        </div>
      </Line>
      <Line label="Permission levels" hint="Set in code on purpose, so a setting cannot loosen them. FREE runs at once, CONFIRM asks you, STRONG needs Touch ID, NEVER is refused.">
        <div className="st-tiers">
          <input className="st-txt st-wide" placeholder="filter by tool or level" aria-label="Filter permissions" value={q} onChange={(e) => setQ(e.target.value)} />
          <table aria-label="Tool permission levels">
            <tbody>
              {tiers.map((t) => (
                <tr key={t.name} title={t.description}>
                  <td>{t.name}</td>
                  <td className={`st-lvl st-lvl-${t.tier.toLowerCase()}`}>{t.tier}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Line>
    </Section>
  )
}

const SHORTCUTS: Array<[string, string]> = [
  ['⌘⌥J', 'Wake or sleep FRIDAY'],
  ['Double clap', 'Wake FRIDAY (if enabled above)'],
  ['“Hey Friday” / “Friday”', 'Wake by voice'],
  ['⌘K', 'Command palette (classic reactor look)'],
  ['⌘⇧F', 'Focus mode (classic reactor look)'],
  ['Esc', 'Back out: close, stop speaking, then sleep'],
  ['⌘⌥⇧K', 'Kill switch']
]

function Shortcuts(): React.JSX.Element {
  // Labels are written the Mac way and shown with Ctrl/Alt/Shift on Windows.
  return (
    <Section title="KEYBOARD SHORTCUTS">
      <dl className="st-keys">
        {SHORTCUTS.map(([k, v]) => (
          <div key={k}><dt>{keys(k)}</dt><dd>{v}</dd></div>
        ))}
      </dl>
    </Section>
  )
}

interface Ctx {
  view: HudView
  ctl: Controller
  busy: string | null
  run: (key: string, fn: () => void | Promise<void>) => void
}

export function SettingsPage({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const { busy, run } = useBusy(view)
  const d = view.settingsData
  return (
    <div className="st-setpage">
      <h2>SETTINGS</h2>
      <p className="intro">Every control here changes something real and shows what happened. Changes to the app are saved on this Mac; model, voice, memory and security settings are held by the brain.</p>
      <Interface view={view} ctl={ctl} busy={busy} run={run} />
      {!d && <p className={`note ${view.brain === 'ONLINE' ? '' : 'bad'}`}>{view.brain === 'ONLINE' ? 'Reading the brain’s settings…' : 'The brain is offline, so model, voice, memory and security settings are unavailable. Start it: npm run brain'}</p>}
      {d && (
        <>
          <Assistant view={view} ctl={ctl} d={d} busy={busy} run={run} />
          <Connected view={view} ctl={ctl} d={d} busy={busy} run={run} />
          <Memory view={view} ctl={ctl} d={d} busy={busy} run={run} />
          <Security view={view} ctl={ctl} d={d} busy={busy} run={run} />
        </>
      )}
      <Shortcuts />
    </div>
  )
}
