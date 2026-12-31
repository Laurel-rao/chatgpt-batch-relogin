import { useCallback, useEffect, useMemo, useState } from "react"
import { toast } from "sonner"

import { ErrorPreview } from "@/components/error-preview"
import { JobsAutoTaskCard } from "@/components/jobs-auto-task-card"
import { LoginLogDialog } from "@/components/login-log-dialog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { api, ApiError } from "@/lib/api"
import { displayEmail } from "@/lib/credentials"
import { useI18n } from "@/lib/i18n"
import { displayLoginError } from "@/lib/login-logs"

type JobStatus = "pending" | "running" | "done" | "failed" | string

type Job = {
  job_id: string
  email?: string
  source?: string
  status: JobStatus
  token?: string | null
  error?: string | null
  metadata?: {
    saved_id?: string
    sub2api_account_id?: string | number
    cli_proxy_save_error?: string
  } | null
  saved_id?: string | null
  created_at?: number
  finished_at?: number | null
}

type DialogKind = "token" | "error"

const STATUS_RANK: Record<string, number> = {
  running: 0,
  pending: 1,
  done: 2,
  failed: 3,
}

const POLL_MS = 4000

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

function savedIdOf(job: Job): string {
  return job.saved_id || job.metadata?.saved_id || ""
}

