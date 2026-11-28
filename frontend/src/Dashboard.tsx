import { useState } from "react";
import { api, type AppState, type EventView, type StationView } from "./api";
import { PrinterArt, Tip, fmtDuration, fmtTime, printerStatus, useBusy } from "./ui";

const DURATIONS = [15, 30, 60, 120];

export function Dashboard({ state, refresh }: { state: AppState; refresh: () => void }) {
  const online = state.stations.filter((s) => s.printer.telemetry === "ok").length;
  return (
    <section>
      <div className="row" style={{ marginBottom: 20 }}>
        <div>
          <div className="eyebrow">Overview</div>
          <h2>Filtration dashboard</h2>
        </div>
        <small>
          <span className={`dot ${online ? "" : "off"}`} />
          {online} of {state.stations.length} printer{state.stations.length === 1 ? "" : "s"} online
        </small>
      </div>
      {state.stations.map((s) => (
        <StationCard key={s.id} s={s} refresh={refresh} />
      ))}
      <div className="grid">
        <FilterPanel stations={state.stations} refresh={refresh} />
        <Activity events={state.events} multi={state.stations.length > 1} />
      </div>
      {state.demo_mode &&
        state.stations.filter((s) => s.simulation && (s.simulation.printer || s.simulation.plug)).map((s) => (
          <SimPanel key={s.id} s={s} refresh={refresh} multi={state.stations.length > 1} />
        ))}
    </section>
  );
}

function relayLabel(s: StationView): { text: string; cls: string; tip: string } {
  const p = s.plug;
  if (p.reachable === null) return { text: "Checking plug", cls: "muted", tip: "Waiting for the first reading from the plug" };
  if (!p.reachable) return { text: "Plug unreachable", cls: "error", tip: p.error ?? "The plug did not answer" };
  return p.relay_on
    ? { text: "● Relay on", cls: "green", tip: "The plug reports its relay is on. Power draw shows whether the fan is actually running." }
    : { text: "○ Relay off", cls: "muted", tip: "The plug reports its relay is off" };
}

function powerStat(s: StationView): { value: string; note: string; tip: string } {
  const p = s.plug;
  if (!p.reachable || p.power_w == null) return { value: "-", note: "", tip: "No power reading available" };
  const value = `${p.power_w.toFixed(1)} W`;
  if (!p.relay_on) return { value, note: "", tip: "Relay is off" };
  return p.drawing_power
    ? { value, note: "Drawing power", tip: "Power draw suggests the fan is running. It is an indication, not a check of airflow." }
    : { value, note: "No load detected", tip: "The relay is on but almost no power is drawn. Check that the fan is plugged in and switched on." };
}

