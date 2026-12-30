import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react"
import {
  ActivityIcon,
  ClockIcon,
  LinkIcon,
  PlayIcon,
  PlusIcon,
  PowerIcon,
  RefreshCwIcon,
  RotateCcwIcon,
  ServerIcon,
  SquareIcon,
  UsersIcon,
} from "lucide-react"
import { toast } from "sonner"

import { CredentialTextarea } from "@/components/credential-textarea"
import { GroupSelect } from "@/components/group-select"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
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
import { Label } from "@/components/ui/label"
import { Skeleton } from "@/components/ui/skeleton"
import { api, ApiError } from "@/lib/api"
import { parseCredentialLine } from "@/lib/credentials"
import { useI18n } from "@/lib/i18n"
import type { HealthResponse, Sub2APIProbeResponse } from "@/lib/types"
import { cn } from "@/lib/utils"

const HEALTH_POLL_MS = 10_000
const STATUS_POLL_MS = 15_000

type CliproxyStatus = {
  active?: string
  running?: boolean
  error?: string
  ActiveState?: string
  SubState?: string
  LoadState?: string
  MainPID?: string
}

type SavedAccountsResponse = {
  accounts?: unknown[]
}

type CliproxyConfig = Record<string, unknown>

type JobSubmitted = {
  job_id?: string
}

type BatchSubmitted = {
  count?: number
  jobs?: JobSubmitted[]
}

type ServiceAction = "start" | "restart" | "stop" | "enable"

type ParsedLine = {
  email: string
  password: string
  totp: string
  line: string
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.detail || err.message
  }
  if (err instanceof Error) {
    return err.message
  }
  return "Request failed"
}

function parseCredentialLines(raw: string): {
  valid: ParsedLine[]
  skippedCount: number
  total: number
} {
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
  const valid: ParsedLine[] = []
  let skippedCount = 0

  lines.forEach((line) => {
    const parsed = parseCredentialLine(line)
    if (!parsed) {
      skippedCount += 1
      return
    }
    valid.push({
      email: parsed.email,
      password: parsed.password,
      totp: parsed.totp,
      line,
    })
  })

  return { valid, skippedCount, total: lines.length }
}

function formatConfigValue(value: unknown): string {
  if (value === undefined || value === null || value === "") {
    return "—"
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false"
  }
  return String(value)
}

function nestedValue(cfg: CliproxyConfig, key: string): unknown {
  return cfg[key]
}

function routingStrategy(cfg: CliproxyConfig): string {
  const routing = cfg.routing
  if (routing && typeof routing === "object" && !Array.isArray(routing)) {
    return formatConfigValue((routing as Record<string, unknown>).strategy)
  }
  return "—"
}

function apiKeyCount(cfg: CliproxyConfig): number {
  const keys = cfg["api-keys"]
  return Array.isArray(keys) ? keys.length : 0
}

function StatCard({
  label,
  value,
  hint,
  icon: Icon,
  tone = "default",
  action,
}: {
  label: string
  value: string
  hint?: string
  icon: typeof ClockIcon
  tone?: "default" | "ok" | "warn" | "bad"
  action?: ReactNode
}) {
  return (
    <Card size="sm" className="bg-card/80">
      <CardHeader className="flex flex-row items-start justify-between gap-3">
        <div className="min-w-0">
          <CardDescription className="text-[11px] tracking-[0.14em] uppercase">
            {label}
          </CardDescription>
          <CardTitle
            className={cn(
              "mt-1 font-mono text-2xl tabular-nums",
              tone === "ok" && "text-emerald-400",
              tone === "warn" && "text-amber-400",
              tone === "bad" && "text-destructive"
            )}
          >
            {value}
          </CardTitle>
        </div>
        <div className="flex items-center gap-1.5">
          {action}
          <div className="rounded-md bg-muted/70 p-2 text-muted-foreground">
            <Icon className="size-4" />
          </div>
        </div>
      </CardHeader>
      {hint ? (
        <CardContent>
          <p className="truncate text-xs text-muted-foreground">{hint}</p>
        </CardContent>
      ) : null}
    </Card>
  )
}

