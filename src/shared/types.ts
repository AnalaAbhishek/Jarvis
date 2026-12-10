/** The assistant's operating state. Drives the reactor and mirrors the brain's state machine. */
export type JarvisState = 'STANDBY' | 'LISTENING' | 'PROCESSING' | 'SPEAKING' | 'ERROR'

export const STATES: readonly JarvisState[] = ['STANDBY', 'LISTENING', 'PROCESSING', 'SPEAKING', 'ERROR']

/** `full`: the full-screen command centre. `orb`: a tiny corner presence while asleep. */
export type SizeMode = 'orb' | 'full'

export type Corner = 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right'

export const ORB_PX = 120

export interface WindowState {
  size: SizeMode
  corner: Corner
}

export interface Settings extends WindowState {
  /** How the user is addressed in greetings. */
  address: string
  /** Where the HUD goes when JARVIS returns to STANDBY. `full` keeps the command centre up permanently. */
  sleepSize: SizeMode
  /** macOS `say` voice used until the neural voice lands (Phase 4). */
  voice: string
  /** Clap detector sensitivity 0..1 (higher = easier to trigger). */
  clapSensitivity: number
  /** Whether the double-clap wake detector is enabled. */
  clapWake: boolean
  /** Whether saying "Friday" or "Hey Friday" wakes FRIDAY (on-device speech recognition listens while it sleeps). */
  voiceWake: boolean
  /** Speak replies aloud. Off by default: JARVIS listens, but answers in text only. */
  voiceOutput: boolean
  /** Open FRIDAY when you log in to the Mac (packaged app only). */
  startAtLogin: boolean
  /** Every time the laptop is opened or unlocked, FRIDAY speaks first: a greeting and what matters right now. */
  talkOnOpen: boolean
  /** Real back-and-forth conversation (Gemini Live): hands-free, interruptible, human voice. Off falls back to one command at a time. */
  liveConversation: boolean
  /** Awake look: `glass` is the small panel at the top of the screen; `centre` is the full-screen command centre with live panels; `reactor` is the original full-screen reactor. */
  hudStyle: 'glass' | 'reactor' | 'centre'
  /** Command centre: `reduced` slows the reactor and stops decorative motion. */
  animation: 'full' | 'reduced'
  /** Command centre panel spacing and text size. */
  density: 'comfortable' | 'compact'
  /** Command centre panel accent colour (the reactor keeps its own palette). */
  accent: 'cyan' | 'orange' | 'green'
  /** The first-run setup has been finished (or skipped). Until then the app opens the setup window. */
  setupDone: boolean
  /** Check GitHub for new versions and install them on restart. */
  autoUpdate: boolean
}

/** Size of the glass panel window (the panel draws 10 px inside it for its shadow). */
export const GLASS_W = 460
export const GLASS_H = 300

export const DEFAULT_SETTINGS: Settings = {
  size: 'orb',
  corner: 'bottom-right',
  address: 'sir',
  sleepSize: 'orb',
  voice: 'Daniel',
  clapSensitivity: 0.5,
  clapWake: true,
  voiceWake: true,
  voiceOutput: false,
  startAtLogin: false,
  talkOnOpen: false,
  liveConversation: true,
  hudStyle: 'glass',
  animation: 'full',
  density: 'comfortable',
  accent: 'cyan',
  setupDone: false,
  autoUpdate: true
}

/** What the app's brain process is doing: first-launch setup, starting, running, or stuck (with a reason to show). */
export type BrainStatus =
  | { phase: 'setup'; detail: string }
  | { phase: 'starting' }
  | { phase: 'running' }
  | { phase: 'failed'; detail: string }

/** Privacy panes the setup screen may open in System Settings. */
export const PRIVACY_PANES = ['microphone', 'speech', 'accessibility', 'automation', 'contacts'] as const
export type PrivacyPane = (typeof PRIVACY_PANES)[number]

/** Real host measurements supplied by the main process. */
export interface SysInfo {
  platform: string
  release: string
  arch: string
  cpus: number
  /** 1-minute load average divided by core count, 0..1+ */
  load: number
  memUsedPct: number
  uptimeH: number
}

