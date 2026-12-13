import { STATES, type JarvisState, type Settings, type SizeMode, type SysInfo } from '@shared/types'
import { ClapDetector } from '../audio/clapDetector'
import { Mic } from '../audio/mic'
import { Speaker } from '../audio/speaker'
import { LiveAudio } from '../audio/liveAudio'
import { BrainClient, type BrainMessage, type WorkspaceData } from './brainClient'
import type { AutopilotSnap, CentrePage, HealthSnap, History, MemoryItem, SettingsData, SettingsResult, SystemSnap, TaskRec } from './centreTypes'
import type { SettingsPatch } from '@shared/settingsPatch'
import { greeting } from './greeting'
import { stripWakePhrase } from './wakePhrase'

export type UiMode = 'assistant' | 'focus' | 'research' | 'coding' | 'automation' | 'voice' | 'globe' | 'files'
export const UI_MODES: readonly UiMode[] = ['assistant', 'focus', 'voice', 'research', 'coding', 'automation', 'files', 'globe']

export interface Step {
  id: number
  name: string
  status: 'running' | 'done' | 'failed'
}

export interface ActivityItem {
  id: number
  at: number
  kind: 'command' | 'response' | 'event' | 'error'
  text: string
}

export interface HudView {
  state: JarvisState
  sublabel: string
  brain: 'ONLINE' | 'OFFLINE'
  mic: 'CLAP' | 'LIVE' | 'OFF' | 'DENIED'
  size: SizeMode
  settings: Settings
  confirm: { id: string; summary: string; tier: string } | null
  kill: { active: boolean; configured: boolean }
  egress: { severed: boolean; hosts: number } | null
  response: { text: string; ok: boolean; at: number } | null
  activity: ActivityItem[]
  sys: SysInfo | null
  mode: UiMode
  /** Real link measurements: round-trip time to the brain, when the brain started, and the model it is using. */
  net: { latencyMs: number | null; started: number | null; provider: string | null }
  /** Touch ID session lock: when required, commands are refused until the owner authenticates. */
  lock: { required: boolean; locked: boolean }
  /** Real data for the contextual workspace (research results, file listing, project status). */
  workspace: WorkspaceData | null
  /** Points the user asked FRIDAY to mark on the globe (nothing else is ever plotted). */
  globePoints: Array<{ label: string; lat: number; lon: number }>
  /** Real tool steps of the command in progress (or just finished). */
  steps: Step[]
  /** On-device speech recognition status and the live transcript of what is being heard. */
  voice: { status: 'idle' | 'listening' | 'unavailable' | 'denied'; heard: string }
  /** True once the user has woken FRIDAY at least once this session (drives the activation sequence). */
  awake: boolean
  /** The brain's "hey jarvis" listener, as last reported by the brain (null until it says hello). */
  /** Listening for "Friday" / "Hey Friday" while asleep: `on` only when the speech listener really reported it started. */
  voiceWake: 'off' | 'on' | 'denied' | 'unavailable'
  /** Command centre data, all real: measurements of this Mac, the brain's health report, tasks. Null until the brain has answered. */
  system: SystemSnap | null
  history: History
  health: HealthSnap | null
  tasks: TaskRec[]
  page: CentrePage
  /** A short message about the last thing the user asked the centre to do (for example a refused cancel). */
  notice: string | null
  /** Settings page data (read from the brain) and the outcome of the last settings action. */
  settingsData: SettingsData | null
  memories: MemoryItem[]
  settingsResult: SettingsResult | null
  /** Autopilot (standing orders, journal, brief) as held by the brain, and the outcome of the last autopilot action. */
  autopilot: AutopilotSnap | null
  autopilotResult: { ok: boolean; reason: string; at: number } | null
}

const IDLE_SLEEP_MS = 60_000
const MAX_ACTIVITY = 60

/**
 * The renderer-side assistant state model. One place that owns: wake/sleep, the brain link, the
 * microphone, and everything the UI shows. UI components only read `getView()`.
 */
export class Controller {
  private view: HudView = {
    state: 'STANDBY',
    sublabel: '',
    brain: 'OFFLINE',
    mic: 'OFF',
    size: 'orb',
    settings: undefined as unknown as Settings,
    confirm: null,
    kill: { active: false, configured: false },
    egress: null,
    response: null,
    activity: [],
    sys: null,
    mode: 'assistant',
    net: { latencyMs: null, started: null, provider: null },
    lock: { required: false, locked: false },
    workspace: null,
    steps: [],
    globePoints: [],
    voice: { status: 'idle', heard: '' },
    awake: false,
    voiceWake: 'off',
    system: null,
    history: { cpu: [], mem: [], down: [], up: [] },
    health: null,
    tasks: [],
    page: 'home',
    notice: null,
    settingsData: null,
    memories: [],
    settingsResult: null,
    autopilot: null,
    autopilotResult: null
  }
  private listeners = new Set<() => void>()
  private detector = new ClapDetector()
  private mic = new Mic((f) => this.onFrame(f))
  private speaker = new Speaker()
  /** Live conversation audio (mic with echo cancellation + FRIDAY's voice). Running only while a conversation is open. */
  private liveAudio = new LiveAudio()
  /** True from asking the brain for a live conversation until it ends. */
  private liveOn = false
  private liveCommand = ''
  private liveTimer = 0
  /** A "laptop opened" that arrived while the brain was still starting: spoken as soon as it is online. */
  private presencePending = ''
  private brain = new BrainClient(
    'ws://127.0.0.1:8765/ws',
    () => window.jarvis.brainToken(),
    (online) => {
      this.patch({ brain: online ? 'ONLINE' : 'OFFLINE' })
      if (!online) this.patch({ confirm: null, system: null, health: null }) // offline means no live numbers, never the last ones shown as if current
      else {
        this.refreshCentre()
        if (this.presencePending) window.setTimeout(() => this.onPresence(this.presencePending), 1500)
      }
    },
    (m) => this.onBrain(m)
  )
  private idle = 0
  private presenceTimer = 0
  private brainVoiceTimer = 0
  private sysTimer = 0
  private centreTimer = 0
  private tick = 0
  private seq = 1
  private offs: Array<() => void> = []
  private wakeHooks = new Set<() => void>()

