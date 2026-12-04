/**
 * Centralized frontend input validation, sanitization, URL verification,
 * and error-redaction utilities following OWASP guidelines.
 */

const EMAIL_REGEX = /^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$/
const SAFE_NAME_REGEX = /^[\p{L}\p{N}\s.'_-]+$/u
const SAFE_ID_REGEX = /^[A-Za-z0-9_-]{1,64}$/
const PHONE_REGEX = /^\+?[0-9\s()-]{7,20}$/
const GITHUB_ISSUE_PATH_REGEX = /^\/([A-Za-z0-9_.-]{1,100})\/([A-Za-z0-9_.-]{1,100})\/issues\/(\d{1,10})\/?$/
const GITHUB_TOKEN_REGEX = /^(gh[pousr]_[A-Za-z0-9_]{20,251}|github_pat_[A-Za-z0-9_]{20,251})$/

/**
 * Removes dangerous ASCII control characters while optionally preserving newlines/tabs.
 */
export function stripControlChars(value, { allowNewlines = false } = {}) {
  if (typeof value !== 'string') return ''
  if (allowNewlines) {
    // Strip C0 controls except \t (0x09), \n (0x0A), \r (0x0D), plus DEL (0x7F)
    return value.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '')
  }
  return value.replace(/[\u0000-\u001F\u007F]/g, '')
}

/**
 * Validates and normalizes an email address.
 */
export function validateEmail(rawEmail) {
  const cleaned = stripControlChars(String(rawEmail ?? '')).trim().toLowerCase()
  if (!cleaned) {
    return { valid: false, value: '', error: 'Please enter your email address.' }
  }
  if (cleaned.length > 254 || !EMAIL_REGEX.test(cleaned)) {
    return { valid: false, value: cleaned, error: 'Please enter a valid email address.' }
  }
  return { valid: true, value: cleaned, error: '' }
}

/**
 * Validates a full name or display username.
 */
export function validateName(rawName, { min = 2, max = 80 } = {}) {
  const cleaned = stripControlChars(String(rawName ?? '')).trim().replace(/\s+/g, ' ')
  if (!cleaned) {
    return { valid: false, value: '', error: 'Please enter your full name.' }
  }
  if (cleaned.length < min || cleaned.length > max) {
    return { valid: false, value: cleaned, error: `Name must be between ${min} and ${max} characters.` }
  }
  if (!SAFE_NAME_REGEX.test(cleaned)) {
    return { valid: false, value: cleaned, error: 'Name contains unsupported characters.' }
  }
  return { valid: true, value: cleaned, error: '' }
}

/**
 * Validates password bounds and complexity (enforced strongly on signup).
 */
export function validatePassword(rawPassword, { isSignup = false } = {}) {
  const value = typeof rawPassword === 'string' ? rawPassword : ''
  if (!value) {
    return { valid: false, error: 'Please enter your password.' }
  }
  if (value.length > 128) {
    return { valid: false, error: 'Password must not exceed 128 characters.' }
  }
  if (isSignup) {
    if (value.length < 8) {
      return { valid: false, error: 'Password must be at least 8 characters long.' }
    }
    const hasUpper = /[A-Z]/.test(value)
    const hasLower = /[a-z]/.test(value)
    const hasDigit = /\d/.test(value)
    const hasSpecial = /[^A-Za-z0-9]/.test(value)
    if (!hasUpper || !hasLower || !hasDigit || !hasSpecial) {
      return {
        valid: false,
        error: 'Password must include uppercase, lowercase, number, and special character.',
      }
    }
  } else if (value.length < 6) {
    return { valid: false, error: 'Your password must be at least 6 characters.' }
  }
  return { valid: true, error: '' }
}

/**
 * Validates workflow prompt / automation goal textareas and inputs.
 */
export function validatePromptGoal(rawGoal, { min = 3, max = 4000 } = {}) {
  const cleaned = stripControlChars(String(rawGoal ?? ''), { allowNewlines: true }).trim()
  if (!cleaned) {
    return { valid: false, value: '', error: 'Please enter a workflow goal.' }
  }
  if (cleaned.length < min) {
    return { valid: false, value: cleaned, error: `Goal must be at least ${min} characters.` }
  }
  if (cleaned.length > max) {
    return { valid: false, value: cleaned, error: `Goal must not exceed ${max} characters.` }
  }
  return { valid: true, value: cleaned, error: '' }
}

/**
 * Sanitizes search input strings with bounded length.
 */
export function sanitizeSearchQuery(rawQuery, maxLength = 120) {
  return stripControlChars(String(rawQuery ?? '')).slice(0, maxLength)
}

/**
 * Validates phone numbers when collected in dynamic forms.
 */
export function validatePhoneNumber(rawPhone) {
  const cleaned = stripControlChars(String(rawPhone ?? '')).trim()
  if (!cleaned || !PHONE_REGEX.test(cleaned)) {
    return { valid: false, value: cleaned, error: 'Please enter a valid phone number.' }
  }
  return { valid: true, value: cleaned, error: '' }
}

/**
 * Validates bounded numeric input values.
 */
export function validateNumericInput(rawValue, { min = Number.MIN_SAFE_INTEGER, max = Number.MAX_SAFE_INTEGER } = {}) {
  const num = Number(rawValue)
  if (!Number.isFinite(num) || num < min || num > max) {
    return { valid: false, value: null, error: `Value must be a number between ${min} and ${max}.` }
  }
  return { valid: true, value: num, error: '' }
}

