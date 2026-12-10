import { useState } from 'react'
import type { Controller, HudView } from '../core/controller'
import { TASK_DONE, type CentrePage, type TaskRec } from '../core/centreTypes'
import { ago, bps, bytes, deviceLabel, taskTone, uptime } from './format'
import { AutopilotPage } from './autopilot'
import { SettingsPage } from './settings'
import { Spark } from './Spark'
import { keys } from '../ui/keys'

const stamp = (t: number): string => new Date(t * 1000).toLocaleString([], { hour12: false })

// ---------------------------------------------------------------- Tasks: every task, with its real steps and result

function TasksPage({ view, ctl, selected, onSelect }: { view: HudView; ctl: Controller; selected: string | null; onSelect: (id: string | null) => void }): React.JSX.Element {
  const [filter, setFilter] = useState<'all' | 'active' | 'done' | 'failed'>('all')
  const list = view.tasks.filter((t) => (filter === 'all' ? true : filter === 'active' ? !TASK_DONE.includes(t.state) : filter === 'failed' ? t.state === 'FAILED' || t.state === 'NEEDS_USER' : t.state === 'COMPLETED'))
  const sel: TaskRec | undefined = view.tasks.find((t) => t.id === selected) ?? list[0]
  const hud = sel?.device === 'hud'
  const open = sel ? !TASK_DONE.includes(sel.state) : false
  return (
    <div className="tpage">
      <div className="tlist">
        <div className="filters" role="tablist" aria-label="Filter tasks">
          {(['all', 'active', 'done', 'failed'] as const).map((f) => (
            <button key={f} role="tab" aria-selected={filter === f} className={filter === f ? 'on' : ''} onClick={() => setFilter(f)}>{f.toUpperCase()}</button>
          ))}
        </div>
        {list.length === 0 && <p className="note">No tasks match. {view.tasks.length === 0 ? 'Ask FRIDAY for something and it appears here.' : ''}</p>}
        <ul>
          {list.map((t) => (
            <li key={t.id}>
              <button className={sel?.id === t.id ? 'on' : ''} onClick={() => onSelect(t.id)}>
                <span className={`st ${taskTone(t)}`}>{t.state.replace(/_/g, ' ')}</span>
                <span className="tx">{t.text}</span>
                <span className="meta">{deviceLabel(t.device)} · {ago(t.created)}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="tdetail">
        {!sel && <p className="note">Select a task to see what really happened.</p>}
        {sel && (
          <>
            <h3>{sel.text}</h3>
            <div className="facts">
              <span className={`st ${taskTone(sel)}`}>{sel.state.replace(/_/g, ' ')}</span>
              <span>FROM {deviceLabel(sel.device)}</span>
              <span>STARTED {stamp(sel.created)}</span>
              <span>UPDATED {ago(sel.updated)}</span>
              {sel.outcome && <span>OUTCOME {sel.outcome.toUpperCase()}</span>}
            </div>
            {sel.approval?.summary && <p className="note warn">Waiting for approval: {sel.approval.summary}</p>}
            <h4>STEPS THAT RAN ({sel.steps.length})</h4>
            {sel.steps.length === 0 && <p className="note">{open ? 'No tool has finished yet.' : 'This task used no tools: it was answered directly.'}</p>}
            <ol className="cc-steps">
              {sel.steps.map((s, i) => {
                const st = s.status ?? (s.ok ? 'done' : 'failed')
                return (
                  <li key={i} className={st}>
                    <span className="mark">{st === 'done' ? '✓' : st === 'failed' ? '✕' : '…'}</span>
                    <span className="nm">{s.summary || s.tool}</span>
                    {(s.evidence || s.error) && <em>{(s.error || s.evidence || '').slice(0, 160)}</em>}
                  </li>
                )
              })}
            </ol>
            {(sel.report || sel.reply) && (
              <>
                <h4>RESULT</h4>
                <pre className="result">{sel.reply || sel.report}</pre>
                {sel.reply && sel.report && <pre className="result dim">{sel.report}</pre>}
              </>
            )}
            <div className="btns">
              <button className="cc-btn" disabled={!open || hud} onClick={() => ctl.cancelTask(sel.id)} title={hud ? 'Commands typed at the Mac cannot be cancelled once started; the kill switch stops everything' : open ? 'Cancel this task' : 'Already finished'}>CANCEL TASK</button>
              {hud && open && <span className="note">Cannot be cancelled from here. The kill switch ({keys('⌘⌥⇧K')}) stops everything.</span>}
            </div>
          </>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- System monitor: the detailed view

function Big({ label, value, sub, spark, max, pct }: { label: string; value: string; sub?: string; spark?: number[]; max?: number; pct?: number }): React.JSX.Element {
  return (
    <div className="big">
      <span className="k">{label}</span>
      <b>{value}</b>
      {sub && <em>{sub}</em>}
      {typeof pct === 'number' && <div className="bar"><i style={{ width: `${Math.min(100, pct)}%` }} className={pct > 90 ? 'hot' : ''} /></div>}
      {spark && <Spark data={spark} max={max} label={label} />}
    </div>
  )
}

function SystemPage({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element {
  const s = view.system
  if (!s) return <div className="info"><h2>SYSTEM MONITOR</h2><p className={`note ${view.brain === 'ONLINE' ? '' : 'bad'}`}>{view.brain === 'ONLINE' ? 'Reading this Mac…' : 'The brain is offline, so there are no live measurements. Start it: npm run brain'}</p></div>
  const h = view.history
  return (
    <div className="syspage">
      <header>
        <h2>SYSTEM MONITOR</h2>
        <span className="tag">LIVE · every 3 s · read from macOS</span>
        <button className="cc-btn" onClick={() => ctl.refreshCentre()}>REFRESH NOW</button>
      </header>
      <div className="cc-grid">
        <Big label="CPU" value={s.cpu ? `${s.cpu.pct.toFixed(1)}%` : 'unavailable'} sub={s.cpu ? `user ${s.cpu.user}% · system ${s.cpu.sys}% · ${s.cores ?? '?'} cores` : s.errors.cpu} spark={h.cpu} max={100} pct={s.cpu?.pct} />
        <Big label="MEMORY (approx.)" value={s.mem ? `${s.mem.pct.toFixed(1)}%` : 'unavailable'} sub={s.mem ? `${bytes(s.mem.used)} of ${bytes(s.mem.total)}${s.swap ? ` · swap ${s.swap.used_mb.toFixed(0)} MB` : ''}` : s.errors.mem} spark={h.mem} max={100} pct={s.mem?.pct} />
        <Big label="STORAGE" value={s.disk ? `${s.disk.pct.toFixed(1)}%` : 'unavailable'} sub={s.disk ? `${bytes(s.disk.used)} used · ${bytes(s.disk.free)} free of ${bytes(s.disk.total)}` : s.errors.disk} pct={s.disk?.pct} />
        <Big label="NETWORK DOWNLOAD" value={s.net ? bps(s.net.down_bps) : 'unavailable'} sub={s.net ? `interface ${s.net.iface}` : s.errors.net} spark={h.down} />
        <Big label="NETWORK UPLOAD" value={s.net ? bps(s.net.up_bps) : 'unavailable'} spark={h.up} />
        <Big label="BATTERY" value={s.battery ? `${s.battery.pct}%` : 'none'} sub={s.battery ? `${s.battery.state}${s.battery.remaining ? ` · ${s.battery.remaining} remaining` : ''}${s.battery.on_ac ? ' · on AC' : ''}` : 'no battery reported (a desktop Mac)'} pct={s.battery?.pct} />
        <Big label="UPTIME" value={uptime(s.uptime_s)} sub={s.load ? `load average ${s.load.join(' · ')}` : undefined} />
        <Big label="PROCESSES" value={s.processes ? String(s.processes.count) : 'unavailable'} />
        <Big label="GPU" value="unavailable" sub={s.unavailable.gpu} />
        <Big label="TEMPERATURE" value="unavailable" sub={s.unavailable.temperature} />
      </div>
      {s.processes && (
        <table className="procs" aria-label="Busiest processes">
          <thead><tr><th>PID</th><th>PROCESS (BY CPU)</th><th>CPU %</th><th>MEM %</th></tr></thead>
          <tbody>{s.processes.top.map((p) => <tr key={p.pid}><td>{p.pid}</td><td>{p.name}</td><td>{p.cpu.toFixed(1)}</td><td>{p.mem.toFixed(1)}</td></tr>)}</tbody>
        </table>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- Chat: the real conversation

function ChatPage({ view }: { view: HudView }): React.JSX.Element {
  const items = view.activity.filter((a) => a.kind !== 'event').slice().reverse()
  return (
    <div className="info">
      <h2>AI CHAT</h2>
      <p className="note">The conversation so far this session. Type below to talk to FRIDAY; a spoken command appears here with a microphone mark.</p>
      <ul className="chat">
        {items.length === 0 && <li className="note">No messages yet.</li>}
        {items.map((a) => (
          <li key={a.id} className={a.kind}>
            <i>{a.kind === 'command' ? 'YOU' : a.kind === 'response' ? 'FRIDAY' : 'NOTICE'}</i>
            <span>{a.text}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

// ---------------------------------------------------------------- Pages that show real status and real actions, and say what is missing

interface Info {
  title: string
  intro: string
  facts?: (view: HudView) => Array<[string, string]>
  actions?: Array<{ label: string; command: string }>
  missing?: string[]
}

const INFO: Partial<Record<CentrePage, Info>> = {
  research: {
    title: 'RESEARCH',
    intro: 'FRIDAY searches the web and reads pages, and names its sources. Ask below, or use a button. Results appear here with their links.',
    facts: (v) => [['BRAIN', v.brain === 'ONLINE' ? 'online' : 'offline: start it with npm run brain']],
    actions: [{ label: 'TOP TECH NEWS TODAY', command: 'Search the web for the top technology news today and give me the sources' }],
    missing: ['Long multi-source reports: FRIDAY currently reads two or three sources and answers briefly.']
  },
  files: {
    title: 'FILES',
    intro: 'Browses Documents, Desktop, Downloads and Developer. Opening or reading a file asks first.',
    facts: (v) => [['STATUS', v.brain === 'ONLINE' ? 'waiting for the folder listing from the brain…' : 'brain offline: start it with npm run brain']]
  },
  dev: {
    title: 'DEVELOPER',
    intro: 'Shows a project\'s git status and files, and runs a project\'s own tests on request.',
    facts: (v) => [['STATUS', v.brain === 'ONLINE' ? 'waiting for the project status from the brain…' : 'brain offline: start it with npm run brain']],
    actions: [{ label: 'LIST MY PROJECTS', command: 'List my code projects' }, { label: 'RUN FRIDAY TESTS', command: 'Run the tests for FRIDAY' }],
    missing: ['GitHub repositories, deployment status and build history: not connected (needs your GitHub login).']
  },
  voice: {
    title: 'VOICE ASSISTANT',
    intro: 'FRIDAY listens on this Mac (wake word, double clap, on-device speech recognition) and answers in your Fish Audio voice.',
    facts: (v) => [
      ['MICROPHONE', v.mic],
      ['SPEECH RECOGNITION', v.voice.status],
      ['WAKE WORD', v.voiceWake === 'on' ? 'listening for “Hey Friday”' : v.voiceWake === 'denied' ? 'Speech Recognition not allowed (System Settings → Privacy & Security)' : v.voiceWake === 'unavailable' ? 'unavailable (see the activity log)' : v.settings.voiceWake ? 'starting (it listens while FRIDAY sleeps)' : 'off'],
      ['SPEAKING VOICE', v.health ? (v.health.voice.available ? (v.health.voice.enabled ? 'on' : 'muted') : 'off (no Fish key stored)') : 'unknown'],
      ['LAST HEARD', v.voice.heard || '—']
    ],
    missing: ['Live transcript history and interrupt-by-voice controls: planned for slice 4.']
  },
  browser: {
    title: 'BROWSER',
    intro: 'FRIDAY drives your own browser through commands: open a site, search, list and close the tabs it opened.',
    actions: [
      { label: 'LIST OPEN TABS', command: 'List my browser tabs' },
      { label: 'CLOSE TABS FRIDAY OPENED', command: 'Close the tabs you opened' }
    ],
    missing: ['Reading page contents and clicking inside pages (browser workflows): not built; Playwright is deferred.']
  },
  apps: {
    title: 'APPLICATIONS',
    intro: 'Each button sends a real command; FRIDAY opens the actual application.',
    actions: ['Google Chrome', 'Safari', 'Terminal', 'Notes', 'Calculator', 'Spotify', 'WhatsApp', 'Finder', 'System Settings'].map((a) => ({ label: a.toUpperCase(), command: `Open ${a}` }))
  },
  calendar: {
    title: 'CALENDAR & REMINDERS',
    intro: 'Reads today\'s events and your open reminders, and adds reminders.',
    actions: [
      { label: 'TODAY\'S EVENTS', command: 'What is on my calendar today?' },
      { label: 'OPEN REMINDERS', command: 'List my reminders' }
    ],
    missing: ['macOS must allow FRIDAY: System Settings → Privacy & Security → Automation → FRIDAY → Calendar and Reminders.', 'Creating or editing calendar events is not built.']
  },
  comms: {
    title: 'COMMUNICATION',
    intro: 'WhatsApp messages are sent from the Mac\'s WhatsApp app after your approval. Results can also reach your phone through Telegram.',
    facts: (v) => [
      ['TELEGRAM', v.health ? (v.health.telegram.linked ? `linked to ${v.health.telegram.user}` : 'not linked') : 'unknown']
    ],
    missing: ['FRIDAY cannot speak on calls yet: "call X" rings them and you talk yourself.', 'Reading WhatsApp messages: not built.', 'FRIDAY never impersonates you and tells people it is an AI.']
  },
}

function InfoPage({ cfg, view, ctl }: { cfg: Info; view: HudView; ctl: Controller }): React.JSX.Element {
  const [sent, setSent] = useState<string | null>(null)
  const busy = view.state === 'PROCESSING'
  return (
    <div className="info">
      <h2>{cfg.title}</h2>
      <p className="intro">{cfg.intro}</p>
      {cfg.facts && (
        <dl className="facts2">
          {cfg.facts(view).map(([k, v]) => (
            <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
          ))}
        </dl>
      )}
      {view.page === 'voice' && (
        <div className="acts">
          <button className="cc-btn" disabled={!view.health?.voice.available} onClick={() => ctl.setVoice(!(view.health?.voice.enabled ?? false))} title="Mute or unmute FRIDAY's spoken voice">{view.health?.voice.enabled ? 'MUTE VOICE' : 'UNMUTE VOICE'}</button>
          <button className="cc-btn" disabled={view.state !== 'SPEAKING'} onClick={() => ctl.stopSpeaking()} title="Cut FRIDAY off mid-sentence">STOP SPEAKING</button>
        </div>
      )}
      {cfg.actions && (
        <div className="acts">
          {cfg.actions.map((a) => (
            <button key={a.label} className="cc-btn" disabled={busy || view.brain !== 'ONLINE'} onClick={() => { setSent(a.command); ctl.submit(a.command) }} title={`Sends: “${a.command}”`}>{a.label}</button>
          ))}
        </div>
      )}
      {sent && <p className="note">Sent: “{sent}”. The answer appears under the reactor, in the task list and in AI Chat.</p>}
      {cfg.missing && cfg.missing.length > 0 && (
        <>
          <h4>NOT AVAILABLE YET</h4>
          <ul className="missing">{cfg.missing.map((m) => <li key={m}>{m}</li>)}</ul>
        </>
      )}
    </div>
  )
}

export function Page({ view, ctl, selected, onSelect }: { view: HudView; ctl: Controller; selected: string | null; onSelect: (id: string | null) => void }): React.JSX.Element {
  if (view.page === 'tasks') return <TasksPage view={view} ctl={ctl} selected={selected} onSelect={onSelect} />
  if (view.page === 'system') return <SystemPage view={view} ctl={ctl} />
  if (view.page === 'chat') return <ChatPage view={view} />
  if (view.page === 'settings') return <SettingsPage view={view} ctl={ctl} />
  if (view.page === 'autopilot') return <AutopilotPage view={view} ctl={ctl} />
  const cfg = INFO[view.page]
  return cfg ? <InfoPage cfg={cfg} view={view} ctl={ctl} /> : <div className="info"><h2>{view.page.toUpperCase()}</h2><p className="note">Nothing here yet.</p></div>
}