  readonly micLevel = (): number | null => this.liveAudio.inLevel() ?? this.mic.level()
  readonly outLevel = (): number | null => this.liveAudio.outLevel() ?? this.speaker.level()

  subscribe = (fn: () => void): (() => void) => {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }
  getView = (): HudView => this.view

  /** Called whenever FRIDAY wakes (activation sequence, pings). Returns an unsubscribe function. */
  onWake(fn: () => void): () => void {
    this.wakeHooks.add(fn)
    return () => this.wakeHooks.delete(fn)
  }

  private patch(p: Partial<HudView>): void {
    this.view = { ...this.view, ...p }
    this.listeners.forEach((l) => l())
  }

  private log(kind: ActivityItem['kind'], text: string): void {
    const item: ActivityItem = { id: this.seq++, at: Date.now(), kind, text }
    this.view = { ...this.view, activity: [item, ...this.view.activity].slice(0, MAX_ACTIVITY) }
    this.listeners.forEach((l) => l())
  }

  // ---------------------------------------------------------------- lifecycle

  async init(): Promise<void> {
    const api = window.jarvis
    const st = await api.getState()
    this.detector.setSensitivity(st.settings.clapSensitivity)
    this.patch({ settings: st.settings, size: st.window.size })
    this.offs.push(
      api.onWindow((w) => this.patch({ size: w.size })),
      api.onSettings((settings) => this.onSettingsChanged(settings)),
      api.onToggleWake(() => (this.view.state === 'STANDBY' ? this.wake('hotkey') : this.sleep('hotkey'))),
      api.onKilled(() => this.onKilledLocally()),
      api.onPresence((reason) => this.onPresence(reason)),
      api.onDebugMode((m) => (m === 'orb' ? this.minimize() : (UI_MODES as readonly string[]).includes(m) && this.setMode(m as UiMode))), // used by the --snapshot-mode test flag
      api.voice.onEvent((e) => this.onVoice(e))
    )
    void this.brain.connect()
    this.syncSpot()
    // Never block start-up on the microphone permission prompt (it waits for the user to answer).
    if (st.settings.clapWake) void this.startMic()
    this.sysTimer = window.setInterval(() => {
      void this.pollSys()
      if (this.view.size === 'full' && !document.hidden && this.brain.online) this.ping()
    }, 5000)
    void this.pollSys()
    this.centreTimer = window.setInterval(() => this.pollCentre(), 3000)
    // Every 30 s: tell the brain whether you're at the computer, so it never speaks up to an empty room or a locked screen.
    this.presenceTimer = window.setInterval(() => void this.sendPresence(), 30000)
    // FRIDAY starting (at login, or opened by hand) counts as "you just opened the laptop".
    if (st.settings.talkOnOpen) this.presencePending = 'start'
  }

  // ---------------------------------------------------------------- live conversation

  /** The laptop was opened or unlocked: FRIDAY speaks first (setting "Talk when I open the laptop"). */
  private onPresence(reason: string): void {
    const s = this.view.settings
    if (!s?.talkOnOpen || this.view.kill.active || this.view.lock.locked) return
    if (!this.brain.online) {
      this.presencePending = reason
      return
    }
    this.presencePending = ''
    if (this.liveOn) return // already talking
    if (s.liveConversation) void this.startLive(reason, true)
    else if (this.view.state === 'STANDBY') this.wake('ui')
  }

  private async sendPresence(): Promise<void> {
    if (!this.brain.online) return
    try {
      const p = await window.jarvis.presenceState()
      this.brain.send({ type: 'presence_state', idle_s: p.idle, locked: p.locked })
    } catch {
      /* the next one comes in 30 s */
    }
  }

  private liveWanted(): boolean {
    return !!this.view.settings?.liveConversation && this.brain.online && !this.view.kill.active
  }

