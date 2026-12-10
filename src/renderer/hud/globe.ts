import * as THREE from 'three'
import { coastlines, landDots, subsolar, toVec } from './earthData'

export interface GlobePoint {
  label: string
  lat: number
  lon: number
}

const DEG = Math.PI / 180

/** lat/lon (degrees) -> THREE vector on a sphere of radius r. */
export function toXYZ(lat: number, lon: number, r = 1): THREE.Vector3 {
  const v = toVec(lat, lon, r)
  return new THREE.Vector3(v.x, v.y, v.z)
}

const OCEAN_V = `varying vec3 vN; varying vec3 vV;
void main(){ vec4 mv = modelViewMatrix * vec4(position,1.0); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }`
const OCEAN_F = `uniform vec3 uSun; varying vec3 vN; varying vec3 vV;
void main(){
  float day = dot(normalize(vN), normalize(uSun));
  float k = smoothstep(-0.15, 0.3, day);
  vec3 col = mix(vec3(0.004,0.014,0.026), vec3(0.012,0.075,0.12), k);
  float rim = pow(1.0 - max(dot(normalize(vN), normalize(vV)), 0.0), 2.6);
  col += rim * vec3(0.0,0.5,0.7) * 0.55;
  gl_FragColor = vec4(col, 0.94);
}`
const ATMO_F = `varying vec3 vN; varying vec3 vV;
void main(){ float i = pow(max(0.62 - dot(normalize(vN), normalize(vV)), 0.0), 4.5); gl_FragColor = vec4(0.0,0.7,1.0,1.0) * clamp(i,0.0,1.0) * 0.55; }`
const DOT_V = `uniform vec3 uSun; uniform float uSize; varying float vK;
void main(){ vec3 n = normalize((modelMatrix * vec4(position,0.0)).xyz); vK = mix(0.3, 1.0, smoothstep(-0.15, 0.3, dot(n, normalize(uSun))));
  gl_PointSize = uSize; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`
const DOT_F = `varying float vK; void main(){ vec2 c = gl_PointCoord - 0.5; float a = smoothstep(0.5, 0.15, length(c)); gl_FragColor = vec4(0.25,0.9,1.0,1.0) * a * vK; }`

function graticule(): Float32Array {
  const out: number[] = []
  const seg = (lat0: number, lon0: number, lat1: number, lon1: number): void => {
    const a = toXYZ(lat0, lon0, 1.001)
    const b = toXYZ(lat1, lon1, 1.001)
    out.push(a.x, a.y, a.z, b.x, b.y, b.z)
  }
  for (let lon = -180; lon < 180; lon += 30) for (let lat = -90; lat < 90; lat += 5) seg(lat, lon, lat + 5, lon)
  for (let lat = -60; lat <= 60; lat += 30) for (let lon = -180; lon < 180; lon += 5) seg(lat, lon, lat, lon + 5)
  return new Float32Array(out)
}

/**
 * The holographic Earth: a dark ocean sphere with a real day/night terminator from the system clock, land drawn as
 * cyan dots, coastlines and a faint graticule. It plots ONLY the points it is given (never invents any).
 */
export class GlobeScene {
  private renderer: THREE.WebGLRenderer
  private scene = new THREE.Scene()
  private camera = new THREE.PerspectiveCamera(32, 1, 0.1, 50)
  private root = new THREE.Group()
  private pointsGroup = new THREE.Group()
  private sun = new THREE.Vector3(1, 0, 0)
  private uniforms = { uSun: { value: new THREE.Vector3(1, 0, 0) }, uSize: { value: 2 } }
  private yaw: number
  private pitch = 0.35
  private vYaw = 0
  private vPitch = 0
  private dist = 4.6
  private drag: { x: number; y: number } | null = null
  private lastInteract = 0
  private raf = 0
  private last = 0
  private pins: Array<{ label: string; mesh: THREE.Mesh; ring: THREE.Mesh; vec: THREE.Vector3 }> = []
  private labelCb: (labels: Array<{ label: string; x: number; y: number; visible: boolean }>) => void = () => {}
  private disposed = false
  private reduce = matchMedia('(prefers-reduced-motion: reduce)').matches

