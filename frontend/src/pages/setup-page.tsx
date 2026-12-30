import { useState, type FormEvent } from "react"
import { Loader2Icon } from "lucide-react"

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
import { ApiError } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { useI18n } from "@/lib/i18n"

export function SetupPage() {
  const { completeSetup } = useAuth()
  const { t } = useI18n()
  const [username, setUsername] = useState("admin")
  const [password, setPassword] = useState("")
  const [confirmPassword, setConfirmPassword] = useState("")
  const [error, setError] = useState("")
  const [submitting, setSubmitting] = useState(false)

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const nextUsername = username.trim() || "admin"
    if (password.length < 8) {
      setError(t("setupPasswordShort"))
      return
    }
    if (password !== confirmPassword) {
      setError(t("setupPasswordMismatch"))
      return
    }
    setError("")
    setSubmitting(true)
    try {
      await completeSetup(nextUsername, password, confirmPassword)
      setPassword("")
      setConfirmPassword("")
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.detail || t("setupFailed")
          : err instanceof Error
            ? err.message
            : t("setupFailed")
      setError(message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="relative flex min-h-svh items-center justify-center bg-background p-6">
      <div className="absolute top-4 right-4 flex items-center gap-1">
        <ThemeToggle />
        <LocaleToggle />
      </div>
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>{t("setupTitle")}</CardTitle>
          <CardDescription>{t("setupSubtitle")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="flex flex-col gap-4" onSubmit={onSubmit}>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-username">{t("username")}</Label>
              <Input
                id="setup-username"
                name="username"
                autoComplete="username"
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                disabled={submitting}
              />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-password">{t("setupPassword")}</Label>
              <Input
                id="setup-password"
                name="password"
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                disabled={submitting}
              />
              <p className="text-xs text-muted-foreground">{t("setupPasswordHint")}</p>
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-confirm">{t("setupConfirmPassword")}</Label>
              <Input
                id="setup-confirm"
                name="confirm-password"
                type="password"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
                disabled={submitting}
              />
            </div>
            {error ? (
              <Alert variant="destructive">
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            ) : null}
            <Button type="submit" disabled={submitting} className="w-full">
              {submitting ? (
                <>
                  <Loader2Icon className="animate-spin" />
                  {t("setupSaving")}
                </>
              ) : (
                t("setupContinue")
              )}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