  /** Open a hands-free conversation. `greet`: FRIDAY speaks first (laptop opened). Falls back to the old path if anything fails. */
  private async startLive(reason: string, greet: boolean, command = ''): Promise<void> {
    if (this.liveOn || this.view.kill.active) return
    this.liveOn = true
    this.liveCommand = command
    clearTimeout(this.idle)
    this.spotRunning = false
    window.jarvis.voice.command('stop') // the wake-word listener hands the microphone over
    this.mic.stop() // the clap detector's raw microphone stream would bypass echo cancellation
    this.speaker.stop()
    window.jarvis.setSize('full')
    this.wakeHooks.forEach((h) => h())
    this.patch({ state: 'LISTENING', awake: true, sublabel: 'LIVE', response: null, mic: 'LIVE', voice: { status: 'listening', heard: '' } })
    try {
      await this.liveAudio.start((b64) => this.brain.send({ type: 'live_audio', data: b64 }))
    } catch (e) {
      this.liveOn = false
      this.log('error', `Microphone unavailable for conversation: ${(e as Error).message}`)
      this.patch({ sublabel: '' })
      if (reason !== 'start' && reason !== 'unlock' && reason !== 'resume') this.wakeClassic('ui', command)
      return
    }
    this.brain.send({ type: 'live_start', reason, greet, command })
    this.log('event', greet ? `Laptop opened (${reason}): FRIDAY is saying hello.` : `Woke (${reason}): live conversation.`)
    window.clearInterval(this.liveTimer)
    this.liveTimer = window.setInterval(() => this.liveTick(), 200)
  }

  /** SPEAKING exactly while FRIDAY's voice is playing; LISTENING otherwise. */
  private liveTick(): void {
    if (!this.liveOn) return
    const talking = this.liveAudio.playing
    if (talking && this.view.state !== 'SPEAKING') this.patch({ state: 'SPEAKING' })
    else if (!talking && this.view.state === 'SPEAKING') this.patch({ state: 'LISTENING' })
  }

  private endLive(reason: string, error: boolean): void {
    if (!this.liveOn && !this.liveAudio.running) return
    this.liveOn = false
    window.clearInterval(this.liveTimer)
    this.liveAudio.stop()
    const command = this.liveCommand
    this.liveCommand = ''
    if (this.view.settings?.clapWake && !this.view.kill.active) void this.startMic()
    if (error) {
      this.log('error', `Live conversation unavailable (${reason}). Using the one-command mode.`)
      this.patch({ state: 'STANDBY', sublabel: '' })
      if (command) this.wakeClassic('wakeword', command)
      else if (reason !== 'kill switch' && reason !== 'locked') this.wakeClassic('ui')
      return
    }
    this.log('event', `Conversation ended (${reason}).`)
    if (this.view.state !== 'STANDBY') this.sleep(`conversation ended: ${reason}`)
  }

  private centreOpen(): boolean {
    return this.view.settings?.hudStyle === 'centre' && this.view.size === 'full' && !document.hidden && this.brain.online
  }

  /** Real data for the command centre: metrics every 3 s, health every 6 s, tasks every 9 s (task changes also arrive live). */
  private pollCentre(): void {
    if (!this.centreOpen()) return
    this.tick++
    this.brain.send({ type: 'system' })
    if (this.tick % 2 === 0) this.brain.send({ type: 'health' })
    if (this.tick % 3 === 0) this.brain.send({ type: 'tasks' })
    if (this.tick % 3 === 0 && this.view.page === 'autopilot') this.brain.send({ type: 'autopilot' })
  }

  refreshCentre(): void {
    if (!this.brain.online) return
    if (this.view.page === 'settings') this.refreshSettings()
    if (this.view.page === 'autopilot') this.brain.send({ type: 'autopilot' })
    this.brain.send({ type: 'system' })
    this.brain.send({ type: 'health' })
    this.brain.send({ type: 'tasks' })
  }

  setPage(page: CentrePage): void {
    this.touch()
    // Pages backed by an existing workspace use its real data; every other page leaves the workspace closed.
    const mode = page === 'research' ? 'research' : page === 'files' ? 'files' : page === 'dev' ? 'coding' : 'assistant'
    this.patch({ page, notice: null })
    if (page === 'settings') this.refreshSettings()
    if (page === 'autopilot') this.brain.send({ type: 'autopilot' })
    if (mode !== this.view.mode || mode !== 'assistant') this.setMode(mode)
    this.refreshCentre()
  }

  /** The app's own settings changed (from the menu bar or the Settings page): apply what needs applying right away. */
  private onSettingsChanged(next: Settings): void {
    const prev = this.view.settings
    this.patch({ settings: next })
    if (!prev) return
    if (prev.clapSensitivity !== next.clapSensitivity) this.detector.setSensitivity(next.clapSensitivity)
    if (prev.voiceWake !== next.voiceWake) {
      this.spotBroken = false
      this.syncSpot()
    }
    if (prev.clapWake !== next.clapWake) {
      if (next.clapWake) void this.startMic()
      else if (this.view.state === 'STANDBY') {
        this.mic.stop()
        this.patch({ mic: 'OFF' })
      }
    }
  }

  refreshSettings(): void {
    if (!this.brain.online) return
    this.brain.send({ type: 'settings_get' })
    this.brain.send({ type: 'memory_list' })
  }

  /** Change an interface setting (saved by the app). The outcome appears beside the control. */
  async setHudSetting(key: string, patch: SettingsPatch): Promise<void> {
    this.touch()
    try {
      const r = await window.jarvis.setSettings(patch)
      this.patch({ settingsResult: { key, ok: r.ok, reason: r.reason, at: Date.now() } })
    } catch (e) {
      this.patch({ settingsResult: { key, ok: false, reason: `Could not save: ${(e as Error).message}`, at: Date.now() } })
    }
  }

