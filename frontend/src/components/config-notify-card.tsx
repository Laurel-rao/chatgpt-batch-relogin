import { useEffect, useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { api, ApiError } from "@/lib/api"
import { useI18n } from "@/lib/i18n"

type NotifyEvents = {
  login_success: boolean
  login_failed: boolean
  account_banned: boolean
  probe_dead: boolean
  auto_relogin: boolean
}

type NotifyConfig = {
  enabled?: boolean
  webhook?: {
    enabled?: boolean
    url?: string
    has_secret?: boolean
  }
  wecom?: {
    enabled?: boolean
    has_webhook_url?: boolean
  }
  email?: {
    enabled?: boolean
    smtp_host?: string
    smtp_port?: number
    use_tls?: boolean
    use_ssl?: boolean
    username?: string
    has_password?: boolean
    from_addr?: string
    to_addrs?: string
  }
  events?: Partial<NotifyEvents>
  config_path?: string
}

type NotifyForm = {
  enabled: boolean
  webhook_enabled: boolean
  webhook_url: string
  webhook_secret: string
  clear_webhook_secret: boolean
  wecom_enabled: boolean
  wecom_webhook_url: string
  clear_wecom_webhook_url: boolean
  email_enabled: boolean
  smtp_host: string
  smtp_port: number
  use_tls: boolean
  use_ssl: boolean
  smtp_username: string
  smtp_password: string
  clear_smtp_password: boolean
  from_addr: string
  to_addrs: string
  events: NotifyEvents
}

type TestChannel = "webhook" | "wecom" | "email" | "all"

type TestResult = {
  ok?: boolean
  error?: string
  results?: Record<string, { ok?: boolean; error?: string }>
}

const DEFAULT_EVENTS: NotifyEvents = {
  login_success: false,
  login_failed: true,
  account_banned: true,
  probe_dead: true,
  auto_relogin: true,
}

const EMPTY_FORM: NotifyForm = {
  enabled: false,
  webhook_enabled: false,
  webhook_url: "",
  webhook_secret: "",
  clear_webhook_secret: false,
  wecom_enabled: false,
  wecom_webhook_url: "",
  clear_wecom_webhook_url: false,
  email_enabled: false,
  smtp_host: "",
  smtp_port: 587,
  use_tls: true,
  use_ssl: false,
  smtp_username: "",
  smtp_password: "",
  clear_smtp_password: false,
  from_addr: "",
  to_addrs: "",
  events: { ...DEFAULT_EVENTS },
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

function displayNotifyError(
  error: string,
  t: (key: "notifyWecomInvalidUrl" | "notifyTestFailed") => string,
): string {
  const text = (error || "").trim()
  if (
    text.includes("93000") ||
    text.includes("removed from the group") ||
    text.includes("invalid or the robot")
  ) {
    return t("notifyWecomInvalidUrl")
  }
  return text || t("notifyTestFailed")
}

function formFromConfig(cfg: NotifyConfig): NotifyForm {
  return {
    ...EMPTY_FORM,
    enabled: !!cfg.enabled,
    webhook_enabled: !!cfg.webhook?.enabled,
    webhook_url: cfg.webhook?.url || "",
    wecom_enabled: !!cfg.wecom?.enabled,
    email_enabled: !!cfg.email?.enabled,
    smtp_host: cfg.email?.smtp_host || "",
    smtp_port: Number(cfg.email?.smtp_port) || 587,
    use_tls: cfg.email?.use_tls !== false,
    use_ssl: !!cfg.email?.use_ssl,
    smtp_username: cfg.email?.username || "",
    from_addr: cfg.email?.from_addr || "",
    to_addrs: cfg.email?.to_addrs || "",
    events: {
      login_success: !!cfg.events?.login_success,
      login_failed: cfg.events?.login_failed !== false,
      account_banned: cfg.events?.account_banned !== false,
      probe_dead: cfg.events?.probe_dead !== false,
      auto_relogin: cfg.events?.auto_relogin !== false,
    },
  }
}

export function ConfigNotifyCard() {
  const { t } = useI18n()
  const [form, setForm] = useState<NotifyForm>(EMPTY_FORM)
  const [hasWebhookSecret, setHasWebhookSecret] = useState(false)
  const [hasWecomUrl, setHasWecomUrl] = useState(false)
  const [hasSmtpPassword, setHasSmtpPassword] = useState(false)
  const [configPath, setConfigPath] = useState("data/notify_config.json")
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState<TestChannel | "">("")

  function applyConfig(cfg: NotifyConfig) {
    setForm(formFromConfig(cfg))
    setHasWebhookSecret(!!cfg.webhook?.has_secret)
    setHasWecomUrl(!!cfg.wecom?.has_webhook_url)
    setHasSmtpPassword(!!cfg.email?.has_password)
    setConfigPath(cfg.config_path || "data/notify_config.json")
  }

  async function loadForm(options?: { silent?: boolean }) {
    if (!options?.silent) setLoading(true)
    try {
      const cfg = await api<NotifyConfig>("GET", "/api/admin/notify/config")
      applyConfig(cfg)
    } catch (err) {
      toast.error(`${t("notifyLoadFailed")}: ${errorMessage(err)}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const cfg = await api<NotifyConfig>("GET", "/api/admin/notify/config")
        if (!cancelled) applyConfig(cfg)
      } catch (err) {
        if (!cancelled) {
          toast.error(`${t("notifyLoadFailed")}: ${errorMessage(err)}`)
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [t])

  function draftPayload(): Record<string, unknown> {
    const payload: Record<string, unknown> = {
      enabled: form.enabled,
      webhook: {
        enabled: form.webhook_enabled,
        url: form.webhook_url.trim(),
        clear_secret: form.clear_webhook_secret,
      },
      wecom: {
        enabled: form.wecom_enabled,
        clear_webhook_url: form.clear_wecom_webhook_url,
      },
      email: {
        enabled: form.email_enabled,
        smtp_host: form.smtp_host.trim(),
        smtp_port: form.smtp_port,
        use_tls: form.use_tls,
        use_ssl: form.use_ssl,
        username: form.smtp_username.trim(),
        from_addr: form.from_addr.trim(),
        to_addrs: form.to_addrs.trim(),
        clear_password: form.clear_smtp_password,
      },
      events: form.events,
    }
    const webhook = payload.webhook as Record<string, unknown>
    const wecom = payload.wecom as Record<string, unknown>
    const email = payload.email as Record<string, unknown>
    if (form.webhook_secret.trim()) webhook.secret = form.webhook_secret
    if (form.wecom_webhook_url.trim()) wecom.webhook_url = form.wecom_webhook_url.trim()
    if (form.smtp_password) email.password = form.smtp_password
    return payload
  }

  async function save() {
    setSaving(true)
    try {
      await api("PUT", "/api/admin/notify/config", draftPayload())
      toast.success(t("notifySaved"))
      await loadForm({ silent: true })
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setSaving(false)
    }
  }

  async function sendTest(channel: TestChannel) {
    setTesting(channel)
    try {
      const result = await api<TestResult>("POST", "/api/admin/notify/test", {
        channel,
        ...draftPayload(),
      })
      const failures = Object.entries(result.results || {})
        .filter(([, item]) => !item?.ok)
        .map(([name, item]) => `${name}: ${displayNotifyError(item?.error || "", t)}`)
      if (result.ok) {
        toast.success(t("notifyTestOk"))
      } else {
        toast.error(
          failures.join("; ") ||
            displayNotifyError(result.error || "", t),
        )
      }
    } catch (err) {
      toast.error(`${t("notifyTestFailed")}: ${errorMessage(err)}`)
    } finally {
      setTesting("")
    }
  }

  const secretPlaceholder = hasWebhookSecret ? t("savedKeep") : t("notSet")
  const wecomPlaceholder = hasWecomUrl ? t("savedKeep") : t("notSet")
  const passwordPlaceholder = hasSmtpPassword ? t("savedKeep") : t("notSet")
  const busy = loading || saving || !!testing

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle>{t("notifyTitle")}</CardTitle>
        <CardDescription>{t("notifyHint")}</CardDescription>
        <CardAction>
          <Button size="sm" onClick={() => void save()} disabled={busy}>
            {saving ? t("saving") : t("notifySave")}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="grid gap-6">
        <label className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
          <span>
            <span className="block">{t("notifyEnable")}</span>
            <span className="text-xs text-muted-foreground">{t("notifyEnableHint")}</span>
          </span>
          <Switch
            checked={form.enabled}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, enabled: checked }))
            }
            disabled={loading}
          />
        </label>

        <section className="grid gap-3 rounded-lg border p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h3 className="font-medium">{t("notifyWebhook")}</h3>
              <p className="text-xs text-muted-foreground">{t("notifyWebhookHint")}</p>
            </div>
            <Switch
              checked={form.webhook_enabled}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, webhook_enabled: checked }))
              }
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-webhook-url">{t("notifyWebhookUrl")}</Label>
            <Input
              id="notify-webhook-url"
              value={form.webhook_url}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, webhook_url: e.target.value }))
              }
              placeholder="https://hooks.example.com/notify"
              autoComplete="off"
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-webhook-secret">{t("notifyWebhookSecret")}</Label>
            <Input
              id="notify-webhook-secret"
              type="password"
              value={form.webhook_secret}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, webhook_secret: e.target.value }))
              }
              placeholder={secretPlaceholder}
              autoComplete="new-password"
              disabled={loading}
            />
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{t("keepBlank")}</span>
              <label className="inline-flex items-center gap-1.5">
                <Checkbox
                  checked={form.clear_webhook_secret}
                  onCheckedChange={(checked) =>
                    setForm((prev) => ({
                      ...prev,
                      clear_webhook_secret: checked === true,
                    }))
                  }
                  disabled={loading}
                />
                {t("notifyClearSecret")}
              </label>
            </div>
          </div>
          <div>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void sendTest("webhook")}
              disabled={busy}
            >
              {testing === "webhook" ? t("notifyTesting") : t("notifyTestWebhook")}
            </Button>
          </div>
        </section>

        <section className="grid gap-3 rounded-lg border p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h3 className="font-medium">{t("notifyWecom")}</h3>
              <p className="text-xs text-muted-foreground">{t("notifyWecomHint")}</p>
            </div>
            <Switch
              checked={form.wecom_enabled}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, wecom_enabled: checked }))
              }
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-wecom-url">{t("notifyWecomUrl")}</Label>
            <Input
              id="notify-wecom-url"
              type="password"
              value={form.wecom_webhook_url}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, wecom_webhook_url: e.target.value }))
              }
              placeholder={wecomPlaceholder}
              autoComplete="new-password"
              disabled={loading}
            />
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{t("keepBlank")}</span>
              <label className="inline-flex items-center gap-1.5">
                <Checkbox
                  checked={form.clear_wecom_webhook_url}
                  onCheckedChange={(checked) =>
                    setForm((prev) => ({
                      ...prev,
                      clear_wecom_webhook_url: checked === true,
                    }))
                  }
                  disabled={loading}
                />
                {t("notifyClearWecomUrl")}
              </label>
            </div>
          </div>
          <div>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void sendTest("wecom")}
              disabled={busy}
            >
              {testing === "wecom" ? t("notifyTesting") : t("notifyTestWecom")}
            </Button>
          </div>
        </section>

        <section className="grid gap-3 rounded-lg border p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h3 className="font-medium">{t("notifyEmail")}</h3>
              <p className="text-xs text-muted-foreground">{t("notifyEmailHint")}</p>
            </div>
            <Switch
              checked={form.email_enabled}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, email_enabled: checked }))
              }
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-smtp-host">{t("notifySmtpHost")}</Label>
            <Input
              id="notify-smtp-host"
              value={form.smtp_host}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, smtp_host: e.target.value }))
              }
              placeholder="smtp.example.com"
              autoComplete="off"
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-smtp-port">{t("notifySmtpPort")}</Label>
            <Input
              id="notify-smtp-port"
              type="number"
              min={1}
              max={65535}
              value={form.smtp_port}
              onChange={(e) =>
                setForm((prev) => ({
                  ...prev,
                  smtp_port: Math.max(1, Math.min(65535, Number(e.target.value) || 587)),
                }))
              }
              disabled={loading}
            />
          </div>
          <label className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
            <span>{t("notifySmtpTls")}</span>
            <Switch
              checked={form.use_tls}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, use_tls: checked }))
              }
              disabled={loading}
            />
          </label>
          <label className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
            <span>{t("notifySmtpSsl")}</span>
            <Switch
              checked={form.use_ssl}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, use_ssl: checked }))
              }
              disabled={loading}
            />
          </label>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-smtp-user">{t("notifySmtpUser")}</Label>
            <Input
              id="notify-smtp-user"
              value={form.smtp_username}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, smtp_username: e.target.value }))
              }
              autoComplete="off"
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-smtp-password">{t("notifySmtpPassword")}</Label>
            <Input
              id="notify-smtp-password"
              type="password"
              value={form.smtp_password}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, smtp_password: e.target.value }))
              }
              placeholder={passwordPlaceholder}
              autoComplete="new-password"
              disabled={loading}
            />
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{t("keepBlank")}</span>
              <label className="inline-flex items-center gap-1.5">
                <Checkbox
                  checked={form.clear_smtp_password}
                  onCheckedChange={(checked) =>
                    setForm((prev) => ({
                      ...prev,
                      clear_smtp_password: checked === true,
                    }))
                  }
                  disabled={loading}
                />
                {t("notifyClearSmtpPassword")}
              </label>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-mail-from">{t("notifyMailFrom")}</Label>
            <Input
              id="notify-mail-from"
              type="email"
              value={form.from_addr}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, from_addr: e.target.value }))
              }
              placeholder="noreply@example.com"
              autoComplete="off"
              disabled={loading}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="notify-mail-to">{t("notifyMailTo")}</Label>
            <Input
              id="notify-mail-to"
              value={form.to_addrs}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, to_addrs: e.target.value }))
              }
              placeholder="ops@example.com, alerts@example.com"
              autoComplete="off"
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">{t("notifyMailToHint")}</p>
          </div>
          <div>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void sendTest("email")}
              disabled={busy}
            >
              {testing === "email" ? t("notifyTesting") : t("notifyTestEmail")}
            </Button>
          </div>
        </section>

        <section className="grid gap-3 rounded-lg border p-4">
          <div>
            <h3 className="font-medium">{t("notifyEvents")}</h3>
            <p className="text-xs text-muted-foreground">{t("notifyEventsHint")}</p>
          </div>
          {(
            [
              ["login_success", "notifyLoginSuccess"],
              ["login_failed", "notifyLoginFailed"],
              ["account_banned", "notifyAccountBanned"],
              ["probe_dead", "notifyProbeDead"],
              ["auto_relogin", "notifyAutoRelogin"],
            ] as const
          ).map(([key, label]) => (
            <label
              key={key}
              className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2"
            >
              <span>{t(label)}</span>
              <Checkbox
                checked={form.events[key]}
                onCheckedChange={(checked) =>
                  setForm((prev) => ({
                    ...prev,
                    events: { ...prev.events, [key]: checked === true },
                  }))
                }
                disabled={loading}
              />
            </label>
          ))}
        </section>

        <div className="flex flex-wrap gap-2">
          <Button onClick={() => void save()} disabled={busy}>
            {saving ? t("saving") : t("notifySave")}
          </Button>
          <Button
            variant="outline"
            onClick={() => void sendTest("all")}
            disabled={busy}
          >
            {testing === "all" ? t("notifyTesting") : t("notifyTestAll")}
          </Button>
        </div>
      </CardContent>
      <CardFooter>
        <p className="text-xs text-muted-foreground">
          {t("savedTo")} <code>{configPath}</code> {t("savedFallback")}
        </p>
      </CardFooter>
    </Card>
  )
}
