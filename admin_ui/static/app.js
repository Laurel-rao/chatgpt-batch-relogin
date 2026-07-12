/* =============================================================================
   app.js — Admin Dashboard Application Logic
   ============================================================================= */

const API = '';  // Same origin; admin endpoints are at /admin/*

// ── State ────────────────────────────────────────────────────────────────────

let jobPollInterval = null;
let proxyStatusInterval = null;
let healthInterval = null;

// ── Utility: API calls ────────────────────────────────────────────────────────

async function api(method, path, body = undefined) {
  const opts = {
    method,
    headers: { 'Content-Type': 'application/json' },
  };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(API + path, opts);
  if (!res.ok) {
    let detail = '';
    try { detail = (await res.json()).detail || ''; } catch {}
    throw new Error(`HTTP ${res.status}: ${detail || res.statusText}`);
  }
  const text = await res.text();
  return text ? JSON.parse(text) : {};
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
  }[status] || 'badge-disabled';
  return `<span class="status-badge ${cls}">${status}</span>`;
}

function closeModal() {
  document.getElementById('modal-backdrop').classList.remove('open');
}

function openModal(title, bodyHtml) {
  document.getElementById('modal-title').textContent = title;
  document.getElementById('modal-body').innerHTML = bodyHtml;
  document.getElementById('modal-backdrop').classList.add('open');
}

// ── Tab switching ─────────────────────────────────────────────────────────────