  /** Change a setting the brain owns (model, voice, alerts). The brain validates it and answers with the new real state. */
  setBrainSetting(key: string, value: unknown): void {
    this.touch()
    if (!this.brain.send({ type: 'settings_set', key, value })) this.patch({ settingsResult: { key, ok: false, reason: 'Brain is offline: nothing was changed.', at: Date.now() } })
  }

  /** Autopilot actions are the user's own clicks on the Autopilot page; the brain validates each one and answers with the new state. */
  setAutopilotMaster(enabled: boolean): void {
    this.touch()
    if (!this.brain.send({ type: 'autopilot_master', enabled })) this.patch({ autopilotResult: { ok: false, reason: 'Brain is offline: nothing was changed.', at: Date.now() } })
  }

  setAutopilotOrder(id: string, patch: Record<string, unknown>): void {
    this.touch()
    this.brain.send({ type: 'autopilot_order', id, patch })
  }

  runAutopilotOrder(id: string): void {
    this.touch()
    this.brain.send({ type: 'autopilot_run', id })
  }

  briefNow(): void {
    this.touch()
    this.brain.send({ type: 'brief_now' })
  }

  speakBrief(): void {
    this.touch()
    this.brain.send({ type: 'brief_speak' })
  }

  forgetMemory(id: number): void {
    this.brain.send({ type: 'memory_forget', id })
  }

  revokeDevice(id: string): void {
    this.brain.send({ type: 'device_revoke', device_id: id })
  }

  /** Setup screen: hand an API key to the brain, which checks it with the provider and keeps it only in the Keychain. */
  setKey(kind: 'gemini' | 'fish' | 'telegram', value: string): void {
    if (!this.brain.send({ type: 'key_set', kind, value })) this.patch({ settingsResult: { key: `key_${kind}`, ok: false, reason: 'Brain is not running yet: nothing was saved.', at: Date.now() } })
  }

  /** Setup screen: ask for the microphone now (macOS shows its prompt), then start clap detection if it is on. */
  async askMic(): Promise<boolean> {
    const granted = await window.jarvis.requestMic()
    if (granted && this.view.settings.clapWake && this.view.mic !== 'CLAP' && this.view.mic !== 'LIVE') void this.startMic()
    return granted
  }

  /** Windows: import a vCard contacts file the owner picked. */
  async importContacts(): Promise<void> {
    const path = await window.jarvis.pickContacts()
    if (!path) return
    if (!this.brain.send({ type: 'contacts_import', path })) this.patch({ settingsResult: { key: 'contacts', ok: false, reason: 'Brain is offline.', at: Date.now() } })
  }

  /** Telegram: ask the brain for a one-time /link code, or to send a test message. */
  telegram(action: 'telegram_link' | 'telegram_test'): void {
    if (!this.brain.send({ type: action })) this.patch({ settingsResult: { key: action, ok: false, reason: 'Brain is offline.', at: Date.now() } })
  }

  setKillPhrase(phrase: string, again: string): void {
    this.brain.send({ type: 'kill_phrase_set', phrase, again })
  }

  playVoiceSample(): void {
    this.brain.send({ type: 'voice_sample' })
  }

  /** Mute or unmute FRIDAY's spoken voice (the brain keeps the setting). */
  setVoice(enabled: boolean): void {
    this.touch()
    this.brain.send({ type: 'voice_set', enabled })
    if (this.view.page === 'settings') this.brain.send({ type: 'settings_get' }) // the Settings page shows the new state
  }

  cancelTask(id: string): void {
    this.touch()
    if (!this.brain.send({ type: 'task_cancel', id })) this.patch({ notice: 'Brain is offline: nothing was cancelled.' })
  }

  private async pollSys(): Promise<void> {
    if (this.view.size !== 'full' || document.hidden) return
    try {
      this.patch({ sys: await window.jarvis.sysInfo() })
    } catch {
      /* ignore: readout simply stays as it was */
    }
  }

  private async startMic(): Promise<void> {
    const granted = await window.jarvis.requestMic()
    const ok = granted && (await this.mic.start())
    this.patch({ mic: ok ? (this.view.state === 'STANDBY' ? 'CLAP' : 'LIVE') : granted ? 'OFF' : 'DENIED' })
    if (!ok) this.log('error', granted ? 'Microphone unavailable. Double-clap wake is off.' : 'Microphone permission denied. Double-clap wake is off.')
  }

  private onFrame(f: { t: number; rms: number; hf: number }): void {
    const ev = this.detector.push(f)
    if (ev?.type === 'double' && this.view.state === 'STANDBY') this.wake('clap')
  }

  // ---------------------------------------------------------------- wake / sleep

  /** `command` is what followed the wake phrase in the same breath ("Friday, open Chrome"): FRIDAY wakes quietly and runs it. */
  wake(source: 'clap' | 'hotkey' | 'tray' | 'gesture' | 'ui' | 'wakeword', command = ''): void {
    if (this.view.state !== 'STANDBY' || this.view.kill.active || !this.view.settings.setupDone) return
    if (this.liveWanted()) {
      void this.startLive(source, false, command)
      return
    }
    this.wakeClassic(source, command)
  }

