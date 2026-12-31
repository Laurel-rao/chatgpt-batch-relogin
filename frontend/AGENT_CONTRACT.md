# Admin UI rewrite contract

Stack: official shadcn/ui + React + TypeScript + Vite + Tailwind. App lives in `frontend/`. Vite `base` is `/admin/`. JSON APIs stay on the FastAPI backend under `/api`.

## Auth
- `GET /api/auth/session` → `{authenticated, username, csrf_token}`
- `POST /api/auth/login` `{username, password}` → sets cookie `c2t_session`, returns `{authenticated, username, csrf_token}`
- `POST /api/auth/logout`
- All fetches use `credentials: "include"`
- Mutating requests send `X-CSRF-Token`
- 401 returns the user to login

## API paths used by the UI
Prefix every call with `/api`. Do not send `save_to_proxy` from the UI.

- `GET /api/health`
- `GET /api/admin/cliproxy/status`
- `POST /api/admin/cliproxy/{start|restart|stop|enable}`
- `GET|PUT|PATCH /api/admin/config`
- `GET|PUT /api/admin/sub2api/config`
- `GET /api/admin/sub2api/groups`
- `GET /api/admin/saved-accounts`
- `GET /api/admin/saved-accounts/{id}/credentials`
- `GET /api/admin/saved-accounts/{id}/export`
- `POST /api/admin/saved-accounts/{id}/write`
- `POST /api/admin/saved-accounts/write-all`
- `POST /api/admin/saved-accounts/{id}/probe`
- `POST /api/admin/saved-accounts/probe-all`
- `DELETE /api/admin/saved-accounts/{id}`
- `POST /api/token` `{credentials, sub2api_group?}`
- `POST /api/token/batch` `{credentials, sub2api_group?}`
- `GET /api/jobs`
- `GET|DELETE /api/job/{job_id}`

## Shared modules the shell agent owns
- `@/lib/api` exports `api(method, path, body?)`, `apiFetch`, `ApiError`
- `@/lib/auth` exports session helpers / `useAuth`
- `@/components/app-shell` authenticated layout
- `@/components/group-select` OpenAI + composite active groups
- `@/pages/login-page`

## Page modules other agents own
- `@/pages/dashboard-page` export `DashboardPage`
- `@/pages/accounts-page` export `AccountsPage`
- `@/pages/config-page` export `ConfigPage`
- `@/pages/jobs-page` export `JobsPage`

## Behavior that must stay
- Group picker includes active OpenAI and composite groups
- Jobs show `job.error` inline; error details are fetched by `job_id`
- Account list never displays raw password / TOTP / tokens; Copy Creds and Export JSON fetch dedicated endpoints
- UI token jobs omit `save_to_proxy`
- Do not print secrets