function StationCard({ s, refresh }: { s: StationView; refresh: () => void }) {
  const { busy, error, run } = useBusy();
  const [showRun, setShowRun] = useState(false);
  const [custom, setCustom] = useState("45");
  const [confirmStop, setConfirmStop] = useState(false);
  const st = printerStatus(s);
  const relay = relayLabel(s);
  const power = powerStat(s);
  const p = s.printer;
  const c = s.control;
  const active = p.print_active;
  const showProgress = p.telemetry === "ok" && (p.phase === "printing" || p.phase === "paused" || p.phase === "preparing");

  async function setMode(mode: "auto" | "on" | "off", minutes?: number | null, confirm = false) {
    const r = await run(() => api.control(s.id, mode, minutes, confirm));
    if (r) {
      setShowRun(false);
      setConfirmStop(false);
      refresh();
    }
  }

  function stop() {
    if (active && c.mode !== "off") setConfirmStop(true);
    else void setMode("off");
  }

  const modeLabel = c.mode === "auto" ? "Auto" : c.mode === "on" ? "Manual run" : "Manual stop";
  let remaining = "-";
  let remainingLabel = "Time remaining";
  if (c.mode === "on") {
    remaining = c.override_remaining_s != null ? fmtDuration(c.override_remaining_s) : "Until stopped";
    remainingLabel = "Manual run ends in";
  } else if (c.mode === "auto" && s.cooldown.active) {
    remaining = fmtDuration(s.cooldown.remaining_s);
    remainingLabel = "Cooldown remaining";
  } else if (c.mode === "auto" && c.desired_on && p.print_active) {
    remaining = "Follows print";
    remainingLabel = "Fan runs";
  }
  const material = p.material ?? (p.job_materials.length ? p.job_materials.join(" + ") : null);

  return (
    <div className="panel" data-testid={`station-${s.id}`}>
      <div className="row">
        <div className="left">
          <PrinterArt />
          <div>
            <h3>{p.name}</h3>
            <p className={st.tone} data-testid="printer-status">
              {st.label}
              {material && p.telemetry === "ok" && (p.phase !== "idle") ? ` · ${material}` : ""}
            </p>
            {p.job_name && p.phase !== "idle" && <small className="truncate">{p.job_name}</small>}
            {st.detail && <small className="error">{st.detail}</small>}
          </div>
        </div>
        <small>{p.kind === "simulated" ? <span className="badge">Simulated</span> : p.host}</small>
      </div>
      {showProgress && (
        <>
          <div className="bar" role="progressbar" aria-valuenow={p.percent ?? 0} aria-valuemin={0} aria-valuemax={100}>
            <i style={{ width: `${p.percent ?? 0}%` }} />
          </div>
          <div className="row">
            <small>{p.phase === "preparing" ? "Preparing" : `${p.percent ?? 0}% complete`}{p.layer != null && p.total_layers ? ` · layer ${p.layer}/${p.total_layers}` : ""}</small>
            <small>{p.remaining_min ? `${fmtDuration(p.remaining_min * 60)} remaining` : ""}</small>
          </div>
        </>
      )}
      <div className="rule" />
      <div className="row">
        <div>
          <h3>{s.plug.name}</h3>
          <small>{s.plug.kind === "simulated" ? "Simulated plug" : `Shelly plug · ${s.plug.host}`}</small>
        </div>
        <Tip text={relay.tip}>
          <strong className={relay.cls} data-testid="relay" tabIndex={0}>{relay.text}</strong>
        </Tip>
      </div>
      {s.plug.error && s.plug.reachable !== null && (
        <div className="alert error" role="alert">
          {s.plug.error}
          {s.plug.retrying && s.plug.next_retry_s != null ? ` · retrying in ${s.plug.next_retry_s} s` : ""}
        </div>
      )}
      <div className="stats">
        <div className="stat">
          <small>Power draw <Tip text={power.tip} /></small>
          <div className="number" data-testid="power">{power.value}</div>
          {power.note && <small className={s.plug.drawing_power ? "green" : "warning"}>{power.note}</small>}
        </div>
        <div className="stat">
          <small>Mode</small>
          <div className={`number ${c.mode === "off" ? "warning" : ""}`} data-testid="mode">{modeLabel}</div>
        </div>
        <div className="stat">
          <small>{remainingLabel}</small>
          <div className="number" data-testid="remaining">{remaining}</div>
          {c.mode === "auto" && s.cooldown.active && s.cooldown.minutes != null && (
            <small>
              {s.cooldown.conservative
                ? `${s.cooldown.minutes} min: print end time uncertain, so the longer profile is used`
                : `${s.cooldown.minutes} min profile${s.cooldown.materials.length ? ` (${s.cooldown.materials.join(", ")})` : ""}`}
            </small>
          )}
        </div>
      </div>
      <h3>Filtration control</h3>
      <div className="controls" role="group" aria-label="Filtration control">
        <button className={c.mode === "auto" ? "active" : ""} disabled={busy} onClick={() => setMode("auto")}>Auto</button>
        <button className={c.mode === "on" ? "active" : ""} disabled={busy} onClick={() => setShowRun((v) => !v)} aria-expanded={showRun}>Run fan</button>
        <button className={c.mode === "off" ? "active" : ""} disabled={busy} onClick={stop}>Stop fan</button>
      </div>
      {showRun && (
        <div className="controls" aria-label="Run duration">
          <small>Run for</small>
          {DURATIONS.map((m) => (
            <button key={m} disabled={busy} onClick={() => setMode("on", m)}>{m} min</button>
          ))}
          <span className="inline" style={{ maxWidth: 190 }}>
            <input type="number" min={1} max={1440} value={custom} aria-label="Custom minutes" onChange={(e) => setCustom(e.target.value)} />
            <button disabled={busy || !(Number(custom) >= 1 && Number(custom) <= 1440)} onClick={() => setMode("on", Number(custom))}>Start</button>
          </span>
          <button disabled={busy} onClick={() => setMode("on", null)}>Until stopped</button>
        </div>
      )}
      {confirmStop && (
        <div className="confirm" role="alertdialog" aria-label="Confirm stop">
          <p className="warning">A print is active. Stopping the fan overrides automation until you select Resume Auto.</p>
          <div className="controls">
            <button className="danger" disabled={busy} onClick={() => setMode("off", null, true)}>Stop fan anyway</button>
            <button disabled={busy} onClick={() => setConfirmStop(false)}>Cancel</button>
          </div>
        </div>
      )}
      <Hint s={s} onResume={() => setMode("auto")} busy={busy} />
      {error && <div className="alert error" role="alert">{error}</div>}
    </div>
  );
}

function Hint({ s, onResume, busy }: { s: StationView; onResume: () => void; busy: boolean }) {
  const c = s.control;
  if (c.mode === "off") {
    return (
      <div className="alert" data-testid="override">
        Automation overridden: fan stopped{s.printer.print_active ? " during an active print" : ""}. It stays off until you resume Auto.{" "}
        <button className="link" disabled={busy} onClick={onResume}>Resume Auto</button>
      </div>
    );
  }
  if (c.mode === "on") {
    return <p className="notice">Manual run{c.override_remaining_s != null ? "; returns to Auto when the timer ends" : " until you select Auto or Stop"}.</p>;
  }
  if (!s.automation_enabled) {
    return <p className="notice">Automation is disabled for this printer. Enable it in Settings; manual controls still work.</p>;
  }
  const want = c.desired_on == null ? "" : c.desired_on ? "Fan on: " : "Fan off: ";
  return <p className="notice" data-testid="reason">Filtration follows printer activity. {want}{c.reason}.</p>;
}

