# chatgpt-batch-relogin

批量登录 ChatGPT 账号，并在 token 失效后自动重新登录补号，把账号写入指定的 sub2api 分组。

---

## 项目名称

**chatgpt-batch-relogin**

本服务对接 **sub2api** 管理接口，完成 OpenAI OAuth 登录、token 兑换和账号入库。调用方提供邮箱、密码和可选的 2FA 密钥；服务向 sub2api 申请授权地址，在浏览器中完成登录，再把授权结果交回 sub2api，在目标分组创建 `platform=openai`、`type=oauth` 的账号。支持批量登录，以及探活失败后的自动补号。

对外提供 REST API、命令行，以及登录保护的管理后台 `/admin`。

---

## 项目功能

- **对接 sub2api 完成 OAuth 建号**：调用 sub2api 生成授权地址、兑换授权码，再按配置写入账号。默认更新已有账号的 token 等信息，保留账号上的其它数据；也可改成每次新建，或新建后删除旧账号。分组在创建账号时写入，生成授权地址时不选分组。
- **浏览器登录**：Patchright 驱动本机 Google Chrome，按页面依次处理邮箱、密码、可选 TOTP，以及工作区选择。Business/Team 或 Personal 选完后会点击 Continue。
- **补齐 sub2api 账号参数**：创建账号时写入并发、优先级、负载因子和计费倍率。随后读取该账号的 `/models`，把模型列表写成 `model_mapping` 再更新回去。并发和优先级可在管理后台配置，默认分别为 `10` 和 `1`。
- **单条与批量任务**：`POST /api/token`、`POST /api/token/batch`。凭证支持 `email----password----2fa`、`email|password|2fa`，以及带 `账号 / 密码 / 密钥` 标签的行；2FA 可选。批量提交会跳过标题、备注等非账号行。
- **管理后台**：`/admin` 需登录。可配置 sub2api、添加账号、管理已保存账号、查看任务和登录日志。界面支持中英文，以及浅色 / 深色 / 跟随系统。
- **账号档案**：按邮箱保存原始凭证、最近一次登录结果和探活状态。列表接口不返回密码、TOTP 密钥或 token。可复制原始凭证，也可导出 sub2api 格式 JSON：`{exported_at, proxies, accounts}`。导出和一键写入都会带上 `model_mapping`；旧档案如果缺模型列表，会从 sub2api 账号或 `/models` 补齐。
- **存活探测**：用已保存的 access token 请求 `https://chatgpt.com/backend-api/me`，结果记为 `alive` / `dead` / `error`。
- **后台自动探活与自动重登**：默认开启。探活间隔在配置的最小 / 最大秒数之间随机。token 失效或缺失时，用已保存凭证重新走一遍 sub2api OAuth 建号。封号、需要邮箱验证码、重试次数用尽、没有密码、或该账号已有登录任务时，不再自动重登。
- **登录日志**：可看全局日志，也可只看某个账号。失败时保存 OpenAI 页面标题、路径、可见文本和截图。日志接口不返回密码、密钥、token 或 OAuth 查询串。
- **消息通知**：支持 Webhook、企业微信群机器人和 SMTP 邮件。可勾选登录成功、登录失败、账号封禁、探活失效、自动重登。探测发送使用当前表单值，不必先保存。
- **sub2api 配置与探测**：后台可改 Base URL、管理员凭证、目标分组、回调地址、无头模式、账号并发 / 优先级，以及自动探活参数。可探测 sub2api 是否可达、管理员凭证是否有效。
- **任务持久化**：登录任务写入 `data/jobs.json`。刷新页面或重启服务后，任务列表仍在；重启前未完成的任务会标为失败。
- **管理鉴权**：浏览器使用 httpOnly 会话 Cookie，写请求还要带 `X-CSRF-Token`。脚本使用 `Authorization: Bearer` 或 `X-API-Key`。

和 sub2api 的交互顺序：

