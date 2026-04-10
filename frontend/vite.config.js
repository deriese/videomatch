import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { VitePWA } from 'vite-plugin-pwa'

// In Docker, docker-compose sets VITE_API_TARGET to the service name so
// Vite's proxy resolves correctly inside the container (localhost:8000 would
// hit the container itself, not FastAPI). Falls back to localhost for bare
// (non-Docker) development.
const API_TARGET = process.env.VITE_API_TARGET || 'http://localhost:8000'
const WS_TARGET  = API_TARGET.replace(/^http/, 'ws')

export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['favicon.ico'],
      manifest: {
        name: 'VideoMatch',
        short_name: 'VideoMatch',
        description: '1:1 Video Matching',
        theme_color: '#0a0a0f',
        background_color: '#0a0a0f',
        display: 'standalone',
        icons: [
          { src: 'pwa-192.png', sizes: '192x192', type: 'image/png' },
          { src: 'pwa-512.png', sizes: '512x512', type: 'image/png' },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,ico,png,svg}'],
        // Push notifications are handled by the VAPID service worker — 
        // Workbox only caches static assets here.
      },
    }),
  ],
  server: {
    // Proxy API calls to FastAPI in dev so we avoid CORS issues.
    // VITE_API_TARGET lets docker-compose override the backend hostname.
    // Default is localhost:8000 for running Vite outside of Docker.
    proxy: {
      '/auth':     API_TARGET,
      '/schedule': API_TARGET,
      '/chat':     API_TARGET,
      '/push':     API_TARGET,
      '/turn':     API_TARGET,
      '/admin':    API_TARGET,
      '/config':   API_TARGET,
      '/health':   API_TARGET,
      '/ws': { target: WS_TARGET, ws: true },
    },
  },
})