const TAB_TITLES = {
  dashboard: ['Dashboard', 'Overview of your auth retrieval system'],
  accounts: ['Accounts', 'Manage ChatGPT accounts in CliProxyAPI'],
  config: ['Config Editor', 'Manage CliProxyAPI configuration'],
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
  if (name === 'accounts') loadAccounts();
  if (name === 'config') loadConfig();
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

// ── Quick Add (Dashboard) ─────────────────────────────────────────────────────

async function submitQuickAdd() {
  const creds = document.getElementById('quick-creds').value.trim();
  const saveProxy = document.getElementById('quick-save-proxy').checked;
  if (!creds) { toast('Enter credentials first', 'warning'); return; }

  setLoading('quick-add-btn', true);
  try {
    const job = await api('POST', '/token', { credentials: creds, save_to_proxy: saveProxy });
    toast(`Job submitted: ${job.job_id.slice(0, 8)}…`, 'success');
    document.getElementById('quick-creds').value = '';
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

async function loadAccounts() {
  const wrap = document.getElementById('accounts-table-wrap');
  wrap.innerHTML = '<div class="loading-state"><div class="spinner"></div><span>Loading…</span></div>';
  try {
    const accounts = await api('GET', '/admin/accounts');
    document.getElementById('stat-accounts').textContent = accounts.length;
    document.getElementById('badge-accounts').textContent = accounts.length;

    if (!accounts.length) {
      wrap.innerHTML = `<div class="empty-state">
        <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>
          <circle cx="9" cy="7" r="4"/>
        </svg>
        <p>No auth accounts found in ~/.cli-proxy-api</p>
      </div>`;
      return;
    }

    const rows = accounts.map(acc => {
      const disabled = acc.disabled;
      const expiry = acc.expired ? new Date(acc.expired).toLocaleDateString() : '—';
      return `
        <tr>
          <td class="td-primary">${escHtml(acc.filename)}</td>
          <td>${escHtml(acc.email || '—')}</td>
          <td>${escHtml(acc.type || '—')}</td>
          <td>${expiry}</td>
          <td>${statusBadge(disabled ? 'disabled' : 'active')}</td>
          <td>
            <div style="display:flex;gap:6px">
              <button class="btn btn-ghost btn-sm" onclick="toggleAccount('${escHtml(acc.filename)}', ${!disabled})">
                ${disabled ? 'Enable' : 'Disable'}
              </button>
              <button class="btn btn-danger btn-sm" onclick="deleteAccount('${escHtml(acc.filename)}')">Remove</button>
            </div>
          </td>
        </tr>
      `;
    }).join('');

    wrap.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>File</th><th>Email</th><th>Type</th><th>Expiry</th><th>Status</th><th>Actions</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  } catch (e) {
    wrap.innerHTML = `<div class="empty-state"><p style="color:var(--danger)">Error: ${e.message}</p></div>`;
  }
}

async function toggleAccount(filename, disabled) {
  try {
    await api('PATCH', `/admin/accounts/${filename}`, { disabled });
    toast(`Account ${disabled ? 'disabled' : 'enabled'}`, 'success');
    loadAccounts();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function deleteAccount(filename) {
  if (!confirm(`Remove ${filename}? This cannot be undone.`)) return;
  try {
    await api('DELETE', `/admin/accounts/${filename}`);
    toast(`Removed ${filename}`, 'success');
    loadAccounts();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  }
}

async function submitAddAccount() {
  const email = document.getElementById('acc-email').value.trim();
  const password = document.getElementById('acc-password').value;
  const totp = document.getElementById('acc-totp').value.trim();
  const saveProxy = document.getElementById('acc-save-proxy').checked;

  if (!email || !password) { toast('Email and password are required', 'warning'); return; }

  setLoading('acc-add-btn', true);
  try {
    const job = await api('POST', '/token', {
      email, password, totp_secret: totp, save_to_proxy: saveProxy
    });
    toast(`Job started: ${job.job_id.slice(0, 8)}… — polling for result`, 'info');
    document.getElementById('acc-email').value = '';
    document.getElementById('acc-password').value = '';
    document.getElementById('acc-totp').value = '';
    switchTab('jobs');
    startJobPolling();
  } catch (e) {
    toast(`Error: ${e.message}`, 'error');
  } finally {
    setLoading('acc-add-btn', false);
  }
}

// ── Config Tab ────────────────────────────────────────────────────────────────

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
    const res = await fetch('/admin/config');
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
      return `
        <tr>
          <td class="td-primary" style="font-family:var(--font-mono);font-size:12px">${j.job_id.slice(0, 8)}…</td>
          <td>${escHtml(j.email || '—')}</td>
          <td>${statusBadge(j.status)}</td>
          <td style="font-size:12px;color:var(--text-muted)">${elapsed(j.created_at)}</td>
          <td>
            <div style="display:flex;gap:6px">
              ${hasToken ? `<button class="btn btn-success btn-sm" onclick="showToken('${j.job_id}')">View Token</button>` : ''}
              ${j.status === 'failed' ? `<button class="btn btn-ghost btn-sm" onclick="showError('${j.job_id}', '${escHtml(j.error || '')}')">Error</button>` : ''}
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

function showError(jobId, error) {
  openModal('Job Error', `
    <p style="color:var(--text-muted);margin-bottom:10px">Job ID: <code style="font-size:11px">${jobId}</code></p>
    <div class="token-display" style="color:var(--danger)">${escHtml(error)}</div>
    <div class="token-actions">
      <button class="btn btn-ghost btn-sm" onclick="closeModal()">Close</button>
    </div>
  `);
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
  loadHealth();
  loadProxyStatus();
  loadConfigSummary();
  const btn = document.getElementById('refresh-btn');
  btn.disabled = true;
  setTimeout(() => btn.disabled = false, 1000);
}

function startJobPolling() {
  if (jobPollInterval) return;
  jobPollInterval = setInterval(() => {
    if (document.getElementById('tab-jobs').classList.contains('active')) {
      loadJobs();
    }
    loadHealth();
  }, 4000);
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  // Initial data load
  loadHealth();
  loadProxyStatus();
  loadConfigSummary();

  // Periodic refresh
  healthInterval = setInterval(loadHealth, 10000);
  proxyStatusInterval = setInterval(loadProxyStatus, 15000);

  // Start job polling
  startJobPolling();

  // Enter key on quick-add
  document.getElementById('quick-creds').addEventListener('keydown', e => {
    if (e.key === 'Enter') submitQuickAdd();
  });
});
