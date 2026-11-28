import { useEffect, useState } from "react";
import { api, type AppState, type Settings, type StationConfig, type StationView } from "./api";
import { PlugFields, PrinterFields, plugInput, printerInput, type PlugForm, type PrinterForm } from "./DeviceForms";
import { Tip, useBusy } from "./ui";

const MATERIALS: [string, string][] = [
  ["PLA", "PLA"], ["PETG", "PETG / PET"], ["TPU", "TPU"], ["ABS", "ABS"], ["ASA", "ASA"], ["PA", "PA / Nylon"],
  ["PC", "PC"], ["Unknown", "Unknown or other"],
];

export function SettingsPage({ state, refresh, onAdd }: { state: AppState; refresh: () => void; onAdd: () => void }) {
  const [configs, setConfigs] = useState<StationConfig[] | null>(null);
  const load = useBusy();
  const reload = () => void load.run(async () => setConfigs(await api.stations()));
  useEffect(reload, []);

  return (
    <section>
      <h2>Settings</h2>
      <p className="notice">Changes apply immediately.</p>
      {load.error && <div className="alert error">{load.error}</div>}
      {configs?.map((c) => (
        <StationEditor key={c.id} config={c} view={state.stations.find((s) => s.id === c.id)} demo={state.demo_mode}
          onSaved={() => { reload(); refresh(); }} />
      ))}
      <div className="controls" style={{ marginBottom: 16 }}>
        <button onClick={onAdd}>Add another printer</button>
      </div>
      <AutomationDefaults settings={state.settings} onSaved={refresh} />
    </section>
  );
}

function StationEditor({ config, view, demo, onSaved }: {
  config: StationConfig; view?: StationView; demo: boolean; onSaved: () => void;
}) {
  const [printer, setPrinter] = useState<PrinterForm>({
    kind: config.printer.kind, name: config.printer.name ?? config.name, host: config.printer.host ?? "",
    serial: config.printer.serial ?? "", access_code: "",
  });
  const [plug, setPlug] = useState<PlugForm>({
    kind: config.plug.kind, name: config.plug.name ?? "Filter fan", host: config.plug.host ?? "", password: "", clear_password: false,
  });
  const [automation, setAutomation] = useState(config.automation_enabled);
  const [filters, setFilters] = useState<FilterRow[]>(
    (view?.filters ?? []).map((f) => ({ id: f.id, name: f.name, threshold: f.threshold_h?.toString() ?? "" })));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [saved, setSaved] = useState(false);
  const save = useBusy();

  async function submit() {
    setSaved(false);
    const r = await save.run(async () => {
      const parsed = filters.map((f) => {
        const t = f.threshold.trim() === "" ? null : Number(f.threshold);
        if (t !== null && !(t > 0)) throw new Error("Replacement interval must be a positive number of hours");
        return { ...f, t };
      });
      const st = await api.updateStation(config.id, {
        name: printer.name, automation_enabled: automation, printer: printerInput(printer), plug: plugInput(plug),
      });
      for (const f of parsed) await api.updateFilter(config.id, f.id, f.name.trim() || "Filter", f.t);
      return st;
    });
    if (r) { setSaved(true); setPrinter({ ...printer, access_code: "" }); setPlug({ ...plug, password: "", clear_password: false }); onSaved(); }
  }
  async function remove() {
    const r = await save.run(() => api.deleteStation(config.id));
    if (r) onSaved();
  }

  return (
    <div className="panel" data-testid={`editor-${config.id}`}>
      <div className="row">
        <h3>{config.name}</h3>
        <label className="check" style={{ margin: 0 }}>
          <input type="checkbox" checked={automation} onChange={(e) => { setAutomation(e.target.checked); setSaved(false); }} />
          <span>Automation enabled</span>
        </label>
      </div>
      <div className="grid" style={{ marginTop: 12 }}>
        <div>
          <div className="eyebrow">Printer connection</div>
          <PrinterFields form={printer} setForm={(f) => { setPrinter(f); setSaved(false); }} demo={demo} stationId={config.id}
            hasStoredCode={config.printer.has_access_code} />
        </div>
        <div>
          <div className="eyebrow">Filtration device</div>
          <PlugFields form={plug} setForm={(f) => { setPlug(f); setSaved(false); }} demo={demo} stationId={config.id}
            hasStoredPassword={config.plug.has_password} />
        </div>
      </div>
      {filters.length > 0 && <FilterThresholds rows={filters} setRows={(r) => { setFilters(r); setSaved(false); }} />}
      <div className="rule" />
      <div className="controls">
        <button className="primary" disabled={save.busy} onClick={submit}>Save</button>
        {!confirmDelete && <button className="danger" disabled={save.busy} onClick={() => setConfirmDelete(true)}>Remove</button>}
        {confirmDelete && (
          <>
            <span className="warning">Remove this printer and plug pair? Automation stops; the relay is left as it is.</span>
            <button className="danger" disabled={save.busy} onClick={remove}>Remove</button>
            <button onClick={() => setConfirmDelete(false)}>Cancel</button>
          </>
        )}
        {saved && <span className="green" role="status">Saved</span>}
      </div>
      {save.error && <div className="alert error" role="alert">{save.error}</div>}
    </div>
  );
}

