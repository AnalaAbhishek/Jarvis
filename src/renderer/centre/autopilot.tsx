import { useEffect, useState } from 'react'
import type { Controller, HudView } from '../core/controller'
import type { ApOrder } from '../core/centreTypes'
import { ago } from './format'

const DAYS = ['M', 'T', 'W', 'T', 'F', 'S', 'S']
const when = (t: number): string => new Date(t * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit', hour12: false })
const EVERY = [15, 30, 60, 120, 240, 480, 1440]
const everyLabel = (m: number): string => (m >= 1440 ? 'once a day' : m >= 60 ? `every ${m / 60} h` : `every ${m} min`)

function Toggle({ on, onChange, disabled, label }: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean; label: string }): React.JSX.Element {
  return (
    <button role="switch" aria-checked={on} aria-label={label} className={`st-toggle ${on ? 'on' : ''}`} disabled={disabled} onClick={() => onChange(!on)}>
      <i />
      <span>{on ? 'ON' : 'OFF'}</span>
    </button>
  )
}

function Order({ o, master, ctl, busy }: { o: ApOrder; master: boolean; ctl: Controller; busy: boolean }): React.JSX.Element {
  const s = o.schedule
  const [at, setAt] = useState(s.type === 'daily' ? s.at : '')
  useEffect(() => setAt(s.type === 'daily' ? s.at : ''), [s.type === 'daily' ? s.at : ''])
  return (
    <div className={`ap-order ${o.enabled ? 'on' : ''}`}>
      <div className="ap-top">
        <div>
          <b>{o.title}</b>
          <p>{o.description}</p>
        </div>
        <Toggle label={`Enable ${o.title}`} on={o.enabled} disabled={busy} onChange={(v) => ctl.setAutopilotOrder(o.id, { enabled: v })} />
      </div>
      <div className="ap-sched">
        {s.type === 'daily' ? (
          <>
            <label>AT <input type="time" className="st-txt" value={at} aria-label={`${o.title} time`} onChange={(e) => setAt(e.target.value)} onBlur={() => at && at !== s.at && ctl.setAutopilotOrder(o.id, { at })} /></label>
            <span className="ap-days" role="group" aria-label="Days">
              {DAYS.map((d, i) => {
                const on = s.days.includes(i)
                return (
                  <button key={i} className={on ? 'on' : ''} aria-pressed={on} disabled={busy || (on && s.days.length === 1)} title={on && s.days.length === 1 ? 'At least one day' : undefined} onClick={() => ctl.setAutopilotOrder(o.id, { days: on ? s.days.filter((x) => x !== i) : [...s.days, i] })}>{d}</button>
                )
              })}
            </span>
          </>
        ) : (
          <label>RUN <select className="st-sel" value={s.every_min} aria-label={`${o.title} interval`} onChange={(e) => ctl.setAutopilotOrder(o.id, { every_min: Number(e.target.value) })}>
            {[...new Set([...EVERY, s.every_min])].sort((a, b) => a - b).map((m) => <option key={m} value={m}>{everyLabel(m)}</option>)}
          </select></label>
        )}
        <label>MAX / DAY <input type="number" min={1} max={48} className="st-txt" style={{ minWidth: 64, width: 64 }} value={o.cap} aria-label={`${o.title} daily cap`} onChange={(e) => e.target.value && ctl.setAutopilotOrder(o.id, { cap: Number(e.target.value) })} /></label>
        <button className="cc-btn" disabled={busy} onClick={() => ctl.runAutopilotOrder(o.id)} title="Run once now (does not count toward the daily cap)">RUN NOW</button>
      </div>
      <em>{o.last_run ? `last ran ${ago(o.last_run)}` : 'has not run yet'} · {o.runs_today} of {o.cap} runs today{!master && o.enabled ? ' · waiting: autopilot is OFF' : ''}</em>
    </div>
  )
}