  /** The original one-command-at-a-time wake (Fish voice): used when live conversation is off or unavailable. */
  private wakeClassic(source: 'clap' | 'hotkey' | 'tray' | 'gesture' | 'ui' | 'wakeword', command = ''): void {
    if (this.view.kill.active) return
    clearTimeout(this.idle)
    this.spotRunning = false
    window.jarvis.voice.command('stop') // the wake-word listener hands the microphone to normal listening
    window.jarvis.setSize('full')
    this.wakeHooks.forEach((h) => h())
    const quiet = command.trim() !== ''
    const text = quiet ? '' : greeting({ now: new Date(), address: this.view.settings.address, brainOnline: this.brain.online })
    this.patch({ state: quiet ? 'LISTENING' : 'SPEAKING', awake: true, sublabel: '', response: quiet ? null : { text, ok: true, at: Date.now() }, mic: this.mic.live ? 'LIVE' : this.view.mic })
    this.log('event', quiet ? `Woke (${source}).` : `Woke (${source}). ${text}`)
    this.brain.send(quiet ? { type: 'wake', source } : { type: 'wake', source, text }) // the brain says the greeting aloud (Fish voice) when voice is on
    if (quiet) this.submit(command, 'voice')
    else this.speak(text)
    this.touch()
  }

  // ---------------------------------------------------------------- wake word ("Friday" / "Hey Friday")

  /** True while the speech listener is asked to wait for the wake phrase. */
  private spotRunning = false
  private spotBroken = false
  private brainTalking = false

  /** Listen for the wake phrase exactly while FRIDAY sleeps, the setting is on, and nothing (kill switch, FRIDAY's own voice) says otherwise. */
  private syncSpot(): void {
    const v = this.view
    const want = !!v.settings?.voiceWake && v.state === 'STANDBY' && !v.kill.active && !this.brainTalking && !this.spotBroken
    if (want && !this.spotRunning) {
      this.spotRunning = true
      window.jarvis.voice.command('spot')
    } else if (!want && this.spotRunning) {
      this.spotRunning = false
      window.jarvis.voice.command('stop')
      if (!v.settings?.voiceWake) this.patch({ voiceWake: 'off' })
    }
  }

  private onSpotWake(spoken: string): void {
    this.spotRunning = false
    if (this.view.state !== 'STANDBY') return
    this.wake('wakeword', stripWakePhrase(spoken))
  }

  /** Speak through the real audio path; SPEAKING lasts exactly as long as playback does.
   *  With voice output off (the default) the reply stays on screen as text and FRIDAY goes straight back to listening. */
  private speak(text: string): void {
    if (!this.view.settings?.voiceOutput) {
      this.afterSpeech()
      return
    }
    this.stopListening()
    this.patch({ state: 'SPEAKING' })
    this.speaker
      .speak(text)
      .catch((e: Error) => this.log('error', `Speech failed: ${e.message}`))
      .finally(() => {
        if (this.view.state === 'SPEAKING' && !this.speaker.playing) this.afterSpeech()
      })
  }

  /** The brain speaks replies itself (Fish Audio) and says when it starts and stops. The microphone must stay off for all of
   *  that time, or the recognizer hears FRIDAY and answers it. A timer stops a lost "ended" message from leaving it deaf. */
  private holdForBrainVoice(): void {
    if (this.view.state === 'STANDBY' || this.view.kill.active) return
    window.clearTimeout(this.voiceEndTimer) // speech started again (the answer after "right away"): an earlier "ended" must not turn the mic on mid-sentence
    this.stopListening()
    this.patch({ state: 'SPEAKING' })
    window.clearTimeout(this.brainVoiceTimer)
    this.brainVoiceTimer = window.setTimeout(() => this.brainVoiceEnded(true), 60_000)
  }

  private voiceEndTimer = 0

  private brainVoiceEnded(immediately = false): void {
    window.clearTimeout(this.brainVoiceTimer)
    // A short tail: the room still echoes for a moment after the last word.
    window.clearTimeout(this.voiceEndTimer)
    this.voiceEndTimer = window.setTimeout(() => {
      if (this.view.state === 'SPEAKING' && !this.speaker.playing) this.afterSpeech()
    }, immediately ? 0 : 1200)
  }

  /** True from a spoken "right away" until the real answer arrives: the mic stays off in between, the command is still running. */
  private waitingForAnswer = false

  private afterSpeech(): void {
    if (this.waitingForAnswer) {
      this.patch({ state: 'PROCESSING' })
      return
    }
    this.patch({ state: 'LISTENING' })
    this.touch()
    this.startListening()
  }

  // ---------------------------------------------------------------- voice input

  /** Begin on-device speech recognition. Only ever called after the user woke FRIDAY, and never while he speaks. */
  private startListening(): void {
    const v = this.view
    if (v.kill.active || v.state !== 'LISTENING' || v.voice.status === 'listening' || v.voice.status === 'unavailable' || v.voice.status === 'denied') return
    window.jarvis.voice.command('start')
  }

  private stopListening(): void {
    window.jarvis.voice.command('stop')
    if (this.view.voice.status === 'listening') this.patch({ voice: { status: 'idle', heard: '' } })
  }

