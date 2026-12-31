import { useCallback, useEffect, useMemo, useState } from "react"
import {
  CheckCircle2Icon,
  CircleAlertIcon,
  HeartPulseIcon,
  Loader2Icon,
  PlusIcon,
  RefreshCwIcon,
  UsersIcon,
} from "lucide-react"
import { toast } from "sonner"

import {
  AccountsTable,
  toAccountSummary,
  type SavedAccountSummary,
} from "@/components/accounts-table"
import { CredentialTextarea } from "@/components/credential-textarea"
import { LoginLogDialog } from "@/components/login-log-dialog"
import { GroupSelect } from "@/components/group-select"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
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
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { api } from "@/lib/api"
import { parseCredentialLine } from "@/lib/credentials"
import { useI18n } from "@/lib/i18n"

type TokenJobResponse = {
  job_id?: string
}

type BatchJobResponse = {
  count?: number
}

type ProbeResponse = {
  probe?: {
    status?: string
    message?: string
  }
}

type ProbeAllResponse = {
  results?: Array<{
    probe?: {
      status?: string
    }
  }>
}

type WriteResponse = {
  write_mode?: string
  sub2api_account_id?: string | number
  model_count?: number
  error?: string
}

type WriteAllResponse = {
  count?: number
  written?: number
  results?: WriteResponse[]
}

type CredentialsResponse = {
  email?: string
  password?: string
  totp_secret?: string
  credentials_line?: string
}

type CredentialInspect = {
  total: number
  validCount: number
  with2fa: number
  skippedCount: number
  validLines: string[]
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : "Request failed"
}

function inspectCredentialLines(raw: string): CredentialInspect {
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
  let validCount = 0
  let with2fa = 0
  let skippedCount = 0
  const validLines: string[] = []

  lines.forEach((line) => {
    const parsed = parseCredentialLine(line)
    if (!parsed) {
      skippedCount += 1
      return
    }
    validCount += 1
    validLines.push(line)
    if (parsed.totp) {
      with2fa += 1
    }
  })

  return { total: lines.length, validCount, with2fa, skippedCount, validLines }
}

function credsHint(
  raw: string,
  t: (key: "credsDefaultHint" | "noAccountLines" | "detectedAccounts" | "ignoredLines", vars?: Record<string, string | number>) => string
): { text: string; invalid: boolean } {
  const trimmed = raw.trim()
  if (!trimmed) {
    return { text: t("credsDefaultHint"), invalid: false }
  }
  const inspected = inspectCredentialLines(trimmed)
  if (inspected.validCount === 0) {
    return {
      text: t("noAccountLines"),
      invalid: true,
    }
  }
  const skipped =
    inspected.skippedCount > 0
      ? t("ignoredLines", {
          count: inspected.skippedCount,
          plural: inspected.skippedCount === 1 ? "" : "s",
        })
      : ""
  return {
    text: t("detectedAccounts", {
      count: inspected.validCount,
      plural: inspected.validCount === 1 ? "" : "s",
      with2fa: inspected.with2fa,
      skipped,
    }),
    invalid: false,
  }
}

function pad2(value: number): string {
  return String(value).padStart(2, "0")
}