1. `POST /api/v1/admin/openai/generate-auth-url`，提交 `redirect_uri`，得到 `auth_url` 和 `session_id`。
2. 为本次任务新建临时 Chrome 配置，打开授权页，填写邮箱、密码；账号要求 2FA 时再填 TOTP。
3. 若出现 “Select a workspace”，按配置选择 Business/Team 或 Personal，再点 Continue。
4. 浏览器跳到 `SUB2API_REDIRECT_URI`（默认 `http://localhost:1455/auth/callback`）。本机不必监听该端口，浏览器上下文会拦截回调并取出 `code` / `state`。
5. `POST /api/v1/admin/openai/exchange-code`，提交 `session_id`、`code`、`state`、`redirect_uri`，得到 OpenAI token 信息。这一步只兑换 token，不会创建账号。
6. 按账号写入方式处理 sub2api 账号。默认 `update`：先按本地记下的账号 ID 或邮箱找到旧账号，再 `PUT /api/v1/admin/accounts/{id}` 写回 token 等信息；找不到才 `POST /api/v1/admin/accounts` 新建。`create` 每次都新建。`replace` 先新建，再 `DELETE` 匹配到的旧账号。
7. `GET /api/v1/admin/accounts/{id}/models` 读取模型列表，再 `PUT /api/v1/admin/accounts/{id}` 写回 `model_mapping`。新建时还会写入并发、优先级、负载因子、计费倍率。

sub2api 管理接口的管理员 API Key（`admin-...` / `adm_sc_...`）放在 `x-api-key`；管理员 JWT 放在 `Authorization: Bearer`。响应使用 `{code, message, data}` 包装。

---

## 项目部署方式

### 环境要求

- Python 3.10+
- Node.js 22+ 与 pnpm，用于构建管理后台
- Google Chrome（启动参数使用 `channel="chrome"`）。支持 macOS、Windows，以及 Linux amd64 / arm64
- 可访问的 **sub2api** 后端，以及下面两种管理员凭证之一：
  - 管理员 API Key（`admin-...` / `adm_sc_...`）或管理员 JWT，写入 `SUB2API_ADMIN_TOKEN`
  - 管理员邮箱和密码：`SUB2API_ADMIN_EMAIL` / `SUB2API_ADMIN_PASSWORD`
- 目标分组 `SUB2API_GROUP_NAME` 必须已在该 sub2api 中存在
- 无显示器的 Linux 主机需要 Xvfb，或设置 `SUB2API_HEADLESS=true`
- Chrome 临时目录默认是相对路径 `data/sub2api_profiles`，可用 `SUB2API_PROFILE_DIR` 或管理后台改到当前机器上的其他位置

### Linux 裸机安装

Debian / Ubuntu 可直接跑安装脚本。它会安装 Chrome、Xvfb、字体和系统库，创建 `.venv`，并构建管理后台：

```bash
git clone https://github.com/Laurel-rao/chatgpt-batch-relogin.git
cd chatgpt-batch-relogin
bash deploy/linux/install.sh
```

然后编辑 `.env`，导出变量后启动：

```bash
set -a && source .env && set +a
xvfb-run -a .venv/bin/uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1
```

如果要用 systemd，把仓库放到 `/opt/chatgpt-batch-relogin`，再安装 [`deploy/linux/chatgpt-batch-relogin.service`](deploy/linux/chatgpt-batch-relogin.service)：

```bash
sudo cp deploy/linux/chatgpt-batch-relogin.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now chatgpt-batch-relogin
```

### 本地安装

macOS / Linux：

```bash
git clone https://github.com/Laurel-rao/chatgpt-batch-relogin.git
cd chatgpt-batch-relogin

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
patchright install chrome

cd frontend
pnpm install
pnpm build
cd ..
```

Windows PowerShell：

```powershell
git clone https://github.com/Laurel-rao/chatgpt-batch-relogin.git
cd chatgpt-batch-relogin
powershell -ExecutionPolicy Bypass -File .\deploy\windows\install.ps1
```

