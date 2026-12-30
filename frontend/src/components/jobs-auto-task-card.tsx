import { useCallback, useEffect, useMemo, useState } from "react"
import { toast } from "sonner"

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
import { Switch } from "@/components/ui/switch"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { api, ApiError } from "@/lib/api"
import { displayEmail } from "@/lib/credentials"
import { useI18n } from "@/lib/i18n"

type AutoProbeConfig = {
  auto_probe_enabled?: boolean
  auto_probe_min_seconds?: number
  auto_probe_max_seconds?: number
  auto_relogin_max_retries?: number
}

type AutoTaskAccount = {
  id: string
  email: string
  login_status: string
  login_banned?: boolean
  auto_relogin_attempts?: number
  auto_relogin_blocked?: string
  next_probe_at_ts?: number | null
  probe?: {
    status?: string
    checked_at_ts?: number | null
  }
}

type AutoProbeStatus = {
  enabled?: boolean
  running?: boolean
  last_tick_at?: number | null
  last_error?: string
  due_count?: number
  next_probe_at_ts?: number | null
}

const POLL_MS = 4000

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

function formatWhen(ts?: number | null): string {
  if (!ts) return "—"
  return new Date(ts * 1000).toLocaleString()
}

function copy(locale: "zh" | "en") {
  if (locale === "en") {
    return {
      title: "Auto probe & re-login",
      hint: "Background liveness scan. Dead tokens queue an automatic login unless the account is banned, needs an email code, or retries are exhausted.",
      running: "Running",
      paused: "Paused",
      interval: "Random interval",
      nextScan: "Next scan",
      lastTick: "Last loop",
      retries: "Retry limit",
      pause: "Pause",
      resume: "Resume",
      scanNow: "Scan now",
      refresh: "Refresh",
      email: "Account",
      liveness: "Liveness",
      nextProbe: "Next probe",
      autoLogin: "Auto login",
      empty: "No saved accounts to scan.",
      banned: "Banned — stopped",
      retriesHit: "Retry limit reached",
      emailCode: "Email code required — stopped",
      noPassword: "No password",
      waiting: "Watching",
      scanQueued: "Auto scan started",
      scanUnavailable: "Scan endpoint is not ready yet. Pause/resume still works.",
      pausedToast: "Auto probe paused",
      resumedToast: "Auto probe resumed",
    }
  }
  return {
    title: "自动探活与自动登录",
    hint: "后台按随机间隔扫描存活。令牌失效后自动重新登录；封号、需要邮箱验证码或重试过多时停止。",
    running: "运行中",
    paused: "已暂停",
    interval: "随机间隔",
    nextScan: "下次扫描",
    lastTick: "最近一轮",
    retries: "重登上限",
    pause: "暂停",
    resume: "继续",
    scanNow: "立即扫描",
    refresh: "刷新",
    email: "账号",
    liveness: "存活",
    nextProbe: "下次探测",
    autoLogin: "自动登录",
    empty: "还没有可扫描的账号。",
    banned: "已封号，已停止",
    retriesHit: "重登已达上限",
    emailCode: "需要邮箱验证码，已停止",
    noPassword: "无密码",
    waiting: "监视中",
    scanQueued: "已开始自动扫描",
    scanUnavailable: "立即扫描接口尚未就绪，暂停/继续仍可用。",
    pausedToast: "已暂停自动探活",
    resumedToast: "已继续自动探活",
  }
}

function autoLoginLabel(
  account: AutoTaskAccount,
  text: ReturnType<typeof copy>,
): string {
  if (account.auto_relogin_blocked === "banned" || account.login_banned) {
    return text.banned
  }
  if (account.auto_relogin_blocked === "retries") {
    return text.retriesHit
  }
  if (account.auto_relogin_blocked === "email_code") {
    return text.emailCode
  }
  if (account.auto_relogin_blocked === "no_password") {
    return text.noPassword
  }
  if ((account.auto_relogin_attempts || 0) > 0) {
    return `${account.auto_relogin_attempts}`
  }
  return text.waiting
}

