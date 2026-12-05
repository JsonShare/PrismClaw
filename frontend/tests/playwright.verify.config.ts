import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const testsRoot = path.dirname(fileURLToPath(import.meta.url))
const frontendRoot = path.resolve(testsRoot, '..')
const chromePath = process.env.PLAYWRIGHT_CHROME_PATH

/**
 * 单 worker 复核配置：用于需要稳定时序、逐条排查的验证跑。
 *
 * 与 tests/playwright.config.ts 的区别：
 * - 不并行、不重试、关闭 trace，避免并发时序掩盖问题；
 * - 固定 127.0.0.1 端口与 HOST，便于隔离 HOME/TMPDIR 后复现。
 *
 * 相对路径都以本配置文件所在目录为基准：配置在 tests/ 下，
 * 所以 testDir 是 './e2e'，frontendRoot 是 '..'。
 *
 * 运行：
 *   npx playwright test --config tests/playwright.verify.config.ts
 * 浏览器缓存版本不匹配时可用 PLAYWRIGHT_CHROME_PATH 指定可执行文件。
 */
export default defineConfig({
  // 相对本配置文件所在目录解析，故为 ./e2e 而不是 ./tests/e2e
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:4173',
    trace: 'off',
    launchOptions: chromePath ? { executablePath: chromePath } : undefined,
  },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        ...(chromePath ? {} : { channel: 'chromium' as const }),
      },
    },
  ],
  webServer: {
    // 自带构建，保证预览的是当前源码产物；cwd 固定为 frontend 根，
    // 避免「从仓库根执行 --config」时找不到 package.json。
    command: 'npm run build && npm run preview -- --port 4173 --host 127.0.0.1',
    cwd: frontendRoot,
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
})
