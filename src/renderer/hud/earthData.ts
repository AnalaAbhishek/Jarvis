import { geoContains } from 'd3-geo'
import { feature } from 'topojson-client'
import land from 'world-atlas/land-110m.json'

/** Shared real-Earth data (Natural Earth 110m land) used by the docked Earth panel and the full 3D globe. */
const DEG = Math.PI / 180

export interface Vec3 {
  x: number
  y: number
  z: number
}

/** lat/lon (degrees) -> point on a sphere. Longitude 0 faces +Z, east is +X. */
export function toVec(lat: number, lon: number, r = 1): Vec3 {
  const phi = lat * DEG
  const lam = lon * DEG
  return { x: Math.cos(phi) * Math.sin(lam) * r, y: Math.sin(phi) * r, z: Math.cos(phi) * Math.cos(lam) * r }
}

/** Subsolar point (where the sun is overhead) from a clock. Approximate to about a degree; real astronomy, not data. */
export function subsolar(d: Date): { lat: number; lon: number } {
  const start = Date.UTC(d.getUTCFullYear(), 0, 0)
  const n = (d.getTime() - start) / 86400000
  const decl = -23.44 * Math.cos(((2 * Math.PI) / 365) * (n + 10))
  const B = ((2 * Math.PI) / 365) * (n - 81)
  const eqt = 9.87 * Math.sin(2 * B) - 7.53 * Math.cos(B) - 1.5 * Math.sin(B)
  const utcH = d.getUTCHours() + d.getUTCMinutes() / 60 + d.getUTCSeconds() / 3600
  let lon = (12 - utcH - eqt / 60) * 15
  lon = ((((lon + 180) % 360) + 360) % 360) - 180
  return { lat: decl, lon }
}

type LandFeature = Parameters<typeof geoContains>[0]
const landFeature = (): LandFeature => feature(land as never, (land as never as { objects: { land: never } }).objects.land) as never

/** Land sample on a lat/lon grid (spacing in degrees) as flat xyz at radius `r`. */
export function landDots(step = 1.7, r = 1.003): Float32Array {
  const fc = landFeature()
  const pts: number[] = []
  for (let lat = -84; lat <= 84; lat += step) {
    const stepLon = step / Math.max(0.25, Math.cos(lat * DEG))
    for (let lon = -180; lon < 180; lon += stepLon) {
      if (geoContains(fc, [lon, lat])) {
        const v = toVec(lat, lon, r)
        pts.push(v.x, v.y, v.z)
      }
    }
  }
  return new Float32Array(pts)
}

/** Coastline segments as flat [x1,y1,z1,x2,y2,z2,...] at radius `r`. */
export function coastlines(r = 1.004): Float32Array {
  const fc = landFeature() as unknown as { features?: Array<{ geometry: Geo }>; geometry?: Geo }
  type Geo = { type: string; coordinates: number[][][][] | number[][][] }
  const geoms: Geo[] = fc.features ? fc.features.map((f) => f.geometry) : [fc.geometry!]
  const out: number[] = []
  const ring = (rg: number[][]): void => {
    for (let i = 0; i < rg.length - 1; i++) {
      const a = toVec(rg[i][1], rg[i][0], r)
      const b = toVec(rg[i + 1][1], rg[i + 1][0], r)
      out.push(a.x, a.y, a.z, b.x, b.y, b.z)
    }
  }
  for (const g of geoms) {
    if (g.type === 'Polygon') (g.coordinates as number[][][]).forEach(ring)
    else if (g.type === 'MultiPolygon') (g.coordinates as number[][][][]).forEach((p) => p.forEach(ring))
  }
  return new Float32Array(out)
}