  private onVoice(e: { type: string; [k: string]: unknown }): void {
    switch (e.type) {
      case 'spotting':
        this.patch({ voiceWake: 'on' })
        break
      case 'wake':
        this.onSpotWake(String(e.text ?? ''))
        break
      case 'started':
        this.patch({ voice: { status: 'listening', heard: '' } })
        break
      case 'partial': {
        const text = String(e.text ?? '')
        this.patch({ voice: { status: 'listening', heard: text } })
        this.brain.send({ type: 'heard', text }) // local kill-phrase check in the brain
        this.touch()
        break
      }
      case 'final': {
        // "hey jarvis" alone is a wake-up, not a question: drop it, and the 'stopped' event resumes listening.
        const text = stripWakePhrase(String(e.text ?? ''))
        this.patch({ voice: { status: 'idle', heard: '' } })
        if (text && this.view.state === 'LISTENING') this.submit(text, 'voice')
        break
      }
      case 'stopped':
        if (this.view.voice.status === 'listening') this.patch({ voice: { status: 'idle', heard: '' } })
        if (this.view.state === 'LISTENING') window.setTimeout(() => this.startListening(), 250) // keep listening until idle timeout
        break
      case 'auth':
        if (e.status !== 'authorized') {
          this.spotRunning = false
          this.spotBroken = true
          this.patch({ voice: { status: 'denied', heard: '' }, voiceWake: 'denied' })
          this.log('error', 'Speech recognition permission was not granted. Type your commands, or allow it in System Settings → Privacy & Security → Speech Recognition.')
        }
        break
      case 'error':
        if (this.spotRunning) {
          // Only the wake-word listener failed: say so, and leave normal listening alone.
          this.spotRunning = false
          this.spotBroken = true
          this.patch({ voiceWake: 'unavailable' })
          this.log('error', `Wake word unavailable: ${String(e.message ?? 'unknown error')}. Double-clap, the hotkey or the tray still wake FRIDAY.`)
          break
        }
        this.patch({ voice: { status: 'unavailable', heard: '' } })
        this.log('error', `Voice input unavailable: ${String(e.message ?? 'unknown error')}`)
        break
      case 'exit':
        if (this.view.voice.status === 'listening') this.patch({ voice: { status: 'idle', heard: '' } })
        break
    }
  }

  sleep(why = 'user'): void {
    clearTimeout(this.idle)
    if (this.liveOn) {
      this.liveOn = false
      window.clearInterval(this.liveTimer)
      this.liveAudio.stop()
      this.brain.send({ type: 'live_stop', reason: `sleep (${why})` })
      if (this.view.settings?.clapWake && !this.view.kill.active) void this.startMic()
    }
    this.speaker.stop()
    window.jarvis.stopSpeaking()
    this.stopListening()
    window.jarvis.setSize(this.view.settings.sleepSize)
    this.patch({ state: 'STANDBY', sublabel: '', response: null, mic: this.mic.live ? 'CLAP' : this.view.mic, mode: 'assistant' })
    this.brain.send({ type: 'sleep', why })
    window.setTimeout(() => this.syncSpot(), 600) // after the microphone has been released
  }

  /** Shrink to the corner orb without going to sleep: listening and conversation carry on. */
  minimize(): void {
    window.jarvis.setSize('orb')
  }

  expand(): void {
    window.jarvis.setSize('full')
  }

  toggleListening(): void {
    if (this.view.state === 'STANDBY') this.wake('ui')
    else if (this.view.state === 'SPEAKING') this.stopSpeaking()
    else this.sleep('reactor button')
  }

  /** Cut FRIDAY off mid-sentence. */
  stopSpeaking(): void {
    if (this.liveOn) {
      this.liveAudio.flush()
      this.patch({ state: 'LISTENING' })
      return
    }
    this.speaker.stop()
    window.jarvis.stopSpeaking()
    if (this.view.state === 'SPEAKING') this.afterSpeech()
  }

  /** Any user interaction pushes back the idle-sleep timer. */
  touch(): void {
    clearTimeout(this.idle)
    if (this.liveOn) return // a live conversation ends itself after silence (the brain watches it)
    if (this.view.state === 'STANDBY' || this.view.settings?.sleepSize === 'full') return
    this.idle = window.setTimeout(() => this.sleep('idle'), IDLE_SLEEP_MS)
  }

  setMode(mode: UiMode): void {
    this.touch()
    this.patch({ mode, ...(mode === 'assistant' || mode === 'focus' || mode === 'voice' || mode === 'globe' ? { workspace: null } : {}) })
    if (mode === 'files') this.browse(this.view.workspace?.kind === 'files' ? this.view.workspace.title : '~/Documents')
    if (mode === 'coding') this.requestWorkspace('coding', '~/Developer/JARVIS')
  }

  requestWorkspace(kind: 'files' | 'coding', path: string): void {
    if (!this.brain.send({ type: 'workspace', kind, path })) this.log('error', 'Brain is offline: workspace unavailable.')
  }

  browse(path: string): void {
    this.requestWorkspace('files', path)
  }

  openPath(path: string): void {
    this.touch()
    this.brain.send({ type: 'open_path', path })
  }

  closeWorkspace(): void {
    this.patch({ workspace: null, mode: this.view.mode === 'focus' ? 'focus' : 'assistant' })
  }

  // ---------------------------------------------------------------- commands

