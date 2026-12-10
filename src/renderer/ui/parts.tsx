import { useEffect, useRef, useState } from 'react'
import type { Controller, HudView } from '../core/controller'
import { CloseIcon, MicIcon, SendIcon } from './icons'
import { keys } from './keys'

export function Identity({ view }: { view: HudView }): React.JSX.Element {
  const on = view.brain === 'ONLINE'
  return (
    <header className="hud-el identity">
      <h1>FRIDAY</h1>
      <div className="sub">PERSONAL AI SYSTEM</div>
      <div className="conn">
        <span className={`dot ${on ? 'ok' : 'bad'}`} />
        <span>{on ? 'ONLINE' : 'BRAIN OFFLINE'}</span>
        <span className="ver">v0.1.0</span>
      </div>
    </header>
  )
}

export function StatusRow({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const mic = { CLAP: ['CLAP WAKE', 'ok'], LIVE: ['LIVE', 'ok'], OFF: ['OFF', ''], DENIED: ['DENIED', 'bad'] }[view.mic]
  const items: Array<[string, string, string]> = [
    ['BACKEND', view.brain === 'ONLINE' ? 'CONNECTED' : 'OFFLINE', view.brain === 'ONLINE' ? 'ok' : 'bad'],
    ['MIC', mic[0], mic[1]],
    ['AUDIO', 'SYSTEM VOICE', 'info'],
    ['MODE', view.mode.toUpperCase(), 'info']
  ]
  return (
    <div className="hud-el status hide-in-focus" role="status" aria-label="System status">
      {items.map(([k, v, c]) => (
        <div className="item" key={k}>
          <span className={`dot ${c}`} />
          <div>
            <div className="k">{k}</div>
            <div className="v">{v}</div>
          </div>
        </div>
      ))}
      <button className="min-btn" onClick={() => ctl.minimize()} aria-label="Shrink to the small orb" title="Shrink to the small orb">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 10l7-7M21 8V3h-5M10 14l-7 7M3 16v5h5" /></svg>
      </button>
    </div>
  )
}

/** Bars show the real microphone level over the last ~2 s. Flat when the mic is not in use. */
function LevelBars({ ctl, live }: { ctl: Controller; live: boolean }): React.JSX.Element {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const c = ref.current!
    const dpr = window.devicePixelRatio || 1
    c.width = 150 * dpr
    c.height = 22 * dpr
    const g = c.getContext('2d')!
    const hist = new Array<number>(30).fill(0)
    const draw = (): void => {
      g.setTransform(dpr, 0, 0, dpr, 0, 0)
      g.clearRect(0, 0, 150, 22)
      for (let i = 0; i < hist.length; i++) {
        const h = live ? 1 + hist[i] * 20 : 1.2
        g.fillStyle = live ? `rgba(101,232,255,${0.35 + hist[i] * 0.6})` : 'rgba(101,232,255,0.22)'
        g.fillRect(i * 5, 11 - h / 2, 2, h)
      }
    }
    draw()
    if (!live) return
    const id = window.setInterval(() => {
      hist.shift()
      hist.push(Math.min(1, ctl.micLevel() ?? 0))
      draw()
    }, 66)
    return () => clearInterval(id)
  }, [ctl, live])
  return <canvas ref={ref} aria-hidden="true" />
}

