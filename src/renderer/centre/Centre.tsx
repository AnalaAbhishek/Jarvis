import { useEffect, useState } from 'react'
import type { Controller, HudView } from '../core/controller'
import { TASK_DONE, type CentrePage } from '../core/centreTypes'
import { CommandInput, Heard, KillBanner, Listening, LockBanner, Reply } from '../ui/parts'
import { Workspace } from '../ui/workspace'
import { ago, bps, bytes, clock, deviceLabel, taskTone, uptime, type Tone } from './format'
import { Page } from './pages'
import { Spark } from './Spark'

export const NAV: Array<{ id: CentrePage; label: string }> = [
  { id: 'home', label: 'HOME' },
  { id: 'autopilot', label: 'AUTOPILOT' },
  { id: 'chat', label: 'AI CHAT' },
  { id: 'voice', label: 'VOICE' },
  { id: 'research', label: 'RESEARCH' },
  { id: 'browser', label: 'BROWSER' },
  { id: 'apps', label: 'APPS' },
  { id: 'files', label: 'FILES' },
  { id: 'tasks', label: 'TASKS' },
  { id: 'calendar', label: 'CALENDAR' },
  { id: 'comms', label: 'COMMS' },
  { id: 'dev', label: 'DEVELOPER' },
  { id: 'system', label: 'SYSTEM' },
  { id: 'settings', label: 'SETTINGS' }
]

function Chip({ k, v, tone }: { k: string; v: string; tone: Tone }): React.JSX.Element {
  return (
    <span className={`chip ${tone}`}>
      <i>{k}</i>
      <b>{v}</b>
    </span>
  )
}

function useClock(): Date {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(id)
  }, [])
  return now
}

const STATE_LABEL: Record<string, string> = { STANDBY: 'STANDBY', LISTENING: 'LISTENING', PROCESSING: 'THINKING', SPEAKING: 'SPEAKING', ERROR: 'ERROR' }

function TopBar({ view }: { view: HudView }): React.JSX.Element {
  const now = useClock()
  const h = view.health
  const on = view.brain === 'ONLINE'
  const executing = view.state === 'PROCESSING' && view.steps.some((s) => s.status === 'running')
  const label = view.kill.active ? 'KILL SWITCH' : executing ? 'EXECUTING' : STATE_LABEL[view.state] ?? view.state
  return (
    <header className="topbar">
      <div className="ident">
        <h1>FRIDAY</h1>
        <span className={`state ${view.state.toLowerCase()} ${view.kill.active ? 'bad' : ''}`}>{label}</span>
      </div>
      <div className="chips" aria-label="System status">
        <Chip k="BRAIN" v={on ? `ONLINE${view.net.latencyMs !== null ? ` · ${view.net.latencyMs} ms` : ''}` : 'OFFLINE'} tone={on ? 'ok' : 'bad'} />
        <Chip k="MODEL" v={h?.model.name ?? (on ? 'NONE' : '—')} tone={h?.model.name ? 'ok' : on ? 'warn' : 'off'} />
        <Chip k="VOICE" v={!h ? '—' : !h.voice.available ? 'NO KEY' : h.voice.enabled ? (h.voice.speaking ? 'SPEAKING' : 'ON') : 'MUTED'} tone={!h ? 'off' : h.voice.available && h.voice.enabled ? 'ok' : 'off'} />
        <Chip k="AUTOPILOT" v={!h ? '—' : h.autopilot.on ? `ON${h.autopilot.unread_brief ? ' · BRIEF READY' : ''}` : h.autopilot.unread_brief ? 'OFF · BRIEF READY' : 'OFF'} tone={!h ? 'off' : h.autopilot.on ? 'ok' : h.autopilot.unread_brief ? 'warn' : 'off'} />
        <Chip k="KILL" v={view.kill.active ? 'ACTIVE' : h ? (h.kill.configured ? 'ARMED' : 'NOT SET') : '—'} tone={view.kill.active ? 'bad' : h ? (h.kill.configured ? 'ok' : 'warn') : 'off'} />
      </div>
      <div className="clock" aria-label="Local time">{clock(now)}</div>
    </header>
  )
}

function Panel({ title, tag, onOpen, children }: { title: string; tag?: string; onOpen?: () => void; children: React.ReactNode }): React.JSX.Element {
  return (
    <section className="cc-panel" aria-label={title}>
      <header>
        <span className="ttl">{title}</span>
        {tag && <span className="tag">{tag}</span>}
        {onOpen && <button className="more" onClick={onOpen} aria-label={`Open ${title}`} title={`Open ${title}`}>OPEN ›</button>}
      </header>
      <div className="body">{children}</div>
    </section>
  )
}

function Row({ k, v, tone = 'ok' }: { k: string; v: string; tone?: Tone }): React.JSX.Element {
  return (
    <div className="row">
      <span className="k">{k}</span>
      <span className={`v ${tone}`}>{v}</span>
    </div>
  )
}

