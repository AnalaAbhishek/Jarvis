import { useMemo } from 'react'

/** Sparse drifting particles done entirely in CSS (compositor-only transforms): no JavaScript runs per frame. */
export function Field(): React.JSX.Element {
  const dots = useMemo(
    () =>
      Array.from({ length: 36 }, (_, i) => ({
        x: (i * 0.618 * 100) % 100,
        y: (i * 0.381 * 100 + 17) % 100,
        s: 1 + (i % 3) * 0.5,
        d: 38 + ((i * 7) % 30),
        o: -((i * 5.3) % 40)
      })),
    []
  )
  return (
    <div className="field" aria-hidden="true">
      {dots.map((p, i) => (
        <i key={i} style={{ left: `${p.x}%`, top: `${p.y}%`, width: p.s, height: p.s, animationDuration: `${p.d}s, ${p.d / 4}s`, animationDelay: `${p.o}s, ${p.o}s` }} />
      ))}
    </div>
  )
}
