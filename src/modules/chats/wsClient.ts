import type { WsTicketDto } from '../../lib/apiClient'
import type { ServerWsEvent, WsConnectionStatus } from './types'

export interface WebSocketLike {
  readyState: number
  onopen: ((ev: Event) => void) | null
  onmessage: ((ev: MessageEvent<string>) => void) | null
  onclose: ((ev: CloseEvent) => void) | null
  onerror: ((ev: Event) => void) | null
  send: (data: string) => void
  close: (code?: number, reason?: string) => void
}

export interface ChatWsClientOptions {
  apiBaseUrl: string
  mintTicket: () => Promise<WsTicketDto>
  onEvent: (event: ServerWsEvent) => void
  onStatusChange: (status: WsConnectionStatus) => void
  createWebSocket?: (wsUrl: string) => WebSocketLike
  heartbeatIntervalMs?: number
  baseReconnectDelayMs?: number
  maxReconnectDelayMs?: number
  randomFn?: () => number
  initialSyncEvent?: Record<string, unknown> | null
}

const WS_OPEN = 1
const AUTH_HALT_CLOSE_CODES = new Set([4401, 4403])

export function buildWebSocketConnectUrl(apiBaseUrl: string): string {
  const cleaned = apiBaseUrl.trim().replace(/\/+$/, '')
  if (cleaned.startsWith('https://')) {
    return `${cleaned.replace(/^https:/, 'wss:')}/ws/v1/connect/`
  }
  if (cleaned.startsWith('http://')) {
    return `${cleaned.replace(/^http:/, 'ws:')}/ws/v1/connect/`
  }
  return `${cleaned}/ws/v1/connect/`
}

export class ChatWebSocketClient {
  private readonly options: ChatWsClientOptions
  private socket: WebSocketLike | null = null
  private status: WsConnectionStatus = 'disconnected'
  private isDestroyed = false
  private manualDisconnect = false
  private reconnectAttempt = 0
  private reconnectTimer: number | null = null
  private heartbeatTimer: number | null = null
  private onlineListenerAdded = false

  constructor(options: ChatWsClientOptions) {
    this.options = options
  }

  private setStatus(next: WsConnectionStatus): void {
    if (this.status !== next) {
      this.status = next
      this.options.onStatusChange(next)
    }
  }

  get currentStatus(): WsConnectionStatus {
    return this.status
  }

  get isConnected(): boolean {
    return this.status === 'connected' && this.socket?.readyState === WS_OPEN
  }

