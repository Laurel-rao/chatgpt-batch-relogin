export type LoginLog = {
  id?: string
  ts?: number
  ts_iso?: string
  email?: string
  account_id?: string
  job_id?: string
  step?: string
  level?: string
  message?: string
  page_url?: string
  page_title?: string
  page_text?: string
  screenshot?: string
}

export type LogsResponse = {
  logs?: LoginLog[]
}

export function formatLogTime(entry: LoginLog): string {
  if (entry.ts_iso) {
    const parsed = new Date(entry.ts_iso)
    if (!Number.isNaN(parsed.getTime())) {
      return parsed.toLocaleString()
    }
  }
  if (entry.ts) {
    return new Date(entry.ts * 1000).toLocaleString()
  }
  return "—"
}

export function logLevelVariant(
  level?: string
): "default" | "secondary" | "destructive" | "outline" {
  if (level === "error") return "destructive"
  if (level === "warn") return "secondary"
  return "outline"
}

export function displayLogStep(
  step: string | undefined,
  twoFaLabel: string
): string {
  if (!step) return "—"
  return step === "totp" ? twoFaLabel : step
}

export function displayLogMessage(
  message: string | undefined,
  labels: {
    submit2fa: string
    failed2fa: string
    emailCode: string
  }
): string {
  const text = (message || "").trim()
  if (!text) return "—"
  if (text === "Submitting TOTP" || text === "Submitting 2FA code") {
    return labels.submit2fa
  }
  const lowered = text.toLowerCase()
  if (
    text.startsWith("OpenAI requires an email verification code") ||
    lowered.includes("check your inbox") ||
    lowered.includes("email-verification") ||
    lowered.includes("verification code we just sent")
  ) {
    return labels.emailCode
  }
  if (
    text.startsWith("TOTP verification failed") ||
    text.startsWith("2FA verification failed")
  ) {
    const page = text.includes(". Page:")
      ? text.slice(text.indexOf(". Page:"))
      : ""
    return `${labels.failed2fa}${page}`
  }
  if (text.startsWith("OpenAI requires an email verification code")) {
    return labels.emailCode
  }
  return text
}

export function displayLoginError(
  message: string | undefined,
  t: (key: "logSubmit2fa" | "log2faFailed" | "logEmailCodeRequired") => string
): string {
  return displayLogMessage(message, {
    submit2fa: t("logSubmit2fa"),
    failed2fa: t("log2faFailed"),
    emailCode: t("logEmailCodeRequired"),
  })
}

export function logsQuery(params: {
  accountId?: string
  jobId?: string
  limit?: number
}): string {
  const search = new URLSearchParams()
  if (params.accountId) search.set("account_id", params.accountId)
  if (params.jobId) search.set("job_id", params.jobId)
  search.set("limit", String(params.limit ?? 300))
  return `/api/admin/logs?${search.toString()}`
}