export function Listening({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const live = view.state === 'LISTENING' && view.mic === 'LIVE'
  const vs = view.voice.status
  const listenNote = vs === 'listening' ? 'Listening… speak your command.' : vs === 'denied' ? 'Speech recognition not allowed. Type your command.' : vs === 'unavailable' ? 'Voice input unavailable. Type your command.' : 'Waiting for your command…'
  const [t1, t2] = {
    STANDBY: ['STANDBY', `Double-clap or press ${keys('⌘⌥J')} to wake.`],
    LISTENING: ['LISTENING MODE', listenNote],
    PROCESSING: ['PROCESSING', 'Working on your request…'],
    SPEAKING: ['SPEAKING', 'Replying aloud.'],
    ERROR: ['ERROR', view.response?.text ?? 'Something went wrong.']
  }[view.state]
  return (
    <div className="hud-el listen">
      <button className={`mic-orb ${view.state !== 'STANDBY' ? 'on' : ''}`} onClick={() => ctl.toggleListening()} aria-label={view.state === 'STANDBY' ? 'Wake FRIDAY' : 'Put FRIDAY to sleep'} aria-pressed={view.state !== 'STANDBY'}>
        <MicIcon />
      </button>
      <div className="meta hide-in-focus">
        <LevelBars ctl={ctl} live={live} />
        <div className="t1">{t1}</div>
        <div className="t2">{t2}</div>
      </div>
    </div>
  )
}

export function CommandInput({ view, ctl, inputRef }: { view: HudView; ctl: Controller; inputRef: React.RefObject<HTMLTextAreaElement | null> }): React.JSX.Element {
  const [text, setText] = useState('')
  const busy = view.state === 'PROCESSING'
  const send = (): void => {
    if (ctl.submit(text)) setText('')
  }
  return (
    <div className="hud-el cmd">
      <div className="plate">
        <div className="in">
          <MicIconButton ctl={ctl} view={view} />
          <textarea
            ref={inputRef}
            value={text}
            rows={1}
            placeholder="Ask FRIDAY anything..."
            aria-label="Command"
            spellCheck={false}
            onChange={(e) => {
              setText(e.target.value)
              ctl.touch()
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                send()
              }
            }}
          />
          <span className="sep" />
          <button className="icon-btn" onClick={send} disabled={!text.trim() || busy} aria-label="Send command">
            <SendIcon />
          </button>
        </div>
      </div>
    </div>
  )
}

function MicIconButton({ ctl, view }: { ctl: Controller; view: HudView }): React.JSX.Element {
  return (
    <button className="icon-btn" onClick={() => ctl.toggleListening()} aria-label={view.state === 'STANDBY' ? 'Wake FRIDAY' : 'Put FRIDAY to sleep'}>
      <MicIcon />
    </button>
  )
}

export function Heard({ view }: { view: HudView }): React.JSX.Element | null {
  if (!view.voice.heard || view.confirm) return null
  return (
    <div className="reply heard" aria-live="polite">
      <span className="tag">HEARD</span>
      {view.voice.heard}
    </div>
  )
}

export function Reply({ view }: { view: HudView }): React.JSX.Element | null {
  const [shown, setShown] = useState<number | null>(null)
  const at = view.response?.at ?? null
  useEffect(() => {
    setShown(at)
    if (at === null) return
    const id = window.setTimeout(() => setShown(null), 14000)
    return () => clearTimeout(id)
  }, [at])
  if (!view.response || shown !== view.response.at || view.confirm || view.voice.heard) return null
  return (
    <div className={`reply ${view.response.ok ? '' : 'bad'}`} role="status" aria-live="polite">
      <span className="tag">{view.response.ok ? 'FRIDAY' : 'NOTICE'}</span>
      {view.response.text}
    </div>
  )
}

