import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { defineConfig, devices } from '@playwright/test'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

// PrismClaw E2E configuration.
//
// Runs against the locally built SPA served by `vite preview` (port 4173).
// All specs drive real UI actions (buttons/menus) — none import source modules —
// so the production bundle is enough; no dev server is needed.
// The backend API must be reachable at the configured origin for full
// login→dashboard→logout flows; the smoke spec below only asserts the SPA
// shell renders and the auth form is present, so it stays green without live
// credentials. Run with: `npm run test:e2e` (after `npm run build`).
export default defineConfig({
  // 相对本配置文件所在目录解析，故为 ./e2e 而不是 ../tests/e2e
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  reporter: process.env.CI ? 'github' : 'list',
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://localhost:4173',
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        // Run the full Chromium build (shipped by `npx playwright install chromium`)
        // instead of chromium-headless-shell, so E2E does not depend on a second
        // browser download / version match and stays closer to what users run.
        channel: 'chromium',
      },
    },
  ],
  webServer: {
    // cwd 固定为 frontend 根，避免「从仓库根执行 --config」时找不到 package.json
    command: 'npm run build && npm run preview -- --port 4173',
    cwd: frontendRoot,
    url: 'http://localhost:4173',
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
})
