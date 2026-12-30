import { useCallback, useEffect, useMemo, useState } from "react"
import { RefreshCwIcon } from "lucide-react"

import { LoginLogTable } from "@/components/login-log-table"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Label } from "@/components/ui/label"
import { api, ApiError } from "@/lib/api"
import { displayEmail } from "@/lib/credentials"
import { useI18n } from "@/lib/i18n"
import { logsQuery, type LoginLog, type LogsResponse } from "@/lib/login-logs"

type AccountOption = {
  id: string
  email: string
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

function readHashAccountId(): string {
  const raw = window.location.hash.replace(/^#\/?/, "")
  const [tab, accountId] = raw.split("/")
  return tab === "logs" ? accountId || "" : ""
}

function writeHashAccountId(accountId: string) {
  const next = accountId ? `#logs/${accountId}` : "#logs"
  if (window.location.hash !== next) {
    window.location.hash = next.slice(1)
  }
}

export function LogsPage() {
  const { t } = useI18n()
  const [accountId, setAccountId] = useState(() => readHashAccountId())
  const [accounts, setAccounts] = useState<AccountOption[]>([])
  const [logs, setLogs] = useState<LoginLog[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")

  const loadAccounts = useCallback(async () => {
    try {
      const data = await api<{ accounts?: Array<{ id?: string; email?: string }> }>(
        "GET",
        "/api/admin/saved-accounts"
      )
      setAccounts(
        (data.accounts || [])
          .filter((item) => item.id)
          .map((item) => ({
            id: String(item.id),
            email: displayEmail(item.email || "") || String(item.id),
          }))
      )
    } catch {
      setAccounts([])
    }
  }, [])

  const loadLogs = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true)
      try {
        const data = await api<LogsResponse>(
          "GET",
          logsQuery({ accountId, limit: 300 })
        )
        setLogs(data.logs || [])
        setError("")
      } catch (err) {
        setError(errorMessage(err))
      } finally {
        setLoading(false)
      }
    },
    [accountId]
  )

  useEffect(() => {
    const onHashChange = () => setAccountId(readHashAccountId())
    window.addEventListener("hashchange", onHashChange)
    return () => window.removeEventListener("hashchange", onHashChange)
  }, [])

  useEffect(() => {
    void loadAccounts()
  }, [loadAccounts])

  useEffect(() => {
    void loadLogs()
    const timer = window.setInterval(() => {
      void loadLogs(true)
    }, 3000)
    return () => window.clearInterval(timer)
  }, [loadLogs])

  const selectedEmail = useMemo(() => {
    return accounts.find((item) => item.id === accountId)?.email || ""
  }, [accountId, accounts])

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader>
          <CardTitle>{t("logsTitle")}</CardTitle>
          <CardDescription>
            {selectedEmail
              ? `${t("logsSubtitle")} · ${selectedEmail}`
              : t("logsSubtitle")}
          </CardDescription>
          <CardAction>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void loadLogs()}
            >
              <RefreshCwIcon />
              {t("refresh")}
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <div className="flex max-w-md flex-col gap-2">
            <Label htmlFor="log-account">{t("accounts")}</Label>
            <select
              id="log-account"
              className="h-9 rounded-md border bg-background px-3 text-sm"
              value={accountId}
              onChange={(event) => {
                const next = event.target.value
                setAccountId(next)
                writeHashAccountId(next)
              }}
            >
              <option value="">{t("allAccounts")}</option>
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.email}
                </option>
              ))}
            </select>
          </div>

          {loading && logs.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("loadingLogs")}</p>
          ) : error ? (
            <p className="text-sm text-destructive">{error}</p>
          ) : logs.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("noLogs")}</p>
          ) : (
            <LoginLogTable
              logs={logs}
              onSelectAccount={(next) => {
                setAccountId(next)
                writeHashAccountId(next)
              }}
            />
          )}
        </CardContent>
      </Card>
    </div>
  )
}
