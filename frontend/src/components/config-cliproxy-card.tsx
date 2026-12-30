import { useEffect, useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { api, ApiError } from "@/lib/api"
import { useI18n } from "@/lib/i18n"

type CliproxyConfig = {
  host?: string
  port?: number | string
  "auth-dir"?: string
  "api-keys"?: string[]
  "request-retry"?: number | string
  "codex-instructions-enabled"?: boolean
  debug?: boolean
  "usage-statistics-enabled"?: boolean
  "logging-to-file"?: boolean
  streaming?: {
    "keepalive-seconds"?: number | string
    "bootstrap-retries"?: number | string
  }
  routing?: {
    strategy?: string
    "session-affinity"?: boolean
  }
  "remote-management"?: {
    "allow-remote"?: boolean
    "secret-key"?: string
  }
}

type CliproxyForm = {
  host: string
  port: string
  authDir: string
  apiKeys: string
  requestRetry: string
  keepalive: string
  bootstrap: string
  routingStrategy: string
  secretKey: string
  codexInstructions: boolean
  debug: boolean
  usageStats: boolean
  logToFile: boolean
  sessionAffinity: boolean
  allowRemote: boolean
}

const EMPTY_FORM: CliproxyForm = {
  host: "",
  port: "",
  authDir: "",
  apiKeys: "",
  requestRetry: "",
  keepalive: "",
  bootstrap: "",
  routingStrategy: "round-robin",
  secretKey: "",
  codexInstructions: false,
  debug: false,
  usageStats: false,
  logToFile: false,
  sessionAffinity: false,
  allowRemote: false,
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

function asString(value: unknown): string {
  if (value === undefined || value === null) return ""
  return String(value)
}

function parseOptionalInt(value: string): number | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  const parsed = Number.parseInt(trimmed, 10)
  return Number.isFinite(parsed) ? parsed : null
}

function formFromConfig(cfg: CliproxyConfig): CliproxyForm {
  return {
    host: asString(cfg.host),
    port: asString(cfg.port),
    authDir: asString(cfg["auth-dir"]),
    apiKeys: (cfg["api-keys"] || []).join("\n"),
    requestRetry: asString(cfg["request-retry"]),
    keepalive: asString(cfg.streaming?.["keepalive-seconds"]),
    bootstrap: asString(cfg.streaming?.["bootstrap-retries"]),
    routingStrategy: cfg.routing?.strategy || "round-robin",
    secretKey: asString(cfg["remote-management"]?.["secret-key"]),
    codexInstructions: !!cfg["codex-instructions-enabled"],
    debug: !!cfg.debug,
    usageStats: !!cfg["usage-statistics-enabled"],
    logToFile: !!cfg["logging-to-file"],
    sessionAffinity: !!cfg.routing?.["session-affinity"],
    allowRemote: !!cfg["remote-management"]?.["allow-remote"],
  }
}

function ToggleRow({
  label,
  description,
  checked,
  onCheckedChange,
  disabled,
}: {
  label: string
  description: string
  checked: boolean
  onCheckedChange: (checked: boolean) => void
  disabled?: boolean
}) {
  return (
    <div className="flex items-start justify-between gap-3 rounded-lg border px-3 py-2">
      <div className="grid gap-0.5">
        <span className="text-sm font-medium">{label}</span>
        <span className="text-xs text-muted-foreground">{description}</span>
      </div>
      <Switch
        checked={checked}
        onCheckedChange={onCheckedChange}
        disabled={disabled}
      />
    </div>
  )
}

export function ConfigCliproxyCard({
  reloadToken = 0,
  onSaved,
}: {
  reloadToken?: number
  onSaved?: () => void
}) {
  const { t } = useI18n()
  const [form, setForm] = useState<CliproxyForm>(EMPTY_FORM)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)

  async function loadConfig() {
    setLoading(true)
    try {
      const cfg = await api<CliproxyConfig>("GET", "/api/admin/config")
      setForm(formFromConfig(cfg || {}))
    } catch (err) {
      toast.error(`Error loading config: ${errorMessage(err)}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const cfg = await api<CliproxyConfig>("GET", "/api/admin/config")
        if (!cancelled) setForm(formFromConfig(cfg || {}))
      } catch (err) {
        if (!cancelled) {
          toast.error(`Error loading config: ${errorMessage(err)}`)
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [reloadToken])

  async function patchConfig() {
    const apiKeys = form.apiKeys
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean)

    await api("PATCH", "/api/admin/config", {
      host: form.host,
      port: parseOptionalInt(form.port),
      auth_dir: form.authDir || null,
      api_keys: apiKeys.length ? apiKeys : null,
      request_retry: parseOptionalInt(form.requestRetry),
      streaming_keepalive_seconds: parseOptionalInt(form.keepalive),
      streaming_bootstrap_retries: parseOptionalInt(form.bootstrap),
      codex_instructions_enabled: form.codexInstructions,
      debug: form.debug,
      usage_statistics_enabled: form.usageStats,
      logging_to_file: form.logToFile,
      routing_strategy: form.routingStrategy || null,
      routing_session_affinity: form.sessionAffinity,
      remote_management_allow_remote: form.allowRemote,
      remote_management_secret_key: form.secretKey || null,
    })
  }

  async function saveConfig() {
    setSaving(true)
    try {
      await patchConfig()
      toast.success("Config saved successfully")
      onSaved?.()
    } catch (err) {
      toast.error(`Error saving config: ${errorMessage(err)}`)
    } finally {
      setSaving(false)
    }
  }

  async function saveAndRestart() {
    setSaving(true)
    try {
      await patchConfig()
      toast.success("Config saved successfully")
      const result = await api<{
        status?: string
        stderr?: string
        error?: string
      }>("POST", "/api/admin/cliproxy/restart")
      if (result.status && result.status !== "error") {
        toast.success(`Service restart: ${result.status}`)
      } else {
        toast.error(
          `Service restart failed: ${result.stderr || result.error || ""}`,
        )
      }
      onSaved?.()
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="grid min-w-0 gap-4">
      <Card>
        <CardHeader className="border-b">
          <CardTitle>{t("coreSettings")}</CardTitle>
          <CardDescription>{t("coreSettingsHint")}</CardDescription>
        </CardHeader>
        <CardContent className="grid min-w-0 gap-4">
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="cfg-host">{t("host")}</Label>
              <Input
                id="cfg-host"
                value={form.host}
                onChange={(e) => setForm((prev) => ({ ...prev, host: e.target.value }))}
                placeholder="127.0.0.1"
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("hostHint")}
              </p>
            </div>
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="cfg-port">{t("port")}</Label>
              <Input
                id="cfg-port"
                type="number"
                value={form.port}
                onChange={(e) => setForm((prev) => ({ ...prev, port: e.target.value }))}
                placeholder="8317"
                disabled={loading}
              />
            </div>
          </div>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="cfg-auth-dir">{t("authDirectory")}</Label>
            <Input
              id="cfg-auth-dir"
              value={form.authDir}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, authDir: e.target.value }))
              }
              placeholder="~/.cli-proxy-api"
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("authDirectoryHint")}
            </p>
          </div>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="cfg-api-keys">{t("apiKeysLines")}</Label>
            <Textarea
              id="cfg-api-keys"
              rows={3}
              value={form.apiKeys}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, apiKeys: e.target.value }))
              }
              placeholder={"my-secure-api-key-1\nmy-secure-api-key-2"}
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("apiKeysHint")}
            </p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b">
          <CardTitle>{t("behavior")}</CardTitle>
          <CardDescription>{t("behaviorHint")}</CardDescription>
        </CardHeader>
        <CardContent className="grid min-w-0 gap-4">
          <div className="grid gap-4 md:grid-cols-3">
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="cfg-retry">{t("retryCount")}</Label>
              <Input
                id="cfg-retry"
                type="number"
                min={0}
                max={10}
                value={form.requestRetry}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, requestRetry: e.target.value }))
                }
                placeholder="3"
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("retryHint")}
              </p>
            </div>
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="cfg-keepalive">{t("keepalive")}</Label>
              <Input
                id="cfg-keepalive"
                type="number"
                min={0}
                value={form.keepalive}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, keepalive: e.target.value }))
                }
                placeholder="15"
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("keepaliveHint")}
              </p>
            </div>
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="cfg-bootstrap">{t("bootstrapRetries")}</Label>
              <Input
                id="cfg-bootstrap"
                type="number"
                min={0}
                value={form.bootstrap}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, bootstrap: e.target.value }))
                }
                placeholder="1"
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("bootstrapHint")}
              </p>
            </div>
          </div>
          <ToggleRow
            label={t("codexInstructions")}
            description={t("codexInstructionsHint")}
            checked={form.codexInstructions}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, codexInstructions: checked }))
            }
            disabled={loading}
          />
          <ToggleRow
            label={t("debugLogging")}
            description={t("debugLoggingHint")}
            checked={form.debug}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, debug: checked }))
            }
            disabled={loading}
          />
          <ToggleRow
            label={t("usageStats")}
            description={t("usageStatsHint")}
            checked={form.usageStats}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, usageStats: checked }))
            }
            disabled={loading}
          />
          <ToggleRow
            label={t("logToFile")}
            description={t("logToFileHint")}
            checked={form.logToFile}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, logToFile: checked }))
            }
            disabled={loading}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b">
          <CardTitle>{t("routing")}</CardTitle>
          <CardDescription>{t("routingHint")}</CardDescription>
        </CardHeader>
        <CardContent className="grid min-w-0 gap-4">
          <div className="grid min-w-0 gap-1.5 md:max-w-sm">
            <Label>{t("routingStrategy")}</Label>
            <Select
              value={form.routingStrategy}
              onValueChange={(value) =>
                setForm((prev) => ({ ...prev, routingStrategy: value }))
              }
              disabled={loading}
            >
              <SelectTrigger className="w-full">
                <SelectValue placeholder={t("roundRobin")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="round-robin">{t("roundRobin")}</SelectItem>
                <SelectItem value="fill-first">{t("fillFirst")}</SelectItem>
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              {t("routingStrategyHint")}
            </p>
          </div>
          <ToggleRow
            label={t("sessionAffinity")}
            description={t("sessionAffinityHint")}
            checked={form.sessionAffinity}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, sessionAffinity: checked }))
            }
            disabled={loading}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b">
          <CardTitle>{t("remoteManagement")}</CardTitle>
          <CardDescription>{t("remoteManagementHint")}</CardDescription>
        </CardHeader>
        <CardContent className="grid min-w-0 gap-4">
          <ToggleRow
            label={t("allowRemote")}
            description={t("allowRemoteHint")}
            checked={form.allowRemote}
            onCheckedChange={(checked) =>
              setForm((prev) => ({ ...prev, allowRemote: checked }))
            }
            disabled={loading}
          />
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="cfg-secret-key">{t("secretKey")}</Label>
            <Input
              id="cfg-secret-key"
              type="password"
              value={form.secretKey}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, secretKey: e.target.value }))
              }
              placeholder={t("secretKeyPlaceholder")}
              autoComplete="new-password"
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("secretKeyHint")}
            </p>
          </div>
        </CardContent>
      </Card>

      <div className="flex flex-wrap gap-2">
        <Button onClick={() => void saveConfig()} disabled={saving || loading}>
          {saving ? t("saving") : t("saveConfig")}
        </Button>
        <Button
          variant="outline"
          onClick={() => void loadConfig()}
          disabled={saving || loading}
        >
          {t("reloadDisk")}
        </Button>
        <Button
          variant="secondary"
          onClick={() => void saveAndRestart()}
          disabled={saving || loading}
        >
          {t("saveRestart")}
        </Button>
      </div>
    </div>
  )
}