export function DashboardPage() {
  const { t } = useI18n()
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [healthError, setHealthError] = useState<string | null>(null)
  const [proxy, setProxy] = useState<CliproxyStatus | null>(null)
  const [proxyError, setProxyError] = useState<string | null>(null)
  const [savedCount, setSavedCount] = useState<number | null>(null)
  const [savedError, setSavedError] = useState<string | null>(null)
  const [sub2apiProbe, setSub2apiProbe] = useState<Sub2APIProbeResponse | null>(null)
  const [sub2apiProbing, setSub2apiProbing] = useState(false)
  const [config, setConfig] = useState<CliproxyConfig | null>(null)
  const [configError, setConfigError] = useState<string | null>(null)
  const [configLoading, setConfigLoading] = useState(true)

  const [creds, setCreds] = useState("")
  const [group, setGroup] = useState("")
  const [submitting, setSubmitting] = useState(false)

  const [serviceBusy, setServiceBusy] = useState<ServiceAction | null>(null)
  const [serviceOutput, setServiceOutput] = useState<string | null>(null)
  const [serviceFailed, setServiceFailed] = useState(false)

  const parsed = useMemo(() => parseCredentialLines(creds), [creds])

  const loadHealth = useCallback(async () => {
    try {
      const data = await api<HealthResponse>("GET", "/api/health")
      setHealth(data)
      setHealthError(null)
    } catch (err) {
      setHealthError(errorMessage(err))
    }
  }, [])

  const loadProxyStatus = useCallback(async () => {
    try {
      const data = await api<CliproxyStatus>("GET", "/api/admin/cliproxy/status")
      setProxy(data)
      setProxyError(null)
    } catch (err) {
      setProxy(null)
      setProxyError(errorMessage(err))
    }
  }, [])

  const loadSavedCount = useCallback(async () => {
    try {
      const data = await api<SavedAccountsResponse>(
        "GET",
        "/api/admin/saved-accounts"
      )
      setSavedCount(Array.isArray(data.accounts) ? data.accounts.length : 0)
      setSavedError(null)
    } catch (err) {
      setSavedError(errorMessage(err))
    }
  }, [])

  const probeSub2api = useCallback(async (silent = false) => {
    setSub2apiProbing(true)
    try {
      const data = await api<Sub2APIProbeResponse>("POST", "/api/admin/sub2api/probe")
      setSub2apiProbe(data)
      if (!silent) {
        if (data.ok) {
          toast.success(
            t("sub2apiProbeOk", {
              count: data.group_count ?? 0,
              ms: data.latency_ms ?? 0,
            })
          )
        } else {
          toast.error(
            t("sub2apiProbeFailed", {
              detail: data.error || t("unreachable"),
            })
          )
        }
      }
    } catch (err) {
      const detail = errorMessage(err)
      setSub2apiProbe({
        ok: false,
        reachable: false,
        error: detail,
      })
      if (!silent) toast.error(t("sub2apiProbeFailed", { detail }))
    } finally {
      setSub2apiProbing(false)
    }
  }, [t])

  const loadConfig = useCallback(async () => {
    try {
      const data = await api<CliproxyConfig>("GET", "/api/admin/config")
      setConfig(data && typeof data === "object" ? data : {})
      setConfigError(null)
    } catch (err) {
      setConfig(null)
      setConfigError(errorMessage(err))
    } finally {
      setConfigLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false

    void (async () => {
      try {
        const data = await api<HealthResponse>("GET", "/api/health")
        if (!cancelled) {
          setHealth(data)
          setHealthError(null)
        }
      } catch (err) {
        if (!cancelled) {
          setHealthError(errorMessage(err))
        }
      }
    })()

    void (async () => {
      try {
        const data = await api<CliproxyStatus>(
          "GET",
          "/api/admin/cliproxy/status"
        )
        if (!cancelled) {
          setProxy(data)
          setProxyError(null)
        }
      } catch (err) {
        if (!cancelled) {
          setProxy(null)
          setProxyError(errorMessage(err))
        }
      }
    })()

    void (async () => {
      try {
        const data = await api<SavedAccountsResponse>(
          "GET",
          "/api/admin/saved-accounts"
        )
        if (!cancelled) {
          setSavedCount(Array.isArray(data.accounts) ? data.accounts.length : 0)
          setSavedError(null)
        }
      } catch (err) {
        if (!cancelled) {
          setSavedError(errorMessage(err))
        }
      }
    })()

    void probeSub2api(true)

    void (async () => {
      try {
        const data = await api<CliproxyConfig>("GET", "/api/admin/config")
        if (!cancelled) {
          setConfig(data && typeof data === "object" ? data : {})
          setConfigError(null)
        }
      } catch (err) {
        if (!cancelled) {
          setConfig(null)
          setConfigError(errorMessage(err))
        }
      } finally {
        if (!cancelled) {
          setConfigLoading(false)
        }
      }
    })()

    const healthTimer = window.setInterval(() => {
      void loadHealth()
      void loadSavedCount()
    }, HEALTH_POLL_MS)
    const statusTimer = window.setInterval(() => {
      void loadProxyStatus()
    }, STATUS_POLL_MS)

    return () => {
      cancelled = true
      window.clearInterval(healthTimer)
      window.clearInterval(statusTimer)
    }
  }, [loadHealth, loadProxyStatus, loadSavedCount])

  const submitQuickAdd = useCallback(async () => {
    const raw = creds.trim()
    if (!raw) {
      toast.warning("Enter credentials first")
      return
    }
    if (parsed.valid.length === 0) {
      toast.warning("No account lines detected")
      return
    }

    const payload: { credentials: string; sub2api_group?: string } = {
      credentials: parsed.valid.map((item) => item.line).join("\n"),
    }
    if (group.trim()) {
      payload.sub2api_group = group.trim()
    }

    setSubmitting(true)
    try {
      if (parsed.valid.length === 1) {
        const job = await api<JobSubmitted>("POST", "/api/token", payload)
        const shortId = job.job_id ? `${job.job_id.slice(0, 8)}…` : "queued"
        toast.success(`Job submitted: ${shortId}`)
      } else {
        const res = await api<BatchSubmitted>(
          "POST",
          "/api/token/batch",
          payload
        )
        toast.success(`Submitted ${res.count ?? parsed.valid.length} jobs`)
      }
      setCreds("")
      void loadHealth()
      void loadSavedCount()
    } catch (err) {
      toast.error(errorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }, [creds, group, loadHealth, loadSavedCount, parsed.valid])

  const onCredsKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault()
      void submitQuickAdd()
    }
  }

  const runServiceAction = async (action: ServiceAction) => {
    setServiceBusy(action)
    setServiceFailed(false)
    setServiceOutput(`Sending ${action}…`)
    try {
      const data = await api<{
        status?: string
        stderr?: string
        error?: string
      }>("POST", `/api/admin/cliproxy/${action}`, {})
      const msg = data.status || data.stderr || data.error || "ok"
      setServiceOutput(`[${action}] ${msg}`)
      if (data.status && data.status !== "error") {
        toast.success(`Service ${action}: ${data.status}`)
      } else {
        setServiceFailed(true)
        toast.error(
          `Service ${action} failed: ${data.stderr || data.error || msg}`
        )
      }
      window.setTimeout(() => {
        void loadProxyStatus()
      }, 1000)
    } catch (err) {
      const message = errorMessage(err)
      setServiceFailed(true)
      setServiceOutput(`Error: ${message}`)
      toast.error(message)
    } finally {
      setServiceBusy(null)
    }
  }

  const proxyRunning = proxy?.running === true
  const proxyLabel = proxyError
    ? t("unknown")
    : proxyRunning
      ? t("running")
      : proxy?.active || t("stopped")
  const proxyTone = proxyError ? "warn" : proxyRunning ? "ok" : "bad"

  const sub2apiConfigured = health?.sub2api_configured
  const sub2apiLabel = (() => {
    if (sub2apiProbe?.ok) return t("reachable")
    if (sub2apiProbe && sub2apiProbe.ok === false) {
      return sub2apiProbe.configured === false ? t("notConfigured") : t("unreachable")
    }
    if (healthError && health == null) return t("unknown")
    return sub2apiConfigured ? t("configured") : t("notConfigured")
  })()
  const sub2apiTone = (() => {
    if (sub2apiProbe?.ok) return "ok" as const
    if (sub2apiProbe && sub2apiProbe.ok === false) return "bad" as const
    if (healthError && health == null) return "warn" as const
    return sub2apiConfigured ? "ok" : "bad"
  })()
  const sub2apiHint = (() => {
    if (sub2apiProbing) return t("probingSub2api")
    if (sub2apiProbe?.ok) {
      return t("sub2apiProbeOk", {
        count: sub2apiProbe.group_count ?? 0,
        ms: sub2apiProbe.latency_ms ?? 0,
      })
    }
    if (sub2apiProbe?.error) return sub2apiProbe.error
    return health?.sub2api_base || undefined
  })()

  const configEmpty =
    !configLoading &&
    !configError &&
    (!config || Object.keys(config).length === 0)

  const credsHint = (() => {
    if (!creds.trim()) {
      return t("credsAutoHint")
    }
    if (parsed.valid.length === 0) {
      return t("noAccountLines")
    }
    const with2fa = parsed.valid.filter((item) => item.totp).length
    const skipped =
      parsed.skippedCount > 0
        ? t("ignoredLines", {
            count: parsed.skippedCount,
            plural: parsed.skippedCount === 1 ? "" : "s",
          })
        : ""
    return t("detectedAccounts", {
      count: parsed.valid.length,
      plural: parsed.valid.length === 1 ? "" : "s",
      with2fa,
      skipped,
    })
  })()

  const summaryRows: Array<[string, string]> = config
    ? [
        [t("host"), formatConfigValue(nestedValue(config, "host"))],
        [t("port"), formatConfigValue(nestedValue(config, "port"))],
        [t("authDir"), formatConfigValue(nestedValue(config, "auth-dir"))],
        [t("retries"), formatConfigValue(nestedValue(config, "request-retry"))],
        [
          "Codex instructions",
          formatConfigValue(nestedValue(config, "codex-instructions-enabled")),
        ],
        [t("routing"), routingStrategy(config)],
        [
          t("apiKeys"),
          t("keyCount", {
            count: apiKeyCount(config),
            plural: apiKeyCount(config) === 1 ? "" : "s",
          }),
        ],
      ]
    : []

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="font-heading text-lg font-medium tracking-tight">
            {t("overview")}
          </h2>
          <p className="text-sm text-muted-foreground">{t("overviewHint")}</p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant={healthError ? "destructive" : "secondary"}>
            {healthError ? t("apiOffline") : t("apiOnline")}
          </Badge>
          <Badge variant={proxyRunning ? "default" : "outline"}>
            Proxy {proxyLabel.toLowerCase()}
          </Badge>
        </div>
      </div>

      {healthError ? (
        <Alert variant="destructive">
          <AlertTitle>{t("apiOffline")}</AlertTitle>
          <AlertDescription>{healthError}</AlertDescription>
        </Alert>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <StatCard
          label={t("activeJobs")}
          value={
            health?.active_jobs != null ? String(health.active_jobs) : "—"
          }
          icon={ActivityIcon}
          tone={(health?.active_jobs || 0) > 0 ? "ok" : "default"}
        />
        <StatCard
          label={t("pendingJobs")}
          value={
            health?.pending_jobs != null ? String(health.pending_jobs) : "—"
          }
          icon={ClockIcon}
          tone={(health?.pending_jobs || 0) > 0 ? "warn" : "default"}
        />
        <StatCard
          label={t("savedAccounts")}
          value={savedCount != null ? String(savedCount) : "—"}
          hint={savedError || undefined}
          icon={UsersIcon}
        />
        <StatCard
          label={t("cliproxy")}
          value={proxyLabel}
          hint={proxy?.SubState || proxyError || undefined}
          icon={ServerIcon}
          tone={proxyTone}
        />
        <StatCard
          label={t("sub2api")}
          value={sub2apiLabel}
          hint={sub2apiHint}
          icon={LinkIcon}
          tone={sub2apiTone}
          action={
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={sub2apiProbing}
              onClick={() => void probeSub2api()}
            >
              {sub2apiProbing ? t("probingSub2api") : t("probeSub2api")}
            </Button>
          }
        />
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,0.8fr)]">
        <Card>
          <CardHeader className="border-b">
            <CardTitle>{t("quickAdd")}</CardTitle>
            <CardDescription>{t("quickAddHint")}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4 pt-1">
            <div className="flex flex-col gap-2">
              <Label htmlFor="dashboard-creds">{t("credentials")}</Label>
              <CredentialTextarea
                id="dashboard-creds"
                value={creds}
                onChange={(event) => setCreds(event.target.value)}
                onKeyDown={onCredsKeyDown}
                rows={8}
                autoComplete="off"
                disabled={submitting}
                placeholder={
                  "email----password----2fa_secret\nemail|password|2fa_secret"
                }
              />
              <p
                className={cn(
                  "text-xs",
                  creds.trim() && parsed.valid.length === 0
                    ? "text-destructive"
                    : creds.trim()
                      ? "text-emerald-400"
                      : "text-muted-foreground"
                )}
              >
                {credsHint}
              </p>
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="dashboard-group">{t("sub2apiGroup")}</Label>
              <GroupSelect
                id="dashboard-group"
                value={group}
                onValueChange={setGroup}
                disabled={submitting}
              />
              <p className="text-xs text-muted-foreground">
                {t("groupOptional")}
              </p>
            </div>
            <div>
              <Button
                type="button"
                onClick={() => void submitQuickAdd()}
                disabled={submitting}
              >
                <PlusIcon data-icon="inline-start" />
                {submitting ? t("submitting") : t("addAccount")}
              </Button>
            </div>
          </CardContent>
        </Card>

        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader className="border-b">
              <CardTitle>{t("cliproxyConfig")}</CardTitle>
              <CardDescription>{t("cliproxyConfigHint")}</CardDescription>
              <CardAction>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setConfigLoading(true)
                    void loadConfig()
                  }}
                >
                  <RefreshCwIcon data-icon="inline-start" />
                  {t("reload")}
                </Button>
              </CardAction>
            </CardHeader>
            <CardContent>
              {configLoading ? (
                <div className="grid gap-2">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-3/4" />
                </div>
              ) : configError ? (
                <Alert variant="destructive">
                  <AlertTitle>Unable to load config</AlertTitle>
                  <AlertDescription>{configError}</AlertDescription>
                </Alert>
              ) : configEmpty ? (
                <Alert>
                  <AlertTitle>{t("noConfig")}</AlertTitle>
                  <AlertDescription>{t("noConfigHint")}</AlertDescription>
                </Alert>
              ) : (
                <dl className="grid gap-2 sm:grid-cols-2">
                  {summaryRows.map(([label, value]) => (
                    <div
                      key={label}
                      className="rounded-lg bg-muted/40 px-3 py-2 ring-1 ring-foreground/5"
                    >
                      <dt className="text-[11px] tracking-[0.12em] text-muted-foreground uppercase">
                        {label}
                      </dt>
                      <dd className="mt-1 truncate font-mono text-sm">
                        {value}
                      </dd>
                    </div>
                  ))}
                </dl>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="border-b">
              <CardTitle>{t("serviceControl")}</CardTitle>
              <CardDescription>{t("serviceControlHint")}</CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  onClick={() => void runServiceAction("start")}
                  disabled={serviceBusy !== null}
                >
                  <PlayIcon data-icon="inline-start" />
                  {t("start")}
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() => void runServiceAction("restart")}
                  disabled={serviceBusy !== null}
                >
                  <RotateCcwIcon data-icon="inline-start" />
                  {t("restart")}
                </Button>
                <Button
                  type="button"
                  variant="destructive"
                  onClick={() => void runServiceAction("stop")}
                  disabled={serviceBusy !== null}
                >
                  <SquareIcon data-icon="inline-start" />
                  {t("stop")}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => void runServiceAction("enable")}
                  disabled={serviceBusy !== null}
                >
                  <PowerIcon data-icon="inline-start" />
                  {t("enableBoot")}
                </Button>
              </div>
              {serviceOutput ? (
                <Alert variant={serviceFailed ? "destructive" : "default"}>
                  <AlertTitle>
                    {serviceBusy ? "Working" : "Last service action"}
                  </AlertTitle>
                  <AlertDescription className="font-mono text-xs">
                    {serviceOutput}
                  </AlertDescription>
                </Alert>
              ) : null}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  )
}
