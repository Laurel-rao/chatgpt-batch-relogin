import { useEffect, useState, type FormEvent } from "react"
import { Loader2Icon } from "lucide-react"
import { toast } from "sonner"

import { Alert, AlertDescription } from "@/components/ui/alert"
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
import { LocaleToggle } from "@/components/locale-toggle"
import { ThemeToggle } from "@/components/theme-toggle"
import { api, ApiError } from "@/lib/api"
import { useI18n } from "@/lib/i18n"
import type { Sub2APIProbeResponse } from "@/lib/types"

type Sub2APIConfig = {
  base?: string
  group_name?: string
  admin_email?: string
}

export function Sub2APISetupPage({ onReady }: { onReady: () => void }) {
  const { t } = useI18n()
  const [base, setBase] = useState("http://127.0.0.1:8080")
  const [token, setToken] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [groupName, setGroupName] = useState("codex")
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)
  const [probing, setProbing] = useState(false)

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const data = await api<Sub2APIConfig>("GET", "/api/admin/sub2api/config")
        if (cancelled) return
        if (data.base) setBase(data.base)
        if (data.group_name) setGroupName(data.group_name)
        if (data.admin_email) setEmail(data.admin_email)
      } catch {
        // Keep defaults when the first-run form cannot load saved config.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  async function saveConfig() {
    const nextBase = base.trim()
    if (!nextBase) {
      throw new Error(t("setupSub2apiNeedBase"))
    }
    if (!token.trim() && !(email.trim() && password)) {
      throw new Error(t("setupSub2apiNeedAuth"))
    }
    const payload: Record<string, unknown> = {
      base: nextBase,
      group_name: groupName.trim() || "codex",
      admin_email: email.trim(),
    }
    if (token.trim()) payload.admin_token = token.trim()
    if (password) payload.admin_password = password
    await api("PUT", "/api/admin/sub2api/config", payload)
  }

  async function onProbe() {
    setError("")
    setProbing(true)
    try {
      await saveConfig()
      const data = await api<Sub2APIProbeResponse>("POST", "/api/admin/sub2api/probe")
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
      const message =
        err instanceof ApiError
          ? err.detail || t("setupFailed")
          : err instanceof Error
            ? err.message
            : t("setupFailed")
      setError(message)
    } finally {
      setProbing(false)
    }
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError("")
    setSaving(true)
    try {
      await saveConfig()
      onReady()
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.detail || t("setupFailed")
          : err instanceof Error
            ? err.message
            : t("setupFailed")
      setError(message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="relative flex min-h-svh items-center justify-center bg-background p-6">
      <div className="absolute top-4 right-4 flex items-center gap-1">
        <ThemeToggle />
        <LocaleToggle />
      </div>
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>{t("setupSub2apiTitle")}</CardTitle>
          <CardDescription>{t("setupSub2apiSubtitle")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="flex flex-col gap-4" onSubmit={onSubmit}>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-sub2api-base">{t("setupSub2apiBase")}</Label>
              <Input
                id="setup-sub2api-base"
                value={base}
                onChange={(event) => setBase(event.target.value)}
                disabled={saving || probing}
              />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-sub2api-token">{t("setupSub2apiToken")}</Label>
              <Input
                id="setup-sub2api-token"
                type="password"
                autoComplete="off"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                disabled={saving || probing}
              />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-sub2api-email">{t("setupSub2apiEmail")}</Label>
              <Input
                id="setup-sub2api-email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                disabled={saving || probing}
              />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-sub2api-password">{t("setupSub2apiPassword")}</Label>
              <Input
                id="setup-sub2api-password"
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                disabled={saving || probing}
              />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-sub2api-group">{t("setupSub2apiGroup")}</Label>
              <Input
                id="setup-sub2api-group"
                value={groupName}
                onChange={(event) => setGroupName(event.target.value)}
                disabled={saving || probing}
              />
            </div>
            {error ? (
              <Alert variant="destructive">
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            ) : null}
            <div className="flex flex-col gap-2 sm:flex-row">
              <Button
                type="button"
                variant="outline"
                className="flex-1"
                disabled={saving || probing}
                onClick={() => void onProbe()}
              >
                {probing ? <Loader2Icon className="animate-spin" /> : null}
                {t("setupProbe")}
              </Button>
              <Button type="submit" className="flex-1" disabled={saving || probing}>
                {saving ? (
                  <>
                    <Loader2Icon className="animate-spin" />
                    {t("setupSaving")}
                  </>
                ) : (
                  t("setupSub2apiSave")
                )}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
