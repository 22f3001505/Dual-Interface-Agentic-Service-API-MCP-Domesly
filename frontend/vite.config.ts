import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

const api = 'http://127.0.0.1:' + (process.env.API_PORT || '8000')
const agent = 'http://127.0.0.1:' + (process.env.AGENT_PORT || '8002')

export default defineConfig({
  base: '/app/',
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    proxy: {
      '/agent': { target: agent, changeOrigin: true, rewrite: (path) => path.slice(6) },
      '^/(api/|docs|openapi.json|health/)': { target: api, changeOrigin: true },
      '^/demo/integrations$': {
        target: 'https://dual-interface-agentic-service-api-mcp-domesly.vercel.app',
        changeOrigin: true,
        configure(proxy) {
          proxy.on('proxyReq', (request) => {
            request.removeHeader('cookie')
            request.removeHeader('authorization')
          })
        },
      },
    },
  },
  test: { include: ['src/**/*.test.ts'] },
})
