import { useCallback, useEffect, useState } from "react"

import { LoginLogTable } from "@/components/login-log-table"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { api, ApiError } from "@/lib/api"
import { useI18n } from "@/lib/i18n"
import { logsQuery, type LoginLog, type LogsResponse } from "@/lib/login-logs"

type LoginLogDialogProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description?: string
  accountId?: string
  jobId?: string
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

export function LoginLogDialog({
  open,
  onOpenChange,
  title,
  description,
  accountId,
  jobId,
}: LoginLogDialogProps) {
  const { t } = useI18n()
  const [logs, setLogs] = useState<LoginLog[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState("")

  const loadLogs = useCallback(
    async (silent = false) => {
      if (!open) return
      if (!silent) setLoading(true)
      try {
        const data = await api<LogsResponse>(
          "GET",
          logsQuery({ accountId, jobId, limit: 300 })
        )
        setLogs(data.logs || [])
        setError("")
      } catch (err) {
        setError(errorMessage(err))
      } finally {
        setLoading(false)
      }
    },
    [accountId, jobId, open]
  )

  useEffect(() => {
    if (!open) {
      setLogs([])
      setError("")
      return
    }
    void loadLogs()
    const timer = window.setInterval(() => {
      void loadLogs(true)
    }, 3000)
    return () => window.clearInterval(timer)
  }, [loadLogs, open])

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[85vh] flex-col sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {description || t("logsSubtitle")}
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 flex-1 overflow-auto">
          {loading && logs.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("loadingLogs")}</p>
          ) : error ? (
            <p className="text-sm text-destructive">{error}</p>
          ) : logs.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("noLogs")}</p>
          ) : (
            <LoginLogTable logs={logs} showEmail={!accountId && !jobId} />
          )}
        </div>
        <DialogFooter>
          <Button size="sm" variant="outline" onClick={() => onOpenChange(false)}>
            {t("close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