也可以手动安装：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
patchright install chrome

cd frontend
pnpm install
pnpm build
cd ..
```

`.env` 不会自动加载。macOS / Linux 需要时先导出变量：

```bash
cp .env.example .env
set -a && source .env && set +a
```

Windows 可先复制 `.env.example` 为 `.env`，再运行启动脚本；脚本会把 `.env` 读进当前进程。至少配置 `SUB2API_BASE`、sub2api 管理员凭证和目标分组。全新部署第一次打开 `/admin` 会先进入初始化页。

启动服务时必须使用单进程。Windows 用启动脚本；有界面的桌面也可以直接启动。Linux 无显示器时用 Xvfb：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\start.ps1
```

```bash
uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1
# Linux 服务器：
xvfb-run -a uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1
```

打开 `http://localhost:8000/admin` 登录。接口文档在 `http://localhost:8000/docs`。

命令行取号：

```bash
python3 get_token.py "user@example.com----password----TOTPSECRET"
python3 get_token.py "user@example.com|password|TOTPSECRET"
```

Windows 把上面的 `python3` 换成 `py -3` 或 `.venv\Scripts\python.exe`。

脚本调用受保护接口时带上本服务的 API Token：

```bash
curl -s -X POST http://localhost:8000/api/token \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $ADMIN_API_TOKEN" \
  -d '{"credentials":"user@example.com----password----TOTPSECRET","sub2api_group":"codex"}'
```

返回 `job_id` 后轮询 `GET /api/job/{job_id}`，直到 `status` 为 `done` 或 `failed`。成功后账号已经写入 sub2api 目标分组。

### Docker

```bash
cp .env.example .env
# 编辑 .env 中的 SUB2API_BASE、管理员凭证和目标分组
docker compose up -d --build
```

也可以不用 Compose：

```bash
docker build -t chatgpt-batch-relogin .
docker run -p 8000:8000 \
  --shm-size=1g \
  -v "$(pwd)/data:/app/data" \
  -e SUB2API_BASE="https://your-sub2api.example" \
  -e SUB2API_ADMIN_TOKEN="admin-..." \
  -e SUB2API_GROUP_NAME="your-group" \
  -e ADMIN_PASSWORD="..." \
  -e ADMIN_API_TOKEN="..." \
  chatgpt-batch-relogin
```

镜像支持 Linux `amd64` 和 `arm64`，会构建 `frontend/`，安装对应架构的 Google Chrome 和 Xvfb，并用 `xvfb-run` 启动单进程 uvicorn。`data/` 挂成卷后，账号档案、任务、日志和管理员凭证会保留。容器必须能访问 `SUB2API_BASE`。

### 常用配置

完整示例见 [`.env.example`](.env.example)。管理后台 Config 页保存的 sub2api、通知和并发设置会写入 `data/`，重启后覆盖同名环境变量。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SUB2API_BASE` | `http://127.0.0.1:8080` | sub2api 地址 |
| `SUB2API_ADMIN_TOKEN` | 空 | sub2api 管理员 API Key 或 JWT |
| `SUB2API_ADMIN_EMAIL` / `SUB2API_ADMIN_PASSWORD` | 空 | 未设置 Token 时，用 sub2api 管理员账号登录 |
| `SUB2API_GROUP_NAME` | `codex` | 默认目标分组，必须已在 sub2api 中存在 |
| `SUB2API_REDIRECT_URI` | `http://localhost:1455/auth/callback` | 交给 sub2api 的 OAuth 回调地址 |
| `SUB2API_SELECT_BUSINESS` | `true` | 出现工作区选择时优先 Business/Team |
| `SUB2API_HEADLESS` | `false` | 是否无头运行浏览器 |
| `SUB2API_ACCOUNT_CONCURRENCY` | `10` | 写入 sub2api 账号的并发数 |
| `SUB2API_ACCOUNT_PRIORITY` | `1` | 写入 sub2api 账号的优先级 |
| `MAX_CONCURRENT_BROWSERS` | `3` | 本服务同时打开的登录浏览器上限，范围 1–10 |
| `AUTO_PROBE_ENABLED` | `true` | 是否开启后台自动探活 |
| `AUTO_PROBE_MIN_SECONDS` / `AUTO_PROBE_MAX_SECONDS` | `180` / `600` | 自动探活随机间隔 |
| `AUTO_RELOGIN_MAX_RETRIES` | `3` | 自动重登次数上限 |
| `ADMIN_USERNAME` | `admin` | 本服务管理后台用户名 |
| `ADMIN_PASSWORD` | 空 | 本服务后台密码。留空时，全新部署第一次打开 `/admin` 进入初始化页自行设置 |
| `ADMIN_API_TOKEN` | 空 | 脚本 Token。初始化完成或已有密码后，如未设置会生成并写入 `data/admin_auth.json` |
| `AUTH_COOKIE_SECURE` | `false` | HTTPS 部署时设为 `true` |

