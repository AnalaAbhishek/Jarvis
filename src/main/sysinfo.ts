import { cpus, freemem, loadavg, platform, release, arch, totalmem, uptime } from 'node:os'
import type { SysInfo } from '../shared/types'

/** Real host measurements. Cheap enough to poll every couple of seconds. */
export function sysInfo(): SysInfo {
  const n = cpus().length || 1
  return {
    platform: platform(),
    release: release(),
    arch: arch(),
    cpus: n,
    load: loadavg()[0] / n,
    memUsedPct: (1 - freemem() / totalmem()) * 100,
    uptimeH: uptime() / 3600
  }
}
