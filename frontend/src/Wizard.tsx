import { useState } from "react";
import { api, type Settings } from "./api";
import { PlugFields, PrinterFields, emptyPlug, emptyPrinter, plugInput, printerInput } from "./DeviceForms";
import { useBusy } from "./ui";

const STEPS = ["Printer", "Filter fan plug", "Review"];

function suggestNetwork(host: string): string | undefined {
  const m = host.trim().match(/^(\d+)\.(\d+)\.(\d+)\.\d+$/);
  return m ? `${m[1]}.${m[2]}.${m[3]}.0/24` : undefined;
}

export function Wizard({ demo, settings, first, onDone }: {
  demo: boolean; settings: Settings; first: boolean; onDone: () => void;
}) {
  const [step, setStep] = useState(1);
  const [printer, setPrinter] = useState(emptyPrinter(demo));
  const [plug, setPlug] = useState(emptyPlug(demo));
  const [printerOk, setPrinterOk] = useState(false);
  const [plugOk, setPlugOk] = useState(false);
  const save = useBusy();
  const p = settings.profiles;
  const ok = step === 1 ? printerOk : plugOk;

  async function finish() {
    const r = await save.run(() => api.createStation({ name: printer.name, printer: printerInput(printer), plug: plugInput(plug) }));
    if (r) onDone();
  }

  return (
    <section>
      <h2>{first ? "Set up your printer and filter fan" : "Add printer and filter fan"}</h2>
      <p className="notice" data-testid="wizard-step">Step {step} of 3 · {STEPS[step - 1]}</p>
      <div className="panel">
        {step === 1 && (
          <>
            <h3>Connect your printer</h3>
            <p className="notice">The controller only reads printer status over the local network. It never sends print or settings commands.</p>
            <PrinterFields form={printer} setForm={setPrinter} demo={demo} onTested={setPrinterOk} />
          </>
        )}
        {step === 2 && (
          <>
            <h3>Connect the plug that powers your filter fan</h3>
            <PlugFields form={plug} setForm={setPlug} demo={demo} onTested={setPlugOk}
              suggestNetwork={suggestNetwork(printer.host)} />
          </>
        )}
        {step === 3 && (
          <>
            <h3>Review</h3>
            <table>
              <tbody>
                <tr><th>Printer</th><td>{printer.name} {printer.kind === "simulated" ? "(simulated)" : `· ${printer.host}`}</td></tr>
                <tr><th>Filter fan plug</th><td>{plug.name} {plug.kind === "simulated" ? "(simulated)" : `· ${plug.host}`}</td></tr>
              </tbody>
            </table>
            <p className="notice">
              Automation starts as soon as you finish. The fan runs {settings.start_on_prepare ? "while the printer prepares, prints and is paused" : "while printing and paused"},
              then for {p.PLA} minutes after PLA, PETG or TPU prints and {p.ABS} minutes after ABS, ASA, PA, PC or unknown materials.
              You can change these in Settings. They are operating defaults, not validated air-clearance times.
            </p>
          </>
        )}
        <div className="controls">
          {step > 1 && <button onClick={() => setStep(step - 1)} disabled={save.busy}>Back</button>}
          {step < 3 && <button className="primary" disabled={!ok} onClick={() => setStep(step + 1)}>Continue</button>}
          {step < 3 && !ok && (
            <button className="link" onClick={() => setStep(step + 1)}>Continue without a successful test</button>
          )}
          {step === 3 && <button className="primary" disabled={save.busy} onClick={finish}>Finish setup</button>}
        </div>
        {save.error && <div className="alert error" role="alert">{save.error}</div>}
      </div>
    </section>
  );
}
