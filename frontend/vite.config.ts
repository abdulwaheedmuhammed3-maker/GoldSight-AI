import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: { host: '0.0.0.0' },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const packagePath = id.split('/node_modules/')[1] || ''
          if (packagePath.startsWith('react/') || packagePath.startsWith('react-dom/') || packagePath.startsWith('scheduler/')) {
            return 'react-vendor'
          }
          if (packagePath.startsWith('lightweight-charts/')) return 'chart-vendor'
          if (packagePath.startsWith('@capacitor/')) return 'capacitor-vendor'
          return undefined
        },
      },
    },
  },
})