/**
 * Validates resource identifiers before interpolating into API routes or lookups.
 */
export function validateSafeId(rawId) {
  const cleaned = String(rawId ?? '').trim()
  return SAFE_ID_REGEX.test(cleaned) ? cleaned : null
}

/**
 * Validates GitHub issue URLs strictly to prevent SSRF and URL injection.
 */
export function validateGithubIssueUrl(rawUrl) {
  const cleaned = stripControlChars(String(rawUrl ?? '')).trim()
  if (!cleaned || cleaned.length > 255) {
    return { valid: false, value: '', error: 'Please enter a valid GitHub issue URL (max 255 characters).' }
  }

  let parsed
  try {
    parsed = new URL(cleaned)
  } catch {
    return { valid: false, value: cleaned, error: 'Invalid URL format. Example: https://github.com/owner/repo/issues/42' }
  }

  if (parsed.protocol !== 'https:' || parsed.hostname.toLowerCase() !== 'github.com') {
    return { valid: false, value: cleaned, error: 'Only HTTPS github.com issue URLs are permitted.' }
  }

  if (parsed.username || parsed.password || parsed.port) {
    return { valid: false, value: cleaned, error: 'URL must not include credentials or custom ports.' }
  }

  if (!GITHUB_ISSUE_PATH_REGEX.test(parsed.pathname)) {
    return {
      valid: false,
      value: cleaned,
      error: 'URL must point directly to a GitHub issue (https://github.com/owner/repo/issues/123).',
    }
  }

  const normalized = `https://github.com${parsed.pathname.replace(/\/+$/, '')}`
  return { valid: true, value: normalized, error: '' }
}

/**
 * Validates GitHub Personal Access Token shape without logging or persisting it.
 */
export function validateGithubToken(rawToken) {
  const cleaned = stripControlChars(String(rawToken ?? '')).trim()
  if (!cleaned) {
    return { valid: false, value: '', error: 'Please enter a GitHub Personal Access Token.' }
  }
  if (cleaned.length < 20 || cleaned.length > 255 || !GITHUB_TOKEN_REGEX.test(cleaned)) {
    return {
      valid: false,
      value: '',
      error: 'Token format appears invalid. Expected a standard GitHub PAT (e.g., ghp_... or github_pat_...).',
    }
  }
  return { valid: true, value: cleaned, error: '' }
}

/**
 * Sanitizes external URLs for <a href> and <img src> rendering (blocks javascript:, data:, http:).
 */
export function sanitizeExternalUrl(rawUrl, { allowedHosts = null } = {}) {
  if (typeof rawUrl !== 'string') return null
  const trimmed = stripControlChars(rawUrl).trim()
  if (!trimmed) return null

  let parsed
  try {
    parsed = new URL(trimmed)
  } catch {
    return null
  }

  if (parsed.protocol !== 'https:') return null
  if (parsed.username || parsed.password) return null

  if (Array.isArray(allowedHosts) && allowedHosts.length > 0) {
    const host = parsed.hostname.toLowerCase()
    const matches = allowedHosts.some((allowed) => {
      const normalized = allowed.toLowerCase()
      return host === normalized || host.endsWith(`.${normalized}`)
    })
    if (!matches) return null
  }

  return parsed.toString()
}

/**
 * Validates post-login redirect paths to prevent open-redirect vulnerabilities.
 */
export function validateInternalRedirect(rawPath, fallback = '/') {
  if (typeof rawPath !== 'string') return fallback
  const trimmed = stripControlChars(rawPath).trim()
  if (!trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.startsWith('/\\')) {
    return fallback
  }
  try {
    const parsed = new URL(trimmed, 'http://localhost.invalid')
    if (parsed.origin !== 'http://localhost.invalid') return fallback
    return `${parsed.pathname}${parsed.search}${parsed.hash}`
  } catch {
    return fallback
  }
}

/**
 * Redacts internal paths, stack traces, and verbose server internals from error messages.
 */
export function sanitizeErrorMessage(err, fallback = 'An unexpected error occurred. Please try again.') {
  const raw = typeof err === 'string' ? err : err?.message
  if (typeof raw !== 'string' || !raw.trim()) return fallback

  const cleaned = stripControlChars(raw).trim()
  const looksInternal =
    /traceback|exception|stack|syntaxerror|typeerror|sqlite|postgres|psycopg|sqlalchemy|uvicorn|fastapi|errno|econnrefused|\/[a-z0-9_.-]+\/[a-z0-9_.-]+\.(py|js|ts|jsx|tsx)|[A-Za-z]:\\/i.test(
      cleaned,
    )

  if (looksInternal || cleaned.length > 220) {
    return fallback
  }

  return cleaned
}

/**
 * Reads a non-HttpOnly cookie safely (used exclusively for CSRF double-submit tokens).
 */
export function getCookie(name) {
  if (typeof document === 'undefined' || !name) return ''
  const target = `${encodeURIComponent(name)}=`
  const parts = document.cookie ? document.cookie.split('; ') : []
  for (const part of parts) {
    if (part.startsWith(target)) {
      try {
        return decodeURIComponent(part.slice(target.length))
      } catch {
        return ''
      }
    }
  }
  return ''
}
