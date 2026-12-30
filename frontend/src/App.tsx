import { useEffect, useState } from "react"

import { AppShell } from "@/components/app-shell"
import { api } from "@/lib/api"
import { AuthProvider, useAuth } from "@/lib/auth"
import { LocaleProvider, useI18n } from "@/lib/i18n"
import type { AdminTab, HealthResponse } from "@/lib/types"
import { AccountsPage } from "@/pages/accounts-page"
import { ConfigPage } from "@/pages/config-page"
import { DashboardPage } from "@/pages/dashboard-page"
import { JobsPage } from "@/pages/jobs-page"
import { LoginPage } from "@/pages/login-page"
import { LogsPage } from "@/pages/logs-page"
import { SetupPage } from "@/pages/setup-page"
import { Sub2APISetupPage } from "@/pages/sub2api-setup-page"

function readHashTab(): AdminTab {
  const raw = window.location.hash.replace(/^#\/?/, "").split(/[/?]/)[0]
  if (raw === "accounts" || raw === "config" || raw === "jobs" || raw === "logs") {
    return raw
  }
  return "dashboard"
}

function AuthenticatedApp() {
  const [tab, setTab] = useState<AdminTab>(() => readHashTab())

  useEffect(() => {
    const onHashChange = () => setTab(readHashTab())
    window.addEventListener("hashchange", onHashChange)
    return () => window.removeEventListener("hashchange", onHashChange)
  }, [])

  return (
    <AppShell>
      {tab === "dashboard" ? <DashboardPage /> : null}
      {tab === "accounts" ? <AccountsPage /> : null}
      {tab === "config" ? <ConfigPage /> : null}
      {tab === "jobs" ? <JobsPage /> : null}
      {tab === "logs" ? <LogsPage /> : null}
    </AppShell>
  )
}

function AppGate() {
  const { ready, authenticated, setupRequired } = useAuth()
  const { t } = useI18n()
  const [checkingBackend, setCheckingBackend] = useState(false)
  const [needsSub2APISetup, setNeedsSub2APISetup] = useState(false)

  useEffect(() => {
    if (!authenticated) {
      setNeedsSub2APISetup(false)
      return
    }
    let cancelled = false
    setCheckingBackend(true)
    void (async () => {
      try {
        const health = await api<HealthResponse>("GET", "/api/health")
        if (!cancelled) {
          setNeedsSub2APISetup(health.sub2api_configured !== true)
        }
      } catch {
        if (!cancelled) {
          setNeedsSub2APISetup(true)
        }
      } finally {
        if (!cancelled) {
          setCheckingBackend(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [authenticated])

  if (!ready) {
    return (
      <div className="flex min-h-svh items-center justify-center text-sm text-muted-foreground">
        {t("checkingSession")}
      </div>
    )
  }

  if (setupRequired) {
    return <SetupPage />
  }

  if (!authenticated) {
    return <LoginPage />
  }

  if (checkingBackend) {
    return (
      <div className="flex min-h-svh items-center justify-center text-sm text-muted-foreground">
        {t("checkingSession")}
      </div>
    )
  }

  if (needsSub2APISetup) {
    return <Sub2APISetupPage onReady={() => setNeedsSub2APISetup(false)} />
  }

  return <AuthenticatedApp />
}

export function App() {
  return (
    <LocaleProvider>
      <AuthProvider>
        <AppGate />
      </AuthProvider>
    </LocaleProvider>
  )
}

export default App
