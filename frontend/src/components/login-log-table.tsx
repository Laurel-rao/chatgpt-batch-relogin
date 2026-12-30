import { useState } from "react"

import { Badge } from "@/components/ui/badge"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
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
import {
  displayLogMessage,
  displayLogStep,
  formatLogTime,
  logLevelVariant,
  type LoginLog,
} from "@/lib/login-logs"

type LoginLogTableProps = {
  logs: LoginLog[]
  showEmail?: boolean
  onSelectAccount?: (accountId: string) => void
}

export function LoginLogTable({
  logs,
  showEmail = true,
  onSelectAccount,
}: LoginLogTableProps) {
  const { t } = useI18n()

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>{t("time")}</TableHead>
          {showEmail ? <TableHead>{t("email")}</TableHead> : null}
          <TableHead>{t("step")}</TableHead>
          <TableHead>{t("status")}</TableHead>
          <TableHead>{t("logs")}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {logs.map((entry) => (
          <TableRow key={entry.id || `${entry.ts}-${entry.job_id}-${entry.step}`}>
            <TableCell className="whitespace-nowrap text-xs text-muted-foreground">
              {formatLogTime(entry)}
            </TableCell>
            {showEmail ? (
              <TableCell>
                {onSelectAccount && entry.account_id ? (
                  <button
                    type="button"
                    className="text-left hover:underline"
                    onClick={() => onSelectAccount(entry.account_id || "")}
                  >
                    {displayEmail(entry.email || "") || "—"}
                  </button>
                ) : (
                  displayEmail(entry.email || "") || "—"
                )}
              </TableCell>
            ) : null}
            <TableCell className="text-xs">
              {displayLogStep(entry.step, t("step2fa"))}
            </TableCell>
            <TableCell>
              <Badge variant={logLevelVariant(entry.level)}>
                {entry.level || "info"}
              </Badge>
            </TableCell>
            <TableCell className="max-w-xl whitespace-normal text-xs break-all">
              <div>
                {displayLogMessage(entry.message, {
                  submit2fa: t("logSubmit2fa"),
                  failed2fa: t("log2faFailed"),
                  emailCode: t("logEmailCodeRequired"),
                })}
              </div>
              <PageEvidence entry={entry} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

function screenshotUrl(id: string): string {
  return `/api/admin/logs/${encodeURIComponent(id)}/screenshot`
}

function PageEvidence({ entry }: { entry: LoginLog }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const shot = entry.screenshot ? screenshotUrl(entry.screenshot) : ""
  const hasPage = Boolean(entry.page_title || entry.page_url || entry.page_text)
  if (!shot && !hasPage) {
    return null
  }
  return (
    <div className="mt-2 flex flex-col gap-1.5 text-xs">
      {shot ? (
        <button
          type="button"
          className="w-fit overflow-hidden rounded-md ring-1 ring-foreground/10"
          onClick={() => setOpen(true)}
        >
          <img
            src={shot}
            alt={t("pageScreenshot")}
            className="max-h-28 max-w-48 object-cover object-top"
          />
        </button>
      ) : null}
      {entry.page_title ? (
        <div>
          <span className="text-muted-foreground">{t("pageTitle")}: </span>
          {entry.page_title}
        </div>
      ) : null}
      {entry.page_url ? (
        <div className="break-all">
          <span className="text-muted-foreground">{t("pageAddress")}: </span>
          {entry.page_url}
        </div>
      ) : null}
      {entry.page_text ? (
        <div className="whitespace-pre-wrap">
          <span className="text-muted-foreground">{t("pageText")}: </span>
          {entry.page_text}
        </div>
      ) : null}
      {shot ? (
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent className="sm:max-w-3xl">
            <DialogHeader>
              <DialogTitle>{t("pageScreenshot")}</DialogTitle>
              <DialogDescription>
                {entry.page_title || entry.page_url || entry.message}
              </DialogDescription>
            </DialogHeader>
            <img
              src={shot}
              alt={t("pageScreenshot")}
              className="max-h-[70vh] w-full rounded-md object-contain ring-1 ring-foreground/10"
            />
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  )
}
