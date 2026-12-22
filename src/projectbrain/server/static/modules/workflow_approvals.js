/**
 * ProjectBrain — Workflow Approvals Inbox (Phase 4, `?view=approvals`)
 *
 * Air-gap ES module: ZERO CDN dependencies, ZERO external URLs, ZERO browser
 * server-sent event primitives, ZERO dynamic code evaluation, ZERO raw browser
 * clipboard writes (uses injected copyText / PBWorkbench). All dynamic text is
 * escaped via esc() / textContent before touching innerHTML. All I/O goes through
 * the injected `apiJson` dependency (falling back to PBWorkbench.apiFetch) with
 * `credentials: 'same-origin'`.
 *
 * Mounted by `./workflow_studio.js` via the lazy hook:
 *   const mod = await import('./workflow_approvals.js');
 *   const cleanup = await mod.mountApprovalsView(hostEl, { projectId, account, ... });
 *
 * The studio calls mount with hookCtx = { projectId, onDecided }; this module also
 * accepts the richer { projectId, account, apiJson, copyText, onToast,
 * onCountChange, onOpenRun } contract. Unknown props are ignored, and a returned
 * cleanup function is honored by the caller.
 *
 * Endpoints consumed:
 *   GET  /workflows/approvals?project_id=<id>&status=<pending|approved|rejected|all>
 *   POST /workflows/approvals/{approval_id}/decide  { decision, comment }
 */

import { PBWorkbench } from './workbench_bridge.js';

// ---------------------------------------------------------------------------
// Escaping (strict XSS safety)
// ---------------------------------------------------------------------------

const HTML_ESCAPE_MAP = {
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
};

function esc(val) {
    let out;
    try {
        if (PBWorkbench && typeof PBWorkbench.escapeHTML === 'function') {
            out = PBWorkbench.escapeHTML(val);
        }
    } catch (_) {
        out = null;
    }
    if (typeof out !== 'string') {
        out = String(val === null || val === undefined ? '' : val)
            .replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
    }
    return out;
}

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const APPROVER_ROLES = new Set(['admin', 'pm']);

const FILTER_TABS = [
    { id: 'pending', label: 'Chờ duyệt', status: 'pending' },
    { id: 'approved', label: 'Đã duyệt', status: 'approved' },
    { id: 'rejected', label: 'Từ chối', status: 'rejected' },
    { id: 'all', label: 'Tất cả', status: '' },
];

const STATUS_BADGE = {
    pending: { label: 'Chờ duyệt', cls: 'wf-badge--warning' },
    approved: { label: 'Đã duyệt', cls: 'wf-badge--success' },
    rejected: { label: 'Đã từ chối', cls: 'wf-badge--danger' },
    expired: { label: 'Đã hết hạn', cls: 'wf-badge--neutral' },
};

const COUNTDOWN_TICK_MS = 30_000;
const COUNTDOWN_WARN_MS = 3_600_000; // < 1h remaining → urgent styling

// ---------------------------------------------------------------------------
// DLP masking (never render secrets in plain text)
// ---------------------------------------------------------------------------