function FilterPanel({ stations, refresh }: { stations: StationView[]; refresh: () => void }) {
  const { busy, run } = useBusy();
  const [confirming, setConfirming] = useState<string | null>(null);
  return (
    <div className="panel">
      <h3>Filter maintenance</h3>
      <p className="notice">Runtime counts while the relay is on. Reset after replacing a filter.</p>
      {stations.map((s) => (
        <div key={s.id}>
          {stations.length > 1 && <div className="eyebrow" style={{ marginTop: 10 }}>{s.name}</div>}
          {s.filters.map((f) => {
            const key = `${s.id}-${f.id}`;
            const due = f.threshold_h != null && f.runtime_h >= f.threshold_h;
            return (
              <div key={f.id} className="list-item">
                <div>
                  <span>{f.name}</span>
                  <br />
                  <small className={due ? "warning" : ""}>
                    {f.runtime_h.toFixed(1)} h{f.threshold_h != null ? ` of ${f.threshold_h} h${due ? " · replacement due" : ""}` : ""}
                  </small>
                </div>
                {confirming === key ? (
                  <span className="inline">
                    <button className="danger" disabled={busy} onClick={async () => { await run(() => api.resetFilter(s.id, f.id)); setConfirming(null); refresh(); }}>Confirm reset</button>
                    <button disabled={busy} onClick={() => setConfirming(null)}>Cancel</button>
                  </span>
                ) : (
                  <button disabled={busy} onClick={() => setConfirming(key)}>Reset</button>
                )}
              </div>
            );
          })}
        </div>
      ))}
      {!stations.length && <p className="notice">Add a printer to start counting.</p>}
    </div>
  );
}

function Activity({ events, multi }: { events: EventView[]; multi: boolean }) {
  return (
    <div className="panel">
      <h3>Recent activity</h3>
      <div data-testid="events">
        {events.slice(0, 8).map((e, i) => (
          <div className="event" key={`${e.ts}-${i}`}>
            {e.message}
            <small> · {multi && e.station ? `${e.station} · ` : ""}{fmtTime(e.ts)}</small>
          </div>
        ))}
        {!events.length && <p className="notice">Nothing yet.</p>}
      </div>
    </div>
  );
}

const SIM_PRINTER: [string, string][] = [
  ["idle", "Idle"], ["prepare", "Prepare"], ["print", "Print"], ["pause", "Pause"], ["finish", "Finish"],
  ["fail", "Fail"], ["cancel", "Cancel"],
];

function SimPanel({ s, refresh, multi }: { s: StationView; refresh: () => void; multi: boolean }) {
  const { busy, error, run } = useBusy();
  const [material, setMaterial] = useState(s.simulation?.printer?.material ?? "PLA");
  const sp = s.simulation?.printer;
  const sg = s.simulation?.plug;
  const act = async (target: "printer" | "plug", action: string) => {
    await run(() => api.simulate(s.id, target, action, target === "printer" ? material : undefined));
    refresh();
  };
  return (
    <div className="panel" data-testid="sim-panel">
      <div className="row">
        <div>
          <h3>Simulation{multi ? ` · ${s.name}` : ""}</h3>
          <small>Demo mode only. Drives the simulated devices; real devices are never touched.</small>
        </div>
      </div>
      {sp && (
        <>
          <div className="controls">
            <label className="inline">
              <small>Material</small>
              <select value={material} onChange={(e) => setMaterial(e.target.value)} aria-label="Simulated material">
                {["PLA", "PETG", "TPU", "ABS", "ASA", "PA", "PC", "PVA"].map((m) => <option key={m}>{m}</option>)}
              </select>
            </label>
          </div>
          <div className="controls" aria-label="Simulated printer">
            {SIM_PRINTER.map(([a, label]) => (
              <button key={a} disabled={busy || !sp.online} onClick={() => act("printer", a)}>{label}</button>
            ))}
            <button disabled={busy} onClick={() => act("printer", sp.online ? "disconnect" : "connect")}>
              {sp.online ? "Disconnect printer" : "Reconnect printer"}
            </button>
          </div>
        </>
      )}
      {sg && (
        <div className="controls" aria-label="Simulated plug">
          <button disabled={busy} onClick={() => act("plug", sg.reachable ? "unreachable" : "reachable")}>
            {sg.reachable ? "Make plug unreachable" : "Make plug reachable"}
          </button>
          <button disabled={busy} onClick={() => act("plug", sg.fan_connected ? "unplug_fan" : "plug_fan")}>
            {sg.fan_connected ? "Unplug fan (no load)" : "Plug fan back in"}
          </button>
        </div>
      )}
      {error && <div className="alert error">{error}</div>}
    </div>
  );
}
