import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const path = id.replaceAll('\\', '/')
          if (/\/node_modules\/(lodash|lodash-es|d3-[^/]+|victory-vendor)\//.test(path)) return 'chart-math'
          if (path.includes('/node_modules/recharts/')) return 'charts'
          if (path.includes('/node_modules/framer-motion/')) return 'motion'
        },
      },
    },
  },
})
