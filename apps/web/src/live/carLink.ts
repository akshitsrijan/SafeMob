// Connection to the car's own stream (edge/safemob_edge/stream.py). It works without internet and without the backend.
import type { HazardObservation, Health, Position, Severity, StreamMessage, Telemetry } from "../contract";

export type Connection = "off" | "connecting" | "live" | "stale";
export interface Alert { observation: HazardObservation; alert: Severity; at: number }
/** Every hazard of the stream, also those that came without an alert. The map needs these. */
export interface LiveHazard { observation: HazardObservation; at: number }

export interface CarState {
  connection: Connection;
  /** The last one received. Only current while `connection` is "live". */
  telemetry: Telemetry | null;
  health: Health | null;
  /** Newest first, one per observation. */
  alerts: Alert[];
  hazards: LiveHazard[];
  /** null unless the car is live. */
  previewUrl: string | null;
}

export const OFF: CarState = { connection: "off", telemetry: null, health: null, alerts: [], hazards: [], previewUrl: null };

export const STALE_MS = 3000;
const SILENT_MS = 10_000;       // the car sends five messages a second, so this long without any means a dead connection
const RETRY_MIN_MS = 1000;
const RETRY_MAX_MS = 10_000;
const MAX_ALERTS = 30;
const MAX_HAZARDS = 200;

export function validLocation(p: Position | null | undefined): p is Position {
  return !!p && Number.isFinite(p.lat) && Number.isFinite(p.lon) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180;
}

/** null when the message is not one of the contract. */
export function parseMessage(text: unknown): StreamMessage | null {
  if (typeof text !== "string") return null;
  try {
    const m = JSON.parse(text) as StreamMessage | null;
    if (!m || typeof m !== "object" || !m.data || typeof m.data !== "object") return null;
    if (m.type === "telemetry" || m.type === "health") return m;
    if (m.type === "hazard" && typeof m.data.observation_id === "string" && m.data.severity && m.data.confidence && m.data.evidence) return m;
  } catch { /* not JSON */ }
  return null;
}

/** Puts the entry first and drops an older one of the same observation. */
export function newestFirst<T extends { observation: HazardObservation }>(list: T[], entry: T, max: number): T[] {
  return [entry, ...list.filter(e => e.observation.observation_id !== entry.observation.observation_id)].slice(0, max);
}

export function nextRetry(previous: number): number {
  return Math.min(previous * 1.7, RETRY_MAX_MS);
}

/** The address of a stream path, or null when the car's address cannot be used. The token is never part of it. */
export function socketUrl(streamUrl: string, path: string): string | null {
  try {
    const url = new URL(path, streamUrl);
    url.username = url.password = "";
    return url.protocol === "ws:" || url.protocol === "wss:" ? url.href : null;
  } catch { return null; }
}

export class CarLink {
  private state: CarState = OFF;
  private stream: WebSocket | null = null;
  private preview: WebSocket | null = null;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private previewTimer: ReturnType<typeof setTimeout> | undefined;
  private watch: ReturnType<typeof setInterval> | undefined;
  private retry = RETRY_MIN_MS;
  private lastTelemetry = 0;
  private lastMessage = 0;
  private pictures: string[] = [];

  constructor(private streamUrl: string, private token: string, private onState: (state: CarState) => void) {}

  start(): void {
    if (!this.token || !socketUrl(this.streamUrl, "/v1/stream")) return this.set(OFF);
    this.watch = setInterval(() => this.check(), 500);
    this.connect();
  }

  stop(): void {
    clearInterval(this.watch);
    clearTimeout(this.retryTimer);
    this.closeSockets();
    this.pictures.forEach(url => URL.revokeObjectURL(url));
    this.pictures = [];
    this.state = OFF;
  }

  private set(change: Partial<CarState>): void {
    this.state = { ...this.state, ...change };
    this.onState(this.state);
  }

  private open(path: string): WebSocket | null {
    try {
      // Browsers cannot send a token header here, so it goes in the subprotocol, never in the address.
      return new WebSocket(socketUrl(this.streamUrl, path)!, ["bearer", this.token]);
    } catch {        // for example ws:// from an https:// page
      return null;
    }
  }

  private connect(): void {
    clearTimeout(this.retryTimer);
    this.closeSockets();
    this.lastMessage = Date.now();
    this.set({ connection: this.state.telemetry ? "stale" : "connecting" });
    const ws = this.stream = this.open("/v1/stream");
    if (!ws) return this.lost();
    ws.onopen = () => this.connectPreview();
    ws.onmessage = event => this.receive(event.data);
    ws.onclose = () => this.lost();
  }

  private lost(): void {
    this.closeSockets();
    this.set({ connection: this.state.telemetry ? "stale" : "connecting", previewUrl: null });
    this.retryTimer = setTimeout(() => this.connect(), this.retry * (0.8 + Math.random() * 0.4));
    this.retry = nextRetry(this.retry);
  }

  private connectPreview(): void {
    clearTimeout(this.previewTimer);
    const ws = this.preview = this.open("/v1/preview");
    if (!ws) return;
    ws.binaryType = "blob";
    ws.onmessage = event => {
      if (!(event.data instanceof Blob)) return;
      const url = URL.createObjectURL(event.data);
      this.pictures.push(url);
      // The picture before this one may still be on screen until the next render.
      while (this.pictures.length > 2) URL.revokeObjectURL(this.pictures.shift()!);
      if (this.state.connection === "live") this.set({ previewUrl: url });
    };
    ws.onclose = () => {        // the pictures alone stopped: the stream decides about the connection
      this.preview = null;
      this.set({ previewUrl: null });
      this.previewTimer = setTimeout(() => this.connectPreview(), 3000);
    };
  }

  private closeSockets(): void {
    clearTimeout(this.previewTimer);
    for (const ws of [this.stream, this.preview]) {
      if (!ws) continue;
      ws.onopen = ws.onmessage = ws.onclose = null;
      ws.close();
    }
    this.stream = this.preview = null;
  }

  private receive(data: unknown): void {
    const message = parseMessage(data);
    if (!message) return;
    const now = this.lastMessage = Date.now();
    this.retry = RETRY_MIN_MS;
    if (message.type === "telemetry") {
      this.lastTelemetry = now;
      const location = validLocation(message.data.location) ? message.data.location : null;
      this.set({ connection: "live", telemetry: { ...message.data, location } });
    } else if (message.type === "health") {
      this.set({ health: message.data });
    } else {
      const observation = message.data, id = observation.observation_id;
      const known = this.state.alerts.find(a => a.observation.observation_id === id);
      let { alerts } = this.state;
      if (message.alert) alerts = newestFirst(alerts, { observation, alert: message.alert, at: now }, MAX_ALERTS);
      // Without an alert this is an update, for example from the bump sensor. It must not sound like a new warning.
      else if (known) alerts = alerts.map(a => (a === known ? { ...a, observation } : a));
      this.set({ alerts, hazards: newestFirst(this.state.hazards, { observation, at: now }, MAX_HAZARDS) });
    }
  }

  private check(): void {
    const now = Date.now();
    if (this.state.connection === "live" && now - this.lastTelemetry > STALE_MS) this.set({ connection: "stale", previewUrl: null });
    if (this.stream && now - this.lastMessage > SILENT_MS) this.lost();
  }
}
