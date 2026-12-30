/* =============================================================================
   app.js — Admin Dashboard Application Logic
   ============================================================================= */

const API = '/api';  // JSON APIs live under /api; UI stays at /admin

// ── State ────────────────────────────────────────────────────────────────────

let jobPollInterval = null;
let proxyStatusInterval = null;
let healthInterval = null;
let sub2apiConfigInterval = null;
let csrfToken = '';
let currentUsername = '';
let dashboardActive = false;
let uiBound = false;

const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

// ── Utility: API calls ────────────────────────────────────────────────────────

function parseApiDetail(payload) {
  if (!payload) return '';
  const detail = payload.detail ?? payload.message ?? payload.error ?? '';
  if (Array.isArray(detail)) {
    return detail.map(item => item.msg || item.message || JSON.stringify(item)).join('; ');
  }
  return typeof detail === 'string' ? detail : (detail ? JSON.stringify(detail) : '');
}

async function readErrorDetail(res) {
  try {
    return parseApiDetail(await res.json());
  } catch {
    return '';
  }
}

function handleUnauthorized() {
  csrfToken = '';
  currentUsername = '';
  showLoginScreen();
}

async function apiFetch(path, options = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body !== undefined && !headers['Content-Type'] && !headers['content-type']) {
    headers['Content-Type'] = 'application/json';
  }
  if (MUTATING_METHODS.has(method) && csrfToken) {
    headers['X-CSRF-Token'] = csrfToken;
  }
  const res = await fetch(API + path, {
    ...options,
    method,
    headers,
    credentials: 'include',
  });
  if (res.status === 401 && !path.startsWith('/auth/login')) {
    handleUnauthorized();
  }
  return res;
}

async function api(method, path, body = undefined) {
  const opts = { method };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await apiFetch(path, opts);
  if (!res.ok) {
    const detail = await readErrorDetail(res);
    throw new Error(`HTTP ${res.status}: ${detail || res.statusText}`);
  }
  const text = await res.text();
  return text ? JSON.parse(text) : {};
}

// ── Auth ──────────────────────────────────────────────────────────────────────

function setLoginError(message) {
  const el = document.getElementById('login-error');
  if (!el) return;
  if (message) {
    el.hidden = false;
    el.textContent = message;
  } else {
    el.hidden = true;
    el.textContent = '';
  }
}

function showLoginScreen(message) {
  stopPolling();
  dashboardActive = false;
  const app = document.getElementById('app');
  const login = document.getElementById('login-screen');
  if (app) app.hidden = true;
  if (login) login.hidden = false;
  const usernameEl = document.getElementById('session-username');
  if (usernameEl) usernameEl.textContent = '';
  const passwordEl = document.getElementById('login-password');
  if (passwordEl) passwordEl.value = '';
  if (message) setLoginError(message);
  closeModal();
  // Do not leave previously entered credentials or secret inputs in the DOM
  // once the admin session ends.
  for (const id of ['quick-creds', 'acc-creds', 'sb-admin-token', 'sb-admin-password', 'cfg-secret-key']) {
    const input = document.getElementById(id);
    if (input) input.value = '';
  }
}

function showDashboard(username) {
  currentUsername = username || currentUsername || '';
  const app = document.getElementById('app');
  const login = document.getElementById('login-screen');
  if (login) login.hidden = true;
  if (app) app.hidden = false;
  const usernameEl = document.getElementById('session-username');
  if (usernameEl) usernameEl.textContent = currentUsername;
  setLoginError('');
  dashboardActive = true;
}

function applySession(data) {
  csrfToken = data && data.csrf_token ? String(data.csrf_token) : '';
  currentUsername = data && data.username ? String(data.username) : '';
}

async function checkSession() {
  try {
    const res = await apiFetch('/auth/session', { method: 'GET' });
    if (!res.ok) {
      showLoginScreen();
      return false;
    }
    const data = await res.json();
    if (!data || data.authenticated !== true) {
      csrfToken = '';
      currentUsername = '';
      showLoginScreen();
      return false;
    }
    applySession(data);
    showDashboard(currentUsername);
    startDashboard();
    return true;
  } catch {
    showLoginScreen('Unable to check session. Please sign in.');
    return false;
  }
}

async function submitLogin(event) {
  if (event) event.preventDefault();
  const username = (document.getElementById('login-username')?.value || '').trim();
  const password = document.getElementById('login-password')?.value || '';
  if (!username || !password) {
    setLoginError('Enter username and password.');
    return;
  }
  setLoginError('');
  setLoading('login-btn', true);
  try {
    const res = await apiFetch('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    });
    if (!res.ok) {
      const detail = await readErrorDetail(res);
      setLoginError(detail || 'Invalid username or password.');
      return;
    }
    const data = await res.json().catch(() => ({}));
    applySession({
      csrf_token: data.csrf_token,
      username: data.username || username,
    });
    if (!csrfToken) {
      const sessionRes = await apiFetch('/auth/session', { method: 'GET' });
      if (sessionRes.ok) {
        const session = await sessionRes.json().catch(() => ({}));
        if (session && session.authenticated === true) applySession(session);
      }
    }
    showDashboard(currentUsername || username);
    startDashboard();
  } catch (e) {
    setLoginError(e.message || 'Login failed.');
  } finally {
    setLoading('login-btn', false);
  }
}

async function logout() {
  try {
    await api('POST', '/auth/logout', {});
  } catch (e) {
    // Do not pretend the user is logged out if the server could not clear the
    // httpOnly cookie. A 401 has already returned the UI to the login screen.
    toast(`Logout failed: ${e.message}`, 'error');
    return;
  }
  csrfToken = '';
  currentUsername = '';
  showLoginScreen();
}

// ── Utility: UI helpers ───────────────────────────────────────────────────────

function toast(msg, type = 'info') {
  const container = document.getElementById('toast-container');
  const el = document.createElement('div');
  el.className = `toast toast-${type}`;
  const icon = { success: '✓', error: '✕', info: 'ℹ', warning: '⚠' }[type] || 'ℹ';
  el.innerHTML = `<span style="font-size:15px;flex-shrink:0">${icon}</span><span>${msg}</span>`;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transform = 'translateX(100%)';
    el.style.transition = 'all 0.25s';
    setTimeout(() => el.remove(), 260);
  }, 3500);
}

