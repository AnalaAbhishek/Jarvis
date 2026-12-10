import { useEffect, useRef, useState } from 'react'
import { coastlines, landDots, subsolar, toVec } from '../hud/earthData'

const TAU = Math.PI * 2
const SIZE = 210

interface Pt {
  label: string
  lat: number
  lon: number
}

const fmtLat = (v: number): string => `${Math.abs(v).toFixed(1)}°${v >= 0 ? 'N' : 'S'}`
const fmtLon = (v: number): string => `${Math.abs(v).toFixed(1)}°${v >= 0 ? 'E' : 'W'}`

/**
 * A small always-on Earth: land dots, coastlines, a real day/night terminator and two decorative orbit rings. Drawn on a
 * plain 2D canvas at ~24 FPS so it costs almost nothing. The readout beside it contains only real values.
 */
export function EarthPanel({ points, onOpen }: { points: Pt[]; onOpen: () => void }): React.JSX.Element {
  const ref = useRef<HTMLCanvasElement>(null)
  const pointsRef = useRef(points)
  pointsRef.current = points
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(id)
  }, [])

  useEffect(() => {
    const c = ref.current!
    const dpr = Math.min(2, window.devicePixelRatio || 1)
    c.width = SIZE * dpr
    c.height = SIZE * dpr
    const g = c.getContext('2d')!
    let dots: Float32Array | null = null
    let coast: Float32Array | null = null
    const boot = window.setTimeout(() => {
      dots = landDots(2.1)
      coast = coastlines()
    }, 60)
    const sunV = (): { x: number; y: number; z: number } => {
      const s = subsolar(new Date())
      return toVec(s.lat, s.lon)
    }
    let sun = sunV()
    let sunAt = performance.now()
    // Start facing the user's own longitude, estimated from the clock's UTC offset (no location is read).
    let yaw = -((-new Date().getTimezoneOffset() / 4) * Math.PI) / 180
    const pitch = 0.38
    const cp = Math.cos(pitch)
    const sp = Math.sin(pitch)
    const r = SIZE * 0.34
    const cx = SIZE / 2
    const cy = SIZE / 2
    let raf = 0
    let last = 0
    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches
    const draw = (now: number): void => {
      raf = requestAnimationFrame(draw)
      if (document.hidden || now - last < 42) return
      const dt = (now - last) / 1000
      last = now
      if (!reduce) yaw += Math.min(dt, 0.1) * 0.16
      if (now - sunAt > 30000) {
        sun = sunV()
        sunAt = now
      }
      const cy2 = Math.cos(yaw)
      const sy = Math.sin(yaw)
      g.setTransform(dpr, 0, 0, dpr, 0, 0)
      g.clearRect(0, 0, SIZE, SIZE)
      // far orbit halves, then the planet, then near orbit halves
      const ring = (rx: number, ry: number, tilt: number, back: boolean): void => {
        g.strokeStyle = 'rgba(101,232,255,0.28)'
        g.lineWidth = 0.8
        g.beginPath()
        g.ellipse(cx, cy, rx, ry, tilt, back ? Math.PI : 0, back ? TAU : Math.PI)
        g.stroke()
      }
      ring(r * 1.42, r * 0.36, -0.35, true)
      ring(r * 1.62, r * 0.46, 0.5, true)
      const body = g.createRadialGradient(cx - r * 0.3, cy - r * 0.3, r * 0.1, cx, cy, r)
      body.addColorStop(0, 'rgba(8,52,92,0.95)')
      body.addColorStop(1, 'rgba(2,10,20,0.98)')
      g.fillStyle = body
      g.beginPath()
      g.arc(cx, cy, r, 0, TAU)
      g.fill()
      if (dots && coast) {
        const buckets: number[][] = [[], [], [], []]
        for (let i = 0; i < dots.length; i += 3) {
          const x = dots[i]
          const y = dots[i + 1]
          const z = dots[i + 2]
          const x1 = x * cy2 + z * sy
          const z1 = -x * sy + z * cy2
          const y2 = y * cp - z1 * sp
          const z2 = y * sp + z1 * cp
          if (z2 <= 0.02) continue
          const day = x * sun.x + y * sun.y + z * sun.z
          const k = (0.3 + 0.7 * Math.min(1, Math.max(0, (day + 0.15) / 0.45))) * (0.35 + 0.65 * z2)
          buckets[Math.min(3, Math.floor(k * 4))].push(cx + x1 * r, cy - y2 * r)
        }
        const alphas = [0.2, 0.4, 0.65, 0.95]
        buckets.forEach((b, i) => {
          if (!b.length) return
          g.fillStyle = `rgba(90,225,255,${alphas[i]})`
          g.beginPath()
          for (let j = 0; j < b.length; j += 2) g.rect(b[j], b[j + 1], 1.5, 1.5)
          g.fill()
        })
        g.strokeStyle = 'rgba(0,217,255,0.4)'
        g.lineWidth = 0.7
        g.beginPath()
        for (let i = 0; i < coast.length; i += 6) {
          const p = (o: number): [number, number, number] => {
            const x = coast![i + o]
            const y = coast![i + o + 1]
            const z = coast![i + o + 2]
            const x1 = x * cy2 + z * sy
            const z1 = -x * sy + z * cy2
            return [cx + x1 * r, cy - (y * cp - z1 * sp) * r, y * sp + z1 * cp]
          }
          const a = p(0)
          const b = p(3)
          if (a[2] > 0 && b[2] > 0) {
            g.moveTo(a[0], a[1])
            g.lineTo(b[0], b[1])
          }
        }
        g.stroke()
        // Places the user asked FRIDAY to mark.
        for (const pt of pointsRef.current) {
          const v = toVec(pt.lat, pt.lon, 1.01)
          const x1 = v.x * cy2 + v.z * sy
          const z1 = -v.x * sy + v.z * cy2
          const z2 = v.y * sp + z1 * cp
          if (z2 <= 0) continue
          const px = cx + x1 * r
          const py = cy - (v.y * cp - z1 * sp) * r
          g.fillStyle = '#ddf7ff'
          g.beginPath()
          g.arc(px, py, 2.2, 0, TAU)
          g.fill()
          g.strokeStyle = 'rgba(0,217,255,0.7)'
          g.beginPath()
          g.arc(px, py, 4.5 + ((now / 160) % 6), 0, TAU)
          g.globalAlpha = 0.5
          g.stroke()
          g.globalAlpha = 1
        }
      }
      // limb light
      const rim = g.createRadialGradient(cx, cy, r * 0.82, cx, cy, r * 1.12)
      rim.addColorStop(0, 'rgba(0,150,255,0)')
      rim.addColorStop(0.55, 'rgba(0,170,255,0.32)')
      rim.addColorStop(1, 'rgba(0,150,255,0)')
      g.fillStyle = rim
      g.beginPath()
      g.arc(cx, cy, r * 1.12, 0, TAU)
      g.fill()
      ring(r * 1.42, r * 0.36, -0.35, false)
      ring(r * 1.62, r * 0.46, 0.5, false)
    }
    raf = requestAnimationFrame(draw)
    return () => {
      cancelAnimationFrame(raf)
      clearTimeout(boot)
    }
  }, [])

  const s = subsolar(now)
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone
  return (
    <section className="hud-el earth hide-in-focus" aria-label="Earth">
      <h3>EARTH</h3>
      <button className="earth-btn" onClick={onOpen} aria-label="Open the interactive globe" title="Open the interactive globe">
        <canvas ref={ref} style={{ width: SIZE, height: SIZE }} />
      </button>
      <dl>
        <dt>TIMEZONE</dt>
        <dd>{tz}</dd>
        <dt>LOCAL TIME</dt>
        <dd>{now.toLocaleTimeString('en-GB', { hour12: false })}</dd>
        <dt>SUN OVERHEAD</dt>
        <dd>{fmtLat(s.lat)} {fmtLon(s.lon)}</dd>
        <dt>MARKED</dt>
        <dd>{points.length ? points.map((p) => p.label).join(', ') : 'NONE'}</dd>
      </dl>
    </section>
  )
}
