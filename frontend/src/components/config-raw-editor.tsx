import { useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Textarea } from "@/components/ui/textarea"
import { api, ApiError } from "@/lib/api"
import { useI18n } from "@/lib/i18n"

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message
  return err instanceof Error ? err.message : "Request failed"
}

export function ConfigRawEditor({
  onSaved,
}: {
  onSaved?: () => void
}) {
  const { t } = useI18n()
  const [raw, setRaw] = useState("")
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)

  async function loadRaw() {
    setLoading(true)
    try {
      const cfg = await api("GET", "/api/admin/config")
      setRaw(JSON.stringify(cfg, null, 2))
      toast.info("Config loaded (displayed as JSON)")
    } catch (err) {
      toast.error(`Error: ${errorMessage(err)}`)
    } finally {
      setLoading(false)
    }
  }

  async function saveRaw() {
    const trimmed = raw.trim()
    if (!trimmed) {
      toast.warning("Editor is empty")
      return
    }
    setSaving(true)
    try {
      const parsed = JSON.parse(trimmed) as unknown
      await api("PUT", "/api/admin/config", parsed)
      toast.success("Raw config saved")
      onSaved?.()
    } catch (err) {
      toast.error(`Invalid JSON or save error: ${errorMessage(err)}`)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle>{t("rawEditor")}</CardTitle>
        <CardDescription>{t("rawEditorHint")}</CardDescription>
        <CardAction className="flex gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadRaw()}
            disabled={loading || saving}
          >
            {loading ? t("loading") : t("load")}
          </Button>
          <Button
            size="sm"
            onClick={() => void saveRaw()}
            disabled={loading || saving}
          >
            {saving ? t("saving") : t("saveRaw")}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent>
        <Textarea
          value={raw}
          onChange={(e) => setRaw(e.target.value)}
          rows={20}
          spellCheck={false}
          placeholder={t("rawPlaceholder")}
          className="min-h-80 w-full min-w-0 font-mono text-xs"
        />
      </CardContent>
    </Card>
  )
}