function setLoading(btnId, loading) {
  const btn = document.getElementById(btnId);
  if (!btn) return;
  btn.disabled = loading;
  if (loading) {
    btn._orig = btn.innerHTML;
    btn.innerHTML = '<div class="spinner" style="width:14px;height:14px;border-width:2px"></div> Loading…';
  } else {
    btn.innerHTML = btn._orig || btn.innerHTML;
  }
}

function fmt(date) {
  if (!date) return '—';
  return new Date(date * 1000).toLocaleString();
}

function elapsed(ts) {
  if (!ts) return '';
  const sec = Math.floor((Date.now() / 1000) - ts);
  if (sec < 60) return `${sec}s ago`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`;
  return `${Math.floor(sec / 3600)}h ago`;
}

function statusBadge(status) {
  const cls = {
    done: 'badge-done', running: 'badge-running', pending: 'badge-pending',
    failed: 'badge-failed', active: 'badge-active',
    success: 'badge-done', alive: 'badge-active',
    dead: 'badge-failed', error: 'badge-failed',
    unknown: 'badge-disabled',
  }[status] || 'badge-disabled';
  return `<span class="status-badge ${cls}">${status}</span>`;
}

function closeModal() {
  document.getElementById('modal-backdrop').classList.remove('open');
  const title = document.getElementById('modal-title');
  if (title) title.textContent = 'Job Details';
  const body = document.getElementById('modal-body');
  if (body) body.replaceChildren();
}

function openModal(title, bodyHtml) {
  document.getElementById('modal-title').textContent = title;
  document.getElementById('modal-body').innerHTML = bodyHtml;
  document.getElementById('modal-backdrop').classList.add('open');
}

// ── Tab switching ─────────────────────────────────────────────────────────────

const TAB_TITLES = {
  dashboard: ['Dashboard', 'Overview of your auth retrieval system'],
  accounts: ['Accounts', 'Manage saved ChatGPT accounts, credentials and exports'],
  config: ['Config Editor', 'Manage sub2api and CliProxyAPI configuration'],
  jobs: ['Token Jobs', 'Live view of token retrieval jobs'],
};

function switchTab(name) {
  document.querySelectorAll('.tab-content').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));

  document.getElementById(`tab-${name}`).classList.add('active');
  document.getElementById(`nav-${name}`).classList.add('active');

  const [title, subtitle] = TAB_TITLES[name] || [name, ''];
  document.getElementById('page-title').textContent = title;
  document.getElementById('page-subtitle').textContent = subtitle;

  // Load tab data
  if (name === 'accounts') loadSavedAccounts();
  if (name === 'config') {
    loadConfig();
    loadSub2APIConfigForm();
  }
  if (name === 'jobs') loadJobs();
}

// ── Dashboard ─────────────────────────────────────────────────────────────────

async function loadHealth() {
  try {
    const data = await api('GET', '/health');
    document.getElementById('stat-active').textContent = data.active_jobs ?? '—';
    document.getElementById('stat-pending').textContent = data.pending_jobs ?? '—';
    document.getElementById('badge-jobs').textContent = (data.active_jobs || 0) + (data.pending_jobs || 0);

    const apiDot = document.getElementById('api-dot');
    apiDot.className = 'status-dot status-ok';
    document.getElementById('api-status-text').textContent = 'API Online';
  } catch {
    const apiDot = document.getElementById('api-dot');
    apiDot.className = 'status-dot status-error';
    document.getElementById('api-status-text').textContent = 'API Offline';
  }
}

async function loadProxyStatus() {
  try {
    const data = await api('GET', '/admin/cliproxy/status');
    const dot = document.getElementById('proxy-dot');
    const text = document.getElementById('proxy-status-text');
    const statVal = document.getElementById('stat-proxy');

    if (data.running) {
      dot.className = 'status-dot status-active';
      text.textContent = 'running';
      statVal.textContent = 'Running';
      statVal.style.color = 'var(--success)';
    } else {
      dot.className = 'status-dot status-error';
      text.textContent = data.active || 'stopped';
      statVal.textContent = data.active || 'Stopped';
      statVal.style.color = 'var(--danger)';
    }
  } catch {
    document.getElementById('proxy-dot').className = 'status-dot status-warning';
    document.getElementById('proxy-status-text').textContent = 'unknown';
    document.getElementById('stat-proxy').textContent = 'Unknown';
  }
}

async function loadSub2APIConfig() {
  try {
    const cfg = await api('GET', '/admin/sub2api/config');
    const el = document.getElementById('stat-sub2api');
    const configured = cfg.has_admin_token || cfg.has_admin_credentials;
    el.textContent = configured ? 'Configured' : 'Not Configured';
    el.style.color = configured ? 'var(--success)' : 'var(--danger)';
  } catch (e) {
    document.getElementById('stat-sub2api').textContent = 'Unknown';
    document.getElementById('stat-sub2api').style.color = 'var(--danger)';
  }
}

async function loadSub2APIGroups() {
  const selects = ['quick-group', 'acc-group']
    .map(id => document.getElementById(id))
    .filter(Boolean);
  if (!selects.length) return;
  try {
    const data = await api('GET', '/admin/sub2api/groups');
    // Same rule as sub2api's account form: same-platform groups plus composite
    // groups (composite groups can schedule accounts of any concrete platform).
    const groups = (data.groups || []).filter(g =>
      ((g.platform || 'openai') === 'openai' || g.platform === 'composite') &&
      (!g.status || g.status === 'active')
    );
    const names = groups.map(g => g.name);
    const fallback = data.default_available && names.includes(data.default_group)
      ? data.default_group
      : (names[0] || '');
    selects.forEach(sel => {
      const prev = sel.value;
      sel.innerHTML = groups.length
        ? groups.map(g => `<option value="${escHtml(g.name)}">${escHtml(g.name)}</option>`).join('')
        : '<option value="">No OpenAI group found</option>';
      sel.value = (prev && names.includes(prev)) ? prev : fallback;
    });
  } catch (e) {
    // Keep the placeholder option; submitting without a group uses the server default.
  }
}

async function loadConfigSummary() {
  try {
    const cfg = await api('GET', '/admin/config');
    const el = document.getElementById('config-summary');
    if (!cfg || Object.keys(cfg).length === 0) {
      el.innerHTML = '<p style="color:var(--text-muted);font-size:13px">No config found.</p>';
      return;
    }
    const keys = [
      ['host', 'Host'],
      ['port', 'Port'],
      ['auth-dir', 'Auth Dir'],
      ['request-retry', 'Retries'],
      ['codex-instructions-enabled', 'Codex Instructions'],
    ];
    el.innerHTML = keys.map(([k, label]) =>
      `<div class="config-item">
        <div class="config-item-label">${label}</div>
        <div class="config-item-value">${cfg[k] !== undefined ? String(cfg[k]) : '—'}</div>
      </div>`
    ).join('');

    // API keys count
    const keysCount = (cfg['api-keys'] || []).length;
    el.innerHTML += `<div class="config-item">
      <div class="config-item-label">API Keys</div>
      <div class="config-item-value">${keysCount} key${keysCount !== 1 ? 's' : ''}</div>
    </div>`;

    // Accounts count for stat
    const accs = await api('GET', '/admin/accounts');
    document.getElementById('stat-accounts').textContent = accs.length;
    document.getElementById('badge-accounts').textContent = accs.length;
  } catch (e) {
    document.getElementById('config-summary').innerHTML =
      `<p style="color:var(--danger);font-size:13px">Error: ${e.message}</p>`;
  }
}

// ── Credential Parser (auto-detect ---- or |, multi-line) ───────────────────

function parseCredentialLines(raw) {
  const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  const valid = [];
  const invalid = [];

  lines.forEach((line, idx) => {
    let sep = null;
    if (line.includes('----')) sep = '----';
    else if (line.includes('|')) sep = '|';

    if (!sep) {
      invalid.push({ lineNum: idx + 1, line });
      return;
    }

    const first = line.indexOf(sep);
    const email = line.slice(0, first).trim();
    const rest = line.slice(first + sep.length);
    const second = rest.indexOf(sep);
    const password = (second === -1 ? rest : rest.slice(0, second)).trim();
    const totp = (second === -1 ? '' : rest.slice(second + sep.length)).trim();

    if (!email || !password) {
      invalid.push({ lineNum: idx + 1, line });
      return;
    }
    valid.push({ email, password, totp, sep });
  });

  return { valid, invalid, total: lines.length };
}

function updateCredsPreview(textareaId, hintId, defaultHtml) {
  const el = document.getElementById(textareaId);
  const hint = document.getElementById(hintId);
  if (!el || !hint) return;
  const raw = el.value.trim();
  if (!raw) {
    hint.innerHTML = defaultHtml;
    hint.style.color = '';
    return;
  }
  const { valid, invalid } = parseCredentialLines(raw);
  const with2fa = valid.filter(v => v.totp).length;
  if (valid.length === 0) {
    hint.textContent = 'No account lines detected. Notes and headers are ignored.';
    hint.style.color = 'var(--danger)';
  } else {
    const skipped = invalid.length > 0 ? `, ignored ${invalid.length} non-account line${invalid.length === 1 ? '' : 's'}` : '';
    hint.textContent = `Detected ${valid.length} account${valid.length !== 1 ? 's' : ''} (${with2fa} with 2FA)${skipped}`;
    hint.style.color = 'var(--success)';
  }
}

// ── Quick Add (Dashboard) ─────────────────────────────────────────────────────

async function submitQuickAdd() {
  const creds = document.getElementById('quick-creds').value.trim();
  const group = (document.getElementById('quick-group')?.value || '').trim();
  if (!creds) { toast('Enter credentials first', 'warning'); return; }

  const { valid } = parseCredentialLines(creds);
  if (valid.length === 0) {
    toast('No account lines detected', 'warning');
    return;
  }
  const credentials = valid.map(item => [item.email, item.password, item.totp].filter(Boolean).join(item.sep)).join('\n');

  setLoading('quick-add-btn', true);
  try {
    const payload = { credentials };
    if (group) payload.sub2api_group = group;
    if (valid.length === 1) {
      const job = await api('POST', '/token', payload);
      toast(`Job submitted: ${job.job_id.slice(0, 8)}…`, 'success');
    } else {
      const res = await api('POST', '/token/batch', payload);
      toast(`Submitted ${res.count} jobs`, 'success');
    }
    document.getElementById('quick-creds').value = '';
    updateCredsPreview('quick-creds', 'quick-creds-hint', 'Auto-detects <code>----</code> or <code>|</code> per line (Cmd/Ctrl+Enter to submit)');
    switchTab('jobs');
    startJobPolling();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  } finally {
    setLoading('quick-add-btn', false);
  }
}

// ── Service actions ───────────────────────────────────────────────────────────

async function serviceAction(action) {
  const output = document.getElementById('service-output');
  output.style.display = 'block';
  output.textContent = `Sending ${action}…`;
  try {
    let endpoint = `/admin/cliproxy/${action}`;
    const data = await api('POST', endpoint);
    const msg = data.status || data.stderr || JSON.stringify(data);
    output.textContent = `[${action}] ${msg}`;
    if (data.status && !['error'].includes(data.status)) {
      toast(`Service ${action}: ${data.status}`, 'success');
    } else {
      toast(`Service ${action} failed: ${data.stderr || data.error || ''}`, 'error');
    }
    setTimeout(loadProxyStatus, 1000);
  } catch (e) {
    output.textContent = `Error: ${e.message}`;
    toast(`Error: ${e.message}`, 'error');
  }
}

// ── Accounts Tab ──────────────────────────────────────────────────────────────

function pad2(value) {
  return String(value).padStart(2, '0');
}

function exportTimestamp() {
  const d = new Date();
  return `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}${pad2(d.getHours())}${pad2(d.getMinutes())}${pad2(d.getSeconds())}`;
}

function downloadJsonFile(filename, data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function fetchSavedAccountExport(savedId) {
  const res = await apiFetch(`/admin/saved-accounts/${encodeURIComponent(savedId)}/export`);
  if (!res.ok) {
    const detail = await readErrorDetail(res);
    throw new Error(`HTTP ${res.status}: ${detail || res.statusText}`);
  }
  return res.json();
}

async function copySavedAccountJson(savedId) {
  try {
    const payload = await fetchSavedAccountExport(savedId);
    copyText(JSON.stringify(payload, null, 2));
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function exportSavedAccountJson(savedId, email) {
  try {
    const payload = await fetchSavedAccountExport(savedId);
    const base = String(email || 'account').replace(/[^A-Za-z0-9._-]/g, '_').slice(0, 40);
    downloadJsonFile(`sub2api-account-${base}-${exportTimestamp()}.json`, payload);
    toast('sub2api JSON exported', 'success');
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

function formatTokenExpiry(unixSeconds) {
  if (!unixSeconds) return '—';
  return new Date(unixSeconds * 1000).toLocaleString();
}

function formatSavedAt(acc) {
  if (acc.saved_at_ts) return new Date(acc.saved_at_ts * 1000).toLocaleString();
  return acc.saved_at || '—';
}

async function loadSavedAccounts() {
  const wrap = document.getElementById('accounts-table-wrap');
  if (!wrap) return;
  wrap.innerHTML = '<div class="loading-state"><div class="spinner"></div><span>Loading…</span></div>';
  try {
    const data = await api('GET', '/admin/saved-accounts');
    const accounts = data.accounts || [];
    const statEl = document.getElementById('stat-accounts');
    const badgeEl = document.getElementById('badge-accounts');
    if (statEl) statEl.textContent = accounts.length;
    if (badgeEl) badgeEl.textContent = accounts.length;

    if (!accounts.length) {
      wrap.innerHTML = `<div class="empty-state">
        <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>
          <circle cx="9" cy="7" r="4"/>
        </svg>
        <p>No accounts yet. Add email / password / 2FA above — the credentials and login result are saved here automatically.</p>
      </div>`;
      return;
    }

    const rows = accounts.map(acc => {
      const savedId = escJs(acc.id || '');
      const email = escJs(acc.email || '');
      const groupName = escJs(acc.sub2api_group_name || '');
      const probe = acc.probe || {};
      const loginStatus = acc.login_status || 'unknown';
      const hasLogin = !!acc.has_login;
      const credsInfo = [
        acc.has_password ? 'password saved' : 'no password',
        acc.has_totp ? '2FA saved' : 'no 2FA secret',
      ].join(' · ');
      const accountLabel = acc.sub2api_account_id != null
        ? `sub2api #${escHtml(acc.sub2api_account_id)}`
        : '—';
      const groupLabel = acc.sub2api_group_name
        ? escHtml(acc.sub2api_group_name) + (acc.sub2api_group_id != null ? ` (#${escHtml(acc.sub2api_group_id)})` : '')
        : (acc.sub2api_group_id != null ? `#${escHtml(acc.sub2api_group_id)}` : '—');
      const loginDetail = acc.login_error
        ? `<div class="job-error">${escHtml(acc.login_error)}</div>`
        : (acc.last_login_at_ts
            ? `<div class="job-meta">${escHtml(new Date(acc.last_login_at_ts * 1000).toLocaleString())}</div>`
            : '');
      const checkedAt = probe.checked_at_ts
        ? new Date(probe.checked_at_ts * 1000).toLocaleString()
        : '';
      const probeDetail = probe.message
        ? `<div class="job-meta">${escHtml(probe.message)}${probe.latency_ms != null ? ` · ${escHtml(probe.latency_ms)} ms` : ''}${checkedAt ? ` · ${escHtml(checkedAt)}` : ''}</div>`
        : (checkedAt ? `<div class="job-meta">${escHtml(checkedAt)}</div>` : '');
      const loginGroupArg = groupName ? `'${groupName}'` : "''";
      return `
        <tr>
          <td class="td-primary">${escHtml(acc.email || '—')}<div class="job-meta">${escHtml(credsInfo)}</div></td>
          <td>${accountLabel}<div class="job-meta">${groupLabel}</div></td>
          <td>${hasLogin ? escHtml(acc.plan_type || 'openai') : '—'}<div class="job-meta">exp ${escHtml(formatTokenExpiry(acc.expires_at))}</div></td>
          <td>${statusBadge(loginStatus)}${loginDetail}</td>
          <td>${statusBadge(probe.status || 'unknown')}${probeDetail}</td>
          <td>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button class="btn btn-success btn-sm" id="probe-${savedId}" onclick="probeSavedAccount('${savedId}')">Probe</button>
              <button class="btn btn-ghost btn-sm" onclick="reloginSavedAccount('${savedId}', ${loginGroupArg})">Login</button>
              ${hasLogin ? `<button class="btn btn-ghost btn-sm" onclick="copySavedAccountJson('${savedId}')">Copy JSON</button>` : ''}
              ${hasLogin ? `<button class="btn btn-ghost btn-sm" onclick="exportSavedAccountJson('${savedId}', '${email}')">Export JSON</button>` : ''}
              <button class="btn btn-ghost btn-sm" onclick="copySavedCredentials('${savedId}')">Copy Creds</button>
              <button class="btn btn-danger btn-sm" onclick="deleteSavedAccount('${savedId}')">Delete</button>
            </div>
          </td>
        </tr>`;
    }).join('');

    wrap.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>Email / Credentials</th><th>sub2api Account</th><th>Token</th><th>Last Login</th><th>Liveness</th><th>Actions</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  } catch (e) {
    wrap.innerHTML = `<div class="empty-state"><p style="color:var(--danger)">Error: ${escHtml(e.message)}</p></div>`;
  }
}

