import { useEffect, useState } from "react"

import { AppShell } from "@/components/app-shell"
import { AuthProvider, useAuth } from "@/lib/auth"
import { LocaleProvider, useI18n } from "@/lib/i18n"
import type { AdminTab } from "@/lib/types"
import { AccountsPage } from "@/pages/accounts-page"
import { ConfigPage } from "@/pages/config-page"
import { DashboardPage } from "@/pages/dashboard-page"
import { JobsPage } from "@/pages/jobs-page"
import { LoginPage } from "@/pages/login-page"
import { LogsPage } from "@/pages/logs-page"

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
  const { ready, authenticated } = useAuth()
  const { t } = useI18n()

  if (!ready) {
    return (
      <div className="flex min-h-svh items-center justify-center text-sm text-muted-foreground">
        {t("checkingSession")}
      </div>
    )
  }

  if (!authenticated) {
    return <LoginPage />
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
