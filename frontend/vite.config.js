import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api/ws': {
        target: 'ws://127.0.0.1:8000',
        ws: true,
      },
      '/api': {
        target: 'http://127.0.0.1:8000',
        ws: true,
      },
    },
  },
  // Vitest config — convive con la config de vite normal
  test: {
    globals: true,                  // describe/it/expect sin imports
    environment: 'jsdom',           // DOM browser-like
    setupFiles: ['./src/test/setup.js'],
    include: ['src/**/*.{test,spec}.{js,jsx,ts,tsx}'],
    css: false,                     // no procesar CSS en tests
  },
})