async function deleteSavedAccount(savedId) {
  if (!confirm('Delete this saved account and its login info? The sub2api account itself is not affected.')) return;
  try {
    await api('DELETE', `/admin/saved-accounts/${encodeURIComponent(savedId)}`);
    toast('Saved account deleted', 'info');
    loadSavedAccounts();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function copySavedCredentials(savedId) {
  try {
    const creds = await api('GET', `/admin/saved-accounts/${encodeURIComponent(savedId)}/credentials`);
    copyText(creds.credentials_line || `${creds.email || ''}----${creds.password || ''}${creds.totp_secret ? `----${creds.totp_secret}` : ''}`);
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function probeSavedAccount(savedId) {
  const btn = document.getElementById('probe-' + savedId);
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Probing…';
  }
  try {
    const res = await api('POST', `/admin/saved-accounts/${encodeURIComponent(savedId)}/probe`, {});
    const probe = res.probe || {};
    const alive = probe.status === 'alive';
    toast(alive ? 'Alive ✓ — token is valid' : `${probe.status || 'error'}: ${probe.message || ''}`, alive ? 'success' : 'warning');
    await loadSavedAccounts();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Probe';
    }
  }
}

async function probeAllSavedAccounts() {
  const btn = document.getElementById('probe-all-btn');
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Probing…';
  }
  try {
    const res = await api('POST', '/admin/saved-accounts/probe-all', {});
    const results = res.results || [];
    const alive = results.filter(r => r.probe && r.probe.status === 'alive').length;
    toast(`Probed ${results.length} account(s): ${alive} alive`, 'info');
    await loadSavedAccounts();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Probe All';
    }
  }
}