export function AutopilotPage({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const a = view.autopilot
  const r = view.autopilotResult
  const [shown, setShown] = useState(false)
  useEffect(() => {
    if (!r) return
    setShown(true)
    const id = window.setTimeout(() => setShown(false), 7000)
    return () => clearTimeout(id)
  }, [r])
  if (view.brain !== 'ONLINE') return <div className="ap"><h2>AUTOPILOT</h2><p className="note bad">The brain is offline, so autopilot cannot run. Start it: npm run brain</p></div>
  if (!a) return <div className="ap"><h2>AUTOPILOT</h2><p className="note">Reading autopilot…</p></div>
  const b = a.brief
  const busy = false
  return (
    <div className="ap">
      <header className="ap-head">
        <h2>AUTOPILOT AND BRIEFING</h2>
        {r && shown && <span className={`st-fb ${r.ok ? 'ok' : 'bad'}`} role="status">{r.ok ? '✓' : '✕'} {r.reason}</span>}
      </header>

      <section className={`ap-master ${a.master ? 'on' : ''}`}>
        <div>
          <b>AUTOPILOT IS {a.master ? 'ON' : 'OFF'}</b>
          <p>{a.master ? 'Enabled standing orders below now run by themselves on their schedule, even when you are away (while this Mac is awake and FRIDAY is running).' : 'Nothing runs by itself. Turn it on when you are ready; each order below is also its own switch.'}</p>
          <p className="ap-small">Today every order only reads and reports. None can send email, pay, change the website or delete anything: those stay behind your approval. The kill switch stops autopilot at once.</p>
        </div>
        <Toggle label="Autopilot" on={a.master} onChange={(v) => ctl.setAutopilotMaster(v)} />
      </section>

      <section>
        <h4>YOUR BRIEF {a.unread && <i className="ap-new">NEW</i>}</h4>
        {!b && <p className="note">No brief yet. Press BRIEF ME NOW, or turn on the morning brief and it will be waiting for you.</p>}
        {b && (
          <div className="ap-brief">
            <p>{b.text}</p>
            {b.attention.length > 0 && <ul>{b.attention.map((x) => <li key={x}>{x}</li>)}</ul>}
            <em>Prepared {when(b.generated)} · covers since {when(b.since)} · counted from the action log, not written by a model</em>
          </div>
        )}
        <div className="ap-btns">
          <button className="cc-btn go" onClick={() => ctl.briefNow()}>BRIEF ME NOW</button>
          <button className="cc-btn" disabled={!b} onClick={() => ctl.speakBrief()} title="Read the latest brief aloud in FRIDAY's voice">READ ALOUD</button>
        </div>
      </section>

      <section>
        <h4>STANDING ORDERS</h4>
        {a.orders.map((o) => <Order key={o.id} o={o} master={a.master} ctl={ctl} busy={busy} />)}
      </section>

      <section>
        <h4>JOURNAL: EVERYTHING AUTOPILOT HAS DONE</h4>
        {a.journal.length === 0 && <p className="note">Nothing yet. Every run, by schedule or by hand, is recorded here and in the tamper-evident action log.</p>}
        <ul className="ap-journal">
          {a.journal.map((e, i) => (
            <li key={i} className={e.ok ? '' : 'bad'}>
              <span className="mark">{e.ok ? '✓' : '✕'}</span>
              <span><b>{e.title}</b> {e.manual && <i>by hand</i>}<em>{e.summary || 'ran'}</em>{e.notified && <em>sent to Telegram</em>}{e.notify_error && <em className="bad">alert failed: {e.notify_error}</em>}</span>
              <time>{when(e.ts)}</time>
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h4>HOW MUCH FRIDAY MAY DO ON ITS OWN</h4>
        <ol className="ap-ladder">
          <li className="live"><b>1 · OBSERVE</b> Read your files, the system and its own history, and report. <em>Live now (the orders above).</em></li>
          <li><b>2 · PREPARE</b> Draft emails, queue leads, write reports for your review. <em>Not built yet.</em></li>
          <li><b>3 · ACT ON A STANDING ORDER</b> Do exactly what you wrote down, within a daily cap, and report. <em>Framework is here; no external action is connected yet.</em></li>
          <li className="never"><b>4 · NEVER ALONE</b> Paying or refunding money, contracts, price changes, production deploys, deleting data, accepting terms, impersonating you. <em>Always asks you.</em></li>
        </ol>
        <ul className="missing">
          <li>Autopilot runs only while this Mac is awake and FRIDAY is running. Working while you are away for long needs an always-on home (a small server); that is not set up.</li>
        </ul>
      </section>
    </div>
  )
}