function Diagnostics({ view }: { view: HudView }): React.JSX.Element {
  const h = view.health
  const on = view.brain === 'ONLINE'
  return (
    <Panel title="DIAGNOSTICS" tag={!on ? 'OFFLINE' : h ? (h.warnings.some((w) => w.level === 'warn') ? 'ATTENTION' : 'NOMINAL') : 'READING'}>
      {!on && <p className="note bad">The brain is not running, so nothing below is live. Start it: npm run brain</p>}
      {on && !h && <p className="note">Waiting for the brain's first health report…</p>}
      {h && (
        <>
          <Row k="MODEL" v={h.model.name ? `${h.model.name}${h.model.cloud ? ' · cloud' : ' · local'}` : 'none connected'} tone={h.model.name ? 'ok' : 'warn'} />
          <Row k="VOICE" v={!h.voice.available ? 'no Fish key' : h.voice.enabled ? 'on' : 'muted'} tone={h.voice.available && h.voice.enabled ? 'ok' : 'off'} />
          <Row k="TELEGRAM" v={h.telegram.linked ? `linked · ${h.telegram.user ?? ''}` : h.telegram.token ? 'token only' : 'not set up'} tone={h.telegram.linked ? 'ok' : 'off'} />
          <Row k="KILL SWITCH" v={h.kill.active ? 'ACTIVE' : h.kill.configured ? 'armed' : 'no phrase set'} tone={h.kill.active ? 'bad' : h.kill.configured ? 'ok' : 'warn'} />
          <Row k="NETWORK GUARD" v={h.egress.severed ? 'SEVERED' : `${h.egress.hosts} hosts allowed`} tone={h.egress.severed ? 'bad' : 'ok'} />
          {h.warnings.length > 0 && (
            <ul className="warns" aria-label="Warnings">
              {h.warnings.map((w) => (
                <li key={w.text} className={w.level}>{w.text}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </Panel>
  )
}

function Meter({ label, value, pct, tone, spark, sparkMax }: { label: string; value: string; pct?: number; tone?: Tone; spark?: number[]; sparkMax?: number }): React.JSX.Element {
  return (
    <div className="meter">
      <div className="top">
        <span className="k">{label}</span>
        <span className={`v ${tone ?? 'ok'}`}>{value}</span>
      </div>
      {typeof pct === 'number' && <div className="bar"><i style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} className={pct > 90 ? 'hot' : ''} /></div>}
      {spark && <Spark data={spark} max={sparkMax} label={label} />}
    </div>
  )
}

function Monitor({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const s = view.system
  const hist = view.history
  return (
    <Panel title="SYSTEM MONITOR" tag={s ? 'LIVE · 3 s' : view.brain === 'ONLINE' ? 'READING' : 'OFFLINE'} onOpen={() => ctl.setPage('system')}>
      {!s && <p className={`note ${view.brain === 'ONLINE' ? '' : 'bad'}`}>{view.brain === 'ONLINE' ? 'Reading this Mac…' : 'No live numbers while the brain is offline.'}</p>}
      {s && (
        <>
          <Meter label="CPU" value={s.cpu ? `${s.cpu.pct.toFixed(0)}%` : 'unavailable'} pct={s.cpu?.pct} tone={s.cpu ? 'ok' : 'off'} spark={hist.cpu} sparkMax={100} />
          <Meter label={`MEMORY${s.mem?.approx ? ' ≈' : ''}`} value={s.mem ? `${s.mem.pct.toFixed(0)}% · ${bytes(s.mem.used)} / ${bytes(s.mem.total)}` : 'unavailable'} pct={s.mem?.pct} tone={s.mem ? 'ok' : 'off'} spark={hist.mem} sparkMax={100} />
          <Meter label="DISK" value={s.disk ? `${s.disk.pct.toFixed(0)}% · ${bytes(s.disk.free)} free` : 'unavailable'} pct={s.disk?.pct} tone={s.disk ? (s.disk.pct > 90 ? 'warn' : 'ok') : 'off'} />
          <Meter label="NETWORK ↓" value={s.net ? bps(s.net.down_bps) : 'unavailable'} tone={s.net ? 'ok' : 'off'} spark={hist.down} />
          <Meter label="NETWORK ↑" value={s.net ? bps(s.net.up_bps) : 'unavailable'} tone={s.net ? 'ok' : 'off'} spark={hist.up} />
          <Row k="BATTERY" v={s.battery ? `${s.battery.pct}% · ${s.battery.state}${s.battery.remaining ? ` · ${s.battery.remaining}` : ''}` : 'none (desktop Mac)'} tone={s.battery ? (s.battery.pct < 20 && !s.battery.on_ac ? 'warn' : 'ok') : 'off'} />
          <Row k="UPTIME" v={uptime(s.uptime_s)} />
          <Row k="PROCESSES" v={s.processes ? String(s.processes.count) : 'unavailable'} tone={s.processes ? 'ok' : 'off'} />
          <Row k="GPU · TEMP" v="unavailable (needs sudo)" tone="off" />
        </>
      )}
    </Panel>
  )
}

function TasksPanel({ view, ctl, onPick }: { view: HudView; ctl: Controller; onPick: (id: string) => void }): React.JSX.Element {
  const active = view.tasks.filter((t) => !TASK_DONE.includes(t.state))
  const recent = view.tasks.filter((t) => TASK_DONE.includes(t.state)).slice(0, 5)
  const rows = [...active, ...recent]
  return (
    <Panel title="TASKS" tag={active.length ? `${active.length} ACTIVE` : 'IDLE'} onOpen={() => ctl.setPage('tasks')}>
      {rows.length === 0 && <p className="note">Nothing has run yet. Ask FRIDAY something and every step shows up here as it really happens.</p>}
      <ul className="tasks">
        {rows.map((t) => {
          const running = t.steps.find((s) => s.status === 'running')
          return (
            <li key={t.id}>
              <button onClick={() => onPick(t.id)} title="Open details">
                <span className={`st ${taskTone(t)}`}>{t.state.replace(/_/g, ' ')}</span>
                <span className="tx">{t.text}</span>
                <span className="meta">
                  {!TASK_DONE.includes(t.state) && running ? `now: ${running.summary ?? running.tool}` : `${t.steps.length} step${t.steps.length === 1 ? '' : 's'}`} · {deviceLabel(t.device)} · {ago(t.created)}
                </span>
              </button>
            </li>
          )
        })}
      </ul>
    </Panel>
  )
}

function Approvals({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const c = view.confirm
  const [busy, setBusy] = useState<string | null>(null)
  useEffect(() => setBusy(null), [c?.id])
  const strong = c?.tier === 'STRONG'
  const answer = (ok: boolean): void => {
    if (!c || busy === c.id) return // one answer per request: no double clicks
    setBusy(c.id)
    ctl.answerConfirm(ok)
  }
  return (
    <Panel title="APPROVALS" tag={c ? 'WAITING' : 'NONE'}>
      {!c && <p className="note">Nothing is waiting for you. FRIDAY asks here before it does anything that needs your approval.</p>}
      {c && (
        <div className="approval" role="alertdialog" aria-label="Approval required">
          <b>{strong ? 'TOUCH ID REQUIRED' : 'APPROVAL REQUIRED'}</b>
          <p>{c.summary}</p>
          <div className="btns">
            <button className="cc-btn" disabled={busy === c.id} onClick={() => answer(false)}>REJECT</button>
            <button className="cc-btn go" disabled={busy === c.id} onClick={() => answer(true)}>{busy === c.id ? 'SENDING…' : strong ? 'TOUCH ID' : 'APPROVE'}</button>
          </div>
        </div>
      )}
    </Panel>
  )
}

function Dock({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  return (
    <nav className="dock" aria-label="Workspaces">
      {NAV.map((n) => (
        <button key={n.id} className={view.page === n.id ? 'on' : ''} aria-current={view.page === n.id ? 'page' : undefined} onClick={() => ctl.setPage(n.id)} title={`Open ${n.label}`}>
          {n.label}
        </button>
      ))}
    </nav>
  )
}

export function Centre({ view, ctl, inputRef }: { view: HudView; ctl: Controller; inputRef: React.RefObject<HTMLTextAreaElement | null> }): React.JSX.Element {
  const [selected, setSelected] = useState<string | null>(null)
  const pick = (id: string): void => {
    setSelected(id)
    ctl.setPage('tasks')
  }
  const kind = view.page === 'research' ? 'research' : view.page === 'files' ? 'files' : view.page === 'dev' ? 'coding' : null
  // These three pages show the existing workspace once the brain has sent its real data; until then (or offline) they say so.
  const workspacePage = kind !== null && view.workspace?.kind === kind
  return (
    <div className={`centre page-${view.page}`} data-accent={view.settings?.accent ?? 'cyan'} data-density={view.settings?.density ?? 'comfortable'} data-anim={view.settings?.animation ?? 'full'}>
      <TopBar view={view} />
      <aside className="col left">
        <Diagnostics view={view} />
        <Monitor view={view} ctl={ctl} />
      </aside>
      <aside className="col right">
        <TasksPanel view={view} ctl={ctl} onPick={pick} />
        <Approvals view={view} ctl={ctl} />
      </aside>
      {view.page !== 'home' && !workspacePage && (
        <section className="cpage" aria-label={view.page}>
          <Page view={view} ctl={ctl} selected={selected} onSelect={setSelected} />
        </section>
      )}
      {workspacePage && <Workspace view={view} ctl={ctl} />}
      {view.notice && <div className="notice" role="status">{view.notice}</div>}
      <Dock view={view} ctl={ctl} />
      <Listening view={view} ctl={ctl} />
      <Reply view={view} />
      <Heard view={view} />
      <KillBanner view={view} ctl={ctl} />
      <LockBanner view={view} ctl={ctl} />
      <CommandInput view={view} ctl={ctl} inputRef={inputRef} />
    </div>
  )
}
