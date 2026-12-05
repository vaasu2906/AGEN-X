import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import env from '../config/env'
import api, { setUnauthorizedHandler } from '../lib/api'
import { stripControlChars, validateEmail, validateName, validatePassword } from '../lib/security'

const AuthContext = createContext(null)

const LEGACY_STORAGE_KEYS = ['agentic-user', 'agentic-github-token']
const SESSION_DURATION_MS = 7 * 24 * 60 * 60 * 1000
const ALLOWED_ROLES = new Set(['admin', 'operator', 'user'])

function purgeLegacyAuthStorage() {
  for (const key of LEGACY_STORAGE_KEYS) {
    try {
      localStorage.removeItem(key)
    } catch {
      /* storage unavailable */
    }
    try {
      sessionStorage.removeItem(key)
    } catch {
      /* storage unavailable */
    }
  }
}

function normalizeUser(raw) {
  if (!raw || typeof raw !== 'object') return null
  const emailCheck = validateEmail(raw.email)
  if (!emailCheck.valid) return null

  const fallbackName = emailCheck.value.split('@')[0].replace(/[._-]/g, ' ')
  const cleanName = stripControlChars(String(raw.name || fallbackName)).trim().slice(0, 80) || fallbackName
  const rawRole = String(raw.role || 'operator').trim().toLowerCase()
  const role = ALLOWED_ROLES.has(rawRole) ? rawRole : 'user'
  const expiresAt =
    typeof raw.expiresAt === 'number' && Number.isFinite(raw.expiresAt)
      ? raw.expiresAt
      : Date.now() + SESSION_DURATION_MS

  return {
    email: emailCheck.value,
    name: cleanName,
    avatar: cleanName.charAt(0).toUpperCase() || 'A',
    role,
    expiresAt,
  }
}

export function AuthProvider({ children }) {
  // Keep authentication state strictly in memory (never persisted in localStorage/sessionStorage)
  const [user, setUser] = useState(null)
  const [isLoading, setIsLoading] = useState(!env.isDemoAuthEnabled)

  const clearClientSession = useCallback(() => {
    purgeLegacyAuthStorage()
    setUser(null)
  }, [])

  // Purge any previously persisted insecure tokens/user blobs and register 401 handler
  useEffect(() => {
    purgeLegacyAuthStorage()
    setUnauthorizedHandler(clearClientSession)
    return () => setUnauthorizedHandler(null)
  }, [clearClientSession])

  // Verify HttpOnly cookie session with backend on mount when running in cookie mode
  useEffect(() => {
    if (env.isDemoAuthEnabled) {
      setIsLoading(false)
      return undefined
    }

    let mounted = true
    async function hydrateSession() {
      try {
        const sessionData = await api.authSession()
        if (mounted) {
          const normalized = normalizeUser(sessionData?.user || sessionData)
          setUser(normalized)
        }
      } catch {
        if (mounted) {
          setUser(null)
        }
      } finally {
        if (mounted) {
          setIsLoading(false)
        }
      }
    }

    hydrateSession()
    return () => {
      mounted = false
    }
  }, [])

  // Enforce automatic client-side session expiration checks
  useEffect(() => {
    if (!user?.expiresAt) return undefined

    const checkExpiry = () => {
      if (Date.now() >= user.expiresAt) {
        clearClientSession()
      }
    }

    checkExpiry()
    const interval = setInterval(checkExpiry, 15000)
    window.addEventListener('focus', checkExpiry)
    return () => {
      clearInterval(interval)
      window.removeEventListener('focus', checkExpiry)
    }
  }, [user?.expiresAt, clearClientSession])

  const login = useCallback(async (email, password) => {
    const emailCheck = validateEmail(email)
    if (!emailCheck.valid) throw new Error(emailCheck.error)
    const passwordCheck = validatePassword(password, { isSignup: false })
    if (!passwordCheck.valid) throw new Error(passwordCheck.error)

    if (env.isDemoAuthEnabled) {
      const nextUser = normalizeUser({
        email: emailCheck.value,
        role: 'operator',
        expiresAt: Date.now() + SESSION_DURATION_MS,
      })
      setUser(nextUser)
      return nextUser
    }

    const res = await api.authLogin(emailCheck.value, password)
    const nextUser = normalizeUser(res?.user || res)
    if (!nextUser) throw new Error('Invalid authentication response from server.')
    setUser(nextUser)
    return nextUser
  }, [])

  const signup = useCallback(async (name, email, password) => {
    const nameCheck = validateName(name)
    if (!nameCheck.valid) throw new Error(nameCheck.error)
    const emailCheck = validateEmail(email)
    if (!emailCheck.valid) throw new Error(emailCheck.error)
    const passwordCheck = validatePassword(password, { isSignup: true })
    if (!passwordCheck.valid) throw new Error(passwordCheck.error)

    if (env.isDemoAuthEnabled) {
      const nextUser = normalizeUser({
        name: nameCheck.value,
        email: emailCheck.value,
        role: 'operator',
        expiresAt: Date.now() + SESSION_DURATION_MS,
      })
      setUser(nextUser)
      return nextUser
    }

    const res = await api.authSignup(nameCheck.value, emailCheck.value, password)
    const nextUser = normalizeUser(res?.user || res)
    if (!nextUser) throw new Error('Invalid account registration response from server.')
    setUser(nextUser)
    return nextUser
  }, [])

  const loginWithGoogle = useCallback(async () => {
    if (!env.isDemoAuthEnabled) {
      const status = await api.authGoogleStatus()
      if (!status?.configured) {
        const err = new Error(
          'Google OAuth is not configured on this server yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env to enable Google Sign-In.',
        )
        err.isGoogleSetupRequired = true
        err.redirectUri = status?.redirect_uri || ''
        throw err
      }
      window.location.assign(`${env.apiBaseUrl}/api/auth/google/start`)
      return null
    }
    throw new Error('Demo authentication is disabled. Configure Google OAuth or sign in with your account.')
  }, [])

  const logout = useCallback(async () => {
    try {
      if (!env.isDemoAuthEnabled) {
        await api.authLogout()
      }
    } catch {
      /* always clear local state even if network logout fails */
    } finally {
      clearClientSession()
    }
  }, [clearClientSession])

  const isAuthenticated = Boolean(user && (!user.expiresAt || user.expiresAt > Date.now()))

  const value = useMemo(
    () => ({
      user,
      isLoading,
      isAuthenticated,
      authMode: env.authMode,
      login,
      loginWithGoogle,
      signup,
      logout,
    }),
    [user, isLoading, isAuthenticated, login, loginWithGoogle, signup, logout],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used within AuthProvider')
  return context
}
