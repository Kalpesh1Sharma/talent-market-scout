import type { FullConfig } from '@playwright/test'
import { createServer } from 'vite'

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
  } catch (error) {
    await server.close()
    throw error
  }
  return () => server.close()
}
