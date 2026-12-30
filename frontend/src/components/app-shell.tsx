import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react"
import {
  ClockIcon,
  LayoutDashboardIcon,
  MenuIcon,
  RefreshCwIcon,
  ScrollTextIcon,
  SettingsIcon,
  UsersIcon,
} from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import { LocaleToggle } from "@/components/locale-toggle"
import { ThemeToggle } from "@/components/theme-toggle"
import { api, ApiError } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { useI18n } from "@/lib/i18n"
import type { AdminTab, HealthResponse } from "@/lib/types"
import { cn } from "@/lib/utils"

const TABS: {
  id: AdminTab
  labelKey: "dashboard" | "accounts" | "config" | "jobs" | "logs"
  titleKey: "dashboard" | "accounts" | "configTitle" | "jobsTitle" | "logsTitle"
  subtitleKey:
    | "dashboardSubtitle"
    | "accountsSubtitle"
    | "configSubtitle"
    | "jobsSubtitle"
    | "logsSubtitle"
  icon: typeof LayoutDashboardIcon
}[] = [
  {
    id: "dashboard",
    labelKey: "dashboard",
    titleKey: "dashboard",
    subtitleKey: "dashboardSubtitle",
    icon: LayoutDashboardIcon,
  },
  {
    id: "accounts",
    labelKey: "accounts",
    titleKey: "accounts",
    subtitleKey: "accountsSubtitle",
    icon: UsersIcon,
  },
  {
    id: "config",
    labelKey: "config",
    titleKey: "configTitle",
    subtitleKey: "configSubtitle",
    icon: SettingsIcon,
  },
  {
    id: "jobs",
    labelKey: "jobs",
    titleKey: "jobsTitle",
    subtitleKey: "jobsSubtitle",
    icon: ClockIcon,
  },
  {
    id: "logs",
    labelKey: "logs",
    titleKey: "logsTitle",
    subtitleKey: "logsSubtitle",
    icon: ScrollTextIcon,
  },
]

const TAB_IDS = new Set<AdminTab>(TABS.map((tab) => tab.id))

type ShellRefreshContextValue = {
  refreshKey: number
  refresh: () => void
}

const ShellRefreshContext = createContext<ShellRefreshContextValue>({
  refreshKey: 0,
  refresh: () => undefined,
})

export function useShellRefresh(): ShellRefreshContextValue {
  return useContext(ShellRefreshContext)
}

