import { lazy, Suspense, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { ORB_PX, STATES } from '@shared/types'
import { Controller } from '../core/controller'
import { CommandPalette } from '../ui/palette'
import { EarthPanel } from '../ui/EarthPanel'
import { DockedWheel } from '../ui/wheel'
import { Workspace } from '../ui/workspace'
import { ActivityList, ActivityPanel, CommandInput, ConfirmBar, Heard, Identity, KillBanner, LockBanner, Listening, NetworkReadout, Reply, StatusRow } from '../ui/parts'
import { GlassHud } from '../ui/glass'
import { Centre } from '../centre/Centre'
import { Field } from './Field'
import { ReactorHost } from './reactorHost'
import { Setup } from '../setup/Setup'

const GlobeView = lazy(() => import('./GlobeView'))

export function App(): React.JSX.Element {
  const ctl = useMemo(() => new Controller(), [])
  const view = useSyncExternalStore(ctl.subscribe, ctl.getView)
  const canvasHost = useRef<HTMLDivElement>(null)
  const reactorRef = useRef<ReactorHost | null>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const [activityOpen, setActivityOpen] = useState(false)
  const wheelRef = useRef<SVGSVGElement>(null)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const full = view.size === 'full'
  /** Awake in the small glass panel (the default) instead of the full-screen reactor. */
  const style = view.settings?.hudStyle ?? 'glass'
  const glass = full && style === 'glass'
  /** The full-screen command centre: reactor in the middle, live panels around it. */
  const centre = full && style === 'centre'
  const glassRef = useRef(glass)
  const [geom, setGeom] = useState({ cx: 0, cy: 0, R: 0 })
  const stageRef = useRef<HTMLDivElement>(null)

  // One reactor and one canvas for the whole session; it animates on its own rAF loop, outside React.
  useEffect(() => {
    // A fresh canvas per mount: a canvas whose control moved to a worker can't be handed over twice (matters for hot reload).
    const canvas = document.createElement('canvas')
    canvas.setAttribute('aria-hidden', 'true')
    canvasHost.current!.appendChild(canvas)
    const reactor = new ReactorHost(canvas)
    reactorRef.current = reactor
    const mq = matchMedia('(prefers-reduced-motion: reduce)')
    const onMq = (): void => reactor.setInputs({ reducedMotion: mq.matches || ctl.getView().settings?.animation === 'reduced' })
    onMq()
    mq.addEventListener('change', onMq)
    const onVis = (): void => (document.hidden || glassRef.current ? reactor.stop() : reactor.start())
    document.addEventListener('visibilitychange', onVis)
    reactor.start()
    // Real mic level, pushed ~30x/s without touching React state.
    const feed = window.setInterval(() => {
      const v = ctl.getView()
      reactor.setInputs({
        micLevel: ctl.micLevel(),
        outputLevel: ctl.outLevel(),
        sublabel: v.sublabel
      })
    }, 33)
    // Real performance numbers, logged every 5 s while the full-screen interface is open (visible in the app's log).
    const perf = window.setInterval(() => {
      const v = ctl.getView()
      if (v.size !== 'full' || document.hidden) return
      const g = reactor.geometry
      console.log(`[perf] thread=${reactor.threaded ? 'worker' : 'main'} fps=${reactor.perf.fps.toFixed(0)} reactorMs=${reactor.perf.ms.toFixed(1)} worstMs=${reactor.perf.worst.toFixed(1)} R=${g.R.toFixed(0)} dpr=${window.devicePixelRatio} win=${innerWidth}x${innerHeight} state=${v.state} mode=${v.mode}`)
    }, 5000)
    const offWake = ctl.onWake(() => reactor.ping())
    void ctl.init()
    return () => {
      offWake()
      clearInterval(feed)
      clearInterval(perf)
      mq.removeEventListener('change', onMq)
      document.removeEventListener('visibilitychange', onVis)
      reactor.dispose()
      canvas.remove()
      ctl.dispose()
    }
  }, [ctl])

  // The glass panel has no reactor: stop drawing it (saves the GPU) and restart it for the orb or the classic view.
  useEffect(() => {
    glassRef.current = glass
    if (glass) reactorRef.current?.stop()
    else if (!document.hidden) reactorRef.current?.start()
  }, [glass])

  // Layout follows the window: the orb fills its tiny window; full-screen sizes the reactor from the viewport height.
  useEffect(() => {
    const apply = (): void => {
      const w = window.innerWidth
      const h = window.innerHeight
      // `?dpr=2` (preview only) forces a Retina pixel density, to benchmark on a 1x display.
      const dpr = Number(new URLSearchParams(location.search).get('dpr')) || window.devicePixelRatio || 1
      if (full && !glass) {
        // The command centre leaves room for the side panels (about 360 px each side) and the dock below.
        const R = centre ? Math.max(90, Math.min(h * 0.24, (w - 780) * 0.4)) : Math.min(h * 0.3, w * 0.2)
        reactorRef.current?.setLayout(w, h, dpr, R, true)
        if (reactorRef.current) setGeom(reactorRef.current.geometry)
      }
      else reactorRef.current?.setLayout(ORB_PX, ORB_PX, dpr, ORB_PX / 2, false)
    }
    apply()
    window.addEventListener('resize', apply)
    return () => window.removeEventListener('resize', apply)
  }, [full, glass, centre])

  useEffect(() => {
    reactorRef.current?.setInputs({ reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches || view.settings?.animation === 'reduced' })
  }, [view.settings?.animation])

  useEffect(() => {
    reactorRef.current?.setInputs({
      state: view.state,
      telemetry: { brain: view.brain, mic: view.mic === 'CLAP' ? 'CLAP' : view.mic === 'LIVE' ? 'LIVE' : 'OFF', hands: 'N/A' }
    })
  }, [view.state, view.brain, view.mic])

  useEffect(() => {
    reactorRef.current?.setInputs({ mode: view.mode, steps: view.steps })
  }, [view.mode, view.steps])

  // Keyboard. Esc peels back one layer at a time: overlays, then the workspace, then speech, then sleep.
  // Cmd/Ctrl+K palette, Cmd/Ctrl+Shift+F focus mode, Alt+W command wheel. Dev: 1-5 preview states.
  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      const mod = e.metaKey || e.ctrlKey
      if (mod && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((o) => !o)
        return
      }
      if (mod && e.shiftKey && e.key.toLowerCase() === 'f') {
        e.preventDefault()
        ctl.setMode(ctl.getView().mode === 'focus' ? 'assistant' : 'focus')
        return
      }
      if (e.altKey && e.code === 'KeyW') {
        e.preventDefault()
        wheelRef.current?.focus() // the wheel is always docked on the right; Alt+W moves keyboard focus to it
        setPaletteOpen(false)
        return
      }
      if (e.key === 'Escape') {
        const v = ctl.getView()
        if (paletteOpen) setPaletteOpen(false)
        else if (activityOpen) setActivityOpen(false)
        else if (v.workspace || v.mode === 'automation') ctl.closeWorkspace()
        else if (v.mode === 'focus' || v.mode === 'voice' || v.mode === 'globe') ctl.setMode('assistant')
        else if (v.state === 'SPEAKING') ctl.stopSpeaking()
        else if (v.state !== 'STANDBY') ctl.sleep()
        return
      }
      const i = Number(e.key) - 1
      const tag = (e.target as HTMLElement).tagName
      if (import.meta.env.DEV && tag !== 'TEXTAREA' && tag !== 'INPUT' && i >= 0 && i < STATES.length) ctl.devForce(STATES[i])
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [ctl, activityOpen, paletteOpen])

  // Any pointer movement counts as activity (keeps FRIDAY awake while you use him).
  useEffect(() => {
    if (!full) return
    let last = 0
    const move = (): void => {
      const n = Date.now()
      if (n - last > 2000) {
        last = n
        ctl.touch()
      }
    }
    window.addEventListener('mousemove', move)
    return () => window.removeEventListener('mousemove', move)
  }, [ctl, full])

  // Focus the command line when waking.
  useEffect(() => {
    if (full && view.state !== 'STANDBY') inputRef.current?.focus({ preventScroll: true })
  }, [full, view.awake, view.state === 'STANDBY'])

  // Cursor parallax: very small, eased offsets on the background layers only (never on text or controls).
  // Off for reduced-motion, small windows and the orb.
  useEffect(() => {
    const el = stageRef.current
    if (!full || glass || !el) return
    const mq = matchMedia('(prefers-reduced-motion: reduce)')
    if (mq.matches || window.innerWidth < 900) return
    let tx = 0
    let ty = 0
    let x = 0
    let y = 0
    let raf = 0
    const move = (e: MouseEvent): void => {
      tx = (e.clientX / window.innerWidth - 0.5) * 2
      ty = (e.clientY / window.innerHeight - 0.5) * 2
      if (!raf) raf = requestAnimationFrame(tick)
    }
    const tick = (): void => {
      x += (tx - x) * 0.08
      y += (ty - y) * 0.08
      el.style.setProperty('--px', x.toFixed(3))
      el.style.setProperty('--py', y.toFixed(3))
      raf = Math.abs(tx - x) + Math.abs(ty - y) > 0.002 ? requestAnimationFrame(tick) : 0
    }
    window.addEventListener('mousemove', move)
    return () => {
      window.removeEventListener('mousemove', move)
      cancelAnimationFrame(raf)
    }
  }, [full, glass])

  // Orb: click-through except over the disc; click wakes, drag moves and snaps to a corner.
  useEffect(() => {
    if (full) return
    const api = window.jarvis
    let ignoring = true
    api.ignoreMouse(true)
    let down: { x: number; y: number; moved: boolean } | null = null
    const inside = (e: MouseEvent): boolean => Math.hypot(e.clientX - ORB_PX / 2, e.clientY - ORB_PX / 2) <= ORB_PX / 2 - 4
    const setIgnore = (v: boolean): void => {
      if (v !== ignoring) {
        ignoring = v
        api.ignoreMouse(v)
      }
    }
    const move = (e: MouseEvent): void => {
      if (down) {
        const dx = e.screenX - down.x
        const dy = e.screenY - down.y
        if (!down.moved && Math.hypot(dx, dy) > 4) {
          down.moved = true
          api.dragStart()
        }
        if (down.moved) api.dragBy(dx, dy)
        return
      }
      setIgnore(!inside(e))
    }
    const md = (e: MouseEvent): void => {
      if (e.button === 0 && inside(e)) down = { x: e.screenX, y: e.screenY, moved: false }
    }
    const mu = (): void => {
      if (!down) return
      if (down.moved) api.dragEnd()
      else if (ctl.getView().state === 'STANDBY') ctl.wake('ui')
      else ctl.expand()
      down = null
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mousedown', md)
    window.addEventListener('mouseup', mu)
    return () => {
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mousedown', md)
      window.removeEventListener('mouseup', mu)
    }
  }, [ctl, full])

  if (view.settings && !view.settings.setupDone) return <Setup ctl={ctl} view={view} />

  return (
    <div ref={stageRef} className={`stage ${glass ? 'glass' : centre ? 'centre' : full ? 'full' : 'orb'} mode-${view.mode} ${view.mode === 'focus' ? 'focus' : ''} ${centre && view.page !== 'home' ? 'has-page' : ''}`}>
      {glass && <GlassHud view={view} ctl={ctl} inputRef={inputRef} />}
      {full && !glass && !centre && (
        <>
          <div className="layer grid" />
          <div className="layer atmos">
            <div className="planet" />
            <svg className="terrain" viewBox="0 0 1600 220" preserveAspectRatio="none" aria-hidden="true">
              <path d="M0 220 L0 148 L80 118 L160 138 L250 86 L330 126 L420 106 L510 158 L600 188 L690 220 Z" />
              <path d="M1600 220 L1600 118 L1500 78 L1420 118 L1340 98 L1260 150 L1180 176 L1100 202 L1040 220 Z" />
            </svg>
          </div>
          <div className="layer field">
            <Field />
          </div>
        </>
      )}
      <div className="layer reactor-layer">
        <div ref={canvasHost} className="reactor-host" />
      </div>
      {full && !glass && view.mode === 'globe' && geom.R > 0 && (
        <Suspense fallback={null}>
          <GlobeView cx={geom.cx} cy={geom.cy} radius={geom.R * 0.62} points={view.globePoints} onClose={() => ctl.setMode('assistant')} />
        </Suspense>
      )}
      {centre && (
        <>
          <div className="layer grid" />
          <div className="layer vignette" />
          <Centre view={view} ctl={ctl} inputRef={inputRef} />
        </>
      )}
      {full && !glass && !centre && (
        <>
          <div className="layer vignette" />
          <div className="layer grain" />
          <Identity view={view} />
          <StatusRow view={view} ctl={ctl} />
          <EarthPanel points={view.globePoints} onOpen={() => ctl.setMode('globe')} />
          <aside className="hud-el rightcol hide-in-focus">
            <DockedWheel ctl={ctl} current={view.mode} onHub={() => setPaletteOpen(true)} svgRef={wheelRef} />
            <NetworkReadout view={view} />
          </aside>
          <Listening view={view} ctl={ctl} />
          <Reply view={view} />
          <Heard view={view} />
          <ConfirmBar view={view} ctl={ctl} />
          <KillBanner view={view} ctl={ctl} />
          <LockBanner view={view} ctl={ctl} />
          <CommandInput view={view} ctl={ctl} inputRef={inputRef} />
          <Workspace view={view} ctl={ctl} />
          <ActivityList view={view} open={activityOpen} onToggle={() => setActivityOpen((o) => !o)} />
          <ActivityPanel view={view} open={activityOpen} onClose={() => setActivityOpen(false)} />
          <CommandPalette open={paletteOpen} view={view} ctl={ctl} onClose={() => setPaletteOpen(false)} actions={{ showActivity: () => setActivityOpen(true), openWheel: () => wheelRef.current?.focus() }} />
        </>
      )}
    </div>
  )
}
