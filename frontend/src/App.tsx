import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, type AppState } from "./api";
import { Dashboard } from "./Dashboard";
import { SettingsPage } from "./SettingsPage";
import { Wizard } from "./Wizard";
import { Logo, useBusy } from "./ui";

type Page = "dashboard" | "settings" | "add";
type Auth = { setup_required: boolean; authenticated: boolean; demo_mode: boolean };

export function App() {
  const [auth, setAuth] = useState<Auth | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);
  const loadAuth = useCallback(() => {
    api.authStatus().then(setAuth, (e) => setAuthError(e.message));
  }, []);
  useEffect(loadAuth, [loadAuth]);

  return (
    <main>
      <header className="top">
        <div className="left">
          <Logo />
          <div>
            <h1>Bambu Filtration Controller</h1>
            <small>Local air filtration automation</small>
          </div>
        </div>
        <ThemeToggle />
      </header>
      {authError && <div className="alert error">Cannot reach the server: {authError}</div>}
      {auth && !auth.authenticated && <AuthForm setup={auth.setup_required} onDone={loadAuth} />}
      {auth?.authenticated && <Shell onSignedOut={loadAuth} />}
      <p className="foot">Independent project, not affiliated with Bambu Lab, Shelly or Voxel. Filtration does not replace proper ventilation.</p>
    </main>
  );
}

function ThemeToggle() {
  const [light, setLight] = useState(() => document.documentElement.classList.contains("light"));
  return (
    <button aria-label={light ? "Switch to dark theme" : "Switch to light theme"} title={light ? "Switch to dark theme" : "Switch to light theme"} onClick={() => {
      const next = !light;
      setLight(next);
      document.documentElement.classList.toggle("light", next);
      localStorage.setItem("theme", next ? "light" : "dark");
    }}>{light ? "Dark theme" : "Light theme"}</button>
  );
}

function AuthForm({ setup, onDone }: { setup: boolean; onDone: () => void }) {
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const { busy, error, setError, run } = useBusy();
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (setup && pw !== pw2) return setError("Passwords don't match");
    const r = await run(() => (setup ? api.setup(pw) : api.login(pw)));
    if (r) onDone();
  }
  return (
    <form className="panel center" onSubmit={submit}>
      <h2>{setup ? "Create an admin password" : "Sign in"}</h2>
      <p className="notice">
        {setup
          ? "This password protects the controls and device settings. Anyone who can reach this page before you set it could set it themselves, so do this now."
          : "Enter the admin password."}
      </p>
      {/* Lets password managers pair the password with a username. */}
      <input type="text" name="username" autoComplete="username" value="admin" readOnly hidden />
      <label className="field">Password
        <input type="password" autoFocus value={pw} minLength={setup ? 8 : 1} autoComplete={setup ? "new-password" : "current-password"} onChange={(e) => setPw(e.target.value)} />
      </label>
      {setup && (
        <label className="field">Repeat password
          <input type="password" value={pw2} autoComplete="new-password" onChange={(e) => setPw2(e.target.value)} />
        </label>
      )}
      {setup && <p className="notice">At least 8 characters.</p>}
      <div className="controls">
        <button className="primary" type="submit" disabled={busy || !pw}>{setup ? "Create password" : "Sign in"}</button>
      </div>
      {error && <div className="alert error" role="alert">{error}</div>}
    </form>
  );
}

function Shell({ onSignedOut }: { onSignedOut: () => void }) {
  const [state, setState] = useState<AppState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState<Page>("dashboard");
  const timer = useRef<number | undefined>(undefined);

  const refresh = useCallback(async () => {
    try {
      setState(await api.state());
      setError(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return onSignedOut();
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [onSignedOut]);

  useEffect(() => {
    void refresh();
    timer.current = window.setInterval(() => void refresh(), 2000);
    return () => window.clearInterval(timer.current);
  }, [refresh]);

  if (!state) return error ? <div className="alert error">{error}</div> : <p className="notice">Loading...</p>;

  const empty = state.stations.length === 0;
  const current: Page = empty ? "add" : page;
  const nav: [Page, string][] = [["dashboard", "Dashboard"], ["settings", "Settings"], ["add", "Add printer"]];

  return (
    <>
      {!empty && (
        <nav className="row">
          <div className="controls" style={{ marginTop: 0 }}>
            {nav.map(([p, label]) => (
              <button key={p} className={current === p ? "active" : ""} aria-current={current === p ? "page" : undefined} onClick={() => setPage(p)}>{label}</button>
            ))}
          </div>
          <div className="controls" style={{ marginTop: 0 }}>
            {state.demo_mode && <span className="badge">Demo mode</span>}
            <SignOut onDone={onSignedOut} />
          </div>
        </nav>
      )}
      {error && <div className="alert error" role="alert">Lost contact with the server: {error}. Showing the last known state.</div>}
      {current === "dashboard" && <Dashboard state={state} refresh={refresh} />}
      {current === "settings" && <SettingsPage state={state} refresh={refresh} onAdd={() => setPage("add")} />}
      {current === "add" && (
        <Wizard demo={state.demo_mode} settings={state.settings} first={empty}
          onDone={async () => { await refresh(); setPage("dashboard"); }} />
      )}
    </>
  );
}

function SignOut({ onDone }: { onDone: () => void }) {
  const { busy, run } = useBusy();
  return <button disabled={busy} onClick={async () => { await run(() => api.logout()); onDone(); }}>Sign out</button>;
}
