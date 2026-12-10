/** A real-data sparkline: draws only the samples it is given (nothing when there are fewer than two). */
export function Spark({ data, max, label }: { data: number[]; max?: number; label: string }): React.JSX.Element {
  const w = 120
  const h = 26
  if (data.length < 2) return <svg className="spark" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${label}: collecting data`}><line x1="0" y1={h - 1} x2={w} y2={h - 1} className="base" /></svg>
  const top = max ?? Math.max(1, ...data)
  const pts = data.map((v, i) => `${((i / (data.length - 1)) * w).toFixed(1)},${(h - 1 - (Math.min(v, top) / top) * (h - 3)).toFixed(1)}`).join(' ')
  return (
    <svg className="spark" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${label}: last ${data.length} readings`}>
      <line x1="0" y1={h - 1} x2={w} y2={h - 1} className="base" />
      <polyline points={pts} />
    </svg>
  )
}
