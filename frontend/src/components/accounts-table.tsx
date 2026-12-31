import { ErrorPreview } from "@/components/error-preview"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { displayEmail } from "@/lib/credentials"
import { useI18n } from "@/lib/i18n"
import { displayLoginError } from "@/lib/login-logs"

export type AccountProbeSummary = {
  status: string
  message: string
  latency_ms: number | null
  checked_at: string | null
  checked_at_ts: number | null
}

export type SavedAccountSummary = {
  id: string
  email: string
  has_password: boolean
  has_totp: boolean
  login_status: string
  login_error: string | null
  auto_relogin_attempts: number
  auto_relogin_blocked: string
  login_banned: boolean
  last_login_at_ts: number | null
  has_login: boolean
  sub2api_account_id: string | number | null
  sub2api_account_name: string | null
  sub2api_group_id: string | number | null
  sub2api_group_name: string | null
  plan_type: string | null
  expires_at: number | null
  probe: AccountProbeSummary
}

type AccountsTableProps = {
  accounts: SavedAccountSummary[]
  probingId: string | null
  busy: boolean
  onProbe: (account: SavedAccountSummary) => void
  onLogin: (account: SavedAccountSummary) => void
  onCopyJson: (account: SavedAccountSummary) => void
  onExportJson: (account: SavedAccountSummary) => void
  onWrite: (account: SavedAccountSummary) => void
  onCopyCreds: (account: SavedAccountSummary) => void
  onViewLogs: (account: SavedAccountSummary) => void
  onDelete: (account: SavedAccountSummary) => void
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object"
    ? (value as Record<string, unknown>)
    : {}
}

function asString(value: unknown): string {
  return value == null ? "" : String(value)
}

function asNullableString(value: unknown): string | null {
  if (value == null || value === "") {
    return null
  }
  return String(value)
}

function asNullableNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value
  }
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function asId(value: unknown): string | number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value
  }
  if (typeof value === "string" && value.trim()) {
    return value
  }
  return null
}

export function toAccountSummary(raw: unknown): SavedAccountSummary | null {
  const record = asRecord(raw)
  const id = asString(record.id).trim()
  if (!id) {
    return null
  }
  const probe = asRecord(record.probe)
  return {
    id,
    email: asString(record.email),
    has_password: record.has_password === true,
    has_totp: record.has_totp === true,
    login_status: asString(record.login_status) || "unknown",
    login_error: asNullableString(record.login_error),
    auto_relogin_attempts: asNullableNumber(record.auto_relogin_attempts) || 0,
    auto_relogin_blocked: asString(record.auto_relogin_blocked),
    login_banned: record.login_banned === true,
    last_login_at_ts: asNullableNumber(record.last_login_at_ts),
    has_login: record.has_login === true,
    sub2api_account_id: asId(record.sub2api_account_id),
    sub2api_account_name: asNullableString(record.sub2api_account_name),
    sub2api_group_id: asId(record.sub2api_group_id),
    sub2api_group_name: asNullableString(record.sub2api_group_name),
    plan_type: asNullableString(record.plan_type),
    expires_at: asNullableNumber(record.expires_at),
    probe: {
      status: asString(probe.status) || "unknown",
      message: asString(probe.message),
      latency_ms: asNullableNumber(probe.latency_ms),
      checked_at: asNullableString(probe.checked_at),
      checked_at_ts: asNullableNumber(probe.checked_at_ts),
    },
  }
}

function formatUnix(seconds: number | null): string {
  if (!seconds) {
    return "—"
  }
  return new Date(seconds * 1000).toLocaleString()
}

function statusVariant(
  status: string
): "default" | "secondary" | "destructive" | "outline" {
  if (status === "alive" || status === "success" || status === "done") {
    return "default"
  }
  if (status === "failed" || status === "dead" || status === "error") {
    return "destructive"
  }
  if (status === "pending" || status === "running") {
    return "secondary"
  }
  return "outline"
}

function credsLabel(
  account: SavedAccountSummary,
  t: (key: "passwordSaved" | "noPassword" | "totpSaved" | "noTotp") => string
): string {
  const password = account.has_password ? t("passwordSaved") : t("noPassword")
  const totp = account.has_totp ? t("totpSaved") : t("noTotp")
  return `${password} · ${totp}`
}

function accountLabel(account: SavedAccountSummary): string {
  if (account.sub2api_account_id != null) {
    return `sub2api #${account.sub2api_account_id}`
  }
  return account.sub2api_account_name || "—"
}

function groupLabel(account: SavedAccountSummary): string {
  if (account.sub2api_group_name) {
    return account.sub2api_group_id != null
      ? `${account.sub2api_group_name} (#${account.sub2api_group_id})`
      : account.sub2api_group_name
  }
  if (account.sub2api_group_id != null) {
    return `#${account.sub2api_group_id}`
  }
  return "—"
}

