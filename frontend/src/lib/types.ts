export type SessionPayload = {
  authenticated: boolean
  username: string | null
  csrf_token: string | null
  setup_required?: boolean
}

export type HealthResponse = {
  status: string
  active_jobs?: number
  pending_jobs?: number
  total_jobs?: number
  max_concurrent_browsers?: number
  sub2api_configured?: boolean
  sub2api_base?: string
}

export type Sub2APIGroup = {
  id?: number | string | null
  name?: string | null
  platform?: string | null
  status?: string | null
}

export type Sub2APIGroupsResponse = {
  default_group?: string
  default_available?: boolean
  groups?: Sub2APIGroup[]
}

export type Sub2APIProbeResponse = {
  ok?: boolean
  configured?: boolean
  reachable?: boolean
  authenticated?: boolean
  latency_ms?: number | null
  base?: string
  group_count?: number
  default_group?: string
  default_available?: boolean
  error?: string | null
}

export type AdminTab = "dashboard" | "accounts" | "config" | "jobs" | "logs"