function elapsed(ts?: number): string {
  if (!ts) return "—"
  const sec = Math.floor(Date.now() / 1000 - ts)
  if (sec < 60) return `${sec}s ago`
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`
  return `${Math.floor(sec / 3600)}h ago`
}

function statusVariant(
  status: JobStatus,
): "default" | "secondary" | "destructive" | "outline" {
  if (status === "failed") return "destructive"
  if (status === "done") return "default"
  if (status === "running") return "secondary"
  return "outline"
}

function pad2(value: number): string {
  return String(value).padStart(2, "0")
}

function exportTimestamp(): string {
  const d = new Date()
  return `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}${pad2(d.getHours())}${pad2(d.getMinutes())}${pad2(d.getSeconds())}`
}

function downloadJsonFile(filename: string, data: unknown) {
  const blob = new Blob([JSON.stringify(data, null, 2)], {
    type: "application/json",
  })
  const url = URL.createObjectURL(blob)
  const link = document.createElement("a")
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast.success("Copied to clipboard")
  } catch {
    toast.error("Copy failed — select manually")
  }
}

export function JobsPage() {
  const { t } = useI18n()
  const [jobs, setJobs] = useState<Job[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState("")
  const [dialogOpen, setDialogOpen] = useState(false)
  const [dialogKind, setDialogKind] = useState<DialogKind>("token")
  const [dialogJobId, setDialogJobId] = useState("")
  const [dialogEmail, setDialogEmail] = useState("")
  const [dialogBody, setDialogBody] = useState("")
  const [dialogLoading, setDialogLoading] = useState(false)
  const [logJob, setLogJob] = useState<Job | null>(null)
  const [jobTab, setJobTab] = useState(() => {
    try {
      const saved = window.sessionStorage.getItem("c2t.jobsTab")
      return saved === "login" || saved === "auto" ? saved : "auto"
    } catch {
      return "auto"
    }
  })

  const loadJobs = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const data = await api<Job[]>("GET", "/api/jobs")
      setJobs(Array.isArray(data) ? data : [])
      setLoadError("")
    } catch (err) {
      const message = errorMessage(err)
      setLoadError(message)
      if (!silent) toast.error(`Error: ${message}`)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false

    async function tick(initial: boolean) {
      try {
        const data = await api<Job[]>("GET", "/api/jobs")
        if (cancelled) return
        setJobs(Array.isArray(data) ? data : [])
        setLoadError("")
      } catch (err) {
        if (cancelled) return
        const message = errorMessage(err)
        setLoadError(message)
        if (initial) toast.error(`Error: ${message}`)
      } finally {
        if (!cancelled) setLoading(false)
      }
    }

    void tick(true)
    const timer = window.setInterval(() => {
      void tick(false)
    }, POLL_MS)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [])

  const sortedJobs = useMemo(() => {
    return [...jobs].sort((a, b) => {
      const rankDiff =
        (STATUS_RANK[a.status] ?? 9) - (STATUS_RANK[b.status] ?? 9)
      if (rankDiff !== 0) return rankDiff
      return (b.created_at || 0) - (a.created_at || 0)
    })
  }, [jobs])

  const liveCount = jobs.filter(
    (job) => job.status === "running" || job.status === "pending",
  ).length

  async function openJobDialog(jobId: string, kind: DialogKind) {
    setDialogKind(kind)
    setDialogJobId(jobId)
    setDialogEmail("")
    setDialogBody("")
    setDialogOpen(true)
    setDialogLoading(true)
    try {
      const job = await api<Job>("GET", `/api/job/${jobId}`)
      setDialogEmail(job.email || "")
      if (kind === "token") {
        setDialogBody(job.token || "")
      } else {
        setDialogBody(
          job.error
            ? displayLoginError(job.error, t)
            : "No error message was recorded."
        )
      }
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
      setDialogOpen(false)
    } finally {
      setDialogLoading(false)
    }
  }

  async function copySavedJson(savedId: string) {
    try {
      const payload = await api(
        "GET",
        `/api/admin/saved-accounts/${encodeURIComponent(savedId)}/export`,
      )
      await copyText(JSON.stringify(payload, null, 2))
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    }
  }

  async function exportSavedJson(savedId: string, email: string) {
    try {
      const payload = await api(
        "GET",
        `/api/admin/saved-accounts/${encodeURIComponent(savedId)}/export`,
      )
      const base = String(email || "account")
        .replace(/[^A-Za-z0-9._-]/g, "_")
        .slice(0, 40)
      downloadJsonFile(
        `sub2api-account-${base}-${exportTimestamp()}.json`,
        payload,
      )
      toast.success("sub2api JSON exported")
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    }
  }

  async function writeSavedAccount(savedId: string) {
    try {
      const res = await api<{ write_mode?: string; model_count?: number }>(
        "POST",
        `/api/admin/saved-accounts/${encodeURIComponent(savedId)}/write`,
        {},
      )
      toast.success(
        `Wrote ${res.write_mode || "update"} · models ${res.model_count ?? 0}`,
      )
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    }
  }

  async function deleteJob(jobId: string) {
    try {
      await api("DELETE", `/api/job/${jobId}`)
      toast.info("Job deleted")
      await loadJobs(true)
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    }
  }

  return (
    <div className="grid gap-4">
      <div>
        <h1 className="text-lg font-medium">{t("jobsPageTitle")}</h1>
        <p className="text-sm text-muted-foreground">{t("jobsPageHint")}</p>
      </div>
      <Tabs
        value={jobTab}
        onValueChange={(value) => {
          setJobTab(value)
          try {
            window.sessionStorage.setItem("c2t.jobsTab", value)
          } catch {
            /* ignore quota / private mode */
          }
        }}
      >
        <TabsList>
          <TabsTrigger value="auto">{t("jobsTabAuto")}</TabsTrigger>
          <TabsTrigger value="login">
            {t("jobsTabLogin")}
            {liveCount ? ` (${liveCount})` : ""}
          </TabsTrigger>
        </TabsList>
        <TabsContent value="auto">
          <JobsAutoTaskCard />
        </TabsContent>
        <TabsContent value="login">
      <Card>
        <CardHeader className="border-b">
          <CardTitle>{t("jobsTabLogin")}</CardTitle>
          <CardDescription>
            {liveCount
              ? `${liveCount} job${liveCount === 1 ? "" : "s"} still running or pending.`
              : "Polling while this page is open."}
          </CardDescription>
          <CardAction className="flex items-center gap-2">
            <Badge variant="secondary">LIVE</Badge>
            <Button
              variant="outline"
              size="sm"
              onClick={() => void loadJobs()}
            >
              {t("refresh")}
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent className="px-0">
          {loading && jobs.length === 0 ? (
            <div className="grid gap-2 px-(--card-spacing)">
              <Skeleton className="h-8 w-full" />
              <Skeleton className="h-8 w-full" />
              <Skeleton className="h-8 w-full" />
            </div>
          ) : loadError && jobs.length === 0 ? (
            <div className="px-(--card-spacing) py-8 text-center text-sm text-destructive">
              Error: {loadError}
            </div>
          ) : sortedJobs.length === 0 ? (
            <div className="px-(--card-spacing) py-10 text-center text-sm text-muted-foreground">
              {t("noJobs")}
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Job ID</TableHead>
                  <TableHead>{t("email")}</TableHead>
                  <TableHead>{t("status")}</TableHead>
                  <TableHead>{t("created")}</TableHead>
                  <TableHead>{t("actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {sortedJobs.map((job) => {
                  const savedId = savedIdOf(job)
                  const finished =
                    job.status === "done" || job.status === "failed"
                  const sub2apiAccountId = job.metadata?.sub2api_account_id
                  return (
                    <TableRow key={job.job_id}>
                      <TableCell className="font-mono text-xs">
                        {job.job_id.slice(0, 8)}…
                      </TableCell>
                      <TableCell>
                        <div>{displayEmail(job.email || "") || "—"}</div>
                        {job.source === "auto_relogin" ? (
                          <div className="text-xs text-muted-foreground">
                            auto re-login
                          </div>
                        ) : null}
                      </TableCell>
                      <TableCell className="whitespace-normal">
                        <div className="grid gap-1">
                          <Badge variant={statusVariant(job.status)}>
                            {job.status}
                          </Badge>
                          {job.status === "failed" && job.error ? (
                            <ErrorPreview
                              text={displayLoginError(job.error, t)}
                              className="block max-w-md text-left text-xs text-destructive hover:underline"
                            />
                          ) : null}
                          {job.status === "done" && sub2apiAccountId ? (
                            <p className="text-xs text-muted-foreground">
                              sub2api #{String(sub2apiAccountId)}
                            </p>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {elapsed(job.created_at)}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap gap-1.5">
                          {job.status === "done" ? (
                            <Button
                              size="sm"
                              onClick={() =>
                                void openJobDialog(job.job_id, "token")
                              }
                            >
                              {t("viewToken")}
                            </Button>
                          ) : null}
                          {savedId ? (
                            <>
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => void copySavedJson(savedId)}
                              >
                                {t("copyJson")}
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() =>
                                  void exportSavedJson(savedId, job.email || "")
                                }
                              >
                                {t("exportJson")}
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => void writeSavedAccount(savedId)}
                              >
                                {t("writeToSub2api")}
                              </Button>
                            </>
                          ) : null}
                          {job.status === "failed" ? (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() =>
                                void openJobDialog(job.job_id, "error")
                              }
                            >
                              {t("error")}
                            </Button>
                          ) : null}
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => setLogJob(job)}
                          >
                            {t("viewLogs")}
                          </Button>
                          {finished ? (
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => void deleteJob(job.job_id)}
                            >
                              Delete
                            </Button>
                          ) : null}
                        </div>
                      </TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
        </TabsContent>
      </Tabs>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>
              {dialogKind === "token" ? "Access Token" : "Job Error"}
            </DialogTitle>
            <DialogDescription>
              {dialogKind === "token"
                ? `Email: ${dialogEmail || "—"}`
                : `Job ID: ${dialogJobId}`}
            </DialogDescription>
          </DialogHeader>
          {dialogLoading ? (
            <Skeleton className="h-24 w-full" />
          ) : (
            <pre
              className={`max-h-64 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs break-all whitespace-pre-wrap ${
                dialogKind === "error" ? "text-destructive" : ""
              }`}
            >
              {dialogBody || (dialogKind === "token" ? "No token returned." : "")}
            </pre>
          )}
          <DialogFooter>
            {dialogKind === "token" ? (
              <Button
                size="sm"
                disabled={!dialogBody || dialogLoading}
                onClick={() => void copyText(dialogBody)}
              >
                Copy Token
              </Button>
            ) : null}
            <Button
              size="sm"
              variant="outline"
              onClick={() => setDialogOpen(false)}
            >
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <LoginLogDialog
        open={logJob != null}
        onOpenChange={(open) => {
          if (!open) setLogJob(null)
        }}
        title={t("logsTitle")}
        description={
          logJob
            ? `${t("jobLogsHint")} · ${displayEmail(logJob.email || "") || logJob.job_id.slice(0, 8)}`
            : t("jobLogsHint")
        }
        jobId={logJob?.job_id}
      />
    </div>
  )
}