  constructor(private readonly canvas: HTMLCanvasElement) {
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true })
    this.renderer.setClearColor(0x000000, 0)
    // Start facing the user's own longitude, estimated from the clock's UTC offset (no location is ever read).
    this.yaw = -(-new Date().getTimezoneOffset() / 4) * DEG
    this.camera.position.set(0, 0, this.dist)
    this.scene.add(this.root)
    this.root.add(this.pointsGroup)
    this.build()
    this.updateSun()
    canvas.addEventListener('pointerdown', this.down)
    canvas.addEventListener('pointermove', this.move)
    canvas.addEventListener('pointerup', this.up)
    canvas.addEventListener('pointercancel', this.up)
    canvas.addEventListener('wheel', this.wheel, { passive: false })
  }

  private build(): void {
    const ocean = new THREE.Mesh(
      new THREE.SphereGeometry(1, 64, 48),
      new THREE.ShaderMaterial({ vertexShader: OCEAN_V, fragmentShader: OCEAN_F, uniforms: { uSun: this.uniforms.uSun }, transparent: true })
    )
    this.root.add(ocean)

    const dotGeo = new THREE.BufferGeometry()
    dotGeo.setAttribute('position', new THREE.BufferAttribute(landDots(), 3))
    this.root.add(
      new THREE.Points(
        dotGeo,
        new THREE.ShaderMaterial({ vertexShader: DOT_V, fragmentShader: DOT_F, uniforms: this.uniforms, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false })
      )
    )

    const lineMat = (c: number, o: number): THREE.LineBasicMaterial => new THREE.LineBasicMaterial({ color: c, transparent: true, opacity: o, blending: THREE.AdditiveBlending, depthWrite: false })
    const coast = new THREE.BufferGeometry()
    coast.setAttribute('position', new THREE.BufferAttribute(coastlines(), 3))
    this.root.add(new THREE.LineSegments(coast, lineMat(0x00d9ff, 0.5)))
    const grat = new THREE.BufferGeometry()
    grat.setAttribute('position', new THREE.BufferAttribute(graticule(), 3))
    this.root.add(new THREE.LineSegments(grat, lineMat(0x00d9ff, 0.07)))

    // Atmosphere (does not rotate with the planet).
    this.scene.add(
      new THREE.Mesh(
        new THREE.SphereGeometry(1.16, 48, 32),
        new THREE.ShaderMaterial({ vertexShader: OCEAN_V, fragmentShader: ATMO_F, side: THREE.BackSide, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false })
      )
    )
    // Two thin orbital rings: pure design language, they represent nothing.
    for (const [r, tilt, op] of [[1.32, 0.5, 0.28], [1.48, -0.35, 0.16]] as const) {
      const g = new THREE.BufferGeometry().setFromPoints(Array.from({ length: 181 }, (_, i) => new THREE.Vector3(Math.cos((i / 180) * Math.PI * 2) * r, 0, Math.sin((i / 180) * Math.PI * 2) * r)))
      const ring = new THREE.Line(g, lineMat(0x65e8ff, op))
      ring.rotation.x = tilt
      ring.rotation.z = tilt * 0.4
      this.scene.add(ring)
    }
  }

  private updateSun(): void {
    const s = subsolar(new Date())
    this.sun.copy(toXYZ(s.lat, s.lon, 1))
    this.uniforms.uSun.value.copy(this.sun)
  }

  /** Replace the plotted points. Only what the caller supplies is ever drawn. */
  setPoints(points: GlobePoint[]): void {
    this.pointsGroup.clear()
    this.pins = points.map((p) => {
      const vec = toXYZ(p.lat, p.lon, 1.01)
      const mesh = new THREE.Mesh(new THREE.SphereGeometry(0.018, 12, 8), new THREE.MeshBasicMaterial({ color: 0xddf7ff }))
      mesh.position.copy(vec)
      const ring = new THREE.Mesh(new THREE.RingGeometry(0.03, 0.036, 32), new THREE.MeshBasicMaterial({ color: 0x00d9ff, transparent: true, opacity: 0.8, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false }))
      ring.position.copy(vec)
      ring.lookAt(vec.clone().multiplyScalar(2))
      this.pointsGroup.add(mesh, ring)
      return { label: p.label, mesh, ring, vec }
    })
  }

  onLabels(cb: (labels: Array<{ label: string; x: number; y: number; visible: boolean }>) => void): void {
    this.labelCb = cb
  }

  /** Square canvas of `px` CSS pixels; the globe fills roughly 60% of it. */
  setSize(px: number, dpr: number): void {
    this.renderer.setPixelRatio(Math.min(2, dpr))
    this.renderer.setSize(px, px, false)
    this.canvas.style.width = `${px}px`
    this.canvas.style.height = `${px}px`
    this.camera.aspect = 1
    this.camera.updateProjectionMatrix()
  }

  private down = (e: PointerEvent): void => {
    this.canvas.setPointerCapture(e.pointerId)
    this.drag = { x: e.clientX, y: e.clientY }
    this.vYaw = this.vPitch = 0
    this.lastInteract = performance.now()
  }
  private move = (e: PointerEvent): void => {
    if (!this.drag) return
    const dx = e.clientX - this.drag.x
    const dy = e.clientY - this.drag.y
    this.drag = { x: e.clientX, y: e.clientY }
    const k = 0.0055 * (this.dist / 4.6)
    this.yaw += dx * k
    this.pitch = Math.max(-1.2, Math.min(1.2, this.pitch + dy * k))
    this.vYaw = dx * k
    this.vPitch = dy * k
    this.lastInteract = performance.now()
  }
  private up = (): void => {
    this.drag = null
    this.lastInteract = performance.now()
  }
  private wheel = (e: WheelEvent): void => {
    e.preventDefault()
    this.dist = Math.max(3.1, Math.min(6, this.dist + e.deltaY * 0.004))
    this.camera.position.z = this.dist
  }

  start(): void {
    if (this.raf) return
    this.last = performance.now()
    let sunTick = 0
    const loop = (now: number): void => {
      this.raf = requestAnimationFrame(loop)
      const dt = Math.min(0.05, (now - this.last) / 1000)
      this.last = now
      if (!this.drag) {
        this.yaw += this.vYaw
        this.pitch = Math.max(-1.2, Math.min(1.2, this.pitch + this.vPitch))
        this.vYaw *= 0.94
        this.vPitch *= 0.94
        if (!this.reduce && now - this.lastInteract > 2500) this.yaw += dt * 0.08 // slow idle rotation
      }
      if ((sunTick += dt) > 30) {
        sunTick = 0
        this.updateSun()
      }
      this.root.rotation.set(this.pitch, this.yaw, 0, 'XYZ')
      this.root.rotation.y = this.yaw
      this.root.rotation.x = this.pitch
      const pulse = (now / 1400) % 1
      this.pins.forEach((p) => {
        p.ring.scale.setScalar(1 + pulse * 1.8)
        ;(p.ring.material as THREE.MeshBasicMaterial).opacity = (1 - pulse) * 0.8
      })
      this.renderer.render(this.scene, this.camera)
      if (this.pins.length) this.emitLabels()
    }
    this.raf = requestAnimationFrame(loop)
  }

  private emitLabels(): void {
    const w = this.canvas.clientWidth
    const out = this.pins.map((p) => {
      const world = p.vec.clone().applyMatrix4(this.root.matrixWorld)
      const facing = world.clone().normalize().dot(this.camera.position.clone().normalize()) > 0.18
      const ndc = world.clone().project(this.camera)
      return { label: p.label, x: ((ndc.x + 1) / 2) * w, y: ((1 - ndc.y) / 2) * w, visible: facing }
    })
    this.labelCb(out)
  }

  stop(): void {
    cancelAnimationFrame(this.raf)
    this.raf = 0
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.stop()
    this.canvas.removeEventListener('pointerdown', this.down)
    this.canvas.removeEventListener('pointermove', this.move)
    this.canvas.removeEventListener('pointerup', this.up)
    this.canvas.removeEventListener('pointercancel', this.up)
    this.canvas.removeEventListener('wheel', this.wheel)
    this.scene.traverse((o) => {
      const m = o as THREE.Mesh
      m.geometry?.dispose?.()
      const mat = m.material as THREE.Material | THREE.Material[] | undefined
      if (Array.isArray(mat)) mat.forEach((x) => x.dispose())
      else mat?.dispose?.()
    })
    this.renderer.dispose()
  }
}