  private clearTimers(): void {
    if (this.reconnectTimer !== null) {
      globalThis.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.heartbeatTimer !== null) {
      globalThis.clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
  }

  private handleBrowserOnline = () => {
    if (!this.isDestroyed && !this.manualDisconnect && !this.isConnected) {
      this.reconnectAttempt = 0
      this.clearTimers()
      void this.connect()
    }
  }

  private attachOnlineListener(): void {
    if (typeof globalThis.addEventListener === 'function' && !this.onlineListenerAdded) {
      globalThis.addEventListener('online', this.handleBrowserOnline)
      this.onlineListenerAdded = true
    }
  }

  private detachOnlineListener(): void {
    if (typeof globalThis.removeEventListener === 'function' && this.onlineListenerAdded) {
      globalThis.removeEventListener('online', this.handleBrowserOnline)
      this.onlineListenerAdded = false
    }
  }

  async connect(): Promise<void> {
    if (this.isDestroyed) return
    this.manualDisconnect = false
    this.attachOnlineListener()
    this.clearTimers()

    if (this.socket && this.socket.readyState === WS_OPEN && this.status === 'connected') {
      return
    }

    this.setStatus(this.reconnectAttempt > 0 ? 'reconnecting' : 'connecting')

    let ticketDto: WsTicketDto
    try {
      ticketDto = await this.options.mintTicket()
    } catch {
      this.scheduleReconnect()
      return
    }

    if (this.isDestroyed || this.manualDisconnect) return

    const wsUrl = buildWebSocketConnectUrl(this.options.apiBaseUrl)
    const factory =
      this.options.createWebSocket ?? ((url: string) => new WebSocket(url) as unknown as WebSocketLike)

    let ws: WebSocketLike
    try {
      ws = factory(wsUrl)
    } catch {
      this.scheduleReconnect()
      return
    }

    this.socket = ws
    ws.onopen = () => {
      if (this.isDestroyed || this.socket !== ws) return
      this.setStatus('authenticating')
      // Single-use short-lived ticket sent ONLY in first WS frame (never URL query string).
      ws.send(JSON.stringify({ type: 'auth.authenticate', ticket: ticketDto.ticket }))
    }

    ws.onmessage = (ev: MessageEvent<string>) => {
      if (this.isDestroyed || this.socket !== ws) return
      let parsed: ServerWsEvent
      try {
        parsed = JSON.parse(ev.data) as ServerWsEvent
      } catch {
        return
      }

      if (parsed.type === 'auth.ready') {
        this.reconnectAttempt = 0
        this.setStatus('connected')
        this.startHeartbeat(ws)
        if (this.options.initialSyncEvent === undefined) {
          // Subscribe / trigger global conversation sync -> receives connection.ready
          ws.send(JSON.stringify({ type: 'conversation.sync' }))
        } else if (this.options.initialSyncEvent !== null) {
          ws.send(JSON.stringify(this.options.initialSyncEvent))
        }
      }
      this.options.onEvent(parsed)
    }

    ws.onerror = () => {
      // Close handler manages reconnect scheduling deterministically.
    }

    ws.onclose = (ev: CloseEvent) => {
      if (this.socket === ws) {
        this.socket = null
      }
      this.clearTimers()
      if (this.isDestroyed || this.manualDisconnect) {
        this.setStatus('disconnected')
        return
      }
      if (AUTH_HALT_CLOSE_CODES.has(ev.code)) {
        this.setStatus('auth_failed')
        return
      }
      this.scheduleReconnect()
    }
  }

  private startHeartbeat(activeSocket: WebSocketLike): void {
    const interval = this.options.heartbeatIntervalMs ?? 25_000
    this.heartbeatTimer = globalThis.setInterval(() => {
      if (this.socket === activeSocket && activeSocket.readyState === WS_OPEN) {
        activeSocket.send(JSON.stringify({ type: 'ping' }))
      }
    }, interval)
  }

  private scheduleReconnect(): void {
    if (this.isDestroyed || this.manualDisconnect) return
    this.setStatus('reconnecting')
    const baseMs = this.options.baseReconnectDelayMs ?? 500
    const maxMs = this.options.maxReconnectDelayMs ?? 30_000
    const jitter = (this.options.randomFn ?? Math.random)()
    const ceiling = Math.min(maxMs, baseMs * 2 ** Math.min(this.reconnectAttempt, 10))
    const delayMs = Math.max(50, Math.floor(ceiling * (0.5 + 0.5 * jitter)))
    this.reconnectAttempt += 1

    this.reconnectTimer = globalThis.setTimeout(() => {
      this.reconnectTimer = null
      void this.connect()
    }, delayMs)
  }

  sendJson(payload: Record<string, unknown>): boolean {
    if (!this.isConnected || !this.socket) {
      return false
    }
    try {
      this.socket.send(JSON.stringify(payload))
      return true
    } catch {
      return false
    }
  }

  disconnect(destroy = false): void {
    this.manualDisconnect = true
    if (destroy) {
      this.isDestroyed = true
      this.detachOnlineListener()
    }
    this.clearTimers()
    if (this.socket) {
      try {
        this.socket.close(1000, 'client_disconnect')
      } catch {
        // Safe cleanup
      }
      this.socket = null
    }
    this.setStatus('disconnected')
  }
}