  submit(raw: string, via: 'typed' | 'voice' = 'typed'): boolean {
    const text = raw.trim()
    if (!text) return false
    this.touch()
    if (this.view.kill.active) {
      this.log('error', 'Kill switch is active. Re-enable FRIDAY first.')
      return false
    }
    if (this.view.lock.locked) {
      this.log('error', 'FRIDAY is locked. Authenticate with Touch ID.')
      this.unlock()
      return false
    }
    if (this.liveOn) {
      this.log('command', text)
      this.brain.send({ type: 'live_text', text })
      return true
    }
    const id = this.seq++
    this.log('command', via === 'voice' ? `🎙 ${text}` : text)
    this.stopListening()
    if (!this.brain.send({ type: 'command', id, text })) {
      const msg = 'Brain is offline. Start it with: npm run brain'
      this.log('error', msg)
      this.patch({ response: { text: msg, ok: false, at: Date.now() }, state: this.view.state === 'STANDBY' ? 'STANDBY' : 'ERROR' })
      window.setTimeout(() => this.view.state === 'ERROR' && this.patch({ state: 'LISTENING' }), 2500)
      return true
    }
    this.patch({ state: 'PROCESSING', response: null })
    return true
  }

  answerConfirm(approve: boolean): void {
    const c = this.view.confirm
    if (!c) return
    this.touch()
    this.brain.send({ type: 'confirm', id: c.id, approve })
  }

  /** Measures the real round trip to the brain. Cheap: one small message every 5 s while full-screen. */
  private ping(): void {
    this.brain.send({ type: 'ping', t: performance.now() })
  }

  unlock(): void {
    this.brain.send({ type: 'unlock' })
  }

  /** Turning the lock on or off asks the owner to authenticate (Touch ID) first. */
  setLock(on: boolean): void {
    this.brain.send({ type: 'set_lock', on })
  }

  resetKill(): void {
    this.brain.send({ type: 'kill_reset' })
  }

  emergencyKill(): void {
    this.brain.send({ type: 'kill', reason: 'hud button' })
    this.onKilledLocally()
  }