const DLP_PATTERNS = [
    // Bearer tokens
    /(bearer\s+)[a-z0-9\-._~+/]+=*/gi,
    // Common secret prefixes: sk-, ghp_, gho_, xox[baprs]-, AIza, AKIA, glpat-, etc.
    /\b((?:sk|pk|ghp|gho|ghu|ghs|ghr|xox[baprs]|AKIA|AIza|glpat|pat|ya29)[\-_.][a-z0-9\-_]{8,})\b/gi,
    // key=value / "key": "value" credential pairs
    /\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key)\b(\s*[:=]\s*)(["']?)([^\s"',;]{4,})\3/gi,
];

function maskDlpText(text) {
    let out = String(text === null || text === undefined ? '' : text);
    for (const re of DLP_PATTERNS) {
        out = out.replace(re, (match, ...groups) => {
            // key=value style: keep the key name, mask the value.
            if (groups.length >= 4 && groups[3] !== undefined && typeof groups[4] === 'string') {
                const key = groups[0];
                const sep = groups[1];
                const quote = groups[2] || '';
                return `${key}${sep}${quote}••••••••`;
            }
            // Prefix-style: keep first 4 chars for recognizability.
            const s = String(match);
            const head = s.slice(0, 4);
            return `${head}••••${s.length > 8 ? s.slice(-2) : ''}`;
        });
    }
    return out;
}

function maskDlpDeep(val) {
    if (typeof val === 'string') return maskDlpText(val);
    if (Array.isArray(val)) return val.map(maskDlpDeep);
    if (val && typeof val === 'object') {
        const out = {};
        for (const [k, v] of Object.entries(val)) out[k] = maskDlpDeep(v);
        return out;
    }
    return val;
}

// ---------------------------------------------------------------------------
// Time helpers
// ---------------------------------------------------------------------------

function parseTimestampMs(raw) {
    if (raw === null || raw === undefined || raw === '') return NaN;
    if (typeof raw === 'number') {
        if (!Number.isFinite(raw) || raw <= 0) return NaN;
        return raw > 1e12 ? raw : raw * 1000;
    }
    const str = String(raw).trim();
    if (!str) return NaN;
    if (/^\d+(?:\.\d+)?$/.test(str)) {
        const num = Number(str);
        if (!Number.isFinite(num) || num <= 0) return NaN;
        return num > 1e12 ? num : num * 1000;
    }
    return Date.parse(str);
}

function formatCountdown(expiresAt) {
    if (!expiresAt) return null;
    const expMs = parseTimestampMs(expiresAt);
    if (!Number.isFinite(expMs)) return null;
    let diffMs = expMs - Date.now();
    if (diffMs <= 0) return { text: 'Đã hết hạn', urgent: true, expired: true };
    const totalMin = Math.floor(diffMs / 60000);
    const days = Math.floor(totalMin / 1440);
    const hours = Math.floor((totalMin % 1440) / 60);
    const mins = totalMin % 60;
    let text;
    if (days > 0) text = `${days}n ${hours}h`;
    else if (hours > 0) text = `${hours}h ${mins}m`;
    else text = `${mins}m`;
    return { text: `Hết hạn sau ${text}`, urgent: diffMs < COUNTDOWN_WARN_MS, expired: false };
}

function formatTimestamp(iso) {
    if (!iso) return '';
    const ms = parseTimestampMs(iso);
    if (!Number.isFinite(ms)) return String(iso);
    try {
        return new Date(ms).toLocaleString('vi-VN', {
            year: 'numeric', month: '2-digit', day: '2-digit',
            hour: '2-digit', minute: '2-digit',
        });
    } catch (_) {
        return new Date(ms).toISOString();
    }
}

// ---------------------------------------------------------------------------
// Module state (single mounted instance; unmount clears everything)
// ---------------------------------------------------------------------------

let rootEl = null;
let activeProps = null;
let activeProjectId = '';
let activeFilterId = 'pending';
let countdownTimer = null;
let eventListeners = [];
let disposed = false;
const lastRowsById = new Map();
// ---------------------------------------------------------------------------
// Dependency resolution
// ---------------------------------------------------------------------------

function resolveApiJson(props) {
    if (props && typeof props.apiJson === 'function') return props.apiJson;
    if (PBWorkbench && typeof PBWorkbench.apiFetch === 'function') {
        // Wrap apiFetch (same-origin, 401-aware) so errors carry `.status` AND the
        // structured `.code` (e.g. 'two_person_approval_required') from the
        // {"detail": {"error": code, "message": ...}} envelope.
        return async (url, options = {}) => {
            const res = await PBWorkbench.apiFetch(url, {
                credentials: 'same-origin',
                ...options,
            });
            if (!res.ok) {
                let detail = null;
                try { detail = await res.json(); } catch (_) { /* non-JSON body */ }
                const structured = detail && typeof detail.detail === 'object' ? detail.detail : null;
                const message = (structured && (structured.message || structured.error))
                    || detail?.detail || detail?.message
                    || `HTTP ${res.status}`;
                const err = new Error(String(message));
                err.status = res.status;
                err.code = structured?.error ? String(structured.error) : '';
                throw err;
            }
            if (res.status === 204) return null;
            return res.json();
        };
    }
    return null;
}

function extractErrorCode(err) {
    if (err && err.code) return String(err.code);
    const msg = String((err && err.message) || '');
    if (msg.includes('two_person_approval_required')) return 'two_person_approval_required';
    return '';
}

function resolveToast(props) {
    if (props && typeof props.onToast === 'function') return props.onToast;
    if (PBWorkbench && typeof PBWorkbench.showToast === 'function') {
        return (msg, type) => PBWorkbench.showToast(msg, type || 'info');
    }
    return null;
}

function toast(props, msg, type) {
    const fn = resolveToast(props);
    if (fn) {
        try { fn(msg, type); } catch (_) { /* toast is best-effort */ }
    }
}

function canApproveRole(props) {
    if (props && typeof props.canApprove === 'boolean') return props.canApprove;
    const account = (props && props.account) || null;
    if (!account) return false;
    const role = String(account.role || account.roles?.[0] || '').trim().toLowerCase();
    const caps = Array.isArray(account.capabilities)
        ? account.capabilities.map((c) => String(c || '').trim())
        : [];
    if (role !== 'admin' && caps.includes('portal:only')) return false;
    if (APPROVER_ROLES.has(role) || caps.includes('*') || caps.includes('workflow:approve_high_risk')) {
        return true;
    }
    const preset = String(
        account.role_preset || account.active_persona || account.primary_persona || ''
    ).trim().toLowerCase();
    return role !== 'reader' && APPROVER_ROLES.has(preset);
}

function accountLabel(props) {
    const account = (props && props.account) || null;
    if (!account) return '';
    return String(account.username || account.name || account.email || '');
}

// ---------------------------------------------------------------------------
// Data fetch
// ---------------------------------------------------------------------------

function activeStatusFilter() {
    const tab = FILTER_TABS.find((t) => t.id === activeFilterId);
    return tab ? tab.status : 'pending';
}

async function fetchApprovals() {
    const apiJson = resolveApiJson(activeProps);
    if (!apiJson || !activeProjectId) return null;
    const status = activeStatusFilter();
    const params = new URLSearchParams({
        project_id: String(activeProjectId),
        limit: '100',
    });
    if (status) params.set('status', status);
    const url = `/workflows/approvals?${params.toString()}`;
    const data = await apiJson(url, { credentials: 'same-origin' });
    const rows = Array.isArray(data?.approvals) ? data.approvals : [];
    const pendingCount = Number.isFinite(Number(data?.pending_count))
        ? Math.max(0, Math.floor(Number(data.pending_count)))
        : null;
    return { rows, pendingCount };
}

function reportPendingCount(rows, serverPendingCount = null) {
    // Prefer the authoritative server pending_count when provided; otherwise
    // derive from the pending rows array.
    let pendingCount;
    if (typeof serverPendingCount === 'number' && Number.isFinite(serverPendingCount)) {
        pendingCount = Math.max(0, Math.floor(serverPendingCount));
    } else if (activeStatusFilter() === 'pending') {
        pendingCount = rows.length;
    } else {
        pendingCount = rows.filter((r) => r && r.status === 'pending').length;
    }
    if (typeof activeProps?.onCountChange === 'function') {
        try { activeProps.onCountChange(pendingCount); } catch (_) { /* ignore */ }
    }
    try {
        window.dispatchEvent(new CustomEvent('pb:wf-approvals-count', {
            detail: { projectId: activeProjectId, count: pendingCount },
        }));
    } catch (_) { /* non-browser env */ }
}

async function refreshPendingBadge() {
    const apiJson = resolveApiJson(activeProps);
    if (!apiJson || !activeProjectId) return;
    try {
        const res = await apiJson(
            `/workflows/approvals?${new URLSearchParams({ project_id: String(activeProjectId), status: 'pending', limit: '100' })}`,
            { credentials: 'same-origin' },
        );
        const rows = Array.isArray(res?.approvals) ? res.approvals : [];
        const serverCount = Number.isFinite(Number(res?.pending_count))
            ? Math.max(0, Math.floor(Number(res.pending_count)))
            : rows.length;
        reportPendingCount(rows, serverCount);
    } catch (_) { /* badge refresh is best-effort */ }
}

// ---------------------------------------------------------------------------
// request_summary preview (DLP-masked)
// ---------------------------------------------------------------------------

function summarizeRequest(summary) {
    const s = maskDlpDeep(summary && typeof summary === 'object' ? summary : {});
    const parts = [];
    if (s.target_url) parts.push(`Đích: ${String(s.target_url)}`);
    const actions = s.actions || s.action_summary || s.operations;
    let actionsText = '';
    if (Array.isArray(actions)) actionsText = actions.map((a) => String(a)).join(', ');
    else if (actions && typeof actions === 'object') {
        actionsText = Object.entries(actions)
            .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
            .join('; ');
    } else if (typeof actions === 'string') actionsText = actions;
    if (actionsText) parts.push(`Hành động: ${actionsText}`);
    return { summary: s, parts, actionsText, twoPerson: s.require_two_person === true };
}

// ---------------------------------------------------------------------------
// Rendering helpers
// ---------------------------------------------------------------------------

function statusBadgeHtml(status) {
    const info = STATUS_BADGE[status] || { label: status || '?', cls: 'wf-badge--neutral' };
    return `<span class="wf-badge ${esc(info.cls)}">${esc(info.label)}</span>`;
}

function riskBadgeHtml(riskLevel) {
    const level = String(riskLevel || '').toLowerCase();
    const label = level ? level.toUpperCase() : 'HIGH';
    const cls = level === 'high' ? 'wf-risk-badge--high' : 'wf-risk-badge';
    return `<span class="wf-risk-badge ${esc(cls)}">${esc(label)}</span>`;
}

function countdownHtml(approval) {
    const cd = formatCountdown(approval.expires_at);
    if (!cd) return '';
    const cls = cd.expired
        ? 'wf-chip wf-chip--danger'
        : (cd.urgent ? 'wf-chip wf-chip--warning' : 'wf-chip');
    const icon = cd.expired ? '⏰' : '⏳';
    return `<span class="${esc(cls)}" data-countdown-for="${esc(approval.approval_id)}" title="Hạn phê duyệt: ${esc(formatTimestamp(approval.expires_at))}">${icon} ${esc(cd.text)}</span>`;
}

function twoPersonBadgeHtml(twoPerson) {
    if (!twoPerson) return '';
    return '<span class="wf-badge wf-badge--warning" title="Yêu cầu người duyệt thứ hai (Admin/PM khác với người yêu cầu)">🔐 Two-person</span>';
}

function approvalCardHtml(approval, canApprove) {
    const a = approval && typeof approval === 'object' ? approval : {};
    const approvalId = String(a.approval_id || '');
    const runId = String(a.run_id || '');
    const capabilityId = String(a.capability_id || '');
    const requestedBy = String(a.requested_by || '');
    const status = String(a.status || 'pending');
    const isPending = status === 'pending';
    const preview = summarizeRequest(a.request_summary);
    const workflowName = a.workflow_name || preview.summary.workflow_name || preview.summary.workflow || runId || 'Workflow';

    const summaryLines = preview.parts.map((p) => `<div class="wf-muted">${esc(p)}</div>`).join('');

    const decidedBlock = !isPending && (a.decided_by || a.decision_note || a.decided_at)
        ? `
        <div class="wf-approval-decided wf-muted">
            ${a.decided_by ? `<div>Người quyết định: <strong>${esc(a.decided_by)}</strong></div>` : ''}
            ${a.decided_at ? `<div>Thời điểm: ${esc(formatTimestamp(a.decided_at))}</div>` : ''}
            ${a.decision_note ? `<div>Lý do: ${esc(maskDlpText(a.decision_note))}</div>` : ''}
        </div>`
        : '';

    const actions = canApprove && isPending
        ? `
        <div class="wf-approval-actions">
            <button type="button" class="wf-btn wf-btn--primary wf-btn--sm"
                    data-wfa-approve="${esc(approvalId)}"
                    data-run-id="${esc(runId)}"
                    data-capability="${esc(capabilityId)}">✅ Duyệt</button>
            <button type="button" class="wf-btn wf-btn--danger wf-btn--sm"
                    data-wfa-reject="${esc(approvalId)}"
                    data-run-id="${esc(runId)}"
                    data-capability="${esc(capabilityId)}">⛔ Từ chối</button>
        </div>`
        : (canApprove ? '' : '<div class="wf-muted">🔒 Chế độ chỉ xem — quyền duyệt yêu cầu vai trò Admin/PM.</div>');

    return `
    <article class="wf-template-card wf-approval-card ${isPending ? '' : 'wf-approval-card--done'}"
             data-approval-id="${esc(approvalId)}"
             data-expires-at="${esc(a.expires_at || '')}">
        <header class="wf-approval-card-header">
            <h4 class="wf-approval-title">${esc(workflowName)}</h4>
            ${riskBadgeHtml(a.risk_level)}
            ${statusBadgeHtml(status)}
            ${twoPersonBadgeHtml(preview.twoPerson)}
        </header>
        <div class="wf-approval-meta">
            ${runId ? `<button type="button" class="wf-link" data-wfa-open-run="${esc(runId)}" title="Mở run này">Run: ${esc(runId)}</button>` : ''}
            ${a.step_run_id ? `<span class="wf-chip">Bước: ${esc(a.step_run_id)}</span>` : ''}
            ${capabilityId ? `<span class="wf-chip">Capability: ${esc(capabilityId)}</span>` : ''}
            ${requestedBy ? `<span class="wf-chip">Yêu cầu bởi: ${esc(requestedBy)}</span>` : ''}
            ${isPending ? countdownHtml(a) : ''}
            ${a.created_at ? `<span class="wf-muted">Tạo: ${esc(formatTimestamp(a.created_at))}</span>` : ''}
        </div>
        <div class="wf-approval-summary">
            ${summaryLines || '<div class="wf-muted">(Không có mô tả yêu cầu)</div>'}
        </div>
        ${decidedBlock}
        ${actions}
    </article>`;
}

function tabsHtml() {
    return `
    <nav class="wf-tabs wf-approval-tabs" role="tablist" aria-label="Bộ lọc phê duyệt">
        ${FILTER_TABS.map((tab) => `
            <button type="button" role="tab"
                    class="wf-tab ${tab.id === activeFilterId ? 'wf-tab--active' : ''}"
                    aria-selected="${tab.id === activeFilterId ? 'true' : 'false'}"
                    data-wfa-filter="${esc(tab.id)}">${esc(tab.label)}</button>
        `).join('')}
    </nav>`;
}

function shellHtml() {
    return `
    <div class="wf-approvals-root">
        <div class="wf-topbar-title">
            <h3 class="wf-inspector-title">Hộp thư Phê duyệt High-Risk</h3>
            <span class="wf-topbar-spacer"></span>
            <button type="button" class="wf-btn wf-btn--sm" data-wfa-refresh>⟳ Làm mới</button>
        </div>
        ${tabsHtml()}
        <div class="wf-approvals-list" data-wfa-list aria-live="polite">
            <div class="wf-muted" style="padding:12px;">Đang tải danh sách phê duyệt…</div>
        </div>
        <dialog class="wf-modal" data-wfa-dialog aria-label="Hộp thoại phê duyệt"></dialog>
    </div>`;
}

// ---------------------------------------------------------------------------
// Modal dialogs (approve / reject) — native <dialog class="wf-modal">
// ---------------------------------------------------------------------------

function getDialogEl() {
    return rootEl ? rootEl.querySelector('[data-wfa-dialog]') : null;
}

function closeDialog() {
    const dlg = getDialogEl();
    if (dlg && dlg.open) dlg.close();
}

function openDecideDialog({ approval, decision }) {
    const dlg = getDialogEl();
    if (!dlg) return;
    const a = approval && typeof approval === 'object' ? approval : {};
    const isApprove = decision === 'approved';
    const title = isApprove ? 'Xác nhận phê duyệt' : 'Từ chối phê duyệt';
    const capability = String(a.capability_id || '');
    const runId = String(a.run_id || '');
    const approver = accountLabel(activeProps);
    const selfRequested = approver && String(a.requested_by || '') === approver;

    const warnBlock = isApprove && selfRequested
        ? '<div class="wf-alert wf-alert--warning">Bạn là người yêu cầu bước này — chính sách two-person có thể từ chối.</div>'
        : '';

    dlg.innerHTML = `
        <div class="wf-modal-header">
            <h4 class="wf-modal-title">${esc(title)}</h4>
            <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfa-dialog-close aria-label="Đóng cửa sổ">✕</button>
        </div>
        <div class="wf-modal-body">
            ${warnBlock}
            <div class="wf-muted">
                Run: ${esc(runId || '—')} · Capability: ${esc(capability || '—')} · Yêu cầu bởi: ${esc(a.requested_by || '—')}
            </div>
            <label class="wf-field-label" for="wfaComment">
                ${isApprove ? 'Nhận xét (tùy chọn)' : 'Lý do từ chối (BẮT BUỘC)'}
            </label>
            <textarea id="wfaComment" class="wf-textarea" rows="4"
                placeholder="${isApprove ? 'Ghi chú thêm cho lượt duyệt này…' : 'Nhập lý do từ chối — không được để trống…'}"
                ${isApprove ? '' : 'required'}></textarea>
            <div class="wf-error-text" data-wfa-dialog-error hidden></div>
        </div>
        <div class="wf-modal-footer">
            <button type="button" class="wf-btn wf-btn--ghost" data-wfa-dialog-close>Hủy</button>
            <button type="button" class="wf-btn ${isApprove ? 'wf-btn--primary' : 'wf-btn--danger'}"
                    data-wfa-dialog-submit="${esc(decision)}" data-approval-id="${esc(a.approval_id || '')}">
                ${isApprove ? '✅ Xác nhận duyệt' : '⛔ Xác nhận từ chối'}
            </button>
        </div>
    `;

    dlg.querySelectorAll('[data-wfa-dialog-close]').forEach((btn) => {
        btn.addEventListener('click', closeDialog);
    });
    dlg.querySelector('[data-wfa-dialog-submit]')?.addEventListener('click', () => {
        const textarea = dlg.querySelector('#wfaComment');
        const comment = textarea ? String(textarea.value || '') : '';
        submitDecision(String(a.approval_id || ''), decision, comment.trim(), dlg);
    });
    textareaAutofocus(dlg);

    if (typeof dlg.showModal === 'function') dlg.showModal();
    else dlg.setAttribute('open', '');
}

function textareaAutofocus(dlg) {
    const ta = dlg.querySelector('#wfaComment');
    if (ta) {
        try { ta.focus(); } catch (_) { /* ignore */ }
    }
}

function showDlgError(dlg, msg) {
    const errEl = dlg.querySelector('[data-wfa-dialog-error]');
    if (!errEl) return;
    errEl.textContent = msg; // textContent → XSS-safe
    errEl.hidden = false;
}

async function submitDecision(approvalId, decision, comment, dlg) {
    if (!approvalId) return;
    if (decision === 'rejected' && !comment) {
        showDlgError(dlg, 'Vui lòng nhập lý do khi từ chối phê duyệt.');
        return;
    }
    const apiJson = resolveApiJson(activeProps);
    if (!apiJson) {
        showDlgError(dlg, 'Không có kênh API để thực hiện thao tác này.');
        return;
    }
    const submitBtn = dlg.querySelector('[data-wfa-dialog-submit]');
    if (submitBtn) submitBtn.disabled = true;
    try {
        await apiJson(
            `/workflows/approvals/${encodeURIComponent(approvalId)}/decide`,
            {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ decision, comment }),
            },
        );
        closeDialog();
        const msg = decision === 'approved'
            ? 'Đã phê duyệt bước High-Risk.'
            : 'Đã từ chối bước High-Risk.';
        toast(activeProps, msg, decision === 'approved' ? 'success' : 'warning');
        if (typeof activeProps?.onDecided === 'function') {
            try { await activeProps.onDecided(approvalId, decision); } catch (_) { /* ignore */ }
        }
        await renderList();
        await refreshPendingBadge();
    } catch (err) {
        if (submitBtn) submitBtn.disabled = false;
        const code = extractErrorCode(err);
        if (err && err.status === 403 && code === 'two_person_approval_required') {
            showDlgError(dlg, 'Chính sách duyệt 2 người yêu cầu Admin/PM khác duyệt bước này.');
            toast(activeProps, 'Chính sách duyệt 2 người yêu cầu Admin/PM khác duyệt bước này.', 'warning');
        } else {
            const msg = (err && err.message) || 'Không thể thực hiện thao tác.';
            showDlgError(dlg, String(msg));
            toast(activeProps, String(msg), 'error');
        }
    }
}

