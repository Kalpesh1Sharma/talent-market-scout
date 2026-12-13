import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, readdir, rmdir } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { setTimeout } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import type { FullConfig } from '@playwright/test'
import { build, createServer } from 'vite'

const sandboxPort = 5175
const repo = fileURLToPath(new URL('../..', import.meta.url))

async function productionSandbox() {
  const frontend = join(repo, 'frontend')
  const previousNodeEnv = process.env.NODE_ENV
  process.env.NODE_ENV = 'production'
  try {
    await build({ root: frontend, envFile: false, logLevel: 'warn', define: { 'import.meta.env.VITE_API_BASE_URL': JSON.stringify('') } })
  } finally {
    if (previousNodeEnv === undefined) delete process.env.NODE_ENV
    else process.env.NODE_ENV = previousNodeEnv
  }
  const runtime = await mkdtemp(join(tmpdir(), 'scout-browser-sandbox-'))
  const python = process.env.SCOUT_TEST_PYTHON ?? join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const child = spawn(python, ['-c', [
    'import sys, uvicorn',
    'from pathlib import Path',
    'from talent_market_scout.api import create_app',
    `uvicorn.run(create_app(frontend_dist=Path(sys.argv[1])), host="127.0.0.1", port=${sandboxPort}, access_log=False)`,
  ].join('; '), join(frontend, 'dist')], {
    cwd: runtime,
    env: {
      ...process.env,
      SCOUT_PUBLIC_DEMO: 'true', SCOUT_PUBLIC_SANDBOX: 'true', SCOUT_DEMO_REPORT_DIR: join(repo, 'demo/catalogue'),
      SCOUT_ENABLE_LIVE: 'false', SCOUT_ENABLE_ANALYSIS_MODELS: 'false',
      SCOUT_DB_PATH: 'checkpoints.sqlite3', SCOUT_REPORTS_DB_PATH: 'reports.sqlite3', SCOUT_BUDGET_PATH: 'ledger.sqlite3',
      ADZUNA_APP_ID: '', ADZUNA_APP_KEY: '', GEMINI_API_KEY: '', GOOGLE_API_KEY: '', GROQ_API_KEY: '',
    },
    stdio: ['ignore', 'ignore', 'pipe'],
  })
  let startupError = ''
  child.on('error', (error) => { startupError = error.message })
  child.stderr.setEncoding('utf8').on('data', (text: string) => { startupError = (startupError + text).slice(-3000) })
  const stop = async () => {
    if (child.pid && child.exitCode === null && child.signalCode === null) {
      const exited = once(child, 'exit')
      child.kill()
      await exited
    }
    if ((await readdir(runtime)).length) throw new Error('Public sandbox wrote runtime files during browser tests.')
    await rmdir(runtime)
  }
  try {
    const deadline = Date.now() + 20_000
    while (Date.now() < deadline && child.pid && child.exitCode === null) {
      const response = await fetch(`http://127.0.0.1:${sandboxPort}/health`, { signal: AbortSignal.timeout(1_000) }).catch(() => undefined)
      if (response?.headers.get('X-Scout-Mode') === 'public-sandbox') return stop
      await setTimeout(150)
    }
    throw new Error(`Could not start isolated production sandbox. ${startupError || 'Health check timed out.'}`)
  } catch (error) {
    await stop()
    throw error
  }
}

export default async function serve(config: FullConfig) {
  const address = new URL(config.projects[0].use.baseURL!)
  const server = await createServer({
    mode: 'browser-test',
    envFile: false,
    define: { 'import.meta.env.VITE_API_BASE_URL': JSON.stringify('/api') },
    server: {
      host: address.hostname,
      port: Number(address.port),
      strictPort: true,
      hmr: false,
    },
  })
  try {
    await server.listen()
    const stopSandbox = await productionSandbox()
    return async () => {
      try { await stopSandbox() } finally { await server.close() }
    }
  } catch (error) {
    await server.close()
    throw error
  }
}