type FilterRow = { id: number; name: string; threshold: string };

function FilterThresholds({ rows, setRows }: { rows: FilterRow[]; setRows: (r: FilterRow[]) => void }) {
  const update = (i: number, patch: Partial<FilterRow>) => { const n = [...rows]; n[i] = { ...rows[i], ...patch }; setRows(n); };
  return (
    <>
      <div className="rule" />
      <div className="eyebrow">Filters</div>
      <table>
        <thead>
          <tr><th>Name</th><th>Replace after (hours, optional) <Tip text="Shows a 'replacement due' note when runtime reaches this. Leave blank for no reminder." /></th></tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={r.id}>
              <td><input className="wide" value={r.name} maxLength={40} aria-label="Filter name" onChange={(e) => update(i, { name: e.target.value })} /></td>
              <td><input type="number" min={1} value={r.threshold} aria-label={`${r.name} replacement hours`} onChange={(e) => update(i, { threshold: e.target.value })} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function AutomationDefaults({ settings, onSaved }: { settings: Settings; onSaved: () => void }) {
  const [s, setS] = useState<Settings>(settings);
  const [saved, setSaved] = useState(false);
  const save = useBusy();
  const set = (patch: Partial<Settings>) => { setS({ ...s, ...patch }); setSaved(false); };

  async function submit() {
    const r = await save.run(() => api.saveSettings(s));
    if (r) { setS(r); setSaved(true); onSaved(); }
  }

  return (
    <div className="panel" data-testid="automation-defaults">
      <h3>Automation defaults</h3>
      <p className="notice">Apply to all printers. Cooldown is measured from print completion, failure or cancellation.</p>
      <label className="check">
        <input type="checkbox" checked={s.start_on_prepare} onChange={(e) => set({ start_on_prepare: e.target.checked })} />
        <span>Start the fan while the printer prepares (heating, levelling)</span>
      </label>
      <p className="notice">If printer status is lost during a print, the fan is kept on. A running cooldown continues until it ends.</p>
      <div className="grid">
        <label className="field">
          <span>When the printer is offline and idle</span>
          <select value={s.idle_loss_policy} onChange={(e) => set({ idle_loss_policy: e.target.value as Settings["idle_loss_policy"] })}>
            <option value="off">Turn the fan off</option>
            <option value="on">Turn the fan on</option>
            <option value="hold">Leave the fan as it is</option>
          </select>
        </label>
        <label className="field">
          <span>Treat printer as offline after (seconds) <Tip text="If no status update arrives for this long, the printer counts as offline. Allowed: 15-900." /></span>
          <input type="number" min={15} max={900} value={s.stale_timeout_s} onChange={(e) => set({ stale_timeout_s: Number(e.target.value) })} />
        </label>
        <label className="field">
          <span>Power draw that counts as running (W) <Tip text="Below this, the dashboard shows 'No load detected' while the relay is on." /></span>
          <input type="number" min={0} max={100} step={0.1} value={s.power_on_threshold_w} onChange={(e) => set({ power_on_threshold_w: Number(e.target.value) })} />
        </label>
      </div>
      <table>
        <thead><tr><th>Filament</th><th>Cooldown (min)</th></tr></thead>
        <tbody>
          {MATERIALS.map(([key, label]) => (
            <tr key={key}>
              <td>{label}</td>
              <td><input type="number" min={0} max={720} aria-label={`${label} cooldown minutes`} value={s.profiles[key] ?? 0}
                onChange={(e) => set({ profiles: { ...s.profiles, [key]: Number(e.target.value) } })} /></td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="notice">Prints with several materials use the longest cooldown among them. These are operating defaults, not validated air-clearance times.</p>
      <div className="controls">
        <button className="primary" disabled={save.busy} onClick={submit}>Save settings</button>
        {saved && <span className="green" role="status">Saved</span>}
      </div>
      {save.error && <div className="alert error" role="alert">{save.error}</div>}
    </div>
  );
}
