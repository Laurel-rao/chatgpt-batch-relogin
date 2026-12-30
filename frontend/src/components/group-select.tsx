import { useEffect, useMemo, useRef, useState } from "react"

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { api } from "@/lib/api"
import { useI18n } from "@/lib/i18n"
import type { Sub2APIGroup, Sub2APIGroupsResponse } from "@/lib/types"
import { cn } from "@/lib/utils"

export function isSelectableGroup(group: Sub2APIGroup): boolean {
  const platform = group.platform || "openai"
  const statusOk = !group.status || group.status === "active"
  return (platform === "openai" || platform === "composite") && statusOk
}

export function filterSelectableGroups(
  groups: Sub2APIGroup[] | undefined
): Sub2APIGroup[] {
  return (groups || []).filter(isSelectableGroup)
}

export function pickGroupName(
  names: string[],
  previous?: string,
  defaultGroup?: string
): string {
  if (previous && names.includes(previous)) {
    return previous
  }
  if (defaultGroup && names.includes(defaultGroup)) {
    return defaultGroup
  }
  return names[0] || ""
}

export async function loadSelectableGroups(): Promise<{
  groups: Sub2APIGroup[]
  names: string[]
  defaultGroup: string
}> {
  const data = await api<Sub2APIGroupsResponse>("GET", "/admin/sub2api/groups")
  const groups = filterSelectableGroups(data.groups)
  const names = groups
    .map((group) => String(group.name || "").trim())
    .filter(Boolean)
  return {
    groups,
    names,
    defaultGroup: data.default_group ? String(data.default_group) : "",
  }
}

type GroupSelectProps = {
  value?: string
  onValueChange?: (value: string) => void
  disabled?: boolean
  className?: string
  id?: string
  placeholder?: string
}

export function GroupSelect({
  value,
  onValueChange,
  disabled,
  className,
  id,
  placeholder,
}: GroupSelectProps) {
  const { t } = useI18n()
  const [names, setNames] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const valueRef = useRef(value)
  const onValueChangeRef = useRef(onValueChange)

  useEffect(() => {
    valueRef.current = value
    onValueChangeRef.current = onValueChange
  }, [value, onValueChange])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const loaded = await loadSelectableGroups()
        if (cancelled) {
          return
        }
        setNames(loaded.names)
        setLoadError(false)
        const next = pickGroupName(
          loaded.names,
          valueRef.current,
          loaded.defaultGroup
        )
        if (next && next !== valueRef.current) {
          onValueChangeRef.current?.(next)
        }
      } catch {
        if (!cancelled) {
          setLoadError(true)
          setNames([])
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  const selected = useMemo(() => {
    if (value && names.includes(value)) {
      return value
    }
    return undefined
  }, [names, value])

  const fallback = placeholder || t("selectGroup")
  const emptyLabel = loading
    ? t("loadingGroups")
    : loadError
      ? fallback
      : names.length
        ? fallback
        : t("noGroups")

  return (
    <Select
      value={selected}
      onValueChange={onValueChange}
      disabled={disabled || loading || names.length === 0}
    >
      <SelectTrigger id={id} className={cn("w-full", className)}>
        <SelectValue placeholder={emptyLabel} />
      </SelectTrigger>
      <SelectContent>
        {names.map((name) => (
          <SelectItem key={name} value={name}>
            {name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
