import { useState, type ReactNode } from "react";
import type { Phase, StationView } from "./api";

export function Tip({ text, children }: { text: string; children?: ReactNode }) {
  return (
    <span className="tip" tabIndex={children ? undefined : 0} aria-label={children ? undefined : text}>
      {children ?? <span className="tip-icon" aria-hidden="true">?</span>}
      <span className="tip-text" role="tooltip">{text}</span>
    </span>
  );
}

export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds == null) return "-";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h} h ${m} min`;
  if (m > 0) return `${m} min`;
  return `${s} s`;
}

export function fmtTime(ts: number): string {
  const d = new Date(ts * 1000);
  const today = new Date();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === today.toDateString() ? time : `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`;
}

const PHASE_LABEL: Record<Phase, string> = {
  unknown: "Unknown", idle: "Idle", preparing: "Preparing", printing: "Printing", paused: "Paused",
  finished: "Finished", failed: "Failed", cancelled: "Cancelled",
};

export function printerStatus(s: StationView): { label: string; tone: "" | "green" | "warning" | "error"; detail: string } {
  const p = s.printer;
  if (p.telemetry === "waiting") return { label: "Connecting", tone: "", detail: "Waiting for the printer's first status report" };
  if (p.telemetry === "lost") {
    const detail = p.error ?? (p.connected ? `No status update for ${fmtDuration(p.last_message_age_s)}` : "Not connected");
    return { label: "Offline", tone: "error", detail };
  }
  const tone = p.phase === "printing" || p.phase === "preparing" ? "green" : p.phase === "paused" ? "warning" : p.phase === "failed" ? "error" : "";
  return { label: PHASE_LABEL[p.phase], tone, detail: "" };
}

export function useBusy() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run<T>(fn: () => Promise<T>): Promise<T | undefined> {
    setBusy(true);
    setError(null);
    try {
      return await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return undefined;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, setError, run };
}

export function PrinterArt() {
  return (
    <svg className="printer-art" viewBox="0 0 70 88" aria-hidden="true">
      <rect x="7" y="3" width="56" height="82" rx="5" fill="#414a52" />
      <rect x="13" y="19" width="44" height="58" rx="3" fill="#151b21" stroke="#78848c" />
      <rect x="19" y="58" width="32" height="5" fill="#79868e" />
      <path d="M17 24h36M35 24v15" stroke="#aab6bc" strokeWidth="3" />
      <rect x="39" y="8" width="16" height="7" rx="2" fill="#80b9c7" />
    </svg>
  );
}

export function Logo() {
  return (
    <svg width="38" height="38" viewBox="0 0 40 40" fill="none" stroke="var(--green)" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true">
      <path d="M4 13h24q9 0 5-7t-10 0M4 20h31M4 27h20q9 0 5 7t-10 0" />
    </svg>
  );
}
