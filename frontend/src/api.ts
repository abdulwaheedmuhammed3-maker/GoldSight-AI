const DEFAULT_API_BASE_URL = 'https://goldsight-ai-api.onrender.com'

const configuredApiBaseUrl = String(import.meta.env.VITE_API_BASE_URL || DEFAULT_API_BASE_URL).trim()

/** One V1 API origin for every screen, including dashboard, charts and economy data. */
export const API_BASE_URL = configuredApiBaseUrl.replace(/\/+$/, '')
