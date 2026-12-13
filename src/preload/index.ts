import { contextBridge, ipcRenderer } from 'electron'
import type { SettingsPatch } from '../shared/settingsPatch'
import type { BrainStatus, PrivacyPane, Settings, SizeMode, SysInfo, WindowState } from '../shared/types'

const on =
  <T extends unknown[]>(channel: string) =>
  (cb: (...a: T) => void): (() => void) => {
    const h = (_e: unknown, ...a: unknown[]): void => cb(...(a as T))
    ipcRenderer.on(channel, h)
    return () => ipcRenderer.removeListener(channel, h)
  }

const api = {
  getState: (): Promise<{ settings: Settings; window: WindowState }> => ipcRenderer.invoke('hud:get-state'),
  onWindow: on<[WindowState]>('hud:window'),
  onSettings: on<[Settings]>('hud:settings'),
  setSettings: (patch: SettingsPatch): Promise<{ ok: boolean; reason: string }> => ipcRenderer.invoke('settings:set', patch),
  onDebugMode: on<[string]>('hud:debug-mode'),
  onToggleWake: on<[]>('hud:toggle-wake'),
  setSize: (s: SizeMode): void => ipcRenderer.send('hud:set-size', s),
  ignoreMouse: (ignore: boolean): void => ipcRenderer.send('hud:ignore-mouse', ignore),
  dragStart: (): void => ipcRenderer.send('hud:drag-start'),
  dragBy: (dx: number, dy: number): void => ipcRenderer.send('hud:drag-by', dx, dy),
  dragEnd: (): void => ipcRenderer.send('hud:drag-end'),
  speak: (text: string): void => ipcRenderer.send('speech:speak', text),
  renderSpeech: (text: string): Promise<Uint8Array> => ipcRenderer.invoke('speech:render', text),
  stopSpeaking: (): void => ipcRenderer.send('speech:stop'),
  onSpeechEnd: on<[]>('speech:end'),
  openUrl: (url: string): void => ipcRenderer.send('ui:open-url', url),
  brainToken: (): Promise<string | null> => ipcRenderer.invoke('brain:token'),
  sysInfo: (): Promise<SysInfo> => ipcRenderer.invoke('sys:info'),
  onKilled: on<[]>('hud:killed'),
  /** The laptop was opened or unlocked (or FRIDAY just started at login). */
  onPresence: on<[string]>('presence:back'),
  brainStatus: (): Promise<BrainStatus> => ipcRenderer.invoke('brain:status'),
  onBrainStatus: on<[BrainStatus]>('brain:status'),
  retryBrain: (): void => ipcRenderer.send('brain:retry'),
  appInfo: (): Promise<{ version: string; packaged: boolean; inApplications: boolean; platform: string }> => ipcRenderer.invoke('app:info'),
  pickContacts: (): Promise<string | null> => ipcRenderer.invoke('contacts:pick'),
  /** Seconds since the last key or mouse input, and whether the screen is locked (FRIDAY only speaks up when you're there). */
  presenceState: (): Promise<{ idle: number; locked: boolean }> => ipcRenderer.invoke('presence:state'),
  moveToApplications: (): Promise<boolean> => ipcRenderer.invoke('app:move-to-applications'),
  openPrivacy: (pane: PrivacyPane): void => ipcRenderer.send('app:open-privacy', pane),
  openLink: (which: 'gemini' | 'fish' | 'project'): void => ipcRenderer.send('app:open-link', which),
  requestMic: (): Promise<boolean> => ipcRenderer.invoke('mic:request'),
  voice: {
    command: (cmd: 'start' | 'spot' | 'stop' | 'status'): void => ipcRenderer.send('voice:cmd', cmd),
    onEvent: on<[{ type: string; [k: string]: unknown }]>('voice:event')
  }
}

contextBridge.exposeInMainWorld('jarvis', api)
export type JarvisApi = typeof api