export function ConfirmBar({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element | null {
  const c = view.confirm
  if (!c) return null
  const strong = c.tier === 'STRONG'
  return (
    <div className="confirm" role="alertdialog" aria-label="Confirmation required">
      <div className="txt">
        <b>{strong ? 'AUTHENTICATION REQUIRED' : 'CONFIRMATION REQUIRED'}</b>
        {c.summary}
      </div>
      <button className="btn" onClick={() => ctl.answerConfirm(false)}>DENY</button>
      <button className="btn go" onClick={() => ctl.answerConfirm(true)}>{strong ? 'TOUCH ID' : 'CONFIRM'}</button>
    </div>
  )
}

export function LockBanner({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element | null {
  if (!view.lock.locked || view.kill.active) return null
  return (
    <div className="kill lockbar" role="alert">
      <span>LOCKED · TOUCH ID REQUIRED</span>
      <button className="btn" onClick={() => ctl.unlock()}>UNLOCK</button>
    </div>
  )
}

export function KillBanner({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element | null {
  if (!view.kill.active) return null
  return (
    <div className="kill" role="alert">
      <span>KILL SWITCH ACTIVE · NETWORK SEVERED</span>
      <button className="btn" onClick={() => ctl.resetKill()}>RE-ENABLE (TOUCH ID)</button>
    </div>
  )
}

export function ActivityPanel({ view, open, onClose }: { view: HudView; open: boolean; onClose: () => void }): React.JSX.Element {
  const fmt = (t: number): string => new Date(t).toLocaleTimeString('en-GB', { hour12: false })
  return (
    <aside className="panel" hidden={!open} role="dialog" aria-label="Recent activity">
      <header>
        <span>ACTIVITY</span>
        <button className="icon-btn" onClick={onClose} aria-label="Close activity">
          <CloseIcon />
        </button>
      </header>
      {view.activity.length === 0 ? (
        <div className="empty">Nothing yet. Commands, replies and events appear here.</div>
      ) : (
        <ol>
          {view.activity.map((a) => (
            <li key={a.id} className={a.kind}>
              <div className="m">
                <span>{a.kind.toUpperCase()}</span>
                <span>{fmt(a.at)}</span>
              </div>
              {a.text}
            </li>
          ))}
        </ol>
      )}
    </aside>
  )
}

const ago = (t: number): string => {
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  return s < 10 ? 'now' : s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`
}

/** Real link readout: round-trip time to the brain, its model, outbound policy, and the Mac's load and memory. */
export function NetworkReadout({ view }: { view: HudView }): React.JSX.Element {
  const e = view.egress
  const s = view.sys
  const up = view.net.started ? Math.max(0, Math.floor((Date.now() / 1000 - view.net.started) / 60)) : null
  return (
    <section className="netread hide-in-focus" aria-label="Network">
      <h3>NETWORK</h3>
      <dl>
        <dt>LATENCY</dt>
        <dd>{view.brain === 'ONLINE' && view.net.latencyMs !== null ? `${view.net.latencyMs} ms` : '—'}</dd>
        <dt>BRAIN UP</dt>
        <dd>{up === null || view.brain !== 'ONLINE' ? '—' : up < 60 ? `${up} min` : `${Math.floor(up / 60)} h ${up % 60} min`}</dd>
        <dt>MODEL</dt>
        <dd>{view.net.provider && view.brain === 'ONLINE' ? view.net.provider.replace('ollama:', '').replace('anthropic:', '') : '—'}</dd>
        <dt>EGRESS</dt>
        <dd>{e ? (e.severed ? 'SEVERED' : e.hosts === 0 ? 'SEALED' : `${e.hosts} HOST${e.hosts > 1 ? 'S' : ''}`) : '—'}</dd>
        {s && (
          <>
            <dt>LOAD</dt>
            <dd>{s.load.toFixed(2)} · MEM {Math.round(s.memUsedPct)}%</dd>
          </>
        )}
      </dl>
    </section>
  )
}

/** The last few real events, newest first. Click to open the full list. */
export function ActivityList({ view, open, onToggle }: { view: HudView; open: boolean; onToggle: () => void }): React.JSX.Element {
  const [, tick] = useState(0)
  useEffect(() => {
    const id = window.setInterval(() => tick((n) => n + 1), 30000)
    return () => clearInterval(id)
  }, [])
  const rows = view.activity.slice(0, 3)
  return (
    <section className="hud-el activity-list hide-in-focus" aria-label="Recent activity">
      <button className="al-head" onClick={onToggle} aria-expanded={open}>
        <span>ACTIVITY</span>
        <span className={`chev ${open ? 'up' : ''}`} aria-hidden="true">⌃</span>
      </button>
      {rows.length === 0 ? (
        <div className="al-empty">Nothing yet.</div>
      ) : (
        <ul>
          {rows.map((a) => (
            <li key={a.id} className={a.kind}>
              <i className="al-dot" />
              <span className="al-txt">{a.text}</span>
              <span className="al-t">{ago(a.at)}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="al-hint">Press <kbd>{keys('⌘K')}</kbd> to open command palette</div>
    </section>
  )
}