async function reloginSavedAccount(savedId, savedGroup) {
  try {
    const creds = await api('GET', `/admin/saved-accounts/${encodeURIComponent(savedId)}/credentials`);
    const group = (savedGroup || (document.getElementById('acc-group')?.value || '')).trim();
    const payload = {
      email: creds.email,
      password: creds.password,
      totp_secret: creds.totp_secret || '',
    };
    if (group) payload.sub2api_group = group;
    const job = await api('POST', '/token', payload);
    toast(`Job started: ${job.job_id.slice(0, 8)}… — polling for result`, 'info');
    switchTab('jobs');
    startJobPolling();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function submitAddAccount() {
  const creds = document.getElementById('acc-creds').value.trim();
  const group = (document.getElementById('acc-group')?.value || '').trim();

  if (!creds) { toast('Enter at least one account', 'warning'); return; }

  const { valid } = parseCredentialLines(creds);
  if (valid.length === 0) {
    toast('No account lines detected', 'warning');
    return;
  }
  const credentials = valid.map(item => [item.email, item.password, item.totp].filter(Boolean).join(item.sep)).join('\n');

  setLoading('acc-add-btn', true);
  try {
    const payload = { credentials };
    if (group) payload.sub2api_group = group;
    if (valid.length === 1) {
      const job = await api('POST', '/token', payload);
      toast(`Job started: ${job.job_id.slice(0, 8)}… — polling for result`, 'info');
    } else {
      const res = await api('POST', '/token/batch', payload);
      toast(`Submitted ${res.count} login jobs — polling for results`, 'info');
    }
    document.getElementById('acc-creds').value = '';
    updateCredsPreview('acc-creds', 'acc-creds-preview', 'One account per line. Auto-detects <code>email----password----2fa</code> and <code>email|password|2fa</code> (2FA optional).');
    switchTab('jobs');
    startJobPolling();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  } finally {
    setLoading('acc-add-btn', false);
  }
}

// ── Config Tab ────────────────────────────────────────────────────────────────

async function loadSub2APIConfigForm() {
  try {
    const cfg = await api('GET', '/admin/sub2api/config');
    document.getElementById('sb-base').value = cfg.base || '';
    document.getElementById('sb-group').value = cfg.group_name || '';
    document.getElementById('sb-redirect').value = cfg.redirect_uri || '';
    document.getElementById('sb-profile-dir').value = cfg.profile_dir || '';
    document.getElementById('sb-admin-email').value = cfg.admin_email || '';
    document.getElementById('sb-select-business').checked = !!cfg.select_business;
    document.getElementById('sb-headless').checked = !!cfg.headless;
    document.getElementById('sb-clear-token').checked = false;
    document.getElementById('sb-clear-password').checked = false;

    const tokenInput = document.getElementById('sb-admin-token');
    tokenInput.value = '';
    tokenInput.placeholder = cfg.has_admin_token
      ? 'Saved — leave blank to keep'
      : 'Not set';
    const passwordInput = document.getElementById('sb-admin-password');
    passwordInput.value = '';
    passwordInput.placeholder = cfg.has_admin_password
      ? 'Saved — leave blank to keep'
      : 'Not set';
    const pathEl = document.getElementById('sb-config-path');
    if (pathEl) pathEl.textContent = cfg.config_path || 'data/sub2api_config.json';

    const groupList = document.getElementById('sb-group-list');
    if (groupList) {
      try {
        const data = await api('GET', '/admin/sub2api/groups');
        const groups = (data.groups || []).filter(g =>
          ((g.platform || 'openai') === 'openai' || g.platform === 'composite') &&
          (!g.status || g.status === 'active')
        );
        groupList.innerHTML = groups
          .map(g => `<option value="${escHtml(g.name)}">${escHtml(g.platform)}</option>`)
          .join('');
      } catch (e) {
        groupList.innerHTML = '';
      }
    }
  } catch (e) {
    toast(`Error loading sub2api config: ${e.message}`, 'error');
  }
}

async function saveSub2APIConfig() {
  const payload = {
    base: document.getElementById('sb-base').value.trim(),
    group_name: document.getElementById('sb-group').value.trim(),
    redirect_uri: document.getElementById('sb-redirect').value.trim(),
    select_business: document.getElementById('sb-select-business').checked,
    headless: document.getElementById('sb-headless').checked,
    profile_dir: document.getElementById('sb-profile-dir').value.trim(),
    admin_email: document.getElementById('sb-admin-email').value.trim(),
    clear_admin_token: document.getElementById('sb-clear-token').checked,
    clear_admin_password: document.getElementById('sb-clear-password').checked,
  };
  const token = document.getElementById('sb-admin-token').value.trim();
  if (token) payload.admin_token = token;
  const password = document.getElementById('sb-admin-password').value;
  if (password) payload.admin_password = password;

  setLoading('sb-save-btn', true);
  try {
    await api('PUT', '/admin/sub2api/config', payload);
    toast('sub2api configuration saved', 'success');
    await loadSub2APIConfigForm();
    loadSub2APIConfig();
    loadSub2APIGroups();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  } finally {
    setLoading('sb-save-btn', false);
  }
}

async function loadConfig() {
  try {
    const cfg = await api('GET', '/admin/config');
    document.getElementById('cfg-host').value = cfg.host ?? '';
    document.getElementById('cfg-port').value = cfg.port ?? '';
    document.getElementById('cfg-auth-dir').value = cfg['auth-dir'] ?? '';
    document.getElementById('cfg-api-keys').value = (cfg['api-keys'] || []).join('\n');
    document.getElementById('cfg-retry').value = cfg['request-retry'] ?? '';
    document.getElementById('cfg-keepalive').value = cfg.streaming?.['keepalive-seconds'] ?? '';
    document.getElementById('cfg-bootstrap').value = cfg.streaming?.['bootstrap-retries'] ?? '';
    document.getElementById('cfg-codex-instructions').checked = !!cfg['codex-instructions-enabled'];
    document.getElementById('cfg-debug').checked = !!cfg.debug;
    document.getElementById('cfg-usage-stats').checked = !!cfg['usage-statistics-enabled'];
    document.getElementById('cfg-log-file').checked = !!cfg['logging-to-file'];
    document.getElementById('cfg-routing-strategy').value = cfg.routing?.strategy ?? 'round-robin';
    document.getElementById('cfg-session-affinity').checked = !!cfg.routing?.['session-affinity'];
    document.getElementById('cfg-allow-remote').checked = !!cfg['remote-management']?.['allow-remote'];
    document.getElementById('cfg-secret-key').value = cfg['remote-management']?.['secret-key'] ?? '';
  } catch (e) {
    toast(`Error loading config: ${e.message}`, 'error');
  }
}

async function saveConfig() {
  setLoading('btn-save-config', true);
  try {
    const apiKeys = document.getElementById('cfg-api-keys').value
      .split('\n').map(s => s.trim()).filter(Boolean);

    await api('PATCH', '/admin/config', {
      host: document.getElementById('cfg-host').value || null,
      port: parseInt(document.getElementById('cfg-port').value) || null,
      auth_dir: document.getElementById('cfg-auth-dir').value || null,
      api_keys: apiKeys.length ? apiKeys : null,
      request_retry: parseInt(document.getElementById('cfg-retry').value) || null,
      streaming_keepalive_seconds: parseInt(document.getElementById('cfg-keepalive').value) || null,
      streaming_bootstrap_retries: parseInt(document.getElementById('cfg-bootstrap').value) || null,
      codex_instructions_enabled: document.getElementById('cfg-codex-instructions').checked,
      debug: document.getElementById('cfg-debug').checked,
      usage_statistics_enabled: document.getElementById('cfg-usage-stats').checked,
      logging_to_file: document.getElementById('cfg-log-file').checked,
      routing_strategy: document.getElementById('cfg-routing-strategy').value || null,
      routing_session_affinity: document.getElementById('cfg-session-affinity').checked,
      remote_management_allow_remote: document.getElementById('cfg-allow-remote').checked,
      remote_management_secret_key: document.getElementById('cfg-secret-key').value || null,
    });
    toast('Config saved successfully', 'success');
    loadConfigSummary();
  } catch (e) {
    toast(`Error saving config: ${e.message}`, 'error');
  } finally {
    setLoading('btn-save-config', false);
  }
}

async function saveAndRestart() {
  await saveConfig();
  await serviceAction('restart');
}

async function loadRawYaml() {
  try {
    const res = await apiFetch('/admin/config');
    if (!res.ok) {
      const detail = await readErrorDetail(res);
      throw new Error(`HTTP ${res.status}: ${detail || res.statusText}`);
    }
    const cfg = await res.json();
    // Convert JSON back to pseudo-YAML display via a simple fetch of raw endpoint
    // We'll request the raw text by sending an 'Accept: text/plain' hint
    // Actually, we'll just pretty-print the JSON to give context
    document.getElementById('cfg-raw-yaml').value = JSON.stringify(cfg, null, 2);
    toast('Config loaded (displayed as JSON)', 'info');
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function saveRawYaml() {
  const raw = document.getElementById('cfg-raw-yaml').value.trim();
  if (!raw) { toast('Editor is empty', 'warning'); return; }
  try {
    // Try to parse as JSON (the editor shows JSON)
    const parsed = JSON.parse(raw);
    await api('PUT', '/admin/config', parsed);
    toast('Raw config saved', 'success');
    loadConfig();
    loadConfigSummary();
  } catch (e) {
    toast(`Invalid JSON or save error: ${e.message}`, 'error');
  }
}

// ── Jobs Tab ──────────────────────────────────────────────────────────────────

async function loadJobs() {
  const wrap = document.getElementById('jobs-table-wrap');
  try {
    const jobs = await api('GET', '/jobs');
    const badgeEl = document.getElementById('badge-jobs');
    const liveCount = jobs.filter(j => j.status === 'running' || j.status === 'pending').length;
    badgeEl.textContent = liveCount;

    if (!jobs.length) {
      wrap.innerHTML = `<div class="empty-state">
        <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>
        </svg>
        <p>No jobs yet. Add an account to start a login job.</p>
      </div>`;
      return;
    }

    // Sort: running first, then pending, then done/failed
    jobs.sort((a, b) => {
      const rank = { running: 0, pending: 1, done: 2, failed: 3 };
      return (rank[a.status] ?? 9) - (rank[b.status] ?? 9);
    });

    const rows = jobs.map(j => {
      const hasToken = j.status === 'done' && j.token;
      const savedId = j.saved_id || (j.metadata && j.metadata.saved_id) || '';
      const sub2apiAccountId = j.metadata && j.metadata.sub2api_account_id;
      const jobDetail = j.status === 'failed' && j.error
        ? `<div class="job-error">${escHtml(j.error)}</div>`
        : (j.status === 'done' && sub2apiAccountId
            ? `<div class="job-meta">sub2api #${escHtml(sub2apiAccountId)}</div>`
            : '');
      return `
        <tr>
          <td class="td-primary" style="font-family:var(--font-mono);font-size:12px">${j.job_id.slice(0, 8)}…</td>
          <td>${escHtml(j.email || '—')}</td>
          <td>${statusBadge(j.status)}${jobDetail}</td>
          <td style="font-size:12px;color:var(--text-muted)">${elapsed(j.created_at)}</td>
          <td>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              ${hasToken ? `<button class="btn btn-success btn-sm" onclick="showToken('${j.job_id}')">View Token</button>` : ''}
              ${savedId ? `<button class="btn btn-success btn-sm" onclick="copySavedAccountJson('${escJs(savedId)}')">Copy JSON</button>` : ''}
              ${savedId ? `<button class="btn btn-ghost btn-sm" onclick="exportSavedAccountJson('${escJs(savedId)}', '${escJs(j.email || '')}')">Export JSON</button>` : ''}
              ${j.status === 'failed' ? `<button class="btn btn-ghost btn-sm" onclick="showError('${j.job_id}')">Error</button>` : ''}
              ${['done','failed'].includes(j.status) ? `<button class="btn btn-ghost btn-sm" onclick="deleteJobUI('${j.job_id}')">Delete</button>` : ''}
            </div>
          </td>
        </tr>
      `;
    }).join('');

    wrap.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>Job ID</th><th>Email</th><th>Status</th><th>Created</th><th>Actions</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  } catch (e) {
    wrap.innerHTML = `<div class="empty-state"><p style="color:var(--danger)">Error: ${e.message}</p></div>`;
  }
}

async function showToken(jobId) {
  try {
    const job = await api('GET', `/job/${jobId}`);
    const token = job.token || '';
    openModal('Access Token', `
      <p style="color:var(--text-muted);margin-bottom:10px">Email: <strong>${escHtml(job.email || '')}</strong></p>
      <div class="token-display">${escHtml(token)}</div>
      <div class="token-actions">
        <button class="btn btn-primary btn-sm" onclick="copyText('${escJs(token)}')">Copy Token</button>
        <button class="btn btn-ghost btn-sm" onclick="closeModal()">Close</button>
      </div>
    `);
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function showError(jobId) {
  try {
    const job = await api('GET', `/job/${jobId}`);
    openModal('Job Error', `
      <p style="color:var(--text-muted);margin-bottom:10px">Job ID: <code style="font-size:11px">${escHtml(jobId)}</code></p>
      <div class="token-display" style="color:var(--danger)">${escHtml(job.error || 'No error message was recorded.')}</div>
      <div class="token-actions">
        <button class="btn btn-ghost btn-sm" onclick="closeModal()">Close</button>
      </div>
    `);
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function deleteJobUI(jobId) {
  try {
    await api('DELETE', `/job/${jobId}`);
    toast('Job deleted', 'info');
    loadJobs();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

// ── Utilities ─────────────────────────────────────────────────────────────────

function copyText(text) {
  navigator.clipboard.writeText(text)
    .then(() => toast('Copied to clipboard', 'success'))
    .catch(() => toast('Copy failed — select manually', 'error'));
}

function escHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function escJs(s) {
  return String(s ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
}

function refreshAll() {
  if (!dashboardActive) return;
  loadHealth();
  loadProxyStatus();
  loadConfigSummary();
  loadSub2APIConfig();
  loadSub2APIGroups();
  loadSavedAccounts();
  const btn = document.getElementById('refresh-btn');
  if (!btn) return;
  btn.disabled = true;
  setTimeout(() => btn.disabled = false, 1000);
}

function startJobPolling() {
  if (!dashboardActive || jobPollInterval) return;
  jobPollInterval = setInterval(() => {
    if (!dashboardActive) return;
    if (document.getElementById('tab-jobs').classList.contains('active')) {
      loadJobs();
    }
    loadHealth();
  }, 4000);
}

function startPolling() {
  if (!dashboardActive) return;
  if (!healthInterval) healthInterval = setInterval(() => { if (dashboardActive) loadHealth(); }, 10000);
  if (!proxyStatusInterval) proxyStatusInterval = setInterval(() => { if (dashboardActive) loadProxyStatus(); }, 15000);
  if (!sub2apiConfigInterval) sub2apiConfigInterval = setInterval(() => { if (dashboardActive) loadSub2APIConfig(); }, 30000);
  startJobPolling();
}

function stopPolling() {
  if (jobPollInterval) {
    clearInterval(jobPollInterval);
    jobPollInterval = null;
  }
  if (proxyStatusInterval) {
    clearInterval(proxyStatusInterval);
    proxyStatusInterval = null;
  }
  if (healthInterval) {
    clearInterval(healthInterval);
    healthInterval = null;
  }
  if (sub2apiConfigInterval) {
    clearInterval(sub2apiConfigInterval);
    sub2apiConfigInterval = null;
  }
}

function startDashboard() {
  if (!dashboardActive) return;
  loadHealth();
  loadProxyStatus();
  loadConfigSummary();
  loadSub2APIConfig();
  loadSub2APIGroups();
  loadSavedAccounts();
  startPolling();
}

function bindUiOnce() {
  if (uiBound) return;
  uiBound = true;

  const loginForm = document.getElementById('login-form');
  if (loginForm) loginForm.addEventListener('submit', submitLogin);

  const quickEl = document.getElementById('quick-creds');
  if (quickEl) {
    quickEl.addEventListener('input', () => {
      updateCredsPreview('quick-creds', 'quick-creds-hint', 'Auto-detects <code>----</code> or <code>|</code> per line (Cmd/Ctrl+Enter to submit)');
    });
    quickEl.addEventListener('keydown', e => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submitQuickAdd();
    });
  }

  const accEl = document.getElementById('acc-creds');
  if (accEl) {
    accEl.addEventListener('input', () => {
      updateCredsPreview('acc-creds', 'acc-creds-preview', 'One account per line. Auto-detects <code>email----password----2fa</code> and <code>email|password|2fa</code> (2FA optional).');
    });
  }
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  bindUiOnce();
  showLoginScreen();
  checkSession();
});