function exportTimestamp(): string {
  const date = new Date()
  return `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}`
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
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function copyText(text: string) {
  await navigator.clipboard.writeText(text)
}

function StatCard({
  label,
  value,
  icon: Icon,
  tone = "default",
  active = false,
  onClick,
}: {
  label: string
  value: string
  icon: typeof UsersIcon
  tone?: "default" | "ok" | "bad"
  active?: boolean
  onClick: () => void
}) {
  return (
    <button type="button" onClick={onClick} className="text-left">
      <Card
        size="sm"
        className={
          active
            ? "bg-card/80 ring-2 ring-foreground/20"
            : "bg-card/80 hover:bg-muted/40"
        }
      >
        <CardHeader className="flex flex-row items-start justify-between gap-3">
          <div className="min-w-0">
            <CardDescription>{label}</CardDescription>
            <CardTitle
              className={
                tone === "ok"
                  ? "mt-1 font-mono text-2xl tabular-nums text-emerald-500"
                  : tone === "bad"
                    ? "mt-1 font-mono text-2xl tabular-nums text-destructive"
                    : "mt-1 font-mono text-2xl tabular-nums"
              }
            >
              {value}
            </CardTitle>
          </div>
          <div className="rounded-md bg-muted/70 p-2 text-muted-foreground">
            <Icon className="size-4" />
          </div>
        </CardHeader>
      </Card>
    </button>
  )
}

function credentialsLine(creds: CredentialsResponse): string {
  if (creds.credentials_line) {
    return creds.credentials_line
  }
  const email = creds.email || ""
  const password = creds.password || ""
  const totp = creds.totp_secret || ""
  return totp ? `${email}----${password}----${totp}` : `${email}----${password}`
}

export function AccountsPage() {
  const { t } = useI18n()
  const [credentials, setCredentials] = useState("")
  const [group, setGroup] = useState("")
  const [submitting, setSubmitting] = useState(false)
  const [accounts, setAccounts] = useState<SavedAccountSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState("")
  const [probingId, setProbingId] = useState<string | null>(null)
  const [probingAll, setProbingAll] = useState(false)
  const [writingAll, setWritingAll] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [pendingDelete, setPendingDelete] =
    useState<SavedAccountSummary | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [logAccount, setLogAccount] = useState<SavedAccountSummary | null>(null)
  const [addOpen, setAddOpen] = useState(false)
  const [query, setQuery] = useState("")
  const [loginFilter, setLoginFilter] = useState("all")
  const [livenessFilter, setLivenessFilter] = useState("all")
  const [totpFilter, setTotpFilter] = useState("all")

  const hint = useMemo(() => credsHint(credentials, t), [credentials, t])
  const busy = submitting || probingAll || writingAll || actionBusy || deleting
  const filteredAccounts = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return accounts.filter((account) => {
      if (needle && !account.email.toLowerCase().includes(needle)) {
        return false
      }
      if (loginFilter !== "all" && account.login_status !== loginFilter) {
        return false
      }
      if (livenessFilter !== "all" && account.probe.status !== livenessFilter) {
        return false
      }
      if (totpFilter === "yes" && !account.has_totp) {
        return false
      }
      if (totpFilter === "no" && account.has_totp) {
        return false
      }
      return true
    })
  }, [accounts, query, loginFilter, livenessFilter, totpFilter])
  const filtersActive =
    query.trim() !== "" ||
    loginFilter !== "all" ||
    livenessFilter !== "all" ||
    totpFilter !== "all"
  const stats = useMemo(() => {
    const success = accounts.filter((item) => item.login_status === "success").length
    const failed = accounts.filter((item) => item.login_status === "failed").length
    const alive = accounts.filter((item) => item.probe.status === "alive").length
    return { total: accounts.length, success, failed, alive }
  }, [accounts])

  const loadAccounts = useCallback(async (showSpinner = true) => {
    if (showSpinner) {
      setLoading(true)
    }
    setLoadError("")
    try {
      const data = await api<{ accounts?: unknown[] }>(
        "GET",
        "/api/admin/saved-accounts"
      )
      const next = (data.accounts || [])
        .map(toAccountSummary)
        .filter((item): item is SavedAccountSummary => item != null)
      setAccounts(next)
    } catch (err) {
      setAccounts([])
      setLoadError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const data = await api<{ accounts?: unknown[] }>(
          "GET",
          "/api/admin/saved-accounts"
        )
        if (cancelled) {
          return
        }
        const next = (data.accounts || [])
          .map(toAccountSummary)
          .filter((item): item is SavedAccountSummary => item != null)
        setAccounts(next)
        setLoadError("")
      } catch (err) {
        if (cancelled) {
          return
        }
        setAccounts([])
        setLoadError(errorMessage(err))
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  async function submitAddAccount() {
    const creds = credentials.trim()
    if (!creds) {
      toast.warning("Enter at least one account")
      return
    }
    const inspected = inspectCredentialLines(creds)
    if (inspected.validCount === 0) {
      toast.warning("No account lines detected")
      return
    }

    const payload: { credentials: string; sub2api_group?: string } = {
      credentials: inspected.validLines.join("\n"),
    }
    if (group.trim()) {
      payload.sub2api_group = group.trim()
    }

    setSubmitting(true)
    try {
      if (inspected.validCount === 1) {
        const job = await api<TokenJobResponse>("POST", "/api/token", payload)
        const shortId = job.job_id ? `${job.job_id.slice(0, 8)}…` : "started"
        toast.info(`Job started: ${shortId}`)
      } else {
        const res = await api<BatchJobResponse>(
          "POST",
          "/api/token/batch",
          payload
        )
        toast.info(`Submitted ${res.count ?? inspected.validCount} login jobs`)
      }
      setCredentials("")
      setAddOpen(false)
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setSubmitting(false)
    }
  }

  async function probeAccount(account: SavedAccountSummary) {
    setProbingId(account.id)
    try {
      const res = await api<ProbeResponse>(
        "POST",
        `/api/admin/saved-accounts/${encodeURIComponent(account.id)}/probe`,
        {}
      )
      const probe = res.probe || {}
      const alive = probe.status === "alive"
      toast[alive ? "success" : "warning"](
        alive
          ? "Alive — token is valid"
          : `${probe.status || "error"}: ${probe.message || ""}`
      )
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setProbingId(null)
    }
  }

  async function probeAll() {
    setProbingAll(true)
    try {
      const res = await api<ProbeAllResponse>(
        "POST",
        "/api/admin/saved-accounts/probe-all",
        {}
      )
      const results = res.results || []
      const alive = results.filter(
        (item) => item.probe && item.probe.status === "alive"
      ).length
      toast.info(`Probed ${results.length} account(s): ${alive} alive`)
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setProbingAll(false)
    }
  }

  async function loginAgain(account: SavedAccountSummary) {
    setActionBusy(true)
    try {
      const creds = await api<CredentialsResponse>(
        "GET",
        `/api/admin/saved-accounts/${encodeURIComponent(account.id)}/credentials`
      )
      const selectedGroup = (account.sub2api_group_name || group || "").trim()
      const payload: { credentials: string; sub2api_group?: string } = {
        credentials: credentialsLine(creds),
      }
      if (selectedGroup) {
        payload.sub2api_group = selectedGroup
      }
      const job = await api<TokenJobResponse>("POST", "/api/token", payload)
      const shortId = job.job_id ? `${job.job_id.slice(0, 8)}…` : "started"
      toast.info(`Job started: ${shortId}`)
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setActionBusy(false)
    }
  }

  async function copyJson(account: SavedAccountSummary) {
    setActionBusy(true)
    try {
      const payload = await api<unknown>(
        "GET",
        `/api/admin/saved-accounts/${encodeURIComponent(account.id)}/export`
      )
      await copyText(JSON.stringify(payload, null, 2))
      toast.success("Copied to clipboard")
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setActionBusy(false)
    }
  }

  async function exportJson(account: SavedAccountSummary) {
    setActionBusy(true)
    try {
      const payload = await api<unknown>(
        "GET",
        `/api/admin/saved-accounts/${encodeURIComponent(account.id)}/export`
      )
      const base = String(account.email || "account")
        .replace(/[^A-Za-z0-9._-]/g, "_")
        .slice(0, 40)
      downloadJsonFile(
        `sub2api-account-${base}-${exportTimestamp()}.json`,
        payload
      )
      toast.success("sub2api JSON exported")
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setActionBusy(false)
    }
  }

  async function writeAccount(account: SavedAccountSummary) {
    setActionBusy(true)
    try {
      const res = await api<WriteResponse>(
        "POST",
        `/api/admin/saved-accounts/${encodeURIComponent(account.id)}/write`,
        {}
      )
      toast.success(
        `Wrote ${res.write_mode || "update"} · models ${res.model_count ?? 0}`
      )
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setActionBusy(false)
    }
  }

  async function writeAll() {
    setWritingAll(true)
    try {
      const res = await api<WriteAllResponse>(
        "POST",
        "/api/admin/saved-accounts/write-all",
        {}
      )
      toast.success(`Wrote ${res.written ?? 0} / ${res.count ?? 0}`)
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setWritingAll(false)
    }
  }

  async function copyCreds(account: SavedAccountSummary) {
    setActionBusy(true)
    try {
      const creds = await api<CredentialsResponse>(
        "GET",
        `/api/admin/saved-accounts/${encodeURIComponent(account.id)}/credentials`
      )
      await copyText(credentialsLine(creds))
      toast.success("Copied to clipboard")
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setActionBusy(false)
    }
  }

  async function confirmDelete() {
    if (!pendingDelete) {
      return
    }
    setDeleting(true)
    try {
      await api(
        "DELETE",
        `/api/admin/saved-accounts/${encodeURIComponent(pendingDelete.id)}`
      )
      toast.info("Saved account deleted")
      setPendingDelete(null)
      await loadAccounts()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label={t("statTotal")}
          value={loading ? "—" : String(stats.total)}
          icon={UsersIcon}
          active={!filtersActive}
          onClick={() => {
            setQuery("")
            setLoginFilter("all")
            setLivenessFilter("all")
            setTotpFilter("all")
          }}
        />
        <StatCard
          label={t("statLoginSuccess")}
          value={loading ? "—" : String(stats.success)}
          icon={CheckCircle2Icon}
          tone="ok"
          active={loginFilter === "success" && livenessFilter === "all"}
          onClick={() => {
            setLoginFilter("success")
            setLivenessFilter("all")
          }}
        />
        <StatCard
          label={t("statLoginFailed")}
          value={loading ? "—" : String(stats.failed)}
          icon={CircleAlertIcon}
          tone={stats.failed > 0 ? "bad" : "default"}
          active={loginFilter === "failed" && livenessFilter === "all"}
          onClick={() => {
            setLoginFilter("failed")
            setLivenessFilter("all")
          }}
        />
        <StatCard
          label={t("statAlive")}
          value={loading ? "—" : String(stats.alive)}
          icon={HeartPulseIcon}
          tone={stats.alive > 0 ? "ok" : "default"}
          active={livenessFilter === "alive" && loginFilter === "all"}
          onClick={() => {
            setLivenessFilter("alive")
            setLoginFilter("all")
          }}
        />
      </div>

      <Card>
        <CardHeader className="has-data-[slot=card-action]:max-sm:grid-cols-1">
          <CardTitle>{t("managedAccounts")}</CardTitle>
          <CardDescription>{t("managedAccountsHint")}</CardDescription>
          <CardAction className="flex flex-wrap gap-2 max-sm:col-span-full max-sm:col-start-1 max-sm:row-span-1 max-sm:row-start-3 max-sm:justify-self-stretch">
            <Button size="sm" onClick={() => setAddOpen(true)} disabled={busy}>
              <PlusIcon />
              {t("addAccount")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void probeAll()}
              disabled={busy || loading || accounts.length === 0}
            >
              {probingAll ? t("probing") : t("probeAll")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void writeAll()}
              disabled={busy || loading || writingAll || accounts.length === 0}
            >
              {writingAll ? t("writing") : t("writeAll")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void loadAccounts()}
              disabled={loading || busy}
            >
              <RefreshCwIcon />
              {t("refresh")}
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent className="px-0">
          {loading ? (
            <div className="flex items-center gap-2 px-(--card-spacing) py-8 text-sm text-muted-foreground">
              <Loader2Icon className="size-4 animate-spin" />
              {t("loadingAccounts")}
            </div>
          ) : loadError ? (
            <div className="px-(--card-spacing)">
              <Alert variant="destructive">
                <AlertTitle>{t("loadAccountsFailed")}</AlertTitle>
                <AlertDescription>{loadError}</AlertDescription>
              </Alert>
              <Button
                className="mt-3"
                variant="outline"
                onClick={() => void loadAccounts()}
              >
                {t("retry")}
              </Button>
            </div>
          ) : accounts.length === 0 ? (
            <div className="px-(--card-spacing) py-8 text-sm text-muted-foreground">
              {t("noAccounts")}
            </div>
          ) : (
            <>
            <div className="grid gap-3 px-(--card-spacing) pb-4 md:grid-cols-4">
              <div className="grid gap-1.5">
                <Label htmlFor="account-filter-query">{t("filterEmail")}</Label>
                <Input
                  id="account-filter-query"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t("filterEmailPlaceholder")}
                  autoComplete="off"
                />
              </div>
              <div className="grid gap-1.5">
                <Label>{t("filterLogin")}</Label>
                <Select value={loginFilter} onValueChange={setLoginFilter}>
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("filterAll")}</SelectItem>
                    <SelectItem value="success">{t("filterLoginSuccess")}</SelectItem>
                    <SelectItem value="failed">{t("filterLoginFailed")}</SelectItem>
                    <SelectItem value="pending">{t("filterLoginPending")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1.5">
                <Label>{t("filterLiveness")}</Label>
                <Select value={livenessFilter} onValueChange={setLivenessFilter}>
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("filterAll")}</SelectItem>
                    <SelectItem value="alive">{t("filterAlive")}</SelectItem>
                    <SelectItem value="dead">{t("filterDead")}</SelectItem>
                    <SelectItem value="error">{t("filterProbeError")}</SelectItem>
                    <SelectItem value="unknown">{t("filterUnknown")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1.5">
                <Label>{t("filterTotp")}</Label>
                <Select value={totpFilter} onValueChange={setTotpFilter}>
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("filterAll")}</SelectItem>
                    <SelectItem value="yes">{t("filterTotpYes")}</SelectItem>
                    <SelectItem value="no">{t("filterTotpNo")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="flex items-center justify-between gap-3 px-(--card-spacing) pb-3 text-xs text-muted-foreground">
              <span>
                {t("filterCount", {
                  shown: filteredAccounts.length,
                  total: accounts.length,
                })}
              </span>
              {filtersActive ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setQuery("")
                    setLoginFilter("all")
                    setLivenessFilter("all")
                    setTotpFilter("all")
                  }}
                >
                  {t("filterClear")}
                </Button>
              ) : null}
            </div>
            {filteredAccounts.length === 0 ? (
              <div className="px-(--card-spacing) py-8 text-sm text-muted-foreground">
                {t("filterEmpty")}
              </div>
            ) : (
            <AccountsTable
              accounts={filteredAccounts}
              probingId={probingId}
              busy={busy || probingId != null}
              onProbe={(account) => void probeAccount(account)}
              onLogin={(account) => void loginAgain(account)}
              onCopyJson={(account) => void copyJson(account)}
              onExportJson={(account) => void exportJson(account)}
              onWrite={(account) => void writeAccount(account)}
              onCopyCreds={(account) => void copyCreds(account)}
              onViewLogs={(account) => setLogAccount(account)}
              onDelete={setPendingDelete}
            />
            )}
            </>
          )}
        </CardContent>
      </Card>

      <Dialog
        open={addOpen}
        onOpenChange={(open) => {
          if (!submitting) {
            setAddOpen(open)
          }
        }}
      >
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{t("addNewAccount")}</DialogTitle>
            <DialogDescription>{t("addNewAccountHint")}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-2">
              <Label htmlFor="acc-creds">{t("accountsMulti")}</Label>
              <CredentialTextarea
                id="acc-creds"
                rows={8}
                value={credentials}
                onChange={(event) => setCredentials(event.target.value)}
                placeholder={
                  "user1@example.com----YourPassword----JBSWY3DPEHPK3PXP\nuser2@example.com|YourPassword|JBSWY3DPEHPK3PXP"
                }
                autoComplete="off"
                disabled={submitting}
              />
              <p
                className={
                  hint.invalid
                    ? "text-xs text-destructive"
                    : "text-xs text-muted-foreground"
                }
              >
                {hint.text}
              </p>
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="acc-group">{t("sub2apiGroup")}</Label>
              <GroupSelect
                id="acc-group"
                value={group}
                onValueChange={setGroup}
                disabled={submitting}
              />
              <p className="text-xs text-muted-foreground">
                {t("groupOptional")}
              </p>
            </div>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              disabled={submitting}
              onClick={() => setAddOpen(false)}
            >
              {t("cancel")}
            </Button>
            <Button
              onClick={() => void submitAddAccount()}
              disabled={submitting}
            >
              {submitting ? (
                <>
                  <Loader2Icon className="animate-spin" />
                  {t("submitting")}
                </>
              ) : (
                t("loginRetrieve")
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pendingDelete != null}
        onOpenChange={(open) => {
          if (!open && !deleting) {
            setPendingDelete(null)
          }
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("deleteTitle")}</DialogTitle>
            <DialogDescription>{t("deleteHint")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              disabled={deleting}
              onClick={() => setPendingDelete(null)}
            >
              {t("cancel")}
            </Button>
            <Button
              variant="destructive"
              disabled={deleting}
              onClick={() => void confirmDelete()}
            >
              {deleting ? t("deleting") : t("delete")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <LoginLogDialog
        open={logAccount != null}
        onOpenChange={(open) => {
          if (!open) setLogAccount(null)
        }}
        title={t("logsTitle")}
        description={
          logAccount
            ? `${t("accountLogsHint")} · ${logAccount.email}`
            : t("accountLogsHint")
        }
        accountId={logAccount?.id}
      />
    </div>
  )
}
