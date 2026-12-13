import { DEFAULT_SETTINGS, type Settings, type SizeMode, type WindowState } from '@shared/types'
import type { JarvisApi } from '../preload'

/**
 * Browser-only stand-in for the Electron preload bridge, so the interface can be previewed and tested in a
 * plain browser tab (`npm run preview:ui`). Never active inside Electron. Query: ?size=orb|full.
 */
export function installDevStub(): void {
  if ((window as { jarvis?: unknown }).jarvis) return
  document.body.style.background = '#0a0d14' // stand-in for the desktop behind the transparent orb
  const q = new URLSearchParams(location.search)
  let win: WindowState = { size: q.get('size') === 'orb' ? 'orb' : 'full', corner: 'bottom-right' }
  const style = q.get('style')
  let settings: Settings = { ...DEFAULT_SETTINGS, size: win.size, sleepSize: q.get('sleep') === 'full' ? 'full' : 'orb', hudStyle: style === 'centre' || style === 'reactor' ? style : 'glass' }
  const winCbs = new Set<(w: WindowState) => void>()
  const wakeCbs = new Set<() => void>()
  const endCbs = new Set<() => void>()
  const settingsCbs = new Set<(s: Settings) => void>()
  const setSize = (s: SizeMode): void => {
    win = { ...win, size: s }
    winCbs.forEach((c) => c(win))
  }
  const sub = <T extends unknown[]>(set: Set<(...a: T) => void>) => (cb: (...a: T) => void) => {
    set.add(cb)
    return () => void set.delete(cb)
  }
  const api: JarvisApi = {
    getState: async () => ({ settings, window: win }),
    onWindow: sub(winCbs),
    onSettings: sub(settingsCbs),
    setSettings: async (patch) => {
      settings = { ...settings, ...patch }
      settingsCbs.forEach((c) => c(settings))
      return { ok: true, reason: 'Saved (browser preview: not persisted)' }
    },
    onDebugMode: () => () => undefined,
    onToggleWake: sub(wakeCbs),
    setSize,
    ignoreMouse: () => {},
    dragStart: () => {},
    dragBy: () => {},
    dragEnd: () => {},
    speak: () => void setTimeout(() => endCbs.forEach((c) => c()), 2500),
    renderSpeech: async () => { throw new Error('no TTS in browser preview') },
    stopSpeaking: () => {},
    onSpeechEnd: sub(endCbs),
    openUrl: (u) => void window.open(u, '_blank', 'noopener'),
    // Preview only: pass ?token=<contents of brain.token> to talk to a live brain from a plain browser tab.
    brainToken: async () => q.get('token'),
    sysInfo: async () => ({
      platform: 'darwin',
      release: '25.6.0',
      arch: 'arm64',
      cpus: navigator.hardwareConcurrency || 8,
      load: 0.18,
      memUsedPct: 62,
      uptimeH: 31
    }),
    onKilled: () => () => undefined,
    onPresence: () => () => undefined,
    brainStatus: async () => ({ phase: 'running' as const }),
    onBrainStatus: () => () => undefined,
    retryBrain: () => {},
    appInfo: async () => ({ version: '1.0.0-dev', packaged: false, inApplications: true, platform: new URLSearchParams(location.search).get('platform') ?? 'darwin' }),
    pickContacts: async () => null,
    presenceState: async () => ({ idle: 0, locked: false }),
    moveToApplications: async () => true,
    openPrivacy: () => {},
    openLink: () => {},
    requestMic: async () => false,
    voice: { command: () => {}, onEvent: () => () => undefined }
  }
  ;(window as unknown as { jarvis: JarvisApi }).jarvis = api
  ;(window as unknown as { __toggleWake: () => void }).__toggleWake = () => wakeCbs.forEach((c) => c())
}
