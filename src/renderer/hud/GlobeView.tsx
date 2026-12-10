import { useEffect, useRef, useState } from 'react'
import { GlobeScene, type GlobePoint } from './globe'

interface Label {
  label: string
  x: number
  y: number
  visible: boolean
}

/** Mounted only while globe mode is active, so the WebGL context exists only when it is needed. */
export default function GlobeView({ cx, cy, radius, points, onClose }: { cx: number; cy: number; radius: number; points: GlobePoint[]; onClose: () => void }): React.JSX.Element {
  const ref = useRef<HTMLCanvasElement>(null)
  const scene = useRef<GlobeScene | null>(null)
  const [labels, setLabels] = useState<Label[]>([])
  const [failed, setFailed] = useState(false)
  // The globe itself fills ~55% of the canvas (camera distance 4.6, fov 32).
  const canvasPx = Math.round(radius * 2 * 1.8)

  useEffect(() => {
    let g: GlobeScene
    try {
      g = new GlobeScene(ref.current!)
    } catch {
      setFailed(true)
      return
    }
    scene.current = g
    g.setSize(canvasPx, window.devicePixelRatio || 1)
    g.onLabels((l) => setLabels(l))
    g.start()
    const vis = (): void => (document.hidden ? g.stop() : g.start())
    document.addEventListener('visibilitychange', vis)
    return () => {
      document.removeEventListener('visibilitychange', vis)
      g.dispose()
      scene.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => scene.current?.setSize(canvasPx, window.devicePixelRatio || 1), [canvasPx])
  useEffect(() => scene.current?.setPoints(points), [points])

  const left = cx - canvasPx / 2
  const top = cy - canvasPx / 2
  return (
    <>
      <div className="globe" style={{ left, top, width: canvasPx, height: canvasPx }}>
        {failed ? <div className="globe-fail">3D rendering (WebGL) is unavailable on this display.</div> : <canvas ref={ref} aria-label="Interactive globe. Drag to rotate, scroll to zoom." />}
        {labels.filter((l) => l.visible).map((l) => (
          <span key={l.label} className="globe-label" style={{ left: l.x + 10, top: l.y - 6 }}>{l.label.toUpperCase()}</span>
        ))}
      </div>
      <div className="globe-cap">
        <div>{points.length ? `${points.length} POINT${points.length > 1 ? 'S' : ''} MARKED BY YOU` : 'DECORATIVE EARTH · NO LIVE FEEDS'}</div>
        <div className="sub">DAY / NIGHT FROM YOUR CLOCK · DRAG TO ROTATE · SCROLL TO ZOOM</div>
        <button className="btn" onClick={onClose}>RETURN TO REACTOR</button>
      </div>
    </>
  )
}
