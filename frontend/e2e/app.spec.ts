import { expect, test, type Page } from "@playwright/test";

const PASSWORD = "e2e-password-123";

// Tests share one server (and database), so they run in order: setup first, then the flows.
test.describe.configure({ mode: "serial" });

async function signIn(page: Page) {
  await page.goto("/");
  const login = page.getByRole("heading", { name: "Sign in" });
  const setup = page.getByRole("heading", { name: "Create an admin password" });
  await expect(login.or(setup)).toBeVisible();
  if (await setup.isVisible()) {
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Repeat password").fill(PASSWORD);
    await page.getByRole("button", { name: "Create password" }).click();
  } else {
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
  }
  // Signed in once the app shell (dashboard nav or first-run wizard) is up.
  await expect(page.getByRole("button", { name: "Sign out" }).or(page.getByTestId("wizard-step"))).toBeVisible();
}

const H = { "X-Requested-With": "filtration" };

// Start a test from a clean slate: one new simulated printer/plug pair, idle, relay off.
async function freshStation(page: Page) {
  const list = await (await page.request.get("/api/stations")).json();
  for (const st of list) await page.request.delete(`/api/stations/${st.id}`, { headers: H });
  const r = await page.request.post("/api/stations", {
    headers: H, data: { name: "Bench P1S", printer: { kind: "simulated", name: "Bench P1S" }, plug: { kind: "simulated", name: "Filter fan" } },
  });
  expect(r.ok()).toBeTruthy();
  await page.reload();
  await expect(page.getByTestId("relay")).toHaveText("○ Relay off");
}

async function sim(page: Page, label: string) {
  await page.getByTestId("sim-panel").getByRole("button", { name: label, exact: true }).click();
}

test("first run: password and onboarding with simulated devices", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "onboarding runs once");
  await signIn(page);
  await expect(page.getByTestId("wizard-step")).toHaveText(/Step 1 of 3/);
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByTestId("test-result")).toHaveText(/Simulated printer ready/);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page.getByTestId("wizard-step")).toHaveText(/Step 2 of 3/);
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByTestId("test-result")).toHaveText(/Simulated plug ready/);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page.getByText(/Automation starts as soon as you finish/)).toBeVisible();
  await page.getByRole("button", { name: "Finish setup" }).click();
  await expect(page.getByRole("heading", { name: "Filtration dashboard" })).toBeVisible();
  await expect(page.getByTestId("printer-status")).toHaveText("Idle");
  await expect(page.getByTestId("relay")).toHaveText("○ Relay off");
});

test("print, pause, finish and cooldown drive the fan", async ({ page }) => {
  await signIn(page);
  await freshStation(page);
  await page.getByLabel("Simulated material").selectOption("ABS");
  await sim(page, "Prepare");
  await expect(page.getByTestId("printer-status")).toHaveText(/Preparing/);
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await sim(page, "Print");
  await expect(page.getByTestId("printer-status")).toHaveText("Printing · ABS");
  await expect(page.getByTestId("power")).toHaveText(/W$/);
  await sim(page, "Pause");
  await expect(page.getByTestId("printer-status")).toHaveText(/Paused/);
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await sim(page, "Print");
  await sim(page, "Finish");
  await expect(page.getByTestId("remaining")).toHaveText(/(59|60) min/);
  await expect(page.getByText(/60 min profile \(ABS\)/)).toBeVisible();
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await expect(page.getByTestId("events")).toContainText("Print finished; cooldown 60 min");
  // A new print cancels the pending cooldown
  await sim(page, "Prepare");
  await expect(page.getByTestId("events")).toContainText("pending cooldown cancelled");
  await sim(page, "Idle");
});

test("manual run, stop with confirmation during a print, resume auto", async ({ page }) => {
  await signIn(page);
  await freshStation(page);
  await page.getByRole("button", { name: "Run fan" }).click();
  await page.getByRole("button", { name: "15 min" }).click();
  await expect(page.getByTestId("mode")).toHaveText("Manual run");
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await page.getByRole("button", { name: "Auto", exact: true }).click();
  await expect(page.getByTestId("relay")).toHaveText("○ Relay off");

  await sim(page, "Print");
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await page.getByRole("button", { name: "Stop fan", exact: true }).click();
  const dialog = page.getByRole("alertdialog", { name: "Confirm stop" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByTestId("mode")).toHaveText("Auto");
  await page.getByRole("button", { name: "Stop fan", exact: true }).click();
  await page.getByRole("button", { name: "Stop fan anyway" }).click();
  await expect(page.getByTestId("override")).toContainText("during an active print");
  await expect(page.getByTestId("relay")).toHaveText("○ Relay off");
  await page.getByRole("button", { name: "Resume Auto" }).click();
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await sim(page, "Cancel");
  await expect(page.getByTestId("events")).toContainText("Print cancelled");
  await sim(page, "Idle");
});

test("connection problems are shown", async ({ page }) => {
  await signIn(page);
  await freshStation(page);
  await page.getByTestId("sim-panel").getByRole("button", { name: "Make plug unreachable" }).click();
  await expect(page.getByTestId("relay")).toHaveText("Plug unreachable");
  await page.getByTestId("sim-panel").getByRole("button", { name: "Make plug reachable" }).click();
  await expect(page.getByTestId("relay")).not.toHaveText("Plug unreachable");
  await sim(page, "Disconnect printer");
  await expect(page.getByTestId("printer-status")).toHaveText("Offline", { timeout: 10_000 });
  await sim(page, "Reconnect printer");
  await expect(page.getByTestId("printer-status")).toHaveText("Idle");
});

test("settings: edit cooldown profile and it applies", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "settings edit runs once");
  await signIn(page);
  await freshStation(page);
  await page.getByRole("button", { name: "Settings" }).click();
  const defaults = page.getByTestId("automation-defaults");
  await defaults.getByLabel("PLA cooldown minutes").fill("45");
  await defaults.getByRole("button", { name: "Save settings" }).click();
  await expect(defaults.getByText("Saved")).toBeVisible();
  await page.getByRole("button", { name: "Dashboard" }).click();
  await page.getByLabel("Simulated material").selectOption("PLA");
  await sim(page, "Print");
  await sim(page, "Finish");
  await expect(page.getByText(/45 min profile \(PLA\)/)).toBeVisible();
  await sim(page, "Idle");
});

test("signing out requires the password again", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByLabel("Password", { exact: true }).fill("wrong-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toHaveText("Wrong password");
});