`SUB2API_ACCOUNT_CONCURRENCY` 是写入 sub2api 账号的并发，`MAX_CONCURRENT_BROWSERS` 是本服务同时登录的浏览器数量，两者不是同一个参数。

`data/` 含凭证、token、任务和管理员密钥，权限为 0600，且已被 gitignore。不要提交该目录。

---

## 项目结构

```
chatgpt-batch-relogin/
├── api.py                 # FastAPI 服务、管理接口、任务队列，并托管 /admin
├── oauth_core.py          # Patchright 登录流程和 sub2api HTTP 客户端
├── get_token.py           # 命令行入口
├── auth.py                # 本服务管理后台登录、会话 Cookie、CSRF、API Token
├── credential_parse.py    # 凭证行解析
├── account_store.py       # 本地账号档案和 sub2api JSON 导出
├── account_probe.py       # token 存活探测
├── auto_relogin.py        # 自动重登判定
├── auto_probe_runtime.py  # 后台自动探活循环
├── job_store.py           # 登录任务持久化
├── login_log.py           # 登录日志和失败截图
├── notify.py              # Webhook / 企业微信 / 邮件通知
├── browser_core.py        # 旧版 SeleniumBase 直登，API / CLI 不再使用
├── frontend/              # React + TypeScript + Vite + shadcn/ui 管理后台
├── admin_ui/              # frontend/dist 缺失时的旧版页面
├── tests/                 # pytest，sub2api 与浏览器流程使用 mock
├── data/                  # 运行时数据，gitignore，不要提交
├── .env.example
├── Dockerfile
├── docker-compose.yml
├── deploy/linux/          # Linux 安装脚本和 systemd 单元
├── deploy/windows/        # Windows 安装和启动脚本
├── requirements.txt
├── requirements-dev.txt
└── AGENTS.md
```

管理后台页面：

- **概览**：任务统计、已保存账号数、sub2api 探测、快速添加
- **账号**：筛选、探活、重新登录、复制凭证、导出 sub2api JSON
- **配置**：sub2api 后端、账号并发 / 优先级、通知、自动探活
- **任务**：登录任务和自动探活任务
- **日志**：全局或单账号登录日志，失败时可看截图和页面信息

---

## 使用问题

**打开 `/admin` 仍是旧页面，或页面空白。**  
先在 `frontend/` 执行 `pnpm build`。服务优先托管 `frontend/dist`；没有构建产物时才会回退到 `admin_ui/`。

**第一次打开没有登录密码。**  
全新部署会先进入初始化页：设置管理员用户名和密码，再填写 sub2api 地址与管理员凭证。已经初始化过的实例仍走登录页。如果环境变量里写了 `ADMIN_PASSWORD`，会直接使用该密码，不再弹出设密步骤。

