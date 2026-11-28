import { useState } from "react";
import { api, type StationInput, type TestResult } from "./api";
import { Tip, useBusy } from "./ui";

export type PrinterForm = { kind: string; name: string; host: string; serial: string; access_code: string };
export type PlugForm = { kind: string; name: string; host: string; password: string; clear_password: boolean };

export const emptyPrinter = (demo: boolean): PrinterForm =>
  ({ kind: demo ? "simulated" : "bambu", name: "Bambu Lab P1S", host: "", serial: "", access_code: "" });
export const emptyPlug = (demo: boolean): PlugForm =>
  ({ kind: demo ? "simulated" : "shelly", name: "Filter fan", host: "", password: "", clear_password: false });

export function printerInput(f: PrinterForm): StationInput["printer"] {
  return f.kind === "simulated" ? { kind: "simulated", name: f.name }
    : { kind: "bambu", name: f.name, host: f.host.trim(), serial: f.serial.trim().toUpperCase(), access_code: f.access_code.trim() };
}

export function plugInput(f: PlugForm): StationInput["plug"] {
  return f.kind === "simulated" ? { kind: "simulated", name: f.name }
    : { kind: "shelly", name: f.name, host: f.host.trim(), password: f.password, clear_password: f.clear_password };
}

function TestStatus({ result }: { result: TestResult | null }) {
  if (!result) return null;
  return <div className={`alert ${result.ok ? "ok" : "error"}`} role="status" data-testid="test-result">{result.message}</div>;
}

export function PrinterFields({ form, setForm, demo, stationId, hasStoredCode, onTested }: {
  form: PrinterForm; setForm: (f: PrinterForm) => void; demo: boolean; stationId?: number; hasStoredCode?: boolean;
  onTested?: (ok: boolean) => void;
}) {
  const t = useBusy();
  const d = useBusy();
  const [result, setResult] = useState<TestResult | null>(null);
  const [found, setFound] = useState<{ host: string; serial: string; model: string | null; name: string | null }[] | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const set = (patch: Partial<PrinterForm>) => { setForm({ ...form, ...patch }); setResult(null); onTested?.(false); };

  async function test() {
    const r = await t.run(() => api.testPrinter({ ...printerInput(form), station_id: stationId }));
    if (r) { setResult(r); onTested?.(r.ok); }
  }
  async function discover() {
    const r = await d.run(() => api.discoverPrinters());
    if (r) { setFound(r.printers); setNotes(r.notes); }
  }

  return (
    <div>
      {demo && (
        <label className="field">Provider
          <select value={form.kind} onChange={(e) => set({ kind: e.target.value })}>
            <option value="bambu">Bambu Lab printer (local MQTT)</option>
            <option value="simulated">Simulated printer</option>
          </select>
        </label>
      )}
      <label className="field">Name<input value={form.name} maxLength={60} onChange={(e) => set({ name: e.target.value })} /></label>
      {form.kind === "bambu" && (
        <>
          <div className="controls" style={{ marginTop: 0 }}>
            <button type="button" disabled={d.busy} onClick={discover}>{d.busy ? "Listening..." : "Find printers"}</button>
            <Tip text="Listens for printer broadcasts for a few seconds. Needs host networking when running in Docker; manual entry always works." />
          </div>
          {found && found.map((p) => (
            <div className="list-item" key={p.serial}>
              <span>{p.name ?? p.model ?? "Printer"} <small>{p.model} · {p.host}</small></span>
              <button type="button" onClick={() => set({ host: p.host, serial: p.serial, name: form.name || p.name || "" })}>Use</button>
            </div>
          ))}
          {notes.map((n) => <p className="notice" key={n}>{n}</p>)}
          {d.error && <div className="alert error">{d.error}</div>}
          <label className="field">IP address
            <input value={form.host} inputMode="decimal" placeholder="192.168.1.40" autoComplete="off" onChange={(e) => set({ host: e.target.value })} />
          </label>
          <label className="field">
            <span>Serial number <Tip text="Shown in the printer's settings screen and on the sticker on the back. P1S serials start with 01P." /></span>
            <input value={form.serial} autoComplete="off" spellCheck={false} onChange={(e) => set({ serial: e.target.value })} />
          </label>
          <label className="field">
            <span>Access code <Tip text="Shown on the printer's network settings screen. LAN Only mode is not required." /></span>
            <input type="password" value={form.access_code} autoComplete="new-password"
              placeholder={hasStoredCode ? "Saved (leave blank to keep)" : ""} onChange={(e) => set({ access_code: e.target.value })} />
          </label>
        </>
      )}
      <div className="controls">
        <button type="button" disabled={t.busy} onClick={test}>{t.busy ? "Testing..." : "Test connection"}</button>
      </div>
      {t.error && <div className="alert error" role="status">{t.error}</div>}
      <TestStatus result={result} />
    </div>
  );
}