// ---------------------------------------------------------------------------
// List loading & event wiring
// ---------------------------------------------------------------------------

async function renderList() {
    const listEl = rootEl ? rootEl.querySelector('[data-wfa-list]') : null;
    if (!listEl) return;
    const canApprove = canApproveRole(activeProps);
    listEl.innerHTML = '<div class="wf-muted" style="padding:12px;">Đang tải danh sách phê duyệt…</div>';
    try {
        const result = await fetchApprovals();
        if (disposed || !rootEl) return;
        if (!result) {
            listEl.innerHTML = '<div class="wf-muted" style="padding:12px;">Chưa cấu hình kênh API.</div>';
            return;
        }
        const { rows, pendingCount } = result;
        if (typeof pendingCount === 'number' || activeStatusFilter() === 'pending' || !activeStatusFilter()) {
            reportPendingCount(rows, pendingCount);
        }
        if (!rows.length) {
            lastRowsById.clear();
            const tab = FILTER_TABS.find((t) => t.id === activeFilterId);
            listEl.innerHTML = `<div class="wf-muted" style="padding:12px;">Không có phê duyệt nào trong mục "${esc(tab ? tab.label : '')}".</div>`;
            return;
        }
        lastRowsById.clear();
        for (const row of rows) {
            if (row && row.approval_id) lastRowsById.set(String(row.approval_id), row);
        }
        listEl.innerHTML = rows.map((r) => approvalCardHtml(r, canApprove)).join('');
        startCountdownTicker();
    } catch (err) {
        if (disposed || !rootEl) return;
        const msg = (err && err.message) || 'Không tải được danh sách phê duyệt.';
        listEl.innerHTML = `<div class="wf-alert wf-alert--danger" style="margin:12px;">${esc(msg)}</div>`;
    }
}

