import { useEffect, useMemo, useRef, useState } from 'react'
import type { Controller, HudView, UiMode } from '../core/controller'
import { UI_MODES } from '../core/controller'
import { keys } from './keys'

interface Cmd {
  id: string
  label: string
  hint?: string
  run: () => void
}

function score(label: string, q: string): number {
  const l = label.toLowerCase()
  const s = q.toLowerCase().trim()
  if (!s) return 1
  if (l.startsWith(s)) return 3
  if (l.includes(s)) return 2
  let i = 0
  for (const ch of l) if (ch === s[i]) i++
  return i === s.length ? 1 : 0
}

/** Command palette (Cmd/Ctrl+K). Lists only actions that exist and are currently possible. */
export function CommandPalette({ open, view, ctl, onClose, actions }: { open: boolean; view: HudView; ctl: Controller; onClose: () => void; actions: { showActivity: () => void; openWheel: () => void } }): React.JSX.Element | null {
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (open) {
      setQ('')
      setSel(0)
      inputRef.current?.focus()
    }
  }, [open])

  const cmds = useMemo<Cmd[]>(() => {
    const list: Cmd[] = []
    const asleep = view.state === 'STANDBY'
    if (view.kill.active) list.push({ id: 'reenable', label: 'Re-enable FRIDAY after kill switch', hint: 'Touch ID', run: () => ctl.resetKill() })
    list.push({ id: 'listen', label: asleep ? 'Wake FRIDAY and start listening' : view.state === 'SPEAKING' ? 'Stop speaking' : 'Stop listening and sleep', run: () => ctl.toggleListening() })
    const names: Record<UiMode, string> = { assistant: 'Assistant mode', focus: 'Focus mode', voice: 'Voice mode', research: 'Research mode', coding: 'Coding mode', automation: 'Automation mode', files: 'Open file browser', globe: 'Globe mode' }
    for (const m of UI_MODES) if (m !== view.mode) list.push({ id: `mode-${m}`, label: names[m], hint: m === 'focus' ? keys('⌘⇧F') : undefined, run: () => ctl.setMode(m) })
    list.push({ id: 'activity', label: 'Show activity', run: actions.showActivity })
    list.push({ id: 'wheel', label: 'Open command wheel', hint: '⌥W', run: actions.openWheel })
    if (view.lock.locked) list.push({ id: 'unlock', label: 'Unlock FRIDAY', hint: 'Touch ID', run: () => ctl.unlock() })
    list.push({ id: 'lock', label: view.lock.required ? 'Stop requiring Touch ID to use FRIDAY' : 'Require Touch ID to use FRIDAY', hint: 'Touch ID', run: () => ctl.setLock(!view.lock.required) })
    if (!view.kill.active) list.push({ id: 'kill', label: 'KILL SWITCH — sever network and stop everything', hint: keys('⌘⌥⇧K'), run: () => ctl.emergencyKill() })
    return list
  }, [view, ctl, actions])

  const ranked = useMemo(() => {
    const hits = cmds.map((c) => ({ c, s: score(c.label, q) })).filter((x) => x.s > 0).sort((a, b) => b.s - a.s).map((x) => x.c)
    const text = q.trim()
    if (text) hits.push({ id: 'ask', label: `Ask FRIDAY: “${text}”`, hint: '↵', run: () => ctl.submit(text) })
    return hits
  }, [cmds, q, ctl])

  if (!open) return null
  const go = (c: Cmd | undefined): void => {
    if (!c) return
    onClose()
    c.run()
  }
  return (
    <div className="palette-wrap" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-label="Command palette">
        <input
          ref={inputRef}
          value={q}
          placeholder="Type a command…"
          aria-label="Search commands"
          autoFocus
          role="combobox"
          aria-expanded="true"
          aria-controls="palette-list"
          spellCheck={false}
          onChange={(e) => {
            setQ(e.target.value)
            setSel(0)
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') setSel((s) => Math.min(ranked.length - 1, s + 1))
            else if (e.key === 'ArrowUp') setSel((s) => Math.max(0, s - 1))
            else if (e.key === 'Enter') go(ranked[sel])
            else if (e.key === 'Escape') onClose()
            else return
            e.preventDefault()
            e.stopPropagation()
          }}
        />
        <ul id="palette-list" role="listbox">
          {ranked.length === 0 && <li className="none">No matching commands.</li>}
          {ranked.map((c, i) => (
            <li key={c.id} role="option" aria-selected={i === sel} className={i === sel ? 'sel' : ''} onMouseEnter={() => setSel(i)} onClick={() => go(c)}>
              <span>{c.label}</span>
              {c.hint && <kbd>{c.hint}</kbd>}
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
