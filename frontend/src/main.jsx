import { createRoot } from 'react-dom/client'
import { registerSW } from 'virtual:pwa-register'
import App from './App.jsx'

// Register the Vite PWA service worker (handles push notification events)
registerSW({ immediate: true })

// StrictMode intentionally omitted: it double-mounts every component in dev,
// which causes useWebRTC to open two simultaneous WebSocket connections to the
// signaling server. The second connection evicts the first mid-handshake,
// producing intermittent connection failures that are impossible to reproduce
// in production (where StrictMode is a no-op). The tradeoffs it catches
// (deprecated lifecycle warnings, missing effect cleanup) are not applicable
// here since we use only function components with explicit cleanup.
createRoot(document.getElementById('root')).render(<App />)
