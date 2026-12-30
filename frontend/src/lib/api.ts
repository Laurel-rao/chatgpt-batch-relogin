const API_PREFIX = "/api"
const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"])

let csrfToken = ""
let unauthorizedHandler: (() => void) | null = null

export class ApiError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail ? `HTTP ${status}: ${detail}` : `HTTP ${status}`)
    this.name = "ApiError"
    this.status = status
    this.detail = detail
  }
}

export function getCsrfToken(): string {
  return csrfToken
}

export function setCsrfToken(token: string | null | undefined): void {
  csrfToken = token ? String(token) : ""
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

export function resolveApiPath(path: string): string {
  if (path.startsWith("http://") || path.startsWith("https://")) {
    return path
  }
  if (path === API_PREFIX || path.startsWith(`${API_PREFIX}/`)) {
    return path
  }
  return path.startsWith("/") ? `${API_PREFIX}${path}` : `${API_PREFIX}/${path}`
}

export function parseApiDetail(payload: unknown): string {
  if (!payload || typeof payload !== "object") {
    return ""
  }
  const record = payload as Record<string, unknown>
  const detail = record.detail ?? record.message ?? record.error ?? ""
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === "object") {
          const entry = item as Record<string, unknown>
          return String(entry.msg || entry.message || JSON.stringify(item))
        }
        return String(item)
      })
      .join("; ")
  }
  if (typeof detail === "string") {
    return detail
  }
  return detail ? JSON.stringify(detail) : ""
}

export async function readErrorDetail(res: Response): Promise<string> {
  try {
    return parseApiDetail(await res.json())
  } catch {
    return ""
  }
}

function isLoginPath(path: string): boolean {
  const resolved = resolveApiPath(path)
  return resolved === "/api/auth/login" || resolved.startsWith("/api/auth/login?")
}

export async function apiFetch(
  path: string,
  options: RequestInit = {}
): Promise<Response> {
  const method = String(options.method || "GET").toUpperCase()
  const headers = new Headers(options.headers)
  if (
    options.body !== undefined &&
    options.body !== null &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json")
  }
  if (MUTATING_METHODS.has(method) && csrfToken) {
    headers.set("X-CSRF-Token", csrfToken)
  }

  const res = await fetch(resolveApiPath(path), {
    ...options,
    method,
    headers,
    credentials: "include",
  })

  if (res.status === 401 && !isLoginPath(path)) {
    unauthorizedHandler?.()
  }

  return res
}

export async function api<T = unknown>(
  method: string,
  path: string,
  body?: unknown
): Promise<T> {
  const opts: RequestInit = { method }
  if (body !== undefined) {
    opts.body = JSON.stringify(body)
  }
  const res = await apiFetch(path, opts)
  if (!res.ok) {
    const detail = await readErrorDetail(res)
    throw new ApiError(res.status, detail || res.statusText)
  }
  const text = await res.text()
  return (text ? JSON.parse(text) : {}) as T
}
