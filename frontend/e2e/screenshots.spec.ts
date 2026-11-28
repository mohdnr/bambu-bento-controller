import { expect, test } from "@playwright/test";

// README screenshots from demo mode. Opt-in: SCREENSHOTS=1 npx playwright test screenshots --project=desktop
test.skip(!process.env.SCREENSHOTS, "set SCREENSHOTS=1 to regenerate docs/screenshots");

const H = { "X-Requested-With": "filtration" };
const OUT = "../docs/screenshots";

test("readme screenshots", async ({ page }) => {
  await page.goto("/");
  const r = await page.request.post("/api/auth/login", { headers: H, data: { password: "e2e-password-123" } });
  if (!r.ok()) await page.request.post("/api/auth/setup", { headers: H, data: { password: "e2e-password-123" } });
  for (const st of await (await page.request.get("/api/stations")).json())
    await page.request.delete(`/api/stations/${st.id}`, { headers: H });
  const st = await (await page.request.post("/api/stations", {
    headers: H, data: { name: "Bambu Lab P1S", printer: { kind: "simulated", name: "Bambu Lab P1S" }, plug: { kind: "simulated", name: "Bento Box filter" } },
  })).json();
  const sim = (action: string, material?: string) =>
    page.request.post(`/api/stations/${st.id}/simulate`, { headers: H, data: { target: "printer", action, material } });

  await sim("prepare", "PETG");
  await sim("print", "PETG");
  await page.waitForTimeout(9000); // let progress advance
  await page.evaluate(() => localStorage.setItem("theme", "dark"));
  await page.reload();
  await expect(page.getByTestId("relay")).toHaveText("● Relay on");
  await page.screenshot({ path: `${OUT}/dashboard-dark.png`, fullPage: false });

  await sim("finish");
  await page.evaluate(() => localStorage.setItem("theme", "light"));
  await page.reload();
  await expect(page.getByTestId("remaining")).toHaveText(/min/);
  await page.screenshot({ path: `${OUT}/cooldown-light.png`, fullPage: false });

  await page.getByRole("button", { name: "Settings" }).click();
  await page.getByTestId("automation-defaults").scrollIntoViewIfNeeded();
  await page.getByTestId("automation-defaults").screenshot({ path: `${OUT}/settings-light.png` });

  const mobile = await page.context().newPage(); // same context keeps the session cookie
  await mobile.setViewportSize({ width: 390, height: 844 });
  await mobile.goto("/");
  await mobile.evaluate(() => localStorage.setItem("theme", "dark"));
  await mobile.reload();
  await expect(mobile.getByTestId("relay")).toBeVisible();
  await mobile.screenshot({ path: `${OUT}/mobile-dark.png` });
});