function readHashTab(): AdminTab {
  const raw = window.location.hash.replace(/^#\/?/, "").split(/[/?]/)[0]
  return TAB_IDS.has(raw as AdminTab) ? (raw as AdminTab) : "dashboard"
}

function writeHashTab(tab: AdminTab) {
  const next = `#${tab}`
  if (window.location.hash !== next) {
    window.location.hash = tab
  }
}

function NavButtons({
  tab,
  onSelect,
}: {
  tab: AdminTab
  onSelect: (next: AdminTab) => void
}) {
  const { t } = useI18n()
  return (
    <nav className="flex flex-col gap-1 p-2">
      {TABS.map((item) => {
        const Icon = item.icon
        const active = tab === item.id
        return (
          <Button
            key={item.id}
            type="button"
            variant={active ? "secondary" : "ghost"}
            className={cn(
              "w-full justify-start",
              active && "bg-sidebar-accent text-sidebar-accent-foreground"
            )}
            onClick={() => onSelect(item.id)}
          >
            <Icon />
            {t(item.labelKey)}
          </Button>
        )
      })}
    </nav>
  )
}

export function AppShell({ children }: { children: ReactNode }) {
  const { username, logout } = useAuth()
  const { t } = useI18n()
  const [tab, setTab] = useState<AdminTab>(() =>
    typeof window === "undefined" ? "dashboard" : readHashTab()
  )
  const [refreshKey, setRefreshKey] = useState(0)
  const [apiOnline, setApiOnline] = useState<boolean | null>(null)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [loggingOut, setLoggingOut] = useState(false)
  const [refreshing, setRefreshing] = useState(false)

  const current = TABS.find((item) => item.id === tab) ?? TABS[0]

  const selectTab = useCallback((next: AdminTab) => {
    setTab(next)
    writeHashTab(next)
    setMobileOpen(false)
  }, [])

  const refresh = useCallback(() => {
    setRefreshing(true)
    setRefreshKey((key) => key + 1)
    window.setTimeout(() => setRefreshing(false), 600)
  }, [])

  useEffect(() => {
    writeHashTab(tab)
    const onHashChange = () => setTab(readHashTab())
    window.addEventListener("hashchange", onHashChange)
    return () => window.removeEventListener("hashchange", onHashChange)
  }, [tab])

  useEffect(() => {
    let cancelled = false

    async function checkHealth() {
      try {
        await api<HealthResponse>("GET", "/api/health")
        if (!cancelled) {
          setApiOnline(true)
        }
      } catch {
        if (!cancelled) {
          setApiOnline(false)
        }
      }
    }

    const timer = window.setInterval(() => {
      void checkHealth()
    }, 10000)
    const start = window.setTimeout(() => {
      void checkHealth()
    }, 0)

    return () => {
      cancelled = true
      window.clearInterval(timer)
      window.clearTimeout(start)
    }
  }, [refreshKey])

  async function onLogout() {
    setLoggingOut(true)
    try {
      await logout()
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.detail || err.message
          : err instanceof Error
            ? err.message
            : t("logoutFailed")
      toast.error(`${t("logoutFailed")}: ${message}`)
    } finally {
      setLoggingOut(false)
    }
  }

  const refreshValue = useMemo(
    () => ({ refreshKey, refresh }),
    [refreshKey, refresh]
  )

  const apiLabel =
    apiOnline === null
      ? t("checkingApi")
      : apiOnline
        ? t("apiOnline")
        : t("apiOffline")

  return (
    <ShellRefreshContext.Provider value={refreshValue}>
      <div className="flex h-svh overflow-hidden bg-background text-foreground">
        <aside className="hidden h-full w-56 shrink-0 flex-col overflow-y-auto border-r border-sidebar-border bg-sidebar text-sidebar-foreground md:flex">
          <div className="flex h-14 shrink-0 items-center px-4">
            <div className="text-sm font-semibold tracking-tight">{t("brand")}</div>
          </div>
          <Separator />
          <NavButtons tab={tab} onSelect={selectTab} />
        </aside>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <header className="flex h-14 shrink-0 items-center gap-3 border-b px-4">
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="md:hidden"
              onClick={() => setMobileOpen(true)}
            >
              <MenuIcon />
              <span className="sr-only">{t("openNav")}</span>
            </Button>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium">{t(current.titleKey)}</div>
              <div className="truncate text-xs text-muted-foreground">
                {t(current.subtitleKey)}
              </div>
            </div>
            <div className="flex items-center gap-2">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={refresh}
                    disabled={refreshing}
                  >
                    <RefreshCwIcon className={refreshing ? "animate-spin" : ""} />
                    {t("refresh")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("reloadView")}</TooltipContent>
              </Tooltip>
              <ThemeToggle />
              <LocaleToggle />
              <div className="hidden items-center gap-2 sm:flex">
                <span className="max-w-32 truncate text-sm text-muted-foreground">
                  {username}
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => void onLogout()}
                  disabled={loggingOut}
                >
                  {t("logout")}
                </Button>
              </div>
              <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <span
                  className={cn(
                    "size-2 rounded-full",
                    apiOnline === true && "bg-emerald-500",
                    apiOnline === false && "bg-destructive",
                    apiOnline === null && "bg-muted-foreground"
                  )}
                />
                <span className="hidden sm:inline">{apiLabel}</span>
              </div>
            </div>
          </header>

          <main className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-4 md:p-6">
            <div key={`${tab}-${refreshKey}`}>{children}</div>
          </main>
        </div>

        <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
          <SheetContent side="left" className="w-64 p-0">
            <SheetHeader>
              <SheetTitle>{t("brand")}</SheetTitle>
            </SheetHeader>
            <NavButtons tab={tab} onSelect={selectTab} />
            <div className="mt-auto flex flex-col gap-2 p-4">
              <div className="truncate text-sm text-muted-foreground">
                {username}
              </div>
              <Button
                type="button"
                variant="outline"
                onClick={() => void onLogout()}
                disabled={loggingOut}
              >
                {t("logout")}
              </Button>
            </div>
          </SheetContent>
        </Sheet>
      </div>
    </ShellRefreshContext.Provider>
  )
}
