// API client and response types.

export type Phase =
  | "unknown" | "idle" | "preparing" | "printing" | "paused" | "finished" | "failed" | "cancelled";

export interface FilterView {
  id: number;
  name: string;
  runtime_h: number;
  threshold_h: number | null;
  reset_at: number | null;
}

export interface StationView {
  id: number;
  name: string;
  automation_enabled: boolean;
  printer: {
    kind: string; name: string; host: string | null; connected: boolean;
    telemetry: "waiting" | "ok" | "lost"; error: string | null; phase: Phase;
    gcode_state: string | null; percent: number | null; remaining_min: number | null;
    layer: number | null; total_layers: number | null; job_name: string | null;
    material: string | null; job_materials: string[]; print_active: boolean;
    last_message_age_s: number | null;
  };
  plug: {
    kind: string; name: string; host: string | null; reachable: boolean | null;
    relay_on: boolean | null; power_w: number | null; drawing_power: boolean | null;
    error: string | null; retrying: boolean; next_retry_s: number | null;
  };
  control: {
    mode: "auto" | "on" | "off"; override_until: number | null; override_remaining_s: number | null;
    desired_on: boolean | null; reason: string; source: string;
  };
  cooldown: {
    active: boolean; until: number | null; remaining_s: number | null; minutes: number | null;
    materials: string[]; conservative: boolean;
  };
  filters: FilterView[];
  simulation?: {
    printer?: { online: boolean; gcode_state: string; material: string };
    plug?: { reachable: boolean; fan_connected: boolean };
  };
}

export interface Settings {
  profiles: Record<string, number>;
  start_on_prepare: boolean;
  stale_timeout_s: number;
  idle_loss_policy: "off" | "on" | "hold";
  power_on_threshold_w: number;
}

export interface EventView { ts: number; message: string; station: string | null }

export interface AppState {
  stations: StationView[];
  events: EventView[];
  settings: Settings;
  demo_mode: boolean;
  now: number;
}

export interface StationConfig {
  id: number;
  name: string;
  automation_enabled: boolean;
  printer: { kind: string; name: string | null; host: string | null; serial: string | null; has_access_code: boolean };
  plug: { kind: string; name: string | null; host: string | null; has_password: boolean };
}

export interface StationInput {
  name: string;
  automation_enabled?: boolean;
  printer: { kind: string; name: string; host?: string; serial?: string; access_code?: string };
  plug: { kind: string; name: string; host?: string; password?: string; clear_password?: boolean };
}

export interface TestResult { ok: boolean; message: string; details?: Record<string, unknown> }

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(method !== "GET" ? { "X-Requested-With": "filtration" } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const j = await res.json();
      if (typeof j.detail === "string") msg = j.detail;
      else if (Array.isArray(j.detail)) msg = j.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  authStatus: () => call<{ setup_required: boolean; authenticated: boolean; demo_mode: boolean }>("GET", "/api/auth/status"),
  setup: (password: string) => call("POST", "/api/auth/setup", { password }),
  login: (password: string) => call("POST", "/api/auth/login", { password }),
  logout: () => call("POST", "/api/auth/logout"),
  state: () => call<AppState>("GET", "/api/state"),
  stations: () => call<StationConfig[]>("GET", "/api/stations"),
  createStation: (s: StationInput) => call<StationConfig>("POST", "/api/stations", s),
  updateStation: (id: number, s: StationInput) => call<StationConfig>("PUT", `/api/stations/${id}`, s),
  deleteStation: (id: number) => call("DELETE", `/api/stations/${id}`),
  testPrinter: (p: StationInput["printer"] & { station_id?: number }) => call<TestResult>("POST", "/api/test/printer", p),
  testPlug: (p: StationInput["plug"] & { station_id?: number }) => call<TestResult>("POST", "/api/test/plug", p),
  control: (id: number, mode: "auto" | "on" | "off", minutes?: number | null, confirm = false) =>
    call<StationView>("POST", `/api/stations/${id}/control`, { mode, minutes: minutes ?? null, confirm }),
  saveSettings: (s: Settings) => call<Settings>("PUT", "/api/settings", s),
  updateFilter: (sid: number, fid: number, name: string, threshold_h: number | null) =>
    call("PUT", `/api/stations/${sid}/filters/${fid}`, { name, threshold_h }),
  resetFilter: (sid: number, fid: number) => call("POST", `/api/stations/${sid}/filters/${fid}/reset`),
  simulate: (sid: number, target: "printer" | "plug", action: string, material?: string) =>
    call<StationView>("POST", `/api/stations/${sid}/simulate`, { target, action, material }),
  discoverPrinters: () =>
    call<{ printers: { host: string; serial: string; model: string | null; name: string | null }[]; notes: string[] }>(
      "POST", "/api/discover/printers"),
  discoverPlugs: (network: string) =>
    call<{ plugs: { host: string; model: string | null; name: string | null; auth: boolean; supported: boolean }[]; notes: string[] }>(
      "POST", "/api/discover/plugs", { network }),
};
