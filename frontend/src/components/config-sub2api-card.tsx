import { useEffect, useState, type ReactNode } from "react"
import { toast } from "sonner"

import { filterSelectableGroups } from "@/components/group-select"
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
import { Separator } from "@/components/ui/separator"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { api, ApiError } from "@/lib/api"
import { useI18n } from "@/lib/i18n"
import type {
  Sub2APIGroup,
  Sub2APIGroupsResponse,
  Sub2APIProbeResponse,
} from "@/lib/types"

type Sub2APIConfig = {
  base?: string
  group_name?: string
  redirect_uri?: string
  select_business?: boolean
  profile_dir?: string
  headless?: boolean
  max_concurrent?: number
  account_concurrency?: number
  account_priority?: number
  account_write_mode?: string
  auto_probe_enabled?: boolean
  auto_probe_min_seconds?: number
  auto_probe_max_seconds?: number
  auto_relogin_max_retries?: number
  admin_email?: string
  has_admin_token?: boolean
  has_admin_password?: boolean
  config_path?: string
}

type Sub2APIForm = {
  base: string
  group_name: string
  redirect_uri: string
  profile_dir: string
  admin_email: string
  admin_token: string
  admin_password: string
  select_business: boolean
  headless: boolean
  max_concurrent: number
  account_concurrency: number
  account_priority: number
  account_write_mode: "create" | "update" | "replace"
  auto_probe_enabled: boolean
  auto_probe_min_seconds: number
  auto_probe_max_seconds: number
  auto_relogin_max_retries: number
  clear_admin_token: boolean
  clear_admin_password: boolean
}

const EMPTY_FORM: Sub2APIForm = {
  base: "",
  group_name: "",
  redirect_uri: "",
  profile_dir: "",
  admin_email: "",
  admin_token: "",
  admin_password: "",
  select_business: false,
  headless: false,
  max_concurrent: 3,
  account_concurrency: 10,
  account_priority: 1,
  account_write_mode: "update",
  auto_probe_enabled: true,
  auto_probe_min_seconds: 180,
  auto_probe_max_seconds: 600,
  auto_relogin_max_retries: 3,
  clear_admin_token: false,
  clear_admin_password: false,
}

