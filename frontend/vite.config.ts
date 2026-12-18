import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const target = process.env.API_TARGET ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  // The chart library is a separate file, loaded with the first chart.
  build: { chunkSizeWarningLimit: 600 },
  server: { proxy: { '/api': { target, changeOrigin: true } } },
})
