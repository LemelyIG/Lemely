import { defineConfig } from "@playwright/test"

// Deliberately independent of the database-backed acceptance configuration and global setup.
export default defineConfig({
  testDir: ".",
  testMatch: ["scan-entry-device.spec.ts"],
  // A navigation away from a live camera can stall about six seconds in a headless browser (the view
  // transition's DOM update times out, on develop as well), so the waits must outlast it.
  timeout: 90_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: "http://127.0.0.1:5199",
    browserName: "chromium",
    // A real (fake-device) camera stream, so the capture path runs without a prompt.
    launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] },
  },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --port 5199 --strictPort",
    url: "http://127.0.0.1:5199",
    reuseExistingServer: false,
    timeout: 60_000,
  },
})
