import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 80000,
  workers: 1,
  use: { trace: "off", screenshot: "off", video: "off" }
});