export function JobsAutoTaskCard() {
  const { locale } = useI18n()
  const text = copy(locale)
  const [config, setConfig] = useState<AutoProbeConfig>({})
  const [status, setStatus] = useState<AutoProbeStatus>({})
  const [accounts, setAccounts] = useState<AutoTaskAccount[]>([])
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    const [cfg, listing] = await Promise.all([
      api<AutoProbeConfig>("GET", "/api/admin/sub2api/config"),
      api<{ accounts?: AutoTaskAccount[] }>("GET", "/api/admin/saved-accounts"),
    ])
    setConfig(cfg)
    setAccounts(Array.isArray(listing.accounts) ? listing.accounts : [])
    try {
      const next = await api<AutoProbeStatus>("GET", "/api/admin/auto-probe")
      setStatus(next)
    } catch {
      setStatus({
        enabled: cfg.auto_probe_enabled !== false,
        running: cfg.auto_probe_enabled !== false,
      })
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    async function tick() {
      try {
        await load()
      } catch (err) {
        if (!cancelled) toast.error(`Error: ${errorMessage(err)}`)
      }
    }
    void tick()
    const timer = window.setInterval(() => {
      void tick()
    }, POLL_MS)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [load])

  const enabled = status.enabled ?? config.auto_probe_enabled !== false
  const nextProbe = useMemo(() => {
    const stamps = accounts
      .map((item) => item.next_probe_at_ts)
      .filter((value): value is number => typeof value === "number")
    if (status.next_probe_at_ts) return status.next_probe_at_ts
    return stamps.length ? Math.min(...stamps) : null
  }, [accounts, status.next_probe_at_ts])

  const rows = useMemo(() => {
    return [...accounts].sort((a, b) => {
      return (a.next_probe_at_ts || 0) - (b.next_probe_at_ts || 0)
    })
  }, [accounts])

  async function setEnabled(next: boolean) {
    setBusy(true)
    try {
      const cfg = await api<AutoProbeConfig>("PATCH", "/api/admin/sub2api/config", {
        auto_probe_enabled: next,
      })
      setConfig(cfg)
      toast.success(next ? text.resumedToast : text.pausedToast)
      await load()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setBusy(false)
    }
  }

  async function scanNow() {
    setBusy(true)
    try {
      await api("POST", "/api/admin/auto-probe/run", {})
      toast.success(text.scanQueued)
      await load()
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        toast.error(text.scanUnavailable)
      } else {
        toast.error(`Error: ${errorMessage(err)}`)
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle>{text.title}</CardTitle>
        <CardDescription>{text.hint}</CardDescription>
        <CardAction className="flex flex-wrap items-center gap-2">
          <Badge variant={enabled ? "secondary" : "outline"}>
            {enabled ? text.running : text.paused}
          </Badge>
          <Switch
            checked={enabled}
            disabled={busy}
            onCheckedChange={(checked) => void setEnabled(checked)}
          />
        </CardAction>
      </CardHeader>
      <CardContent className="grid gap-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <div className="text-xs text-muted-foreground">{text.interval}</div>
            <div className="text-sm">
              {config.auto_probe_min_seconds || 180}–
              {config.auto_probe_max_seconds || 600}s
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{text.nextScan}</div>
            <div className="text-sm">{formatWhen(nextProbe)}</div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{text.lastTick}</div>
            <div className="text-sm">{formatWhen(status.last_tick_at)}</div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{text.retries}</div>
            <div className="text-sm">{config.auto_relogin_max_retries ?? 3}</div>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={busy || !enabled} onClick={() => void scanNow()}>
            {text.scanNow}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void load()}
          >
            {text.refresh}
          </Button>
        </div>
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">{text.empty}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{text.email}</TableHead>
                <TableHead>{text.liveness}</TableHead>
                <TableHead>{text.nextProbe}</TableHead>
                <TableHead>{text.autoLogin}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((account) => (
                <TableRow key={account.id}>
                  <TableCell>{displayEmail(account.email) || "—"}</TableCell>
                  <TableCell>
                    <Badge variant="outline">
                      {account.probe?.status || "unknown"}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    {formatWhen(account.next_probe_at_ts)}
                  </TableCell>
                  <TableCell className="text-xs">
                    {autoLoginLabel(account, text)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  )
}
