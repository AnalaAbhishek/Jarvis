import { useRef, useState } from 'react'
import type { Controller, UiMode } from '../core/controller'

interface Item {
  mode: UiMode
  label: string
  icon: React.JSX.Element
}

const ic = (d: React.ReactNode): React.JSX.Element => (
  <g fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
    {d}
  </g>
)

// Only commands the application really supports. Each switches to a real mode with real data behind it.
export const WHEEL_ITEMS: Item[] = [
  { mode: 'research', label: 'RESEARCH', icon: ic(<><circle cx="-3" cy="-3" r="6" /><path d="M2 2l7 7" /></>) },
  { mode: 'coding', label: 'CODE', icon: ic(<path d="M-5 -6l-6 6 6 6M5 -6l6 6-6 6M2 -9l-4 18" />) },
  { mode: 'files', label: 'FILES', icon: ic(<path d="M-10 -6h7l3 3h10v13h-20z" />) },
  { mode: 'automation', label: 'AUTOMATE', icon: ic(<><rect x="-10" y="-8" width="20" height="13" rx="1" /><path d="M-4 9h8M0 5v4" /></>) },
  { mode: 'voice', label: 'VOICE', icon: ic(<><rect x="-3" y="-10" width="6" height="12" rx="3" /><path d="M-8 -1a8 8 0 0 0 16 0M0 7v5" /></>) },
  { mode: 'globe', label: 'GLOBE', icon: ic(<><circle r="10" /><path d="M-10 0h20M0 -10c-6 5-6 15 0 20M0 -10c6 5 6 15 0 20" /></>) }
]

const R1 = 78
const R2 = 168
const GAP = 2.2

function sector(i: number): string {
  const a0 = ((i * 60 - 90 - 30 + GAP) * Math.PI) / 180
  const a1 = ((i * 60 - 90 + 30 - GAP) * Math.PI) / 180
  const p = (r: number, a: number): string => `${(Math.cos(a) * r).toFixed(2)} ${(Math.sin(a) * r).toFixed(2)}`
  return `M ${p(R1, a0)} A ${R1} ${R1} 0 0 1 ${p(R1, a1)} L ${p(R2, a1)} A ${R2} ${R2} 0 0 0 ${p(R2, a0)} Z`
}

/**
 * The docked command wheel: always visible, six real commands around a COMMANDS hub that opens the palette.
 * Mouse (hover/click) and keyboard (arrows, Enter) driven. Alt+W moves keyboard focus here.
 */
export function DockedWheel({ ctl, current, onHub, svgRef }: { ctl: Controller; current: UiMode; onHub: () => void; svgRef: React.RefObject<SVGSVGElement | null> }): React.JSX.Element {
  const [active, setActive] = useState<number | null>(null)
  const idx = useRef(0)
  const choose = (i: number): void => ctl.setMode(WHEEL_ITEMS[i].mode === current ? 'assistant' : WHEEL_ITEMS[i].mode)
  return (
    <svg
      ref={svgRef}
      className="wheel dock"
      viewBox="-190 -190 380 380"
      role="menu"
      aria-label="Command wheel"
      tabIndex={0}
      onBlur={() => setActive(null)}
      onKeyDown={(e) => {
        const n = WHEEL_ITEMS.length
        if (e.key === 'ArrowRight' || e.key === 'ArrowDown') idx.current = (idx.current + 1) % n
        else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') idx.current = (idx.current + n - 1) % n
        else if (e.key === 'Enter' || e.key === ' ') {
          choose(idx.current)
          e.preventDefault()
          return
        } else return
        setActive(idx.current)
        e.preventDefault()
      }}
    >
      <circle r={R2 + 10} className="wheel-halo" />
      {WHEEL_ITEMS.map((it, i) => {
        const mid = ((i * 60 - 90) * Math.PI) / 180
        const lx = Math.cos(mid) * ((R1 + R2) / 2)
        const ly = Math.sin(mid) * ((R1 + R2) / 2)
        return (
          <g key={it.mode} role="menuitem" aria-label={it.label} className={`seg ${i === active ? 'on' : ''} ${it.mode === current ? 'cur' : ''}`} onMouseEnter={() => setActive(i)} onMouseLeave={() => setActive(null)} onClick={() => choose(i)}>
            <path d={sector(i)} />
            <g transform={`translate(${lx} ${ly - 9}) scale(0.9)`}>{it.icon}</g>
            <text x={lx} y={ly + 22} textAnchor="middle">{it.label}</text>
          </g>
        )
      })}
      <g className="hub" onClick={onHub} role="button" aria-label="Open command palette">
        <circle r={R1 - 12} />
        <circle r={R1 - 22} className="hub-in" />
        <text y="3" textAnchor="middle">COMMANDS</text>
      </g>
    </svg>
  )
}
