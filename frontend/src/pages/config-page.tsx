import { useState } from "react"

import { ConfigCliproxyCard } from "@/components/config-cliproxy-card"
import { ConfigNotifyCard } from "@/components/config-notify-card"
import { ConfigRawEditor } from "@/components/config-raw-editor"
import { ConfigSub2APICard } from "@/components/config-sub2api-card"
import { useI18n } from "@/lib/i18n"

export function ConfigPage() {
  const { t } = useI18n()
  const [reloadKey, setReloadKey] = useState(0)

  function bumpReload() {
    setReloadKey((value) => value + 1)
  }

  return (
    <div className="grid min-w-0 gap-4">
      <div>
        <h1 className="text-lg font-medium">{t("configPageTitle")}</h1>
        <p className="text-sm text-muted-foreground">{t("configPageHint")}</p>
      </div>
      <ConfigSub2APICard />
      <ConfigNotifyCard />
      <ConfigCliproxyCard reloadToken={reloadKey} onSaved={bumpReload} />
      <ConfigRawEditor onSaved={bumpReload} />
    </div>
  )
}
