import { useState } from "react"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { compactError } from "@/lib/error-text"
import { useI18n } from "@/lib/i18n"

type ErrorPreviewProps = {
  text: string
  className?: string
}

export function ErrorPreview({ text, className }: ErrorPreviewProps) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const compact = compactError(text)

  return (
    <>
      <button
        type="button"
        className={
          className ??
          "mt-1 block max-w-56 text-left text-xs text-destructive hover:underline"
        }
        title={t("showFullError")}
        onClick={() => setOpen(true)}
      >
        <span className="line-clamp-2 break-all">{compact}</span>
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{t("errorDetail")}</DialogTitle>
            <DialogDescription>{t("errorDetailHint")}</DialogDescription>
          </DialogHeader>
          <pre className="max-h-64 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs break-all whitespace-pre-wrap text-destructive">
            {text}
          </pre>
          <DialogFooter>
            <Button size="sm" variant="outline" onClick={() => setOpen(false)}>
              {t("close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
