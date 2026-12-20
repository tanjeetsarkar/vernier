/// <reference types="vitest/config" />
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The UI is a thin client: in dev, API and SSE calls are proxied to `uv run omni-bi serve`.
// `npm run build` writes `dist/`, which the FastAPI app serves at http://localhost:8000.
const api = process.env.OMNI_API_URL ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { proxy: { '/v1': api, '/healthz': api } },
  build: { chunkSizeWarningLimit: 1600 },
  // Component tests (*.test.tsx) opt into jsdom with a `@vitest-environment jsdom` docblock.
  test: { include: ['src/**/*.test.{ts,tsx}'], environment: 'node' },
})
