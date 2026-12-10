import React from 'react'
import { Capacitor } from '@capacitor/core'
import { createRoot } from 'react-dom/client'
import App from './App'
import AuthGate from './AuthGate'
import { initializeV1CleanHistoryClientCaches } from './demoApi'
import { startMarketDataRuntime } from './market-data/runtime'
import './styles.css'
import './layout-fixes.css'
import './desktop-layout.css'
import './visual-system.css'
import './home-redesign.css'

// Cache only the app shell; live market data must always be fetched fresh.
if (!Capacitor.isNativePlatform() && 'serviceWorker' in navigator && import.meta.env.PROD) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch((error) => {
      console.error('GoldSight service worker registration failed:', error)
    })
  })
}

initializeV1CleanHistoryClientCaches()
void startMarketDataRuntime().catch((error) => console.warn('TradeSight V1 market-data startup failed:', error))

createRoot(document.getElementById('root')!).render(
  <React.StrictMode><AuthGate><App /></AuthGate></React.StrictMode>,
)