export function PlugFields({ form, setForm, demo, stationId, hasStoredPassword, suggestNetwork, onTested }: {
  form: PlugForm; setForm: (f: PlugForm) => void; demo: boolean; stationId?: number; hasStoredPassword?: boolean;
  suggestNetwork?: string; onTested?: (ok: boolean) => void;
}) {
  const t = useBusy();
  const d = useBusy();
  const [result, setResult] = useState<TestResult | null>(null);
  const [network, setNetwork] = useState(suggestNetwork ?? "192.168.1.0/24");
  const [found, setFound] = useState<{ host: string; model: string | null; name: string | null; auth: boolean; supported: boolean }[] | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const set = (patch: Partial<PlugForm>) => { setForm({ ...form, ...patch }); setResult(null); onTested?.(false); };

  async function test() {
    const r = await t.run(() => api.testPlug({ ...plugInput(form), station_id: stationId }));
    if (r) { setResult(r); onTested?.(r.ok); }
  }
  async function scan() {
    const r = await d.run(() => api.discoverPlugs(network));
    if (r) { setFound(r.plugs); setNotes(r.notes); }
  }

  return (
    <div>
      {demo && (
        <label className="field">Provider
          <select value={form.kind} onChange={(e) => set({ kind: e.target.value })}>
            <option value="shelly">Shelly Gen2+ plug (local HTTP)</option>
            <option value="simulated">Simulated plug</option>
          </select>
        </label>
      )}
      <label className="field">Name<input value={form.name} maxLength={60} onChange={(e) => set({ name: e.target.value })} /></label>
      {form.kind === "shelly" && (
        <>
          <div className="controls" style={{ marginTop: 0 }}>
            <span className="inline" style={{ maxWidth: 260 }}>
              <input value={network} aria-label="Network to scan" onChange={(e) => setNetwork(e.target.value)} />
            </span>
            <button type="button" disabled={d.busy} onClick={scan}>{d.busy ? "Scanning..." : "Scan for plugs"}</button>
            <Tip text="Asks every address in this /24 network whether it is a Shelly device. Takes a few seconds." />
          </div>
          {found && found.map((p) => (
            <div className="list-item" key={p.host}>
              <span>{p.name ?? p.model} <small>{p.host}{p.auth ? " · password set" : ""}{p.supported ? "" : " · Gen1, not supported"}</small></span>
              <button type="button" disabled={!p.supported} onClick={() => set({ host: p.host })}>Use</button>
            </div>
          ))}
          {notes.map((n) => <p className="notice" key={n}>{n}</p>)}
          {d.error && <div className="alert error">{d.error}</div>}
          <label className="field">IP address
            <input value={form.host} inputMode="decimal" placeholder="192.168.1.50" autoComplete="off" onChange={(e) => set({ host: e.target.value })} />
          </label>
          <label className="field">
            <span>Password (optional) <Tip text="The plug's admin password, if you set one in its web UI. The username is always admin." /></span>
            <input type="password" value={form.password} autoComplete="new-password"
              placeholder={hasStoredPassword ? "Saved (leave blank to keep)" : ""} onChange={(e) => set({ password: e.target.value, clear_password: false })} />
          </label>
          {hasStoredPassword && (
            <label className="check">
              <input type="checkbox" checked={form.clear_password} onChange={(e) => set({ clear_password: e.target.checked, password: "" })} />
              <span>Remove the saved password</span>
            </label>
          )}
        </>
      )}
      <div className="controls">
        <button type="button" disabled={t.busy} onClick={test}>{t.busy ? "Testing..." : "Test connection"}</button>
      </div>
      {t.error && <div className="alert error" role="status">{t.error}</div>}
      <TestStatus result={result} />
    </div>
  );
}
