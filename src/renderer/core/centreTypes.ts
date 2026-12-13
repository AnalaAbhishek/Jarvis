/** Shapes of the real data the brain sends to the command centre. Every field that can be unreadable is nullable: the screen shows
 *  "unavailable" for null and never substitutes a number. */

export type CentrePage = 'home' | 'autopilot' | 'chat' | 'voice' | 'research' | 'browser' | 'apps' | 'files' | 'tasks' | 'calendar' | 'comms' | 'dev' | 'system' | 'settings'

export interface SystemSnap {
  ts: number
  cpu: { pct: number; user: number; sys: number; idle: number } | null
  mem: { used: number; total: number; pct: number; approx: boolean } | null
  swap: { used_mb: number; total_mb: number; pct: number } | null
  disk: { used: number; total: number; free: number; pct: number } | null
  net: { iface: string; down_bps: number | null; up_bps: number | null } | null
  battery: { pct: number; state: string; remaining: string | null; on_ac: boolean } | null
  load: number[] | null
  cores: number | null
  uptime_s: number | null
  processes: { count: number; top: Array<{ pid: number; cpu: number; mem: number; name: string }> } | null
  gpu: null
  temperature: null
  unavailable: Record<string, string>
  errors: Record<string, string>
}

export interface HealthSnap {
  brain: { ok: boolean; state: string; started: number }
  model: { name: string | null; cloud: boolean }
  voice: { available: boolean; enabled: boolean; speaking: boolean; status: string }
  telegram: { token: boolean; linked: boolean; user: string | null }
  addons: { loaded: string[]; failed: Array<{ name: string; error: string }> }
  kill: { active: boolean; configured: boolean }
  lock: { required: boolean; locked: boolean }
  egress: { severed: boolean; hosts: number }
  pending_approvals: number
  autopilot: { on: boolean; unread_brief: boolean }
  warnings: Array<{ level: 'warn' | 'info'; text: string }>
}

export interface TaskStep {
  tool?: string
  summary?: string
  ok?: boolean
  status?: 'running' | 'done' | 'failed'
  evidence?: string
  error?: string
}

export type TaskState = 'QUEUED' | 'PLANNING' | 'WAITING_FOR_APPROVAL' | 'RUNNING' | 'VERIFYING' | 'COMPLETED' | 'FAILED' | 'CANCELLED' | 'NEEDS_USER'
export const TASK_DONE: readonly TaskState[] = ['COMPLETED', 'FAILED', 'CANCELLED', 'NEEDS_USER']

export interface TaskRec {
  id: string
  device: string
  text: string
  state: TaskState
  created: number
  updated: number
  steps: TaskStep[]
  outcome: string
  report: string
  reply: string
  approval: { summary?: string } | null
}

export interface History {
  cpu: number[]
  mem: number[]
  down: number[]
  up: number[]
}

export interface SettingsData {
  model: {
    current: string | null
    provider: 'auto' | 'gemini' | 'anthropic' | 'ollama'
    gemini_model: string
    providers: string[]
    gemini_models: string[]
    available: { gemini: boolean; anthropic: boolean; ollama: boolean }
    env_override: boolean
  }
  voice: { available: boolean; enabled: boolean; voice_id: string | null; status: string }
  telegram: { token: boolean; linked: boolean; user: string | null; alerts: boolean }
  devices: Array<{ id: string; name: string; created: number; last_seen: number }>
  memory: { count: number }
  nudges: { on: boolean; quiet: [string, string]; today: number; cap: number }
  kill: { configured: boolean; active: boolean }
  tiers: Array<{ name: string; tier: 'FREE' | 'CONFIRM' | 'STRONG' | 'NEVER'; description: string }>
  egress_hosts: string[]
}

export interface MemoryItem {
  id: number
  ts: number
  text: string
}

/** Outcome of the last Settings action, shown beside the control that made it. */
export interface SettingsResult {
  key: string
  ok: boolean
  reason: string
  at: number
}

export interface ApOrder {
  id: string
  title: string
  kind: string
  description: string
  enabled: boolean
  schedule: { type: 'daily'; at: string; days: number[] } | { type: 'interval'; every_min: number }
  cap: number
  last_run: number | null
  runs_today: number
}

export interface ApEntry {
  ts: number
  order: string
  kind: string
  title: string
  manual: boolean
  ok: boolean
  summary: string
  findings?: string[]
  notified: boolean
  notify_error?: string
}

export interface BriefData {
  since: number
  generated: number
  activity: { commands: number; tool_calls: number; tool_failures: number; approvals_asked: number; approved: number; denied: number; engine_completed: number; engine_failed: number; autopilot_runs: number }
  attention: string[]
  text: string
}

export interface AutopilotSnap {
  master: boolean
  orders: ApOrder[]
  journal: ApEntry[]
  brief: BriefData | null
  unread: boolean
  now: number
}