function probeDetail(account: SavedAccountSummary): string {
  const parts: string[] = []
  if (account.probe.message) {
    parts.push(account.probe.message)
  }
  if (account.probe.latency_ms != null) {
    parts.push(`${account.probe.latency_ms} ms`)
  }
  if (account.probe.checked_at_ts) {
    parts.push(formatUnix(account.probe.checked_at_ts))
  } else if (account.probe.checked_at) {
    parts.push(account.probe.checked_at)
  }
  return parts.join(" · ")
}

export function AccountsTable({
  accounts,
  probingId,
  busy,
  onProbe,
  onLogin,
  onCopyJson,
  onExportJson,
  onWrite,
  onCopyCreds,
  onViewLogs,
  onDelete,
}: AccountsTableProps) {
  const { t } = useI18n()
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>{t("emailCredentials")}</TableHead>
          <TableHead>{t("sub2apiAccount")}</TableHead>
          <TableHead>{t("token")}</TableHead>
          <TableHead>{t("lastLogin")}</TableHead>
          <TableHead>{t("liveness")}</TableHead>
          <TableHead>{t("actions")}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {accounts.map((account) => {
          const probing = probingId === account.id
          const loginDetail = account.login_error
            ? ""
            : account.last_login_at_ts
              ? formatUnix(account.last_login_at_ts)
              : ""
          const livenessDetail = probeDetail(account)
          return (
            <TableRow key={account.id}>
              <TableCell className="whitespace-normal">
                <div className="font-medium">
                  {displayEmail(account.email) || "—"}
                </div>
                <div className="text-xs text-muted-foreground">
                  {credsLabel(account, t)}
                </div>
              </TableCell>
              <TableCell className="whitespace-normal">
                <div>{accountLabel(account)}</div>
                <div className="text-xs text-muted-foreground">
                  {groupLabel(account)}
                </div>
              </TableCell>
              <TableCell className="whitespace-normal">
                <div>
                  {account.has_login ? account.plan_type || "openai" : "—"}
                </div>
                <div className="text-xs text-muted-foreground">
                  exp {formatUnix(account.expires_at)}
                </div>
              </TableCell>
              <TableCell className="whitespace-normal">
                <Badge variant={statusVariant(account.login_status)}>
                  {account.login_status}
                </Badge>
                {account.login_error ? (
                  <ErrorPreview text={displayLoginError(account.login_error, t)} />
                ) : loginDetail ? (
                  <div className="mt-1 text-xs text-muted-foreground">
                    {loginDetail}
                  </div>
                ) : null}
              </TableCell>
              <TableCell className="whitespace-normal">
                <Badge variant={statusVariant(account.probe.status)}>
                  {account.probe.status}
                </Badge>
                {livenessDetail ? (
                  <div className="mt-1 text-xs text-muted-foreground">
                    {livenessDetail}
                  </div>
                ) : null}
                {account.auto_relogin_blocked === "banned" || account.login_banned ? (
                  <div className="mt-1 text-xs text-destructive">
                    {t("autoReloginBanned")}
                  </div>
                ) : account.auto_relogin_blocked === "retries" ? (
                  <div className="mt-1 text-xs text-destructive">
                    {t("autoReloginRetries")}
                  </div>
                ) : account.auto_relogin_blocked === "email_code" ? (
                  <div className="mt-1 text-xs text-destructive">
                    {t("autoReloginEmailCode")}
                  </div>
                ) : account.auto_relogin_blocked === "no_password" ? (
                  <div className="mt-1 text-xs text-muted-foreground">
                    {t("autoReloginNoPassword")}
                  </div>
                ) : account.auto_relogin_attempts > 0 ? (
                  <div className="mt-1 text-xs text-muted-foreground">
                    {t("autoReloginAttempts", {
                      count: account.auto_relogin_attempts,
                    })}
                  </div>
                ) : null}
              </TableCell>
              <TableCell className="whitespace-normal">
                <div className="flex flex-wrap gap-1.5">
                  <Button
                    size="sm"
                    disabled={busy || probing}
                    onClick={() => onProbe(account)}
                  >
                    {probing ? t("probing") : t("probe")}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => onLogin(account)}
                  >
                    {t("login")}
                  </Button>
                  {account.has_login ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => onCopyJson(account)}
                    >
                      {t("copyJson")}
                    </Button>
                  ) : null}
                  {account.has_login ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => onExportJson(account)}
                    >
                      {t("exportJson")}
                    </Button>
                  ) : null}
                  {account.has_login ? (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => onWrite(account)}
                    >
                      {t("writeToSub2api")}
                    </Button>
                  ) : null}
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => onCopyCreds(account)}
                  >
                    {t("copyCreds")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => onViewLogs(account)}
                  >
                    {t("viewLogs")}
                  </Button>
                  <Button
                    size="sm"
                    variant="destructive"
                    disabled={busy}
                    onClick={() => onDelete(account)}
                  >
                    {t("delete")}
                  </Button>
                </div>
              </TableCell>
            </TableRow>
          )
        })}
      </TableBody>
    </Table>
  )
}