function asWriteMode(value: unknown): "create" | "update" | "replace" {
  return value === "create" || value === "replace" ? value : "update"
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

function ConfigSection({
  title,
  children,
}: {
  title: string
  children: ReactNode
}) {
  return (
    <section className="grid min-w-0 gap-4">
      <h3 className="text-sm font-medium">{title}</h3>
      {children}
    </section>
  )
}

export function ConfigSub2APICard() {
  const { t } = useI18n()
  const [form, setForm] = useState<Sub2APIForm>(EMPTY_FORM)
  const [hasAdminToken, setHasAdminToken] = useState(false)
  const [hasAdminPassword, setHasAdminPassword] = useState(false)
  const [configPath, setConfigPath] = useState("data/sub2api_config.json")
  const [groups, setGroups] = useState<Sub2APIGroup[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [probing, setProbing] = useState(false)
  const [probe, setProbe] = useState<Sub2APIProbeResponse | null>(null)

  async function loadForm(options?: { silent?: boolean }) {
    if (!options?.silent) setLoading(true)
    try {
      const cfg = await api<Sub2APIConfig>("GET", "/api/admin/sub2api/config")
      setForm({
        ...EMPTY_FORM,
        base: cfg.base || "",
        group_name: cfg.group_name || "",
        redirect_uri: cfg.redirect_uri || "",
        profile_dir: cfg.profile_dir || "",
        admin_email: cfg.admin_email || "",
        select_business: !!cfg.select_business,
        headless: !!cfg.headless,
        max_concurrent: Number(cfg.max_concurrent) || 3,
        account_concurrency: Number(cfg.account_concurrency) || 10,
        account_priority: Number.isFinite(Number(cfg.account_priority))
          ? Number(cfg.account_priority)
          : 1,
        account_write_mode: asWriteMode(cfg.account_write_mode),
        auto_probe_enabled: cfg.auto_probe_enabled !== false,
        auto_probe_min_seconds: Number(cfg.auto_probe_min_seconds) || 180,
        auto_probe_max_seconds: Number(cfg.auto_probe_max_seconds) || 600,
        auto_relogin_max_retries: Number.isFinite(Number(cfg.auto_relogin_max_retries))
          ? Number(cfg.auto_relogin_max_retries)
          : 3,
      })
      setHasAdminToken(!!cfg.has_admin_token)
      setHasAdminPassword(!!cfg.has_admin_password)
      setConfigPath(cfg.config_path || "data/sub2api_config.json")
      setLoading(false)

      try {
        const data = await api<Sub2APIGroupsResponse>(
          "GET",
          "/api/admin/sub2api/groups",
        )
        setGroups(filterSelectableGroups(data.groups))
      } catch {
        setGroups([])
      }
    } catch (err) {
      toast.error(`Error loading sub2api config: ${errorMessage(err)}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const cfg = await api<Sub2APIConfig>("GET", "/api/admin/sub2api/config")
        if (cancelled) return
        setForm({
          ...EMPTY_FORM,
          base: cfg.base || "",
          group_name: cfg.group_name || "",
          redirect_uri: cfg.redirect_uri || "",
          profile_dir: cfg.profile_dir || "",
          admin_email: cfg.admin_email || "",
          select_business: !!cfg.select_business,
          headless: !!cfg.headless,
          max_concurrent: Number(cfg.max_concurrent) || 3,
          account_concurrency: Number(cfg.account_concurrency) || 10,
          account_priority: Number.isFinite(Number(cfg.account_priority))
            ? Number(cfg.account_priority)
            : 1,
          account_write_mode: asWriteMode(cfg.account_write_mode),
          auto_probe_enabled: cfg.auto_probe_enabled !== false,
          auto_probe_min_seconds: Number(cfg.auto_probe_min_seconds) || 180,
          auto_probe_max_seconds: Number(cfg.auto_probe_max_seconds) || 600,
          auto_relogin_max_retries: Number.isFinite(
            Number(cfg.auto_relogin_max_retries)
          )
            ? Number(cfg.auto_relogin_max_retries)
            : 3,
        })
        setHasAdminToken(!!cfg.has_admin_token)
        setHasAdminPassword(!!cfg.has_admin_password)
        setConfigPath(cfg.config_path || "data/sub2api_config.json")
        setLoading(false)

        try {
          const data = await api<Sub2APIGroupsResponse>(
            "GET",
            "/api/admin/sub2api/groups",
          )
          if (!cancelled) setGroups(filterSelectableGroups(data.groups))
        } catch {
          if (!cancelled) setGroups([])
        }
      } catch (err) {
        if (!cancelled) {
          toast.error(`Error loading sub2api config: ${errorMessage(err)}`)
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  async function save() {
    const payload: Record<string, unknown> = {
      base: form.base.trim(),
      group_name: form.group_name.trim(),
      redirect_uri: form.redirect_uri.trim(),
      select_business: form.select_business,
      headless: form.headless,
      max_concurrent: form.max_concurrent,
      account_concurrency: form.account_concurrency,
      account_priority: form.account_priority,
      account_write_mode: form.account_write_mode,
      auto_probe_enabled: form.auto_probe_enabled,
      auto_probe_min_seconds: form.auto_probe_min_seconds,
      auto_probe_max_seconds: form.auto_probe_max_seconds,
      auto_relogin_max_retries: form.auto_relogin_max_retries,
      profile_dir: form.profile_dir.trim(),
      admin_email: form.admin_email.trim(),
      clear_admin_token: form.clear_admin_token,
      clear_admin_password: form.clear_admin_password,
    }
    const token = form.admin_token.trim()
    if (token) payload.admin_token = token
    if (form.admin_password) payload.admin_password = form.admin_password

    setSaving(true)
    try {
      await api("PUT", "/api/admin/sub2api/config", payload)
      toast.success("sub2api configuration saved")
      await loadForm({ silent: true })
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setSaving(false)
    }
  }

  async function probeBackend() {
    setProbing(true)
    try {
      const data = await api<Sub2APIProbeResponse>("POST", "/api/admin/sub2api/probe")
      setProbe(data)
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
    } catch (err) {
      const detail = errorMessage(err)
      setProbe({ ok: false, reachable: false, error: detail })
      toast.error(t("sub2apiProbeFailed", { detail }))
    } finally {
      setProbing(false)
    }
  }

  const tokenPlaceholder = hasAdminToken ? t("savedKeep") : t("notSet")
  const passwordPlaceholder = hasAdminPassword ? t("savedKeep") : t("notSet")

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle>{t("sub2apiBackend")}</CardTitle>
        <CardDescription>{t("sub2apiBackendHint")}</CardDescription>
        <CardAction className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={() => void probeBackend()}
            disabled={probing || loading}
          >
            {probing ? t("probingSub2api") : t("probeSub2api")}
          </Button>
          <Button size="sm" onClick={() => void save()} disabled={saving || loading}>
            {saving ? t("saving") : t("saveSub2api")}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="grid min-w-0 gap-6">
        <ConfigSection title={t("configSectionConnection")}>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="sb-base">{t("baseUrl")}</Label>
            <Input
              id="sb-base"
              value={form.base}
              onChange={(e) => setForm((prev) => ({ ...prev, base: e.target.value }))}
              placeholder="https://sub2api.example:8081"
              autoComplete="off"
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">{t("baseUrlHint")}</p>
            {probe ? (
              <p
                className={
                  probe.ok
                    ? "text-xs text-emerald-500"
                    : "text-xs text-destructive"
                }
              >
                {probe.ok
                  ? t("sub2apiProbeOk", {
                      count: probe.group_count ?? 0,
                      ms: probe.latency_ms ?? 0,
                    })
                  : t("sub2apiProbeFailed", {
                      detail: probe.error || t("unreachable"),
                    })}
              </p>
            ) : null}
          </div>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="sb-group">{t("targetGroup")}</Label>
            <Input
              id="sb-group"
              list="sb-group-list"
              value={form.group_name}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, group_name: e.target.value }))
              }
              placeholder="统一分组"
              autoComplete="off"
              disabled={loading}
            />
            <datalist id="sb-group-list">
              {groups.map((group) => (
                <option
                  key={`${group.id ?? group.name}-${group.platform ?? ""}`}
                  value={group.name || ""}
                >
                  {group.platform || "openai"}
                </option>
              ))}
            </datalist>
            <p className="text-xs text-muted-foreground">
              {t("targetGroupHint")}
            </p>
          </div>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="sb-redirect">{t("redirectUri")}</Label>
            <Input
              id="sb-redirect"
              value={form.redirect_uri}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, redirect_uri: e.target.value }))
              }
              placeholder="http://localhost:1455/auth/callback"
              autoComplete="off"
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("redirectUriHint")}
            </p>
          </div>
        </ConfigSection>

        <Separator />

        <ConfigSection title={t("configSectionAdminAuth")}>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="sb-admin-token">{t("adminToken")}</Label>
            <Input
              id="sb-admin-token"
              type="password"
              value={form.admin_token}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, admin_token: e.target.value }))
              }
              placeholder={tokenPlaceholder}
              autoComplete="new-password"
              disabled={loading}
            />
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{t("keepBlank")}</span>
              <label className="inline-flex items-center gap-1.5">
                <Checkbox
                  checked={form.clear_admin_token}
                  onCheckedChange={(checked) =>
                    setForm((prev) => ({
                      ...prev,
                      clear_admin_token: checked === true,
                    }))
                  }
                  disabled={loading}
                />
                {t("clearToken")}
              </label>
            </div>
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="sb-admin-email">{t("adminEmail")}</Label>
              <Input
                id="sb-admin-email"
                type="email"
                value={form.admin_email}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, admin_email: e.target.value }))
                }
                placeholder="admin@example.com"
                autoComplete="off"
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("adminEmailHint")}
              </p>
            </div>
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="sb-admin-password">{t("adminPassword")}</Label>
              <Input
                id="sb-admin-password"
                type="password"
                value={form.admin_password}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, admin_password: e.target.value }))
                }
                placeholder={passwordPlaceholder}
                autoComplete="new-password"
                disabled={loading}
              />
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                <span>{t("keepBlank")}</span>
                <label className="inline-flex items-center gap-1.5">
                  <Checkbox
                    checked={form.clear_admin_password}
                    onCheckedChange={(checked) =>
                      setForm((prev) => ({
                        ...prev,
                        clear_admin_password: checked === true,
                      }))
                    }
                    disabled={loading}
                  />
                  {t("clearPassword")}
                </label>
              </div>
            </div>
          </div>
        </ConfigSection>

        <Separator />

        <ConfigSection title={t("configSectionBrowserLogin")}>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="sb-profile-dir">{t("profileDir")}</Label>
            <Input
              id="sb-profile-dir"
              value={form.profile_dir}
              onChange={(e) =>
                setForm((prev) => ({ ...prev, profile_dir: e.target.value }))
              }
              placeholder="data/sub2api_profiles"
              autoComplete="off"
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("profileDirHint")}
            </p>
          </div>
          <label className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
            <span>{t("preferBusiness")}</span>
            <Switch
              checked={form.select_business}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, select_business: checked }))
              }
              disabled={loading}
            />
          </label>
          <label className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
            <span>{t("headless")}</span>
            <Switch
              checked={form.headless}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, headless: checked }))
              }
              disabled={loading}
            />
          </label>
          <p className="text-xs text-muted-foreground">{t("headlessHint")}</p>
          <div className="grid min-w-0 gap-1.5 md:max-w-xs">
            <Label htmlFor="max-concurrent">{t("maxConcurrent")}</Label>
            <Input
              id="max-concurrent"
              type="number"
              min={1}
              max={10}
              value={form.max_concurrent}
              onChange={(event) =>
                setForm((prev) => ({
                  ...prev,
                  max_concurrent: Math.max(
                    1,
                    Math.min(10, Number(event.target.value) || 1)
                  ),
                }))
              }
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("maxConcurrentHint")}
            </p>
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="account-concurrency">{t("accountConcurrency")}</Label>
              <Input
                id="account-concurrency"
                type="number"
                min={1}
                max={1000}
                value={form.account_concurrency}
                onChange={(event) =>
                  setForm((prev) => ({
                    ...prev,
                    account_concurrency: Math.max(
                      1,
                      Math.min(1000, Number(event.target.value) || 1)
                    ),
                  }))
                }
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("accountConcurrencyHint")}
              </p>
            </div>
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="account-priority">{t("accountPriority")}</Label>
              <Input
                id="account-priority"
                type="number"
                min={0}
                max={1000}
                value={form.account_priority}
                onChange={(event) =>
                  setForm((prev) => ({
                    ...prev,
                    account_priority: Math.max(
                      0,
                      Math.min(1000, Number(event.target.value) || 0)
                    ),
                  }))
                }
                disabled={loading}
              />
              <p className="text-xs text-muted-foreground">
                {t("accountPriorityHint")}
              </p>
            </div>
          </div>
          <div className="grid min-w-0 gap-1.5">
            <Label htmlFor="account-write-mode">{t("accountWriteMode")}</Label>
            <Select
              value={form.account_write_mode}
              onValueChange={(value) =>
                setForm((prev) => ({
                  ...prev,
                  account_write_mode: asWriteMode(value),
                }))
              }
              disabled={loading}
            >
              <SelectTrigger id="account-write-mode" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="create">{t("accountWriteCreate")}</SelectItem>
                <SelectItem value="update">{t("accountWriteUpdate")}</SelectItem>
                <SelectItem value="replace">{t("accountWriteReplace")}</SelectItem>
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              {t("accountWriteModeHint")}
            </p>
          </div>
        </ConfigSection>

        <Separator />

        <ConfigSection title={t("configSectionAutoProbe")}>
          <label className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
            <span>{t("autoProbe")}</span>
            <Switch
              checked={form.auto_probe_enabled}
              onCheckedChange={(checked) =>
                setForm((prev) => ({ ...prev, auto_probe_enabled: checked }))
              }
              disabled={loading}
            />
          </label>
          <p className="text-xs text-muted-foreground">{t("autoProbeHint")}</p>
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="auto-probe-min">{t("autoProbeMin")}</Label>
              <Input
                id="auto-probe-min"
                type="number"
                min={30}
                max={86400}
                value={form.auto_probe_min_seconds}
                onChange={(event) =>
                  setForm((prev) => ({
                    ...prev,
                    auto_probe_min_seconds: Math.max(
                      30,
                      Math.min(86400, Number(event.target.value) || 30)
                    ),
                  }))
                }
                disabled={loading}
              />
            </div>
            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="auto-probe-max">{t("autoProbeMax")}</Label>
              <Input
                id="auto-probe-max"
                type="number"
                min={30}
                max={86400}
                value={form.auto_probe_max_seconds}
                onChange={(event) =>
                  setForm((prev) => ({
                    ...prev,
                    auto_probe_max_seconds: Math.max(
                      30,
                      Math.min(86400, Number(event.target.value) || 30)
                    ),
                  }))
                }
                disabled={loading}
              />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            {t("autoProbeIntervalHint")}
          </p>
          <div className="grid min-w-0 gap-1.5 md:max-w-xs">
            <Label htmlFor="auto-relogin-retries">{t("autoReloginMaxRetries")}</Label>
            <Input
              id="auto-relogin-retries"
              type="number"
              min={0}
              max={20}
              value={form.auto_relogin_max_retries}
              onChange={(event) =>
                setForm((prev) => ({
                  ...prev,
                  auto_relogin_max_retries: Math.max(
                    0,
                    Math.min(20, Number(event.target.value) || 0)
                  ),
                }))
              }
              disabled={loading}
            />
            <p className="text-xs text-muted-foreground">
              {t("autoReloginMaxRetriesHint")}
            </p>
          </div>
        </ConfigSection>
      </CardContent>
      <CardFooter>
        <p className="text-xs text-muted-foreground">
          {t("savedTo")} <code className="break-all">{configPath}</code> {t("savedFallback")}
        </p>
      </CardFooter>
    </Card>
  )
}