  private onBrain(m: BrainMessage): void {
    switch (m.type) {
      case 'hello':
        this.patch({ kill: m.kill, egress: m.egress ?? null, confirm: m.pending[0] ?? null, globePoints: m.globe ?? [], lock: m.lock ?? { required: false, locked: false }, net: { latencyMs: null, started: m.started ?? null, provider: m.provider ?? null } })
        this.ping()
        if (m.kill.active) this.onKilledLocally()
        break
      case 'pong':
        this.patch({ net: { ...this.view.net, latencyMs: Math.max(0, Math.round(performance.now() - m.t)) } })
        break
      case 'lock':
        this.patch({ lock: { required: m.required, locked: m.locked } })
        break
      case 'ui':
        if ((UI_MODES as readonly string[]).includes(m.mode)) this.setMode(m.mode as UiMode)
        break
      case 'globe':
        this.patch({ globePoints: m.points })
        if (m.points.length) this.patch({ mode: 'globe', workspace: null })
        break
      case 'workspace': {
        const { type: _t, ...data } = m
        void _t
        const kind = data.kind
        this.patch({ workspace: data as WorkspaceData, mode: kind === 'research' ? 'research' : kind === 'coding' ? 'coding' : 'files' })
        break
      }
      case 'steps':
        if (m.reset) this.patch({ steps: [] })
        else if (m.id !== undefined && m.name && m.status) {
          const step: Step = { id: m.id, name: m.name, status: m.status }
          const rest = this.view.steps.filter((x) => x.id !== m.id)
          const steps = [...rest, step].sort((a, b) => a.id - b.id).slice(-12)
          this.patch({ steps })
          if (this.view.mode === 'assistant' && steps.length > 1 && this.view.settings?.hudStyle !== 'centre') this.patch({ mode: 'automation' }) // multi-step work: show it (the command centre's task panel already does)
        }
        break
      case 'state':
        if ((STATES as readonly string[]).includes(m.state)) this.patch({ state: m.state as JarvisState })
        break
      case 'confirm_request':
        window.jarvis.setSize('full')
        this.patch({ confirm: { id: m.id, summary: m.summary, tier: m.tier } })
        this.log('event', `Confirmation needed: ${m.summary}`)
        break
      case 'confirm_resolved':
        if (this.view.confirm?.id === m.id) this.patch({ confirm: null })
        break
      case 'killed':
        this.onKilledLocally()
        break
      case 'kill_reset':
        if (m.ok) {
          this.patch({ kill: { ...this.view.kill, active: false }, state: 'STANDBY' })
          this.log('event', 'FRIDAY re-enabled.')
          this.syncSpot()
        } else this.log('error', 'Re-enable was not authenticated.')
        break
      case 'live_state':
        if (m.status === 'open') this.log('event', `Live conversation open${m.model ? ` (${m.model})` : ''}.`)
        break
      case 'live_audio':
        if (this.liveOn) {
          this.liveAudio.play(m.data)
          if (this.view.state !== 'SPEAKING') this.patch({ state: 'SPEAKING' })
        }
        break
      case 'live_interrupted':
        this.liveAudio.flush()
        if (this.liveOn) this.patch({ state: 'LISTENING' })
        break
      case 'live_transcript':
        if (m.who === 'user') this.patch({ voice: { status: 'listening', heard: m.text } })
        else this.patch({ response: { text: m.text, ok: true, at: Date.now() } })
        break
      case 'live_turn_done':
        if (this.view.voice.heard) this.log('command', `🎙 ${this.view.voice.heard}`)
        if (this.view.response?.text) this.log('response', this.view.response.text)
        this.patch({ voice: { status: 'listening', heard: '' } })
        break
      case 'live_ended':
        this.endLive(m.reason, !!m.error)
        break
      case 'ack':
        // "Right away, sir." The command is still running; show the line now and keep the microphone off until the answer.
        this.waitingForAnswer = true
        this.log('event', m.text)
        break
      case 'response':
        this.waitingForAnswer = false
        if (m.ignored) {
          // The brain recognised the command as FRIDAY's own voice coming back through the microphone: do nothing, keep listening.
          if (this.view.state === 'PROCESSING') this.afterSpeech()
          break
        }
        this.log(m.ok ? 'response' : 'error', m.text)
        this.patch({ response: { text: m.text, ok: m.ok, at: Date.now() } })
        if (m.ok && this.view.state === 'PROCESSING') {
          if (m.speaking) this.holdForBrainVoice()
          else this.speak(m.text)
        } else if (this.view.state === 'PROCESSING') this.patch({ state: 'LISTENING' })
        this.touch()
        break
      case 'speaking':
        // The wake-word listener is deaf while FRIDAY talks (its own voice could say "Friday").
        if (m.on) {
          this.brainTalking = true
          this.syncSpot()
          this.holdForBrainVoice()
        } else {
          this.brainVoiceEnded()
          window.setTimeout(() => {
            this.brainTalking = false
            this.syncSpot()
          }, 1500)
        }
        break
      case 'tool_result':
        this.log(m.ok ? 'event' : 'error', `${m.name}: ${m.ok ? 'done' : m.reason}`)
        break
      case 'system': {
        const { type: _t, ...snap } = m
        void _t
        const keep = (a: number[], v: number | null | undefined): number[] => (typeof v === 'number' ? [...a, v].slice(-60) : a)
        const h = this.view.history
        this.patch({
          system: snap as SystemSnap,
          history: { cpu: keep(h.cpu, snap.cpu?.pct), mem: keep(h.mem, snap.mem?.pct), down: keep(h.down, snap.net?.down_bps), up: keep(h.up, snap.net?.up_bps) }
        })
        break
      }
      case 'health': {
        const { type: _t, ...snap } = m
        void _t
        this.patch({ health: snap as HealthSnap })
        break
      }
      case 'tasks':
        this.patch({ tasks: [...m.tasks].sort((a, b) => b.created - a.created).slice(0, 40) })
        break
      case 'task':
        this.patch({ tasks: [m.task, ...this.view.tasks.filter((t) => t.id !== m.task.id)].sort((a, b) => b.created - a.created).slice(0, 40) })
        break
      case 'settings': {
        const { type: _t, result, ...data } = m
        void _t
        this.patch({ settingsData: data as SettingsData, ...(result ? { settingsResult: { ...result, at: Date.now() } } : {}) })
        break
      }
      case 'memories':
        this.patch({ memories: m.items })
        break
      case 'autopilot': {
        const { type: _t, result, ...snap } = m
        void _t
        this.patch({ autopilot: snap as AutopilotSnap, ...(result ? { autopilotResult: { ...result, at: Date.now() } } : {}) })
        break
      }
      case 'nudge':
        this.log('event', `FRIDAY spoke up: ${m.text}`)
        break
      case 'autopilot_event':
        this.patch({ autopilotResult: { ok: m.entry.ok, reason: `${m.entry.title}: ${m.entry.summary}`, at: Date.now() } })
        if (this.view.page === 'autopilot') this.brain.send({ type: 'autopilot' })
        break
      case 'task_cancel_result':
        this.patch({ notice: m.ok ? 'Task cancelled.' : m.reason || 'That task could not be cancelled (it may already be finished).' })
        break
    }
  }

  private onKilledLocally(): void {
    this.liveOn = false
    window.clearInterval(this.liveTimer)
    this.liveAudio.stop()
    this.syncSpot() // the kill switch ends all listening, the wake word included
    clearTimeout(this.idle)
    this.speaker.stop()
    window.jarvis.stopSpeaking()
    window.jarvis.voice.command('stop')
    this.mic.stop()
    window.jarvis.setSize('full')
    this.patch({
      kill: { ...this.view.kill, active: true },
      state: 'ERROR',
      confirm: null,
      mic: 'OFF',
      response: { text: 'KILL SWITCH ACTIVE. Network severed, memory cleared, microphone stopped.', ok: false, at: Date.now() }
    })
    this.log('error', 'Kill switch triggered.')
  }

  /** Dev only: force a state to preview the reactor. Clearly labelled on screen. */
  devForce(state: JarvisState): void {
    if (!import.meta.env.DEV) return
    clearTimeout(this.idle)
    if (state !== 'STANDBY') window.jarvis.setSize('full')
    this.patch({ state, sublabel: 'DEV PREVIEW' })
  }

  dispose(): void {
    this.offs.forEach((o) => o())
    this.liveAudio.stop()
    window.clearInterval(this.liveTimer)
    this.speaker.dispose()
    this.mic.stop()
    this.brain.close()
    clearTimeout(this.idle)
    clearInterval(this.sysTimer)
    clearInterval(this.centreTimer)
    clearInterval(this.presenceTimer)
  }
}
