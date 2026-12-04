/**
 * Centralized, validated frontend environment configuration.
 * All public VITE_* variables are parsed and validated here rather than
 * accessing import.meta.env directly across components.
 *
 * SECURITY NOTE: Values bundled here are visible to end users in the browser.
 * Never place secrets, private API keys, or credentials in VITE_* variables.
 */

const rawEnv = typeof import.meta !== 'undefined' && import.meta.env ? import.meta.env : {}

const ALLOWED_ENVIRONMENTS = new Set(['development', 'test', 'production'])
const LOCAL_HOSTNAMES = new Set(['localhost', '127.0.0.1', '[::1]'])

function resolveEnvironment() {
  const explicit = String(rawEnv.VITE_APP_ENV || '').trim().toLowerCase()
  if (ALLOWED_ENVIRONMENTS.has(explicit)) return explicit
  if (rawEnv.PROD) return 'production'
  if (rawEnv.MODE === 'test') return 'test'
  return 'development'
}

function validateUrlValue(rawValue, { name, allowEmpty = false, isProd = false }) {
  const trimmed = typeof rawValue === 'string' ? rawValue.trim() : ''

  if (!trimmed) {
    if (allowEmpty) return ''
    throw new Error(`[Config] Missing required environment variable: ${name}`)
  }

  let parsed
  try {
    parsed = new URL(trimmed)
  } catch {
    throw new Error(`[Config] Invalid URL configured for ${name}`)
  }

  if (parsed.username || parsed.password) {
    throw new Error(`[Config] Credentials must not be embedded in ${name}`)
  }

  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    throw new Error(`[Config] Unsupported protocol in ${name}; only http/https allowed`)
  }

  if (isProd && parsed.protocol !== 'https:') {
    throw new Error(`[Config] ${name} must use HTTPS in production`)
  }

  if (!isProd && parsed.protocol === 'http:' && !LOCAL_HOSTNAMES.has(parsed.hostname)) {
    throw new Error(`[Config] Non-HTTPS URL in ${name} is only allowed for localhost`)
  }

  return trimmed.replace(/\/+$/, '')
}

function parseTimeoutMs(rawValue) {
  const parsed = Number.parseInt(String(rawValue ?? ''), 10)
  if (Number.isNaN(parsed)) return 15000
  return Math.min(Math.max(parsed, 1000), 60000)
}

function parseHeaderTokenName(rawValue, fallback) {
  const cleaned = String(rawValue ?? '').trim()
  if (!cleaned || !/^[A-Za-z0-9_-]{1,64}$/.test(cleaned)) return fallback
  return cleaned
}

const appEnv = resolveEnvironment()
const isProduction = appEnv === 'production' || Boolean(rawEnv.PROD)

// Same-origin relative "" is supported when served directly by FastAPI,
// but we never fall back silently to an insecure hardcoded remote HTTP URL.
let apiBaseUrl = ''
if (typeof rawEnv.VITE_API_URL === 'string') {
  apiBaseUrl = validateUrlValue(rawEnv.VITE_API_URL, {
    name: 'VITE_API_URL',
    allowEmpty: true,
    isProd: isProduction,
  })
} else if (!isProduction) {
  // Missing explicit variable: remain on safe same-origin relative path ""
  apiBaseUrl = ''
}

let appUrl = ''
if (typeof rawEnv.VITE_APP_URL === 'string' && rawEnv.VITE_APP_URL.trim()) {
  appUrl = validateUrlValue(rawEnv.VITE_APP_URL, {
    name: 'VITE_APP_URL',
    allowEmpty: true,
    isProd: isProduction,
  })
}

const requestedAuthMode = String(rawEnv.VITE_AUTH_MODE || 'cookie').trim().toLowerCase()
// Fail closed: demo auth is strictly prohibited in production builds.
const authMode = !isProduction && requestedAuthMode === 'demo' ? 'demo' : 'cookie'

export const env = Object.freeze({
  appEnv,
  isProduction,
  isDevelopment: appEnv === 'development',
  isTest: appEnv === 'test',
  apiBaseUrl,
  appUrl,
  authMode,
  isDemoAuthEnabled: authMode === 'demo' && !isProduction,
  requestTimeoutMs: parseTimeoutMs(rawEnv.VITE_REQUEST_TIMEOUT_MS),
  csrfCookieName: parseHeaderTokenName(rawEnv.VITE_CSRF_COOKIE_NAME, 'csrf_token'),
  csrfHeaderName: parseHeaderTokenName(rawEnv.VITE_CSRF_HEADER_NAME, 'X-CSRF-Token'),
})

export default env
