import { defineConfig, devices } from "@playwright/test";

// Runs the real backend in demo mode against the built UI (npm run build first).
// Each run starts from an empty data directory.
const PORT = 8091;
const DATA = process.env.E2E_DATA_DIR ?? "../backend/.e2e-data";

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  use: { baseURL: `http://127.0.0.1:${PORT}`, trace: "retain-on-failure" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    command: `rm -rf ${DATA} && cd ../backend && FILTRATION_DATA_DIR=${DATA.replace("../backend/", "")} FILTRATION_DEMO_MODE=1 FILTRATION_STATIC_DIR=../frontend/dist uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port ${PORT}`,
    url: `http://127.0.0.1:${PORT}/api/health`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
