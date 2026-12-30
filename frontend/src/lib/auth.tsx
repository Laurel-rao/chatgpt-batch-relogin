import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react"

import {
  api,
  apiFetch,
  ApiError,
  readErrorDetail,
  setCsrfToken,
  setUnauthorizedHandler,
} from "@/lib/api"
import type { SessionPayload } from "@/lib/types"

type AuthContextValue = {
  ready: boolean
  authenticated: boolean
  setupRequired: boolean
  username: string
  login: (username: string, password: string) => Promise<void>
  completeSetup: (
    username: string,
    password: string,
    confirmPassword: string
  ) => Promise<void>
  logout: () => Promise<void>
  refreshSession: () => Promise<boolean>
}

const AuthContext = createContext<AuthContextValue | null>(null)

function applySession(data: SessionPayload | null | undefined): {
  authenticated: boolean
  username: string
} {
  const authenticated = data?.authenticated === true
  const username = authenticated && data?.username ? String(data.username) : ""
  setCsrfToken(authenticated ? data?.csrf_token : "")
  return { authenticated, username }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false)
  const [authenticated, setAuthenticated] = useState(false)
  const [setupRequired, setSetupRequired] = useState(false)
  const [username, setUsername] = useState("")

  const clearSession = useCallback(() => {
    setCsrfToken("")
    setAuthenticated(false)
    setUsername("")
  }, [])

  const handleUnauthorized = useCallback(() => {
    clearSession()
  }, [clearSession])

  const refreshSession = useCallback(async () => {
    try {
      const res = await apiFetch("/auth/session", { method: "GET" })
      if (!res.ok) {
        clearSession()
        return false
      }
      const data = (await res.json()) as SessionPayload
      const next = applySession(data)
      setAuthenticated(next.authenticated)
      setUsername(next.username)
      setSetupRequired(data.setup_required === true && next.authenticated !== true)
      return next.authenticated
    } catch {
      clearSession()
      setSetupRequired(false)
      return false
    }
  }, [clearSession])

  const login = useCallback(
    async (nextUsername: string, password: string) => {
      const res = await apiFetch("/auth/login", {
        method: "POST",
        body: JSON.stringify({
          username: nextUsername,
          password,
        }),
      })
      if (!res.ok) {
        const detail = await readErrorDetail(res)
        throw new ApiError(
          res.status,
          detail || "Invalid username or password."
        )
      }
      const data = (await res.json().catch(() => ({}))) as SessionPayload
      let next = applySession({
        authenticated: true,
        username: data.username || nextUsername,
        csrf_token: data.csrf_token,
      })
      if (!data.csrf_token) {
        const sessionRes = await apiFetch("/auth/session", { method: "GET" })
        if (sessionRes.ok) {
          const session = (await sessionRes.json().catch(() => null)) as
            | SessionPayload
            | null
          if (session?.authenticated === true) {
            next = applySession(session)
          }
        }
      }
      setAuthenticated(true)
      setSetupRequired(false)
      setUsername(next.username || nextUsername)
    },
    []
  )

  const completeSetup = useCallback(
    async (nextUsername: string, password: string, confirmPassword: string) => {
      const res = await apiFetch("/auth/setup", {
        method: "POST",
        body: JSON.stringify({
          username: nextUsername,
          password,
          confirm_password: confirmPassword,
        }),
      })
      if (!res.ok) {
        const detail = await readErrorDetail(res)
        throw new ApiError(res.status, detail || "Setup failed.")
      }
      const data = (await res.json().catch(() => ({}))) as SessionPayload
      const next = applySession({
        authenticated: true,
        username: data.username || nextUsername,
        csrf_token: data.csrf_token,
      })
      setAuthenticated(true)
      setSetupRequired(false)
      setUsername(next.username || nextUsername)
    },
    []
  )

  const logout = useCallback(async () => {
    await api("POST", "/auth/logout", {})
    clearSession()
  }, [clearSession])

  useEffect(() => {
    setUnauthorizedHandler(handleUnauthorized)
    return () => setUnauthorizedHandler(null)
  }, [handleUnauthorized])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      await refreshSession()
      if (!cancelled) {
        setReady(true)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [refreshSession])

  const value = useMemo<AuthContextValue>(
    () => ({
      ready,
      authenticated,
      setupRequired,
      username,
      login,
      completeSetup,
      logout,
      refreshSession,
    }),
    [
      ready,
      authenticated,
      setupRequired,
      username,
      login,
      completeSetup,
      logout,
      refreshSession,
    ]
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider")
  }
  return context
}