**登录接口返回 401，或保存配置失败。**  
浏览器请求需要先登录本服务后台。`POST` / `PUT` / `PATCH` / `DELETE` 还要带 `X-CSRF-Token`。脚本改用本服务的 `X-API-Key` 或 `Authorization: Bearer`。

**sub2api 探测失败，或提示管理员未认证。**  
检查 `SUB2API_BASE` 是否可达，以及 `SUB2API_ADMIN_TOKEN` 或管理员邮箱密码是否正确。API Key 使用 `x-api-key`，JWT 使用 Bearer。

**提示目标分组不存在。**  
`SUB2API_GROUP_NAME` 或提交时选择的分组必须已在 sub2api 中。管理后台会列出可用的 OpenAI 分组和组合分组。默认值 `codex` 只在该分组确实存在时可用。

**任务显示成功，但 sub2api 账号没有模型或并发不对。**  
建号会先创建账号，再拉取 `/models` 并写回模型映射、并发和优先级。并发、优先级以管理后台或 `SUB2API_ACCOUNT_CONCURRENCY` / `SUB2API_ACCOUNT_PRIORITY` 为准，默认是 `10` 和 `1`。

**任务一直失败，日志停在邮箱验证码、封号或工作区选择。**  
需要邮箱验证码或账号已封禁时，任务会失败，自动重登也会停止。Business 账号出现 “Select a workspace” 是正常步骤，流程会选择工作区并点击 Continue。账号开启了 2FA 时必须提供 TOTP 密钥。

**无头模式或服务器上打不开登录页。**  
确认已安装 Google Chrome。无显示器时用 Xvfb，或设置 `SUB2API_HEADLESS=true`。无头启动会把 User-Agent 里的 `HeadlessChrome` 改成 `Chrome`。遇到验证码时，有界面的 Chrome 成功率更高。

**uvicorn 开了多个 worker 后并发失控。**  
浏览器并发上限在进程内。必须 `--workers 1`。要提高吞吐，增加容器数量，并按内存调整 `MAX_CONCURRENT_BROWSERS`。每个浏览器大约占用 300–400 MB。

**同一邮箱再次登录后，sub2api 里出现多个账号。**  
默认会更新旧账号。如果配置成了「新建」，每次成功登录都会在目标分组新建一个 OpenAI OAuth 账号。

**通知探测失败，企业微信返回 93000。**  
Webhook 地址无效，或机器人已不在群里。探测会使用当前表单内容；完整 URL 和单独的 key 都可以。

**重启后任务还在，但进行中的任务变成失败。**  
任务列表会从 `data/jobs.json` 恢复，默认保留 7 天。可用 `JOB_TTL_SECONDS` 调整。重启时仍为 pending / running 的任务会标记为失败，需要重新提交。

**换到 Windows、Linux 或容器后，Chrome 临时目录不可用。**  
不要保存另一台机器上的绝对路径。默认使用相对目录 `data/sub2api_profiles`。如果旧配置里还留着家目录或 `/tmp` 下的旧路径，服务会回退到这个默认目录。

**Linux 上 Chrome 起不来，或缺共享库。**  
先跑 `bash deploy/linux/install.sh`，确认 `google-chrome --version` 可用。无显示器时用 `xvfb-run`，或设置 `SUB2API_HEADLESS=true`。Docker 需要 `--shm-size=1g`，否则 Chrome 容易因 `/dev/shm` 太小崩溃。

**Windows 上提示找不到 Chrome，或脚本无法执行。**  
先安装 Google Chrome，再运行 `deploy\windows\install.ps1`。如果 PowerShell 拦截脚本，使用 `powershell -ExecutionPolicy Bypass -File ...`。本服务通过 `channel="chrome"` 启动本机 Chrome，不使用 Linux 的 Xvfb。

**`.env` 改了却不生效。**  
本服务不自动读取 `.env`。导出变量后再启动，或在管理后台 Config 页保存。后台已保存的 sub2api 配置优先于环境变量。