function startCountdownTicker() {
    stopCountdownTicker();
    countdownTimer = setInterval(() => {
        if (!rootEl) return;
        const chips = rootEl.querySelectorAll('[data-countdown-for]');
        for (const chip of chips) {
            // Re-derive from the rendered approval id; simple text refresh only.
            const card = chip.closest('[data-approval-id]');
            if (!card) continue;
            // Countdown text is refreshed wholesale on the next renderList(); here we
            // only toggle urgency styling based on the original expires_at attribute.
            const expRaw = card.getAttribute('data-expires-at') || '';
            if (!expRaw) continue;
            const cd = formatCountdown(expRaw);
            if (!cd) continue;
            chip.textContent = `${cd.expired ? '⏰' : '⏳'} ${cd.text}`;
            chip.classList.toggle('wf-chip--warning', !cd.expired && cd.urgent);
            chip.classList.toggle('wf-chip--danger', cd.expired);
        }
    }, COUNTDOWN_TICK_MS);
}

function stopCountdownTicker() {
    if (countdownTimer) {
        clearInterval(countdownTimer);
        countdownTimer = null;
    }
}

function onListClick(evt) {
    const target = evt.target;
    if (!target || typeof target.closest !== 'function') return;

    const filterBtn = target.closest('[data-wfa-filter]');
    if (filterBtn) {
        const filterId = filterBtn.getAttribute('data-wfa-filter') || 'pending';
        if (filterId !== activeFilterId) {
            activeFilterId = filterId;
            // Re-render tabs + list.
            const root = rootEl?.querySelector('.wf-approvals-root');
            if (root) {
                const navHost = root.querySelector('.wf-approval-tabs');
                if (navHost) {
                    const wrapper = document.createElement('div');
                    wrapper.innerHTML = tabsHtml();
                    const newNav = wrapper.firstElementChild;
                    if (newNav && newNav.parentNode) {
                        root.replaceChild(newNav, navHost);
                    }
                }
            }
            renderList();
        }
        return;
    }

    if (target.closest('[data-wfa-refresh]')) {
        renderList();
        return;
    }

    const runBtn = target.closest('[data-wfa-open-run]');
    if (runBtn) {
        const runId = runBtn.getAttribute('data-wfa-open-run') || '';
        if (runId) {
            if (typeof activeProps?.onOpenRun === 'function') {
                try { activeProps.onOpenRun(runId); } catch (_) { /* ignore */ }
            } else {
                try {
                    window.dispatchEvent(new CustomEvent('pb:wf-open-run', {
                        detail: { projectId: activeProjectId, runId },
                    }));
                } catch (_) { /* non-browser env */ }
            }
        }
        return;
    }

    const approveBtn = target.closest('[data-wfa-approve]');
    if (approveBtn && canApproveRole(activeProps)) {
        const approvalId = approveBtn.getAttribute('data-wfa-approve') || '';
        const approval = lastRowsById.get(approvalId) || { approval_id: approvalId };
        openDecideDialog({ approval, decision: 'approved' });
        return;
    }

    const rejectBtn = target.closest('[data-wfa-reject]');
    if (rejectBtn && canApproveRole(activeProps)) {
        const approvalId = rejectBtn.getAttribute('data-wfa-reject') || '';
        const approval = lastRowsById.get(approvalId) || { approval_id: approvalId };
        openDecideDialog({ approval, decision: 'rejected' });
    }
}

