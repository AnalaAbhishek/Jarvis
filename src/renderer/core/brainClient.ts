import type { ApEntry, AutopilotSnap, HealthSnap, MemoryItem, SettingsData, SettingsResult, SystemSnap, TaskRec } from './centreTypes'

export type BrainMessage =
  | { type: 'hello'; state: string; kill: { active: boolean; configured: boolean }; egress?: { severed: boolean; hosts: number }; globe?: Array<{ label: string; lat: number; lon: number }>; lock?: { required: boolean; locked: boolean }; started?: number; provider?: string | null; pending: Array<{ id: string; summary: string; tier: string }> }
  | { type: 'state'; state: string; caption?: string }
  | { type: 'confirm_request'; id: string; summary: string; tier: string }
  | { type: 'confirm_resolved'; id: string }
  | { type: 'killed'; reason?: string }
  | { type: 'kill_reset'; ok: boolean }
  | { type: 'response'; id: number; ok: boolean; text: string; speaking?: boolean; ignored?: boolean }
  | { type: 'speaking'; on: boolean }
  | { type: 'live_state'; status: 'connecting' | 'open'; model?: string }
  | { type: 'live_audio'; data: string }
  | { type: 'live_transcript'; who: 'user' | 'friday'; text: string }
  | { type: 'live_interrupted' }
  | { type: 'live_turn_done' }
  | { type: 'live_ended'; reason: string; error?: boolean }
  | { type: 'ack'; id: number | string; text: string }
  | { type: 'lock'; required: boolean; locked: boolean }
  | { type: 'pong'; t: number }
  | { type: 'ui'; mode: string }
  | { type: 'globe'; points: Array<{ label: string; lat: number; lon: number }> }
  | { type: 'steps'; reset?: boolean; id?: number; name?: string; status?: 'running' | 'done' | 'failed' }
  | ({ type: 'workspace' } & WorkspaceData)
  | { type: 'tool_result'; id?: number; name: string; ok: boolean; reason: string }
  | ({ type: 'system' } & SystemSnap)
  | ({ type: 'health' } & HealthSnap)
  | { type: 'tasks'; tasks: TaskRec[] }
  | { type: 'task'; task: TaskRec }
  | { type: 'task_cancel_result'; id: string; ok: boolean; reason: string }
  | ({ type: 'settings'; result?: Omit<SettingsResult, 'at'> } & SettingsData)
  | { type: 'memories'; items: MemoryItem[] }
  | ({ type: 'autopilot'; result?: { ok: boolean; reason: string } } & AutopilotSnap)
  | { type: 'autopilot_event'; entry: ApEntry }
  | { type: 'nudge'; kind: string; text: string }

export interface WorkspaceData {
  kind: 'research' | 'files' | 'coding'
  title: string
  items: unknown[]
  parent?: string | null
  git?: { repo: boolean; branch: string | null; changed: number; commits: string[] }
  error?: string
}

/** Link to the Python brain. Reconnects forever and reports honestly whether it is up. */
export class BrainClient {
  private ws: WebSocket | null = null
  private timer = 0
  private closed = false
  online = false

  constructor(
    private readonly url: string,
    private readonly getToken: () => Promise<string | null>,
    private readonly onStatus: (online: boolean) => void,
    private readonly onMessage: (m: BrainMessage) => void
  ) {}

  async connect(): Promise<void> {
    if (this.closed) return
    const token = await this.getToken()
    if (!token) return this.retry()
    let ws: WebSocket
    try {
      ws = new WebSocket(`${this.url}?token=${encodeURIComponent(token)}`)
    } catch {
      return this.retry()
    }
    this.ws = ws
    ws.onopen = (): void => this.set(true)
    ws.onclose = (): void => {
      this.set(false)
      this.retry()
    }
    ws.onerror = (): void => ws.close()
    ws.onmessage = (e): void => {
      try {
        this.onMessage(JSON.parse(String(e.data)) as BrainMessage)
      } catch {
        /* ignore malformed frames */
      }
    }
  }

  send(msg: Record<string, unknown>): boolean {
    if (this.ws?.readyState !== WebSocket.OPEN) return false
    this.ws.send(JSON.stringify(msg))
    return true
  }

  close(): void {
    this.closed = true
    clearTimeout(this.timer)
    this.ws?.close()
  }

  private set(online: boolean): void {
    if (this.online !== online) {
      this.online = online
      this.onStatus(online)
    }
  }

  private retry(): void {
    if (this.closed) return
    clearTimeout(this.timer)
    this.timer = window.setTimeout(() => void this.connect(), 3000)
  }
}