// ---------------------------------------------------------------------------
// Mount / unmount
// ---------------------------------------------------------------------------

export async function mountApprovalsView(containerEl, props = {}) {
    unmountApprovalsView();
    if (!containerEl || typeof containerEl.querySelector !== 'function') {
        throw new TypeError('mountApprovalsView requires a container element.');
    }
    disposed = false;
    activeProps = props && typeof props === 'object' ? { ...props } : {};
    activeProjectId = String(activeProps.projectId || 'default');
    activeFilterId = 'pending';

    rootEl = containerEl;
    rootEl.innerHTML = shellHtml();

    const clickHandler = onListClick;
    rootEl.addEventListener('click', clickHandler);
    eventListeners.push(() => rootEl?.removeEventListener('click', clickHandler));

    // Dialog Esc / backdrop close: native dialog handles Esc; also close on
    // cancel to keep state tidy.
    const dlg = getDialogEl();
    if (dlg) {
        const onCancel = (e) => { e.preventDefault(); closeDialog(); };
        dlg.addEventListener('cancel', onCancel);
        eventListeners.push(() => dlg.removeEventListener('cancel', onCancel));
    }

    await renderList();
    // Badge is refreshed independently of the visible filter so counts stay live.
    refreshPendingBadge();

    return function cleanup() {
        unmountApprovalsView();
    };
}

export function unmountApprovalsView() {
    disposed = true;
    stopCountdownTicker();
    lastRowsById.clear();
    for (const remove of eventListeners) {
        try { remove(); } catch (_) { /* ignore */ }
    }
    eventListeners = [];
    closeDialog();
    if (rootEl) {
        try { rootEl.innerHTML = ''; } catch (_) { /* ignore */ }
    }
    rootEl = null;
    activeProps = null;
    activeProjectId = '';
    activeFilterId = 'pending';
}

export default { mountApprovalsView, unmountApprovalsView };
