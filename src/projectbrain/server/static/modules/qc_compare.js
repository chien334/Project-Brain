/**
 * ProjectBrain — Multi-Member Test Case Compare (`qc_compare.js`)
 *
 * Host section: `#qcCompareTab` (standalone route `/app/qa/compare`)
 * Embedded mode: `mountEmbedded(containerEl, opts)` inside `qc_workbench.js` Compare sub-tab.
 * Exports `window.PBQcCompare = { init, onActivate, mountEmbedded, openComparison, refreshSets }`.
 *
 * Backend contracts (`routes/qa_uat.py` + `graphify_engine/qc_compare.py`):
 * - `GET    /qa/testcase-sets?project_id=...`
 * - `GET    /qa/testcase-sets/{set_id}?project_id=...`
 * - `PATCH  /qa/testcase-sets/{set_id}`
 * - `GET    /qa/testcase-sets/sample?format=xlsx|csv&lang=vi|en|ja`
 * - `POST   /qa/testcase-sets/upload` (multipart)
 * - `DELETE /qa/testcase-sets/{set_id}?project_id=...`
 * - `GET    /qa/uat/cycles?project_id=...`
 * - `POST   /qa/compare` (multipart when files staged, JSON otherwise; supports `background: true` -> 202)
 * - `GET    /qa/compare/jobs?project_id=...`
 * - `GET    /qa/compare/jobs/{job_id}?project_id=...`
 * - `POST   /qa/compare/jobs/{job_id}/cancel?project_id=...`
 * - `GET    /qa/comparisons?project_id=...`
 * - `GET    /qa/comparisons/{comparison_id}?project_id=...`
 * - `PATCH  /qa/comparisons/{comparison_id}/resolutions`
 * - `POST   /qa/comparisons/{comparison_id}/merge`
 * - `POST   /qa/comparisons/{comparison_id}/export` (blob download)
 * - `DELETE /qa/comparisons/{comparison_id}?project_id=...`
 * - `GET    /templates?project_id=...&category=qc`
 * - `GET    /sources/documents?project_id=...`
 *
 * Air-gap & security invariants:
 * - Zero inline `on*=` attributes (all listeners attached via `addEventListener`).
 * - Zero external CDN URLs.
 * - Zero decorative CSS keyframes, animations, or transitions.
 * - Balanced CSS braces.
 * - All dynamic values escaped via `PBWorkbench.escapeHTML(...)`.
 */

import { PBWorkbench } from './workbench_bridge.js';

const HOST_ID = 'qcCompareTab';
const STYLE_ID = 'pbQcCompareStyles';
const DIALOG_ID = 'qcCompareConfirmDialog';
const MIN_SOURCES = 2;
const MAX_SOURCES = 20;
const JOB_POLL_INTERVAL_MS = 800;
const MAX_DISPLAY_JOBS = 5;
const TERMINAL_JOB_STATUSES = new Set(['completed', 'failed', 'cancelled']);
const ALLOWED_EXTS = ['.xlsx', '.csv', '.json', '.md', '.docx'];
const RESTRICTED_WRITE_PERSONAS = new Set(['client', 'auditor', 'trainee']);
const RESTRICTED_WRITE_MEMBERSHIPS = new Set(['kb_reader', 'doc_reader']);

const esc = (v) => PBWorkbench.escapeHTML(v);

function getLocale() {
    try {
        const loc = window?.PBI18n?.getLocale?.() || window?.PB_I18N?.getLocale?.();
        if (loc) return String(loc).toLowerCase();
        const stored = typeof localStorage !== 'undefined' ? localStorage.getItem('pb_locale') : '';
        if (stored) return String(stored).toLowerCase();
    } catch (_) {
        // Ignore storage errors
    }
    return 'vi';
}

function t(vi, en, ja) {
    const loc = getLocale();
    if (loc.startsWith('ja') && ja) return ja;
    if (loc.startsWith('en')) return en;
    return vi;
}

function clampSampleLang(raw) {
    const s = String(raw || '').trim().toLowerCase();
    if (s.startsWith('en')) return 'en';
    if (s.startsWith('ja')) return 'ja';
    return 'vi';
}

function canMutateQc() {
    const account = PBWorkbench.getAccount();
    if (!account) return true;
    const role = String(account.effective_project_role || account.role || '').trim().toLowerCase();
    if (role === 'admin' || role === 'superadmin' || role === 'owner') return true;
    const persona = String(account.primary_persona || '').trim().toLowerCase();
    const memRole = String(account.project_membership_role || '').trim().toLowerCase();
    if (RESTRICTED_WRITE_PERSONAS.has(persona) || RESTRICTED_WRITE_MEMBERSHIPS.has(memRole)) {
        return false;
    }
    if (PBWorkbench.isPortalOnly()) return false;
    return PBWorkbench.hasCapability('qa:run') || PBWorkbench.hasCapability('uat:write');
}

function isExportAllowed() {
    if (PBWorkbench.isPortalOnly()) return false;
    const account = PBWorkbench.getAccount();
    if (!account) return true;
    return PBWorkbench.hasCapability('export:download') || PBWorkbench.hasCapability('qa:run');
}

function formatBytes(bytes) {
    const num = Number(bytes || 0);
    if (!Number.isFinite(num) || num <= 0) return '0 B';
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(2)} MB`;
}

function formatTimestamp(ms) {
    const val = Number(ms || 0);
    if (!Number.isFinite(val) || val <= 0) return '—';
    try {
        return new Date(val).toLocaleString();
    } catch (_) {
        return String(val);
    }
}

function stripExt(filename) {
    const s = String(filename || '').trim();
    const idx = s.lastIndexOf('.');
    return idx > 0 ? s.slice(0, idx) : (s || 'member');
}

function getExt(filename) {
    const s = String(filename || '').trim().toLowerCase();
    const idx = s.lastIndexOf('.');
    return idx >= 0 ? s.slice(idx) : '';
}

function parseContentDispositionFilename(headerVal, fallback) {
    if (!headerVal) return fallback;
    const mStar = headerVal.match(/filename\*=UTF-8''([^;\n]+)/i);
    if (mStar && mStar[1]) {
        try {
            return decodeURIComponent(mStar[1].trim().replace(/^["']|["']$/g, ''));
        } catch (_) {
            // Fall through
        }
    }
    const mPlain = headerVal.match(/filename="?([^";\n]+)"?/i);
    if (mPlain && mPlain[1]) {
        return mPlain[1].trim();
    }
    return fallback;
}

function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename || 'comparison_export';
    a.rel = 'noopener';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
        a.remove();
        URL.revokeObjectURL(url);
    }, 1000);
}

async function confirmActionSafe(title, message, confirmLabel = 'Delete') {
    if (typeof PBWorkbench.confirmAction === 'function') {
        try {
            const res = await PBWorkbench.confirmAction({
                title,
                message,
                confirmText: confirmLabel,
                danger: true
            });
            if (typeof res === 'boolean') return res;
        } catch (_) {
            // Use fallback dialog below
        }
    }
    return new Promise((resolve) => {
        let dlg = document.getElementById(DIALOG_ID);
        if (!dlg) {
            dlg = document.createElement('dialog');
            dlg.id = DIALOG_ID;
            dlg.className = 'dh-dialog';
            document.body.appendChild(dlg);
        }
        dlg.innerHTML = `
            <div class="qcc-dialog-body">
                <h3 style="margin:0 0 0.5rem;">${esc(title)}</h3>
                <p class="description-text" style="margin:0 0 1rem;">${esc(message)}</p>
                <div class="qcc-btn-row" style="justify-content:flex-end;">
                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-dlg="cancel">${esc(t('Hủy', 'Cancel', 'キャンセル'))}</button>
                    <button type="button" class="btn btn-danger btn-sm" data-qcc-dlg="ok">${esc(confirmLabel)}</button>
                </div>
            </div>
        `;
        const finish = (val) => {
            if (dlg.open) dlg.close();
            resolve(val);
        };
        dlg.querySelector('[data-qcc-dlg="cancel"]')?.addEventListener('click', () => finish(false), { once: true });
        dlg.querySelector('[data-qcc-dlg="ok"]')?.addEventListener('click', () => finish(true), { once: true });
        dlg.addEventListener('cancel', () => resolve(false), { once: true });
        dlg.showModal();
    });
}

function heatBucketClass(pct) {
    const val = Number(pct || 0);
    if (val >= 80) return 'qcc-heat-4';
    if (val >= 60) return 'qcc-heat-3';
    if (val >= 40) return 'qcc-heat-2';
    if (val >= 20) return 'qcc-heat-1';
    return 'qcc-heat-0';
}

function priorityPillClass(prio) {
    const p = String(prio || 'P2').toUpperCase();
    if (p === 'P0') return 'qcc-pill-danger';
    if (p === 'P1') return 'qcc-pill-warn';
    if (p === 'P2') return 'qcc-pill-info';
    return 'qcc-pill-ok';
}

function statusPillClass(status) {
    const s = String(status || '').toLowerCase();
    if (s === 'pushed_uat' || s === 'merged' || s === 'consensus') return 'qcc-pill-ok';
    if (s === 'conflict') return 'qcc-pill-danger';
    if (s === 'resolving' || s === 'duplicate') return 'qcc-pill-warn';
    if (s === 'unique' || s === 'completed') return 'qcc-pill-info';
    return 'qcc-pill-neutral';
}

function classificationLabel(cls) {
    const c = String(cls || '').toLowerCase();
    if (c === 'consensus') return t('Đồng thuận', 'Consensus', '合意');
    if (c === 'conflict') return t('Xung đột', 'Conflict', '競合');
    if (c === 'unique') return t('Thiếu phủ (Duy nhất)', 'Coverage Gap', 'カバレッジ不足');
    if (c === 'duplicate') return t('Trùng lặp', 'Duplicate', '重複');
    return c || 'cluster';
}

function formatListLines(val) {
    if (Array.isArray(val)) return val.map((x) => String(x || '').trim()).filter(Boolean);
    if (val === null || val === undefined) return [];
    return String(val).split('\n').map((s) => s.trim()).filter(Boolean);
}

// =========================================================================
// Scoped Styles (zero animations, zero external URLs, balanced braces)
// =========================================================================

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .qcc-shell { display: flex; flex-direction: column; gap: 1rem; }
        .qcc-header-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .qcc-btn-row { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .qcc-panel { background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 1rem; display: flex; flex-direction: column; gap: 0.85rem; }
        .qcc-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; }
        .qcc-panel-title { margin: 0; font-size: 0.98rem; font-weight: 700; display: inline-flex; align-items: center; gap: 0.45rem; color: var(--text-primary); }
        .qcc-picker-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.9rem; }
        .qcc-split-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.9rem; }
        .qcc-picker-col { background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.75rem; display: flex; flex-direction: column; gap: 0.6rem; min-width: 0; }
        .qcc-col-title { font-size: 0.8rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); display: flex; align-items: center; justify-content: space-between; gap: 0.4rem; }
        .qcc-dropzone { border: 2px dashed var(--border-strong); border-radius: var(--radius-sm); padding: 0.9rem 0.65rem; text-align: center; background: var(--bg-surface); cursor: pointer; font-size: 0.8rem; color: var(--text-muted); }
        .qcc-dropzone.is-dragover { border-color: var(--brand); background: var(--brand-tint); color: var(--brand); }
        .qcc-sample-bar { display: flex; flex-direction: column; gap: 0.4rem; padding: 0.5rem 0.55rem; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); }
        .qcc-sample-row { display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }
        .qcc-sample-lang { padding: 0.24rem 0.4rem; font-size: 0.74rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-canvas); color: var(--text-primary); }
        .qcc-sample-hint { font-size: 0.71rem; line-height: 1.35; color: var(--text-muted); }
        .qcc-scroll-list { display: flex; flex-direction: column; gap: 0.4rem; max-height: 240px; overflow-y: auto; padding-right: 0.15rem; }
        .qcc-item-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.45rem; padding: 0.45rem 0.55rem; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); font-size: 0.79rem; }
        .qcc-item-row.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .qcc-file-card { display: flex; flex-direction: column; gap: 0.35rem; padding: 0.5rem; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); font-size: 0.78rem; }
        .qcc-file-top { display: flex; align-items: center; justify-content: space-between; gap: 0.4rem; min-width: 0; }
        .qcc-file-name { font-weight: 600; color: var(--text-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .qcc-controls-grid { display: grid; grid-template-columns: 1.5fr 1fr 1fr auto; gap: 0.75rem; align-items: end; }
        .qcc-spec-baseline-bar { display: grid; grid-template-columns: 1fr 1.25fr; gap: 0.75rem; align-items: end; padding: 0.65rem 0.75rem; background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); }
        .qcc-spec-panel { background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.85rem; display: flex; flex-direction: column; gap: 0.65rem; }
        .qcc-spec-panel.has-gaps { border-left: 4px solid var(--danger); }
        .qcc-spec-row-uncovered td { background: var(--danger-tint); }
        .qcc-spec-row-uncovered td:first-child { border-left: 3px solid var(--danger); }
        .qcc-spec-gap-msg { color: var(--danger); font-weight: 600; font-size: 0.78rem; display: inline-flex; align-items: center; gap: 0.3rem; }
        .qcc-badge-wrap { display: flex; align-items: center; gap: 0.25rem; flex-wrap: wrap; }
        .qcc-range-wrap { display: flex; flex-direction: column; gap: 0.25rem; }
        .qcc-range-row { display: flex; align-items: center; gap: 0.5rem; }
        .qcc-range-row input[type="range"] { flex: 1; }
        .qcc-pill { display: inline-flex; align-items: center; gap: 0.28rem; padding: 0.14rem 0.5rem; border-radius: 999px; font-size: 0.72rem; font-weight: 600; border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); white-space: nowrap; }
        .qcc-pill-neutral { background: var(--bg-elevated); color: var(--text-muted); }
        .qcc-pill-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 35%, transparent); }
        .qcc-pill-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 35%, transparent); }
        .qcc-pill-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 35%, transparent); }
        .qcc-pill-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 35%, transparent); }
        .qcc-pill-brand { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 35%, transparent); }
        .qcc-banner { padding: 0.65rem 0.9rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-elevated); display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; font-size: 0.82rem; }
        .qcc-banner.is-info { background: var(--info-tint); border-color: color-mix(in oklab, var(--info) 38%, transparent); }
        .qcc-banner.is-warn { background: var(--amber-tint); border-color: color-mix(in oklab, var(--amber) 38%, transparent); }
        .qcc-banner.is-danger { background: var(--danger-tint); border-color: color-mix(in oklab, var(--danger) 38%, transparent); }
        .qcc-banner.is-ok { background: var(--success-tint); border-color: color-mix(in oklab, var(--success) 38%, transparent); }
        .qcc-kpi-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 0.65rem; }
        .qcc-kpi-card { background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.7rem 0.85rem; }
        .qcc-kpi-label { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); font-weight: 600; }
        .qcc-kpi-val { font-size: 1.25rem; font-weight: 800; margin-top: 0.2rem; color: var(--text-primary); }
        .qcc-kpi-sub { font-size: 0.71rem; color: var(--text-muted); margin-top: 0.12rem; }
        .qcc-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .qcc-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
        .qcc-table th, .qcc-table td { padding: 0.48rem 0.62rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: middle; }
        .qcc-table th { font-size: 0.71rem; text-transform: uppercase; letter-spacing: 0.03em; color: var(--text-muted); background: var(--bg-elevated); white-space: nowrap; }
        .qcc-table tbody tr:last-child td { border-bottom: none; }
        .qcc-heat-cell { text-align: center; font-variant-numeric: tabular-nums; font-weight: 600; }
        .qcc-heat-0 { background: transparent; color: var(--text-muted); }
        .qcc-heat-1 { background: color-mix(in oklab, var(--brand) 12%, transparent); }
        .qcc-heat-2 { background: color-mix(in oklab, var(--brand) 22%, transparent); }
        .qcc-heat-3 { background: color-mix(in oklab, var(--brand) 34%, transparent); }
        .qcc-heat-4 { background: color-mix(in oklab, var(--brand) 48%, transparent); color: var(--text-primary); }
        .qcc-filter-bar { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.6rem; }
        .qcc-filter-tabs { display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }
        .qcc-tab-btn { display: inline-flex; align-items: center; gap: 0.35rem; padding: 0.36rem 0.72rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-muted); font-size: 0.79rem; font-weight: 600; cursor: pointer; }
        .qcc-tab-btn.active { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 42%, transparent); }
        .qcc-search-input { min-width: 220px; max-width: 320px; padding: 0.36rem 0.6rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-canvas); color: var(--text-primary); font-size: 0.8rem; }
        .qcc-cluster-list { display: flex; flex-direction: column; gap: 0.8rem; }
        .qcc-cluster-card { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); background: var(--bg-canvas); padding: 0.85rem; display: flex; flex-direction: column; gap: 0.65rem; }
        .qcc-cluster-card.is-conflict { border-left: 4px solid var(--danger); }
        .qcc-cluster-card.is-consensus { border-left: 4px solid var(--success); }
        .qcc-cluster-card.is-unique { border-left: 4px solid var(--info); }
        .qcc-cluster-card.is-duplicate { border-left: 4px solid var(--amber); }
        .qcc-cluster-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; }
        .qcc-diff-chips { display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }
        .qcc-sbs-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 0.65rem; }
        .qcc-member-card { background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.65rem; display: flex; flex-direction: column; gap: 0.45rem; font-size: 0.79rem; min-width: 0; }
        .qcc-member-card.is-chosen { border-color: var(--success); background: var(--success-tint); }
        .qcc-member-head { display: flex; align-items: center; justify-content: space-between; gap: 0.35rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.35rem; }
        .qcc-field-block { display: flex; flex-direction: column; gap: 0.14rem; padding: 0.25rem 0.35rem; border-radius: 4px; }
        .qcc-field-block.qcc-diff-hit { background: var(--amber-tint); border: 1px solid color-mix(in oklab, var(--amber) 45%, transparent); }
        .qcc-field-lbl { font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); font-weight: 700; }
        .qcc-field-val { color: var(--text-primary); word-break: break-word; }
        .qcc-step-list { margin: 0; padding-left: 1.15rem; }
        .qcc-step-list li { margin-bottom: 0.12rem; }
        .qcc-resolver-bar { background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.6rem 0.7rem; display: flex; flex-direction: column; gap: 0.5rem; }
        .qcc-radio-group { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .qcc-radio-opt { display: inline-flex; align-items: center; gap: 0.3rem; font-size: 0.78rem; padding: 0.22rem 0.5rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-canvas); cursor: pointer; }
        .qcc-radio-opt.is-active { border-color: var(--brand); background: var(--brand-tint); color: var(--brand); font-weight: 600; }
        .qcc-custom-edit-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.5rem; padding-top: 0.45rem; border-top: 1px solid var(--border-subtle); }
        .qcc-save-bar { position: sticky; bottom: 0.5rem; z-index: 4; display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; padding: 0.65rem 0.9rem; background: var(--bg-elevated); border: 1px solid var(--brand); border-radius: var(--radius-sm); }
        .qcc-action-bar { display: grid; grid-template-columns: 1.35fr 1fr; gap: 0.9rem; }
        .qcc-form-inline { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.55rem; }
        .qcc-check-label { display: inline-flex; align-items: center; gap: 0.38rem; font-size: 0.79rem; color: var(--text-primary); cursor: pointer; }
        .qcc-dialog-body { padding: 1.1rem; min-width: 320px; max-width: 460px; }
        .qcc-muted { color: var(--text-muted); font-size: 0.78rem; }
        .qcc-input-sm { padding: 0.28rem 0.48rem; font-size: 0.78rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-canvas); color: var(--text-primary); width: 100%; }
        .qcc-empty { text-align: center; padding: 1.25rem; color: var(--text-muted); font-size: 0.82rem; }
        .qcc-run-meta-bar { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; padding: 0.55rem 0.75rem; background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); }
        .qcc-jobs-bar { display: flex; flex-direction: column; gap: 0.55rem; padding: 0.7rem 0.85rem; background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); }
        .qcc-jobs-bar[hidden] { display: none; }
        .qcc-job-card { display: flex; flex-direction: column; gap: 0.4rem; padding: 0.6rem 0.75rem; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); }
        .qcc-job-card.is-running { border-left: 3px solid var(--brand); }
        .qcc-job-card.is-cancelling { border-left: 3px solid var(--amber); }
        .qcc-job-card.is-completed { border-left: 3px solid var(--success); }
        .qcc-job-card.is-failed { border-left: 3px solid var(--danger); }
        .qcc-job-card.is-cancelled { border-left: 3px solid var(--text-muted); }
        .qcc-job-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .qcc-progress-track { width: 100%; height: 8px; background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: 999px; overflow: hidden; }
        .qcc-progress-fill { height: 100%; background: var(--brand); border-radius: 999px; }
        .qcc-progress-fill.is-cancelling { background: var(--amber); }
        .qcc-progress-fill.is-completed { background: var(--success); }
        .qcc-progress-fill.is-failed { background: var(--danger); }
        .qcc-progress-fill.is-cancelled { background: var(--text-muted); }
        .qcc-picker-grid.has-expanded-set { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        .qcc-picker-col-sets.has-expanded-set { grid-column: 1 / -1; order: 3; }
        .qcc-picker-col-sets.has-expanded-set .qcc-scroll-list { max-height: 560px; }
        .qcc-set-group { display: flex; flex-direction: column; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .qcc-set-group > .qcc-item-row { border: none; border-radius: var(--radius-sm); background: transparent; }
        .qcc-set-group.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .qcc-set-drawer { border-top: 1px solid var(--border-subtle); background: var(--bg-canvas); padding: 0.7rem; display: flex; flex-direction: column; gap: 0.6rem; border-bottom-left-radius: var(--radius-sm); border-bottom-right-radius: var(--radius-sm); }
        .qcc-set-drawer-bar { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .qcc-set-add-form { background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.65rem; display: flex; flex-direction: column; gap: 0.5rem; }
        .qcc-set-add-grid { display: grid; grid-template-columns: minmax(0, 2fr) minmax(90px, 0.65fr); gap: 0.5rem; }
        .qcc-set-tc-table-wrap { max-height: 300px; overflow: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .qcc-tc-expected { max-width: 280px; white-space: pre-wrap; word-break: break-word; }
        @media (max-width: 1080px) {
            .qcc-picker-grid, .qcc-picker-grid.has-expanded-set, .qcc-action-bar { grid-template-columns: 1fr; }
            .qcc-picker-col-sets.has-expanded-set { grid-column: auto; order: 0; }
            .qcc-controls-grid { grid-template-columns: 1fr 1fr; }
        }
        @media (max-width: 720px) {
            .qcc-split-2, .qcc-controls-grid, .qcc-spec-baseline-bar, .qcc-custom-edit-grid, .qcc-form-inline, .qcc-set-add-grid { grid-template-columns: 1fr; }
        }
    `;
    document.head.appendChild(style);
}

// =========================================================================
// Module State
// =========================================================================

let hostContainer = null;
let isEmbedded = false;
let embeddedHideHeader = false;
let initialized = false;
let nextFileUid = 1;
let jobPollTimer = null;
let jobPollInFlight = false;
let lifecycleCleanupBound = false;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    loadingMeta: false,
    metaError: '',
    sets: [],
    uatCycles: [],
    qcTemplates: [],
    projectDocs: [],
    history: [],
    historyExpanded: true,
    // Background comparison jobs state
    activeJobs: [],
    dismissedJobIds: new Set(),
    // Expandable Saved Set Drawer state
    expandedSetIds: new Set(),
    setDetailsById: {}, // setId -> { loading, error, testcases: [...] }
    setFilters: {}, // setId -> filter text
    setAddOpenIds: new Set(), // setId with inline "+ Thêm Test Case" open
    setAddDrafts: {}, // setId -> { title, priority, steps, expected_result }
    setMutatingIds: new Set(), // setId currently PATCHing
    // Source Picker state
    stagedFiles: [], // [{ uid, file, authorMember, saving }]
    sampleLang: '',
    sampleDownloading: '',
    selectedSetIds: new Set(),
    selectedCycleIds: new Set(),
    picker: {
        title: '',
        threshold: 0.65,
        matchStrategy: 'hybrid_deterministic',
        useLlmTiebreak: false,
        useProjectRequirements: false,
        referenceDocKey: '',
        runInBackground: true,
        running: false,
        error: '',
        warnings: []
    },
    // Active comparison dashboard state
    activeComparison: null,
    activeLoading: false,
    activeError: '',
    specCoverageExpanded: true,
    specCoverageFilter: 'all', // all | uncovered | covered
    syncingRtmLinks: false,
    filterTab: 'all', // all | conflict | unique | consensus | duplicate
    searchQuery: '',
    // Draft conflict resolutions keyed by cluster_id
    draftResolutions: {},
    dirtyResolutionIds: new Set(),
    savingResolutions: false,
    // Merge Golden Suite state
    merge: {
        title: '',
        includeUnanimous: true,
        includeUnique: true,
        defaultConflictStrategy: 'highest_priority',
        pushToCycleId: '',
        running: false,
        error: '',
        result: null
    },
    // Export state
    exp: {
        format: 'xlsx',
        templateId: '',
        includeMergedOnly: false,
        running: false,
        error: ''
    }
};

// =========================================================================
// Data Loading Helpers
// =========================================================================

function buildQs(extra = {}) {
    const params = new URLSearchParams({ project_id: state.projectId });
    if (state.branch && state.branch !== '%') params.set('branch', state.branch);
    Object.entries(extra).forEach(([k, v]) => {
        if (v !== undefined && v !== null && String(v).trim() !== '') {
            params.set(k, String(v));
        }
    });
    return params.toString();
}

function pruneSetCacheByIds(validIds) {
    for (const id of Array.from(state.selectedSetIds)) {
        if (!validIds.has(id)) state.selectedSetIds.delete(id);
    }
    for (const id of Array.from(state.expandedSetIds)) {
        if (!validIds.has(id)) state.expandedSetIds.delete(id);
    }
    for (const id of Array.from(state.setAddOpenIds)) {
        if (!validIds.has(id)) state.setAddOpenIds.delete(id);
    }
    for (const id of Array.from(state.setMutatingIds)) {
        if (!validIds.has(id)) state.setMutatingIds.delete(id);
    }
    Object.keys(state.setDetailsById).forEach((id) => {
        if (!validIds.has(id)) delete state.setDetailsById[id];
    });
    Object.keys(state.setFilters).forEach((id) => {
        if (!validIds.has(id)) delete state.setFilters[id];
    });
    Object.keys(state.setAddDrafts).forEach((id) => {
        if (!validIds.has(id)) delete state.setAddDrafts[id];
    });
}

function isLlmModeEnabled() {
    return Boolean(state.picker.useLlmTiebreak) || state.picker.matchStrategy === 'hybrid_llm';
}

function getLlmModeBadgeMeta() {
    if (isLlmModeEnabled()) {
        return {
            cls: 'qcc-pill-warn',
            icon: 'fa-wand-magic-sparkles',
            text: t(
                'Có gọi LLM Tie-Break (Tối đa 15 cặp / 25s)',
                'Uses LLM Tie-Break (Max 15 pairs / 25s)',
                'LLMタイブレーク使用 (最大15ペア / 25秒)'
            )
        };
    }
    return {
        cls: 'qcc-pill-ok',
        icon: 'fa-bolt',
        text: t(
            'Không gọi LLM (Thuật toán nhanh)',
            'No LLM (Fast Algorithm)',
            'LLM不使用 (高速アルゴリズム)'
        )
    };
}

function updateLlmModeBadgeDom() {
    const el = hostContainer?.querySelector('#qccLlmModeBadge');
    if (!el) return;
    const meta = getLlmModeBadgeMeta();
    el.className = `qcc-pill ${meta.cls}`;
    el.innerHTML = `<i class="fa-solid ${meta.icon}" aria-hidden="true"></i> ${esc(meta.text)}`;
}

function isHostVisible() {
    if (!hostContainer || !hostContainer.isConnected) return false;
    const tabEl = isEmbedded ? hostContainer.closest('.tab-content') : hostContainer;
    if (tabEl && tabEl.classList.contains('tab-content')) {
        return tabEl.classList.contains('active');
    }
    return !hostContainer.hidden;
}

function isUserTypingInHost() {
    if (!hostContainer || typeof document === 'undefined') return false;
    const active = document.activeElement;
    if (!active || !hostContainer.contains(active)) return false;
    const tag = String(active.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

function hasInFlightJobs() {
    return state.activeJobs.some((j) => j && !TERMINAL_JOB_STATUSES.has(String(j.status || '').toLowerCase()));
}

function stopJobPolling() {
    if (jobPollTimer !== null) {
        clearTimeout(jobPollTimer);
        jobPollTimer = null;
    }
}

function ensureJobPolling() {
    if (jobPollTimer !== null) return;
    if (!hasInFlightJobs() || !isHostVisible() || PBWorkbench.isPortalOnly()) return;
    jobPollTimer = setTimeout(pollActiveJobs, JOB_POLL_INTERVAL_MS);
}

function refreshHistorySilently() {
    const targetProject = state.projectId;
    PBWorkbench.apiJson(`/qa/comparisons?${buildQs({ limit: 100 })}`)
        .then((res) => {
            if (state.projectId !== targetProject) return;
            state.history = Array.isArray(res?.comparisons) ? res.comparisons : [];
            if (!isUserTypingInHost()) {
                render();
            }
        })
        .catch(() => {});
}

function applyCompletedComparison(data, { showToastMsg = true, toastText = '' } = {}) {
    if (!data || typeof data !== 'object') return;
    state.activeComparison = data;
    state.picker.warnings = Array.isArray(data?.warnings) ? data.warnings : [];
    state.merge.title = data?.title ? `${data.title} — Golden Suite` : 'Golden Suite';
    state.merge.result = null;
    state.merge.error = '';
    state.exp.error = '';
    state.specCoverageExpanded = true;
    state.specCoverageFilter = 'all';
    state.filterTab = Number(data?.summary_metrics?.conflict_count || 0) > 0 ? 'conflict' : 'all';
    state.searchQuery = '';
    hydrateDraftResolutions(data);
    if (showToastMsg) {
        PBWorkbench.showToast(
            toastText || `${t('Đã hoàn tất so sánh', 'Comparison completed')}: ${data?.summary_metrics?.total_clusters || 0} ${t('cụm', 'clusters')}`,
            'success'
        );
    }
}

async function loadActiveJobs() {
    if (!state.projectId || PBWorkbench.isPortalOnly()) return [];
    const targetProject = state.projectId;
    try {
        const res = await PBWorkbench.apiJson(`/qa/compare/jobs?project_id=${encodeURIComponent(targetProject)}`);
        if (state.projectId !== targetProject) return [];
        const jobs = Array.isArray(res?.jobs) ? res.jobs : [];
        state.activeJobs = jobs;
        patchJobsBarDom();
        if (hasInFlightJobs()) {
            ensureJobPolling();
        } else {
            stopJobPolling();
        }
        return jobs;
    } catch (_) {
        return [];
    }
}

async function pollActiveJobs() {
    jobPollTimer = null;
    if (jobPollInFlight) return;
    if (!isHostVisible() || PBWorkbench.isPortalOnly()) {
        stopJobPolling();
        return;
    }
    const inFlight = state.activeJobs.filter(
        (j) => j && !TERMINAL_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
    if (inFlight.length === 0) return;

    jobPollInFlight = true;
    const targetProject = state.projectId;
    let shouldRenderFull = false;
    let shouldRefreshHistory = false;
    let autoOpenCompId = '';

    try {
        const results = await Promise.allSettled(
            inFlight.map((job) => PBWorkbench.apiJson(
                `/qa/compare/jobs/${encodeURIComponent(job.job_id)}?project_id=${encodeURIComponent(targetProject)}`
            ))
        );
        if (state.projectId !== targetProject) return;

        results.forEach((outcome, idx) => {
            const existing = inFlight[idx];
            if (!existing) return;
            const prevStatus = String(existing.status || '').toLowerCase();
            if (outcome.status === 'fulfilled' && outcome.value) {
                const payload = outcome.value;
                const nextStatus = String(payload.status || existing.status || 'running').toLowerCase();
                existing.status = nextStatus;
                existing.progress = Number.isFinite(Number(payload.progress)) ? Number(payload.progress) : existing.progress;
                existing.phase = payload.phase || existing.phase;
                existing.message = payload.message || existing.message;
                existing.uses_llm = payload.uses_llm !== undefined ? Boolean(payload.uses_llm) : Boolean(existing.uses_llm);
                existing.comparison_id = payload.comparison_id || existing.comparison_id;
                existing.error = payload.error || null;
                existing.warnings = Array.isArray(payload.warnings) ? payload.warnings : existing.warnings;
                existing.updated_at = payload.updated_at || Date.now();

                if (!TERMINAL_JOB_STATUSES.has(prevStatus) && nextStatus === 'completed') {
                    shouldRefreshHistory = true;
                    const busyEditing = state.dirtyResolutionIds.size > 0 || isUserTypingInHost();
                    if (!busyEditing && payload.comparison) {
                        applyCompletedComparison(payload.comparison, {
                            toastText: t(
                                'So sánh nền đã hoàn tất — đã mở kết quả.',
                                'Background comparison completed — results opened.'
                            )
                        });
                        shouldRenderFull = true;
                    } else if (!busyEditing && payload.comparison_id) {
                        autoOpenCompId = String(payload.comparison_id);
                    } else {
                        PBWorkbench.showToast(
                            t(
                                'So sánh nền đã hoàn tất! Bấm "Mở kết quả" trong thanh tác vụ để xem.',
                                'Background comparison completed! Click "Open Result" in the jobs bar.'
                            ),
                            'success'
                        );
                    }
                } else if (!TERMINAL_JOB_STATUSES.has(prevStatus) && nextStatus === 'cancelled') {
                    PBWorkbench.showToast(
                        t('Đã dừng tác vụ so sánh nền.', 'Background comparison cancelled.'),
                        'info'
                    );
                } else if (!TERMINAL_JOB_STATUSES.has(prevStatus) && nextStatus === 'failed') {
                    PBWorkbench.showToast(
                        existing.error || existing.message || t('Tác vụ so sánh nền thất bại.', 'Background comparison failed.'),
                        'error'
                    );
                }
            } else if (outcome.status === 'rejected') {
                const errStatus = Number(outcome.reason?.status || 0);
                if (errStatus === 404) {
                    existing.status = 'failed';
                    existing.phase = 'failed';
                    existing.error = t('Tác vụ không còn tồn tại trên máy chủ.', 'Job no longer exists on server.');
                }
            }
        });
    } finally {
        jobPollInFlight = false;
    }

    if (autoOpenCompId) {
        await openComparison(autoOpenCompId);
    } else if (shouldRenderFull) {
        render();
    } else {
        patchJobsBarDom();
    }

    if (shouldRefreshHistory) {
        refreshHistorySilently();
    }
    if (hasInFlightJobs() && isHostVisible()) {
        ensureJobPolling();
    }
}

async function cancelBackgroundJob(jobId) {
    const jid = String(jobId || '').trim();
    if (!jid) return;
    const job = state.activeJobs.find((j) => j.job_id === jid);
    if (job) {
        job.status = 'cancelling';
        job.phase = 'cancelling';
        job.message = t('Đang gửi yêu cầu dừng...', 'Cancellation requested...');
        patchJobsBarDom();
    }
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/compare/jobs/${encodeURIComponent(jid)}/cancel?project_id=${encodeURIComponent(state.projectId)}`,
            { method: 'POST' }
        );
        const nextStatus = String(res?.status || 'cancelling').toLowerCase();
        if (job) {
            job.status = nextStatus;
            if (nextStatus === 'cancelled') {
                job.phase = 'cancelled';
                job.message = t('Đã dừng theo yêu cầu.', 'Cancelled by user');
            }
        }
        PBWorkbench.showToast(
            nextStatus === 'cancelled'
                ? t('Đã dừng tác vụ so sánh.', 'Comparison job cancelled.')
                : t('Đã gửi lệnh dừng — đang dừng tác vụ...', 'Stop requested — cancelling job...'),
            'info'
        );
        patchJobsBarDom();
        if (hasInFlightJobs()) ensureJobPolling();
    } catch (err) {
        if (job && job.status === 'cancelling') {
            job.status = 'running';
            job.phase = 'matching';
        }
        patchJobsBarDom();
        PBWorkbench.showToast(err?.message || t('Không dừng được tác vụ.', 'Failed to cancel job.'), 'error');
    }
}

export async function refreshSets() {
    if (!state.projectId || PBWorkbench.isPortalOnly()) return [];
    try {
        const res = await PBWorkbench.apiJson(`/qa/testcase-sets?${buildQs({ limit: 200 })}`);
        const sets = Array.isArray(res?.sets) ? res.sets : [];
        state.sets = sets;
        // Prune deleted set selections & cached drawer state
        const validIds = new Set(sets.map((s) => s.id));
        pruneSetCacheByIds(validIds);
        render();
        return sets;
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Không tải được danh sách bộ test case.', 'Failed to load testcase sets.'), 'error');
        return [];
    }
}

async function loadAllMetadata() {
    if (PBWorkbench.isPortalOnly()) return;
    state.loadingMeta = true;
    state.metaError = '';
    render();
    try {
        const docsBranchQs = state.branch && state.branch !== '%' ? `&branch=${encodeURIComponent(state.branch)}` : '';
        const [setsRes, cyclesRes, cmpRes, tplRes, docsRes, jobsRes] = await Promise.all([
            PBWorkbench.apiJson(`/qa/testcase-sets?${buildQs({ limit: 200 })}`).catch(() => ({ sets: [] })),
            PBWorkbench.apiJson(`/qa/uat/cycles?project_id=${encodeURIComponent(state.projectId)}`).catch(() => ({ cycles: [] })),
            PBWorkbench.apiJson(`/qa/comparisons?${buildQs({ limit: 100 })}`).catch(() => ({ comparisons: [] })),
            PBWorkbench.apiJson(`/templates?project_id=${encodeURIComponent(state.projectId)}&category=qc`).catch(() => ({ templates: [] })),
            PBWorkbench.apiJson(`/sources/documents?project_id=${encodeURIComponent(state.projectId)}${docsBranchQs}`).catch(() => ({ documents: [] })),
            PBWorkbench.apiJson(`/qa/compare/jobs?project_id=${encodeURIComponent(state.projectId)}`).catch(() => ({ jobs: [] }))
        ]);
        state.sets = Array.isArray(setsRes?.sets) ? setsRes.sets : [];
        state.uatCycles = Array.isArray(cyclesRes) ? cyclesRes : (Array.isArray(cyclesRes?.cycles) ? cyclesRes.cycles : []);
        state.history = Array.isArray(cmpRes?.comparisons) ? cmpRes.comparisons : [];
        state.qcTemplates = Array.isArray(tplRes?.templates) ? tplRes.templates : [];
        state.activeJobs = Array.isArray(jobsRes?.jobs) ? jobsRes.jobs : [];
        const rawDocs = Array.isArray(docsRes?.documents) ? docsRes.documents : [];
        const seenDocKeys = new Set();
        state.projectDocs = rawDocs.filter((d) => {
            const dk = String(d?.doc_key || '').trim();
            if (!dk || seenDocKeys.has(dk)) return false;
            seenDocKeys.add(dk);
            return true;
        });

        const validSetIds = new Set(state.sets.map((s) => s.id));
        pruneSetCacheByIds(validSetIds);
        const validCycleIds = new Set(state.uatCycles.map((c) => c.id));
        for (const id of Array.from(state.selectedCycleIds)) {
            if (!validCycleIds.has(id)) state.selectedCycleIds.delete(id);
        }
        if (state.merge.pushToCycleId && !validCycleIds.has(state.merge.pushToCycleId)) {
            state.merge.pushToCycleId = '';
        }
        const validTplIds = new Set(state.qcTemplates.map((tp) => tp.id));
        if (state.exp.templateId && !validTplIds.has(state.exp.templateId)) {
            state.exp.templateId = '';
        }
        if (state.picker.referenceDocKey && !seenDocKeys.has(state.picker.referenceDocKey)) {
            state.picker.referenceDocKey = '';
        }
    } catch (err) {
        state.metaError = err?.message || t('Không tải được dữ liệu so sánh.', 'Failed to load compare metadata.');
    } finally {
        state.loadingMeta = false;
        render();
        if (hasInFlightJobs()) {
            ensureJobPolling();
        } else {
            stopJobPolling();
        }
    }
}

function hydrateDraftResolutions(comp) {
    state.draftResolutions = {};
    state.dirtyResolutionIds.clear();
    if (!comp || !Array.isArray(comp.clusters)) return;
    const resMap = comp.resolutions && typeof comp.resolutions === 'object' ? comp.resolutions : {};
    comp.clusters.forEach((cluster) => {
        const cid = cluster.cluster_id;
        const saved = resMap[cid] || cluster.resolution;
        if (saved && saved.action) {
            state.draftResolutions[cid] = {
                cluster_id: cid,
                action: String(saved.action),
                chosen_member: saved.chosen_member || '',
                note: saved.note || '',
                merged_case: saved.merged_case ? { ...saved.merged_case } : null
            };
        }
    });
}

function ensureCustomCaseDraft(cluster) {
    const cid = cluster.cluster_id;
    const existing = state.draftResolutions[cid]?.merged_case;
    if (existing) return existing;
    const entries = Array.isArray(cluster.entries) ? cluster.entries : [];
    const base = entries[0] || {};
    return {
        case_id: base.case_id || cluster.case_id || '',
        title: base.title || cluster.title || '',
        priority: base.priority || cluster.priority || 'P2',
        severity: base.severity || 'medium',
        preconditions: formatListLines(base.preconditions),
        steps: formatListLines(base.steps),
        expected_result: base.expected_result || '',
        notes: base.notes || ''
    };
}

export async function openComparison(comparisonId) {
    const cid = String(comparisonId || '').trim();
    if (!cid) return null;
    state.activeLoading = true;
    state.activeError = '';
    state.merge.result = null;
    state.merge.error = '';
    state.exp.error = '';
    render();
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/comparisons/${encodeURIComponent(cid)}?project_id=${encodeURIComponent(state.projectId)}`
        );
        const comp = res?.comparison || res;
        state.activeComparison = comp;
        state.merge.title = comp?.title ? `${comp.title} — Golden Suite` : 'Golden Suite';
        state.specCoverageExpanded = true;
        state.specCoverageFilter = 'all';
        state.filterTab = Number(comp?.summary_metrics?.conflict_count || 0) > 0 ? 'conflict' : 'all';
        state.searchQuery = '';
        hydrateDraftResolutions(comp);
        return comp;
    } catch (err) {
        state.activeError = err?.message || t('Không mở được kết quả so sánh.', 'Failed to open comparison.');
        PBWorkbench.showToast(state.activeError, 'error');
        return null;
    } finally {
        state.activeLoading = false;
        render();
    }
}

// =========================================================================
// Actions
// =========================================================================

function stageFiles(fileList) {
    const files = Array.from(fileList || []);
    let added = 0;
    files.forEach((file) => {
        const ext = getExt(file.name);
        if (!ALLOWED_EXTS.includes(ext)) {
            PBWorkbench.showToast(
                `${file.name}: ${t('Định dạng không hỗ trợ', 'Unsupported format')} (${ALLOWED_EXTS.join(', ')})`,
                'warning'
            );
            return;
        }
        state.stagedFiles.push({
            uid: `f_${nextFileUid++}`,
            file,
            authorMember: stripExt(file.name),
            saving: false
        });
        added += 1;
    });
    if (added > 0) render();
}

async function saveStagedFileAsSet(uid) {
    const entry = state.stagedFiles.find((f) => f.uid === uid);
    if (!entry) return;
    const author = String(entry.authorMember || '').trim() || stripExt(entry.file.name);
    entry.saving = true;
    render();
    try {
        const fd = new FormData();
        fd.append('file', entry.file);
        fd.append('project_id', state.projectId);
        fd.append('branch', state.branch || 'main');
        fd.append('source_id', state.sourceId || '__default__');
        fd.append('author_member', author);
        fd.append('title', stripExt(entry.file.name));
        const res = await PBWorkbench.apiJson('/qa/testcase-sets/upload', {
            method: 'POST',
            body: fd
        });
        const savedSet = res?.set;
        if (savedSet?.id) {
            state.selectedSetIds.add(savedSet.id);
        }
        state.stagedFiles = state.stagedFiles.filter((f) => f.uid !== uid);
        const warnCount = Array.isArray(res?.warnings) ? res.warnings.length : 0;
        PBWorkbench.showToast(
            `${t('Đã lưu bộ test case', 'Saved set')}: ${savedSet?.title || entry.file.name} (${savedSet?.testcase_count || 0})${warnCount ? ` · ${warnCount} warn` : ''}`,
            'success'
        );
        await refreshSets();
    } catch (err) {
        entry.saving = false;
        PBWorkbench.showToast(err?.message || t('Lưu bộ test case thất bại.', 'Failed to save testcase set.'), 'error');
        render();
    }
}

async function deleteSavedSet(setId, setTitle) {
    const ok = await confirmActionSafe(
        t('Xóa bộ Test Case', 'Delete Test Case Set', 'テストケースセットを削除'),
        `${t('Bạn chắc chắn muốn xóa', 'Delete saved set')} "${setTitle || setId}"?`,
        t('Xóa', 'Delete', '削除')
    );
    if (!ok) return;
    try {
        await PBWorkbench.apiJson(
            `/qa/testcase-sets/${encodeURIComponent(setId)}?project_id=${encodeURIComponent(state.projectId)}`,
            { method: 'DELETE' }
        );
        state.selectedSetIds.delete(setId);
        state.expandedSetIds.delete(setId);
        state.setAddOpenIds.delete(setId);
        state.setMutatingIds.delete(setId);
        delete state.setDetailsById[setId];
        delete state.setFilters[setId];
        delete state.setAddDrafts[setId];
        PBWorkbench.showToast(t('Đã xóa bộ test case.', 'Deleted testcase set.'), 'success');
        await refreshSets();
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Xóa thất bại.', 'Failed to delete set.'), 'error');
    }
}

async function fetchSetDetails(setId) {
    const sid = String(setId || '').trim();
    if (!sid) return;
    const targetProject = state.projectId;
    state.setDetailsById[sid] = {
        ...(state.setDetailsById[sid] || {}),
        loading: true,
        error: ''
    };
    render();
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/testcase-sets/${encodeURIComponent(sid)}?project_id=${encodeURIComponent(targetProject)}`
        );
        if (state.projectId !== targetProject) return;
        const setData = res?.set || res || {};
        const testcases = Array.isArray(setData.testcases) ? setData.testcases : [];
        state.setDetailsById[sid] = {
            loading: false,
            error: '',
            testcases,
            loadedAt: Date.now()
        };
        const listEntry = state.sets.find((s) => s.id === sid);
        if (listEntry) {
            listEntry.testcase_count = Number.isFinite(Number(setData.testcase_count))
                ? Number(setData.testcase_count)
                : testcases.length;
        }
    } catch (err) {
        if (state.projectId !== targetProject) return;
        state.setDetailsById[sid] = {
            loading: false,
            error: err?.message || t('Không tải được chi tiết bộ test case.', 'Failed to load testcase set details.'),
            testcases: state.setDetailsById[sid]?.testcases || []
        };
    } finally {
        render();
    }
}

function toggleExpandSet(setId) {
    const sid = String(setId || '').trim();
    if (!sid) return;
    if (state.expandedSetIds.has(sid)) {
        state.expandedSetIds.delete(sid);
        render();
        return;
    }
    state.expandedSetIds.add(sid);
    const cached = state.setDetailsById[sid];
    if (!cached || (!cached.loading && !Array.isArray(cached.testcases))) {
        fetchSetDetails(sid);
    } else {
        render();
    }
}

function ensureSetAddDraft(setId) {
    if (!state.setAddDrafts[setId]) {
        state.setAddDrafts[setId] = {
            title: '',
            priority: 'P2',
            steps: '',
            expected_result: ''
        };
    }
    return state.setAddDrafts[setId];
}

function syncUpdatedSetPayload(setId, res) {
    const updated = res?.set || res || {};
    const testcases = Array.isArray(updated.testcases) ? updated.testcases : [];
    state.setDetailsById[setId] = {
        loading: false,
        error: '',
        testcases,
        loadedAt: Date.now()
    };
    const listEntry = state.sets.find((s) => s.id === setId);
    if (listEntry) {
        listEntry.testcase_count = Number.isFinite(Number(updated.testcase_count))
            ? Number(updated.testcase_count)
            : testcases.length;
        if (updated.title) listEntry.title = updated.title;
        if (updated.author_member) listEntry.author_member = updated.author_member;
    }
}

async function removeTestCaseFromSet(setId, idx) {
    const sid = String(setId || '').trim();
    const numericIdx = Number(idx);
    if (!sid || !Number.isInteger(numericIdx) || numericIdx < 0) return;
    if (state.setMutatingIds.has(sid)) return;
    state.setMutatingIds.add(sid);
    render();
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/testcase-sets/${encodeURIComponent(sid)}`,
            {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    remove_indices: [numericIdx]
                })
            }
        );
        syncUpdatedSetPayload(sid, res);
        PBWorkbench.showToast(t('Đã xóa test case khỏi bộ.', 'Removed test case from set.'), 'success');
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Xóa test case thất bại.', 'Failed to remove test case.'), 'error');
    } finally {
        state.setMutatingIds.delete(sid);
        render();
    }
}

async function addTestCaseToSet(setId) {
    const sid = String(setId || '').trim();
    if (!sid || state.setMutatingIds.has(sid)) return;
    const draft = ensureSetAddDraft(sid);
    const title = String(draft.title || '').trim();
    if (!title) {
        PBWorkbench.showToast(t('Vui lòng nhập tiêu đề test case.', 'Please enter a test case title.'), 'warning');
        const safeSid = typeof CSS !== 'undefined' && typeof CSS.escape === 'function' ? CSS.escape(sid) : sid;
        const inputEl = hostContainer?.querySelector(`[data-qcc-add-field="title"][data-set-id="${safeSid}"]`);
        inputEl?.focus();
        return;
    }
    state.setMutatingIds.add(sid);
    render();
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/testcase-sets/${encodeURIComponent(sid)}`,
            {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    add_testcases: [
                        {
                            title,
                            priority: String(draft.priority || 'P2').toUpperCase(),
                            steps: formatListLines(draft.steps),
                            expected_result: String(draft.expected_result || '').trim()
                        }
                    ]
                })
            }
        );
        syncUpdatedSetPayload(sid, res);
        state.setAddDrafts[sid] = { title: '', priority: 'P2', steps: '', expected_result: '' };
        PBWorkbench.showToast(t('Đã thêm test case vào bộ.', 'Added test case to set.'), 'success');
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Thêm test case thất bại.', 'Failed to add test case.'), 'error');
    } finally {
        state.setMutatingIds.delete(sid);
        render();
    }
}

async function deleteSavedComparison(comparisonId, title) {
    const ok = await confirmActionSafe(
        t('Xóa lịch sử so sánh', 'Delete Comparison', '比較履歴を削除'),
        `${t('Xóa báo cáo so sánh', 'Delete comparison')} "${title || comparisonId}"?`,
        t('Xóa', 'Delete', '削除')
    );
    if (!ok) return;
    try {
        await PBWorkbench.apiJson(
            `/qa/comparisons/${encodeURIComponent(comparisonId)}?project_id=${encodeURIComponent(state.projectId)}`,
            { method: 'DELETE' }
        );
        if (state.activeComparison && (state.activeComparison.id === comparisonId || state.activeComparison.comparison_id === comparisonId)) {
            state.activeComparison = null;
            state.draftResolutions = {};
            state.dirtyResolutionIds.clear();
        }
        state.history = state.history.filter((c) => c.id !== comparisonId && c.comparison_id !== comparisonId);
        PBWorkbench.showToast(t('Đã xóa bản so sánh.', 'Deleted comparison.'), 'success');
        render();
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Xóa thất bại.', 'Failed to delete comparison.'), 'error');
    }
}

function getTotalSelectedSources() {
    return state.stagedFiles.length + state.selectedSetIds.size + state.selectedCycleIds.size;
}

async function runComparison() {
    if (state.picker.running) return;
    const total = getTotalSelectedSources();
    if (total < MIN_SOURCES || total > MAX_SOURCES) {
        state.picker.error = t(
            `Vui lòng chọn từ ${MIN_SOURCES} đến ${MAX_SOURCES} nguồn test case (đang chọn ${total}).`,
            `Select between ${MIN_SOURCES} and ${MAX_SOURCES} testcase sources (currently ${total}).`
        );
        render();
        return;
    }

    state.picker.running = true;
    state.picker.error = '';
    state.picker.warnings = [];
    render();

    const setIds = Array.from(state.selectedSetIds);
    const cycleIds = Array.from(state.selectedCycleIds);
    const refDocKey = String(state.picker.referenceDocKey || '').trim();
    const runBg = Boolean(state.picker.runInBackground);
    const metaPayload = {
        project_id: state.projectId,
        branch: state.branch || 'main',
        source_id: state.sourceId || '__default__',
        title: state.picker.title.trim() || undefined,
        set_ids: setIds,
        cycle_ids: cycleIds,
        similarity_threshold: Number(state.picker.threshold) || 0.65,
        match_strategy: state.picker.matchStrategy || 'hybrid_deterministic',
        use_llm_tiebreak: Boolean(state.picker.useLlmTiebreak),
        use_project_requirements: Boolean(state.picker.useProjectRequirements),
        reference_doc_key: refDocKey || null,
        background: runBg
    };

    try {
        let data;
        if (state.stagedFiles.length > 0) {
            const fd = new FormData();
            fd.append('meta_json', JSON.stringify(metaPayload));
            fd.append(
                'authors_json',
                JSON.stringify(state.stagedFiles.map((f) => String(f.authorMember || '').trim() || stripExt(f.file.name)))
            );
            state.stagedFiles.forEach((f) => {
                fd.append('files', f.file);
            });
            data = await PBWorkbench.apiJson('/qa/compare', {
                method: 'POST',
                body: fd
            });
        } else {
            data = await PBWorkbench.apiJson('/qa/compare', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(metaPayload)
            });
        }

        if (runBg && data?.job_id) {
            const newJob = {
                job_id: String(data.job_id),
                project_id: data.project_id || state.projectId,
                title: metaPayload.title || `${total} ${t('nguồn test case', 'sources')}`,
                status: String(data.status || 'running').toLowerCase(),
                progress: Number.isFinite(Number(data.progress)) ? Number(data.progress) : 5,
                phase: String(data.phase || 'matching'),
                message: String(data.message || ''),
                uses_llm: Boolean(data.uses_llm),
                created_at: Date.now(),
                updated_at: Date.now(),
                comparison_id: null,
                error: null
            };
            state.dismissedJobIds.delete(newJob.job_id);
            state.activeJobs = [newJob, ...state.activeJobs.filter((j) => j.job_id !== newJob.job_id)];
            state.picker.running = false;
            PBWorkbench.showToast(
                t(
                    'Đã khởi chạy so sánh nền — bạn có thể tiếp tục chỉnh sửa bộ test case hoặc dừng bất cứ lúc nào.',
                    'Background comparison started — you can keep editing sets or stop it anytime.'
                ),
                'info'
            );
            render();
            ensureJobPolling();
            return;
        }

        applyCompletedComparison(data);
        refreshHistorySilently();
    } catch (err) {
        state.picker.error = err?.message || t('Chạy so sánh thất bại.', 'Comparison failed.');
        PBWorkbench.showToast(state.picker.error, 'error');
    } finally {
        state.picker.running = false;
        render();
    }
}

async function saveResolutions() {
    const comp = state.activeComparison;
    const compId = comp?.id || comp?.comparison_id;
    if (!comp || !compId || state.savingResolutions) return false;

    const idsToSave = Array.from(state.dirtyResolutionIds);
    const payloadList = idsToSave
        .map((cid) => state.draftResolutions[cid])
        .filter((item) => item && item.action)
        .map((item) => {
            const out = {
                cluster_id: item.cluster_id,
                action: item.action,
                note: String(item.note || '')
            };
            if (item.action === 'keep_member') {
                out.chosen_member = item.chosen_member;
            } else if (item.action === 'merge_custom' && item.merged_case) {
                out.merged_case = {
                    ...item.merged_case,
                    preconditions: formatListLines(item.merged_case.preconditions),
                    steps: formatListLines(item.merged_case.steps)
                };
            }
            return out;
        });

    if (payloadList.length === 0) {
        PBWorkbench.showToast(t('Chưa có thay đổi phân xử mới.', 'No pending resolution changes.'), 'info');
        return true;
    }

    state.savingResolutions = true;
    render();
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/comparisons/${encodeURIComponent(compId)}/resolutions`,
            {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    resolutions: payloadList
                })
            }
        );
        comp.status = res?.status || 'resolving';
        comp.resolutions = res?.resolutions && typeof res.resolutions === 'object' ? res.resolutions : comp.resolutions;
        if (Array.isArray(comp.clusters)) {
            comp.clusters.forEach((c) => {
                if (comp.resolutions && comp.resolutions[c.cluster_id]) {
                    c.resolution = comp.resolutions[c.cluster_id];
                }
            });
        }
        state.dirtyResolutionIds.clear();
        PBWorkbench.showToast(
            `${t('Đã lưu phân xử', 'Saved resolutions')}: ${res?.resolved_count ?? payloadList.length} (${t('còn', 'remaining')} ${res?.unresolved_conflicts ?? 0} ${t('xung đột', 'conflicts')})`,
            'success'
        );
        return true;
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Lưu phân xử thất bại.', 'Failed to save resolutions.'), 'error');
        return false;
    } finally {
        state.savingResolutions = false;
        render();
    }
}

async function runMergeGoldenSuite() {
    const comp = state.activeComparison;
    const compId = comp?.id || comp?.comparison_id;
    if (!comp || !compId || state.merge.running) return;

    if (state.dirtyResolutionIds && state.dirtyResolutionIds.size > 0) {
        const saved = await saveResolutions();
        if (!saved) return;
    }

    state.merge.running = true;
    state.merge.error = '';
    state.merge.result = null;
    render();
    try {
        const res = await PBWorkbench.apiJson(
            `/qa/comparisons/${encodeURIComponent(compId)}/merge`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    merged_title: state.merge.title.trim() || undefined,
                    include_unanimous: Boolean(state.merge.includeUnanimous),
                    include_unique: Boolean(state.merge.includeUnique),
                    default_conflict_strategy: state.merge.defaultConflictStrategy || 'highest_priority',
                    push_to_cycle_id: state.merge.pushToCycleId || undefined
                })
            }
        );
        state.merge.result = res;
        comp.status = res?.status || 'merged';
        comp.merged_set_id = res?.merged_set_id || comp.merged_set_id;
        if (res?.pushed_cycle_id) comp.target_cycle_id = res.pushed_cycle_id;
        PBWorkbench.showToast(
            `${t('Đã gộp Golden Suite', 'Merged Golden Suite')}: ${res?.merged_count ?? 0} test case(s)`,
            'success'
        );
        await refreshSets();
        PBWorkbench.apiJson(`/qa/comparisons?${buildQs({ limit: 100 })}`)
            .then((hRes) => {
                state.history = Array.isArray(hRes?.comparisons) ? hRes.comparisons : [];
                render();
            })
            .catch(() => {});
    } catch (err) {
        state.merge.error = err?.message || t('Gộp Golden Suite thất bại.', 'Failed to merge Golden Suite.');
        PBWorkbench.showToast(state.merge.error, 'error');
    } finally {
        state.merge.running = false;
        render();
    }
}

async function downloadSampleTemplate(format) {
    const fmt = format === 'csv' ? 'csv' : 'xlsx';
    if (state.sampleDownloading) return;
    const lang = clampSampleLang(state.sampleLang || getLocale());
    state.sampleDownloading = fmt;
    render();
    try {
        const params = new URLSearchParams({
            format: fmt,
            lang,
            project_id: state.projectId || 'default'
        });
        const res = await PBWorkbench.apiFetch(`/qa/testcase-sets/sample?${params.toString()}`);
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
            throw new Error(msg);
        }
        const blob = await res.blob();
        const fallbackName = `qc_testcase_sample_${lang}.${fmt}`;
        const filename = parseContentDispositionFilename(res.headers.get('content-disposition'), fallbackName);
        triggerBlobDownload(blob, filename);
        PBWorkbench.showToast(
            `${t('Đã tải tệp mẫu', 'Downloaded sample template', 'サンプルをダウンロードしました')}: ${filename}`,
            'success'
        );
    } catch (err) {
        PBWorkbench.showToast(
            err?.message || t('Tải tệp mẫu thất bại.', 'Failed to download sample template.', 'サンプルのダウンロードに失敗しました。'),
            'error'
        );
    } finally {
        state.sampleDownloading = '';
        render();
    }
}

async function runExportComparison() {
    const comp = state.activeComparison;
    const compId = comp?.id || comp?.comparison_id;
    if (!comp || !compId || state.exp.running) return;

    state.exp.running = true;
    state.exp.error = '';
    render();
    try {
        const fmt = state.exp.format === 'md' ? 'md' : 'xlsx';
        const payload = {
            project_id: state.projectId,
            format: fmt,
            include_merged_only: Boolean(state.exp.includeMergedOnly)
        };
        if (fmt === 'xlsx' && state.exp.templateId) {
            payload.template_id = state.exp.templateId;
        }
        const res = await PBWorkbench.apiFetch(
            `/qa/comparisons/${encodeURIComponent(compId)}/export`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            }
        );
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
            throw new Error(msg);
        }
        const blob = await res.blob();
        const fallbackName = `comparison_${compId}.${fmt}`;
        const filename = parseContentDispositionFilename(res.headers.get('content-disposition'), fallbackName);
        triggerBlobDownload(blob, filename);
        PBWorkbench.showToast(`${t('Đã xuất tệp', 'Exported')}: ${filename}`, 'success');
    } catch (err) {
        state.exp.error = err?.message || t('Xuất báo cáo thất bại.', 'Export failed.');
        PBWorkbench.showToast(state.exp.error, 'error');
    } finally {
        state.exp.running = false;
        render();
    }
}

// =========================================================================
// Rendering
// =========================================================================

function renderHistoryPanel(canWrite) {
    const rows = state.history || [];
    return `
        <div class="qcc-panel">
            <div class="qcc-panel-head">
                <h3 class="qcc-panel-title">
                    <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i>
                    ${esc(t('Lịch sử so sánh', 'Saved Comparisons', '保存済み比較履歴'))}
                    <span class="qcc-pill qcc-pill-neutral">${rows.length}</span>
                </h3>
                <div class="qcc-btn-row">
                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-action="toggle-history">
                        ${esc(state.historyExpanded ? t('Thu gọn', 'Collapse') : t('Mở rộng', 'Expand'))}
                    </button>
                </div>
            </div>
            ${state.historyExpanded ? (rows.length ? `
                <div class="qcc-table-wrap">
                    <table class="qcc-table">
                        <thead>
                            <tr>
                                <th>${esc(t('Tiêu đề', 'Title'))}</th>
                                <th>${esc(t('Trạng thái', 'Status'))}</th>
                                <th>${esc(t('Đồng thuận', 'Agreement'))}</th>
                                <th>${esc(t('Thành viên', 'Members'))}</th>
                                <th>${esc(t('Cụm / Xung đột', 'Clusters / Conflicts'))}</th>
                                <th>${esc(t('Cập nhật', 'Updated'))}</th>
                                <th>${esc(t('Hành động', 'Actions'))}</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${rows.map((cmp) => {
                                const id = cmp.id || cmp.comparison_id;
                                const m = cmp.summary_metrics || {};
                                const mems = Array.isArray(cmp.members) ? cmp.members : [];
                                const isActive = state.activeComparison && (state.activeComparison.id === id || state.activeComparison.comparison_id === id);
                                return `
                                    <tr${isActive ? ' class="is-active"' : ''}>
                                        <td>
                                            <div style="font-weight:600;">${esc(cmp.title || id)}</div>
                                            <div class="qcc-muted code-font">${esc(id)}</div>
                                        </td>
                                        <td><span class="qcc-pill ${statusPillClass(cmp.status)}">${esc(cmp.status || 'completed')}</span></td>
                                        <td>
                                            <div><strong>${esc(String(m.agreement_score ?? 0))}%</strong></div>
                                            ${m.spec_coverage && Number(m.spec_coverage.total_requirements || 0) > 0 ? `
                                                <div style="margin-top:0.2rem;">
                                                    <span class="qcc-pill ${Number(m.spec_coverage.uncovered_count || 0) > 0 ? 'qcc-pill-warn' : 'qcc-pill-ok'}">
                                                        Spec: ${esc(Number(m.spec_coverage.spec_coverage_pct ?? 0).toFixed(1))}% (${esc(String(m.spec_coverage.covered_count ?? 0))}/${esc(String(m.spec_coverage.total_requirements ?? 0))})
                                                    </span>
                                                </div>
                                            ` : ''}
                                        </td>
                                        <td>${mems.length} <span class="qcc-muted">(${esc(mems.slice(0, 3).map((x) => x.member_key || x.author_member).join(', '))}${mems.length > 3 ? '…' : ''})</span></td>
                                        <td>${esc(String(m.total_clusters ?? 0))} / <span style="color:var(--danger);font-weight:600;">${esc(String(m.conflict_count ?? 0))}</span></td>
                                        <td class="qcc-muted">${esc(formatTimestamp(cmp.updated_at || cmp.created_at))}</td>
                                        <td>
                                            <div class="qcc-btn-row">
                                                <button type="button" class="btn btn-primary btn-sm" data-qcc-open-cmp="${esc(id)}">
                                                    ${esc(t('Mở', 'Open'))}
                                                </button>
                                                ${canWrite ? `
                                                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-del-cmp="${esc(id)}" data-qcc-del-title="${esc(cmp.title || id)}" aria-label="${esc(t('Xóa bản so sánh', 'Delete comparison'))}">
                                                        <i class="fa-solid fa-trash" aria-hidden="true"></i>
                                                    </button>
                                                ` : ''}
                                            </div>
                                        </td>
                                    </tr>
                                `;
                            }).join('')}
                        </tbody>
                    </table>
                </div>
            ` : `<div class="qcc-empty">${esc(t('Chưa có bản so sánh nào trong dự án này.', 'No saved comparisons for this project yet.'))}</div>`) : ''}
        </div>
    `;
}

function jobPhaseLabel(phase) {
    const p = String(phase || '').toLowerCase();
    if (p === 'indexing') return t('indexing · Đánh chỉ mục', 'indexing');
    if (p === 'matching') return t('matching · Đối khớp', 'matching');
    if (p === 'clustering') return t('clustering · Gom cụm', 'clustering');
    if (p === 'spec_coverage') return t('spec_coverage · Đối chiếu Spec', 'spec_coverage');
    if (p === 'saving') return t('saving · Đang lưu', 'saving');
    if (p === 'cancelling') return t('cancelling · Đang dừng', 'cancelling');
    if (p === 'cancelled') return t('cancelled · Đã dừng', 'cancelled');
    if (p === 'done') return t('done · Hoàn tất', 'done');
    if (p === 'failed') return t('failed · Lỗi', 'failed');
    return p || 'running';
}

function getVisibleJobs() {
    const visible = (state.activeJobs || []).filter((j) => j && !state.dismissedJobIds.has(j.job_id));
    const running = visible.filter((j) => !TERMINAL_JOB_STATUSES.has(String(j.status || '').toLowerCase()));
    const done = visible.filter((j) => TERMINAL_JOB_STATUSES.has(String(j.status || '').toLowerCase()));
    return [...running, ...done].slice(0, MAX_DISPLAY_JOBS);
}

function renderJobsBarInnerHtml(canWrite) {
    const jobs = getVisibleJobs();
    if (!jobs.length) return '';
    return `
        <div class="qcc-panel-head" role="status" aria-live="polite">
            <span class="qcc-col-title" style="margin:0;">
                <i class="fa-solid fa-bars-progress" aria-hidden="true"></i>
                ${esc(t('Tác vụ so sánh nền', 'Background Comparison Jobs'))}
                <span class="qcc-pill qcc-pill-neutral">${jobs.length}</span>
            </span>
        </div>
        ${jobs.map((job) => {
            const status = String(job.status || 'running').toLowerCase();
            const isTerminal = TERMINAL_JOB_STATUSES.has(status);
            const pct = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? (status === 'completed' ? 100 : 0)))));
            const jobTitle = job.title || job.job_id;
            const llmBadge = job.uses_llm
                ? `<span class="qcc-pill qcc-pill-warn"><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(t('LLM Tie-Break', 'LLM Tie-Break'))}</span>`
                : `<span class="qcc-pill qcc-pill-ok"><i class="fa-solid fa-bolt" aria-hidden="true"></i> ${esc(t('Không dùng LLM', 'No LLM'))}</span>`;
            const statusPillCls = status === 'completed'
                ? 'qcc-pill-ok'
                : (status === 'failed' ? 'qcc-pill-danger' : (status === 'cancelling' ? 'qcc-pill-warn' : (status === 'cancelled' ? 'qcc-pill-neutral' : 'qcc-pill-brand')));
            return `
                <div class="qcc-job-card is-${esc(status)}" data-qcc-job-id="${esc(job.job_id)}">
                    <div class="qcc-job-head">
                        <div class="qcc-btn-row" style="min-width:0;">
                            <strong style="font-size:0.82rem;color:var(--text-primary);">${esc(jobTitle)}</strong>
                            <span class="qcc-pill ${statusPillCls}">${esc(status)}</span>
                            <span class="qcc-pill qcc-pill-neutral code-font">${esc(jobPhaseLabel(job.phase))}</span>
                            ${llmBadge}
                            <span class="qcc-muted"><strong>${pct}%</strong></span>
                        </div>
                        <div class="qcc-btn-row">
                            ${!isTerminal && canWrite ? `
                                <button type="button" class="btn btn-danger btn-sm" data-qcc-cancel-job="${esc(job.job_id)}" ${status === 'cancelling' ? 'disabled' : ''}>
                                    <i class="fa-solid fa-stop" aria-hidden="true"></i>
                                    ${esc(status === 'cancelling' ? t('Đang dừng...', 'Stopping...') : t('Dừng ngay', 'Stop Now'))}
                                </button>
                            ` : ''}
                            ${status === 'completed' && job.comparison_id ? `
                                <button type="button" class="btn btn-primary btn-sm" data-qcc-open-job-cmp="${esc(job.comparison_id)}">
                                    <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i>
                                    ${esc(t('Mở kết quả', 'Open Result'))}
                                </button>
                            ` : ''}
                            ${isTerminal ? `
                                <button type="button" class="btn btn-secondary btn-sm" data-qcc-dismiss-job="${esc(job.job_id)}" aria-label="${esc(t('Ẩn tác vụ', 'Dismiss job'))}">
                                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                                </button>
                            ` : ''}
                        </div>
                    </div>
                    <div class="qcc-progress-track" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100" aria-label="${esc(jobTitle)}">
                        <div class="qcc-progress-fill is-${esc(status)}" style="width:${pct}%;"></div>
                    </div>
                    ${job.message && status !== 'failed' ? `<div class="qcc-muted" style="font-size:0.74rem;">${esc(job.message)}</div>` : ''}
                    ${status === 'failed' && job.error ? `<div style="font-size:0.75rem;color:var(--danger);font-weight:600;">${esc(job.error)}</div>` : ''}
                </div>
            `;
        }).join('')}
    `;
}

function bindJobsBarEvents(barEl) {
    if (!barEl) return;
    barEl.querySelectorAll('[data-qcc-cancel-job]').forEach((btn) => {
        btn.addEventListener('click', () => cancelBackgroundJob(btn.getAttribute('data-qcc-cancel-job')));
    });
    barEl.querySelectorAll('[data-qcc-open-job-cmp]').forEach((btn) => {
        btn.addEventListener('click', () => openComparison(btn.getAttribute('data-qcc-open-job-cmp')));
    });
    barEl.querySelectorAll('[data-qcc-dismiss-job]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const jid = btn.getAttribute('data-qcc-dismiss-job');
            if (jid) state.dismissedJobIds.add(jid);
            patchJobsBarDom();
        });
    });
}

function patchJobsBarDom() {
    const barEl = hostContainer?.querySelector('#qccJobsBar');
    if (!barEl) return;
    const jobs = getVisibleJobs();
    if (!jobs.length) {
        barEl.hidden = true;
        barEl.innerHTML = '';
        return;
    }
    barEl.hidden = false;
    barEl.innerHTML = renderJobsBarInnerHtml(canMutateQc());
    bindJobsBarEvents(barEl);
}

function filterSetTestcasesWithIndex(testcases, queryText) {
    const list = Array.isArray(testcases) ? testcases : [];
    const q = String(queryText || '').trim().toLowerCase();
    const out = [];
    list.forEach((tc, idx) => {
        const item = tc && typeof tc === 'object' ? tc : {};
        if (q) {
            const hay = [
                item.case_id,
                item.title,
                item.priority,
                item.expected_result,
                formatListLines(item.steps).join(' ')
            ].join(' ').toLowerCase();
            if (!hay.includes(q)) return;
        }
        out.push({ tc: item, idx });
    });
    return out;
}

function renderSetDrawerTableHtml(setId, detail, filterText, canWrite) {
    const isMutating = state.setMutatingIds.has(setId);
    if (detail?.loading && !Array.isArray(detail.testcases)) {
        return `<div class="qcc-empty"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(t('Đang tải danh sách test case...', 'Loading test cases...'))}</div>`;
    }
    if (detail?.error && !Array.isArray(detail.testcases)) {
        return `<div class="qcc-banner is-danger"><span>${esc(detail.error)}</span></div>`;
    }
    const allTcs = Array.isArray(detail?.testcases) ? detail.testcases : [];
    const matched = filterSetTestcasesWithIndex(allTcs, filterText);
    if (!allTcs.length) {
        return `<div class="qcc-empty">${esc(t('Bộ này chưa có test case nào.', 'No test cases in this set yet.'))}</div>`;
    }
    if (!matched.length) {
        return `<div class="qcc-empty">${esc(t('Không có test case nào khớp bộ lọc.', 'No test cases match this filter.'))}</div>`;
    }
    return `
        <div class="qcc-set-tc-table-wrap" tabindex="0" role="region" aria-label="${esc(t('Danh sách test case trong bộ', 'Test cases in saved set'))}">
            <table class="qcc-table">
                <thead>
                    <tr>
                        <th>#</th>
                        <th>${esc(t('Mã TC', 'Case ID'))}</th>
                        <th>${esc(t('Tiêu đề', 'Title'))}</th>
                        <th>${esc(t('Ưu tiên', 'Priority'))}</th>
                        <th>${esc(t('Kết quả mong đợi', 'Expected Result'))}</th>
                        ${canWrite ? `<th>${esc(t('Xóa', 'Delete'))}</th>` : ''}
                    </tr>
                </thead>
                <tbody>
                    ${matched.map(({ tc, idx }) => `
                        <tr>
                            <td class="qcc-muted">${idx + 1}</td>
                            <td><span class="code-font">${esc(tc.case_id || '—')}</span></td>
                            <td>
                                <div style="font-weight:600;color:var(--text-primary);word-break:break-word;">${esc(tc.title || '')}</div>
                                ${Array.isArray(tc.steps) && tc.steps.length ? `<div class="qcc-muted" style="font-size:0.72rem;margin-top:0.15rem;">${esc(tc.steps.length)} ${esc(t('bước', 'step(s)'))}</div>` : ''}
                            </td>
                            <td><span class="qcc-pill ${priorityPillClass(tc.priority)}">${esc(tc.priority || 'P2')}</span></td>
                            <td class="qcc-tc-expected">${esc(tc.expected_result || '—')}</td>
                            ${canWrite ? `
                                <td>
                                    <button type="button" class="btn btn-danger btn-sm" data-qcc-remove-tc-set="${esc(setId)}" data-qcc-remove-tc-idx="${idx}" ${isMutating ? 'disabled' : ''}>
                                        <i class="fa-solid fa-trash" aria-hidden="true"></i>
                                        ${esc(t('Xóa', 'Delete'))}
                                    </button>
                                </td>
                            ` : ''}
                        </tr>
                    `).join('')}
                </tbody>
            </table>
        </div>
    `;
}

function patchSetDrawerTableDom(setId) {
    const safeSid = typeof CSS !== 'undefined' && typeof CSS.escape === 'function' ? CSS.escape(setId) : setId;
    const container = hostContainer?.querySelector(`[data-qcc-set-tc-region="${safeSid}"]`);
    if (!container) return;
    const detail = state.setDetailsById[setId] || {};
    const filterText = state.setFilters[setId] || '';
    const canWrite = canMutateQc();
    container.innerHTML = renderSetDrawerTableHtml(setId, detail, filterText, canWrite);
    container.querySelectorAll('[data-qcc-remove-tc-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
            removeTestCaseFromSet(
                btn.getAttribute('data-qcc-remove-tc-set'),
                Number(btn.getAttribute('data-qcc-remove-tc-idx'))
            );
        });
    });
}

function renderSetDrawerHtml(s, canWrite) {
    const sid = s.id;
    const detail = state.setDetailsById[sid] || { loading: true, error: '', testcases: null };
    const filterText = state.setFilters[sid] || '';
    const addOpen = state.setAddOpenIds.has(sid);
    const isMutating = state.setMutatingIds.has(sid);
    const draft = addOpen ? ensureSetAddDraft(sid) : null;
    const totalCount = Array.isArray(detail.testcases) ? detail.testcases.length : Number(s.testcase_count || 0);

    return `
        <div class="qcc-set-drawer" data-qcc-set-drawer="${esc(sid)}">
            <div class="qcc-set-drawer-bar">
                <div class="qcc-btn-row" style="flex:1;min-width:180px;">
                    <input type="search" class="qcc-search-input" style="min-width:180px;max-width:300px;flex:1;" data-qcc-set-filter="${esc(sid)}" value="${esc(filterText)}" placeholder="${esc(t('Lọc theo mã, tiêu đề, kết quả mong đợi...', 'Filter by ID, title, expected result...'))}" aria-label="${esc(t('Lọc test case trong bộ', 'Filter test cases in set'))}">
                    <span class="qcc-muted">${esc(String(totalCount))} TCs</span>
                </div>
                <div class="qcc-btn-row">
                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-refresh-set="${esc(sid)}" ${detail.loading ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i>
                        ${esc(t('Tải lại', 'Reload'))}
                    </button>
                    ${canWrite ? `
                        <button type="button" class="btn btn-primary btn-sm" data-qcc-toggle-add-tc="${esc(sid)}" ${isMutating ? 'disabled' : ''}>
                            <i class="fa-solid fa-plus" aria-hidden="true"></i>
                            ${esc(addOpen ? t('Đóng form thêm', 'Close Add Form') : t('+ Thêm Test Case', '+ Add Test Case'))}
                        </button>
                    ` : ''}
                </div>
            </div>

            ${canWrite && addOpen && draft ? `
                <div class="qcc-set-add-form" data-qcc-add-form="${esc(sid)}">
                    <div class="qcc-col-title">${esc(t('Thêm Test Case mới vào bộ', 'Add New Test Case to Set'))}</div>
                    <div class="qcc-set-add-grid">
                        <div class="form-group" style="margin:0;">
                            <label>${esc(t('Tiêu đề *', 'Title *'))}</label>
                            <input type="text" class="qcc-input-sm" data-qcc-add-field="title" data-set-id="${esc(sid)}" value="${esc(draft.title)}" placeholder="${esc(t('VD: Đăng nhập sai mật khẩu 3 lần', 'e.g. Login fails after 3 bad attempts'))}" aria-label="${esc(t('Tiêu đề test case mới', 'New test case title'))}" ${isMutating ? 'disabled' : ''}>
                        </div>
                        <div class="form-group" style="margin:0;">
                            <label>${esc(t('Ưu tiên', 'Priority'))}</label>
                            <select class="qcc-input-sm" data-qcc-add-field="priority" data-set-id="${esc(sid)}" aria-label="${esc(t('Độ ưu tiên test case mới', 'New test case priority'))}" ${isMutating ? 'disabled' : ''}>
                                ${['P0', 'P1', 'P2', 'P3'].map((p) => `<option value="${p}"${String(draft.priority || 'P2').toUpperCase() === p ? ' selected' : ''}>${p}</option>`).join('')}
                            </select>
                        </div>
                    </div>
                    <div class="form-group" style="margin:0;">
                        <label>${esc(t('Các bước thực hiện (mỗi dòng 1 bước)', 'Steps (one per line)'))}</label>
                        <textarea rows="2" class="qcc-input-sm" data-qcc-add-field="steps" data-set-id="${esc(sid)}" placeholder="${esc(t('1. Mở trang đăng nhập\n2. Nhập sai mật khẩu', '1. Open login page\n2. Enter wrong password'))}" aria-label="${esc(t('Các bước test case mới', 'New test case steps'))}" ${isMutating ? 'disabled' : ''}>${esc(draft.steps)}</textarea>
                    </div>
                    <div class="form-group" style="margin:0;">
                        <label>${esc(t('Kết quả mong đợi', 'Expected Result'))}</label>
                        <input type="text" class="qcc-input-sm" data-qcc-add-field="expected_result" data-set-id="${esc(sid)}" value="${esc(draft.expected_result)}" placeholder="${esc(t('VD: Hiển thị thông báo lỗi và tạm khóa tài khoản', 'e.g. Show error and lock account temporarily'))}" aria-label="${esc(t('Kết quả mong đợi test case mới', 'New test case expected result'))}" ${isMutating ? 'disabled' : ''}>
                    </div>
                    <div class="qcc-btn-row" style="justify-content:flex-end;">
                        <button type="button" class="btn btn-secondary btn-sm" data-qcc-toggle-add-tc="${esc(sid)}" ${isMutating ? 'disabled' : ''}>${esc(t('Hủy', 'Cancel'))}</button>
                        <button type="button" class="btn btn-primary btn-sm" data-qcc-submit-add-tc="${esc(sid)}" ${isMutating ? 'disabled' : ''}>
                            <i class="fa-solid fa-plus" aria-hidden="true"></i>
                            ${esc(isMutating ? t('Đang thêm...', 'Adding...') : t('Thêm Test Case', 'Add Test Case'))}
                        </button>
                    </div>
                </div>
            ` : ''}

            <div data-qcc-set-tc-region="${esc(sid)}">
                ${renderSetDrawerTableHtml(sid, detail, filterText, canWrite)}
            </div>
        </div>
    `;
}

function renderSourcePickerPanel(canWrite) {
    const total = getTotalSelectedSources();
    const countValid = total >= MIN_SOURCES && total <= MAX_SOURCES;
    const countPillCls = countValid ? 'qcc-pill-ok' : (total > MAX_SOURCES ? 'qcc-pill-danger' : 'qcc-pill-warn');
    const activeSampleLang = clampSampleLang(state.sampleLang || getLocale());
    const visibleJobs = getVisibleJobs();
    const llmMeta = getLlmModeBadgeMeta();
    const hasExpandedSet = state.sets.some((s) => state.expandedSetIds.has(s.id));

    return `
        <div class="qcc-panel">
            <div class="qcc-panel-head">
                <h3 class="qcc-panel-title">
                    <i class="fa-solid fa-layer-group" aria-hidden="true"></i>
                    ${esc(t('Chọn nguồn Test Case (2–20 thành viên)', 'Source Picker (2–20 Member Sources)', '比較ソース選択 (2〜20件)'))}
                </h3>
                <div class="qcc-btn-row">
                    <span class="qcc-pill ${countPillCls}">
                        ${esc(t('Đang chọn', 'Selected'))}: ${total} / ${MAX_SOURCES}
                    </span>
                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-action="refresh-all" ${state.loadingMeta ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(t('Làm mới', 'Refresh'))}
                    </button>
                </div>
            </div>

            <div id="qccJobsBar" class="qcc-jobs-bar" role="region" aria-label="${esc(t('Tác vụ so sánh nền', 'Background comparison jobs'))}"${visibleJobs.length ? '' : ' hidden'}>
                ${visibleJobs.length ? renderJobsBarInnerHtml(canWrite) : ''}
            </div>

            ${!canWrite ? `
                <div class="qcc-banner is-info">
                    <span><i class="fa-solid fa-eye" aria-hidden="true"></i> ${esc(t('Chế độ chỉ đọc: bạn có thể xem lịch sử và xuất báo cáo so sánh, nhưng không thể tạo hoặc phân xử.', 'Read-only mode: you can view saved comparisons and export reports, but cannot run comparisons or edit resolutions.'))}</span>
                </div>
            ` : ''}

            <div class="qcc-picker-grid${hasExpandedSet ? ' has-expanded-set' : ''}">
                <!-- Column 1: Multi-File Upload -->
                <div class="qcc-picker-col">
                    <div class="qcc-col-title">
                        <span><i class="fa-solid fa-file-arrow-up" aria-hidden="true"></i> ${esc(t('Tải tệp thành viên', 'Upload Member Files'))}</span>
                        <span class="qcc-pill qcc-pill-neutral">${state.stagedFiles.length}</span>
                    </div>
                    <div id="qccDropzone" class="qcc-dropzone" tabindex="0" role="button" aria-label="${esc(t('Kéo thả hoặc bấm để chọn tệp test case', 'Drop or click to select testcase files'))}">
                        <i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i>
                        <div style="font-weight:600;margin-top:0.25rem;">${esc(t('Chọn nhiều tệp test case', 'Drop or browse files'))}</div>
                        <div class="qcc-muted">.xlsx, .csv, .json, .md, .docx</div>
                        <input type="file" id="qccFileInput" accept=".xlsx,.csv,.json,.md,.docx" multiple hidden ${!canWrite ? 'disabled' : ''}>
                    </div>
                    <div class="qcc-sample-bar">
                        <div class="qcc-sample-row">
                            <select id="qccSampleLangSel" class="qcc-sample-lang" aria-label="${esc(t('Ngôn ngữ tệp mẫu', 'Sample template language', 'サンプル言語'))}">
                                <option value="vi"${activeSampleLang === 'vi' ? ' selected' : ''}>VI</option>
                                <option value="en"${activeSampleLang === 'en' ? ' selected' : ''}>EN</option>
                                <option value="ja"${activeSampleLang === 'ja' ? ' selected' : ''}>JA</option>
                            </select>
                            <button type="button" class="btn btn-secondary btn-sm" id="qccSampleXlsxBtn" ${state.sampleDownloading ? 'disabled' : ''}>
                                <i class="fa-solid fa-file-excel" aria-hidden="true"></i>
                                ${esc(state.sampleDownloading === 'xlsx' ? t('Đang tải...', 'Downloading...', 'ダウンロード中...') : t('Tải mẫu Excel (.xlsx)', 'Download Excel Sample (.xlsx)', 'Excelサンプル (.xlsx)'))}
                            </button>
                            <button type="button" class="btn btn-secondary btn-sm" id="qccSampleCsvBtn" ${state.sampleDownloading ? 'disabled' : ''}>
                                <i class="fa-solid fa-file-csv" aria-hidden="true"></i>
                                ${esc(state.sampleDownloading === 'csv' ? t('Đang tải...', 'Downloading...', 'ダウンロード中...') : t('Tải mẫu CSV (.csv)', 'Download CSV Sample (.csv)', 'CSVサンプル (.csv)'))}
                            </button>
                        </div>
                        <div class="qcc-sample-hint">
                            <strong>${esc(t('Cột hỗ trợ', 'Accepted columns', '対応列'))}:</strong>
                            ${esc('Case ID / Mã TC · Title / Tiêu đề · Preconditions · Steps / Các bước · Expected Result / Kết quả mong đợi · Priority / Độ ưu tiên · Category / Loại')}
                        </div>
                    </div>
                    <div class="qcc-scroll-list">
                        ${state.stagedFiles.length ? state.stagedFiles.map((f) => `
                            <div class="qcc-file-card">
                                <div class="qcc-file-top">
                                    <span class="qcc-file-name" title="${esc(f.file.name)}">${esc(f.file.name)}</span>
                                    <span class="qcc-muted">${esc(formatBytes(f.file.size))}</span>
                                </div>
                                <input type="text" class="qcc-input-sm" data-qcc-file-author="${esc(f.uid)}" value="${esc(f.authorMember)}" placeholder="${esc(t('Tên thành viên (author_member)', 'Member name (author_member)'))}" aria-label="${esc(t('Tên thành viên', 'Member author tag'))}" ${!canWrite ? 'disabled' : ''}>
                                <div class="qcc-btn-row" style="justify-content:space-between;">
                                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-save-file="${esc(f.uid)}" ${(!canWrite || f.saving) ? 'disabled' : ''}>
                                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i>
                                        ${esc(f.saving ? t('Đang lưu...', 'Saving...') : t('Lưu thành Set', 'Save Set Only'))}
                                    </button>
                                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-remove-file="${esc(f.uid)}" aria-label="${esc(t('Bỏ tệp', 'Remove file'))}">
                                        <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                                    </button>
                                </div>
                            </div>
                        `).join('') : `<div class="qcc-empty">${esc(t('Chưa có tệp nào được chọn.', 'No files staged yet.'))}</div>`}
                    </div>
                </div>

                <!-- Column 2: Saved Member Test Case Sets -->
                <div class="qcc-picker-col qcc-picker-col-sets${hasExpandedSet ? ' has-expanded-set' : ''}">
                    <div class="qcc-col-title">
                        <span><i class="fa-solid fa-database" aria-hidden="true"></i> ${esc(t('Bộ Test Case đã lưu', 'Saved Test Case Sets'))}</span>
                        <span class="qcc-pill qcc-pill-neutral">${state.selectedSetIds.size} / ${state.sets.length}</span>
                    </div>
                    <div class="qcc-scroll-list">
                        ${state.sets.length ? state.sets.map((s) => {
                            const checked = state.selectedSetIds.has(s.id);
                            const expanded = state.expandedSetIds.has(s.id);
                            return `
                                <div class="qcc-set-group${checked ? ' is-selected' : ''}">
                                    <div class="qcc-item-row">
                                        <label class="qcc-check-label" style="flex:1;align-items:flex-start;min-width:0;">
                                            <input type="checkbox" data-qcc-toggle-set="${esc(s.id)}" ${checked ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                                            <div style="min-width:0;">
                                                <div style="font-weight:600;word-break:break-word;">${esc(s.title || s.id)}</div>
                                                <div class="qcc-btn-row" style="margin-top:0.2rem;gap:0.25rem;">
                                                    <span class="qcc-pill qcc-pill-brand">${esc(s.author_member || 'unknown')}</span>
                                                    <span class="qcc-pill qcc-pill-neutral">${esc(s.source_type || 'upload')}</span>
                                                    <span class="qcc-muted">${esc(String(s.testcase_count || 0))} TCs</span>
                                                </div>
                                            </div>
                                        </label>
                                        <div class="qcc-btn-row" style="flex-shrink:0;gap:0.28rem;">
                                            <button type="button" class="btn btn-secondary btn-sm" data-qcc-expand-set="${esc(s.id)}" aria-expanded="${expanded ? 'true' : 'false'}">
                                                <i class="fa-solid ${expanded ? 'fa-chevron-up' : 'fa-chevron-down'}" aria-hidden="true"></i>
                                                ${esc(expanded ? t('Thu gọn', 'Collapse') : t('Mở rộng', 'Expand'))}
                                            </button>
                                            ${canWrite ? `
                                                <button type="button" class="btn btn-secondary btn-sm" data-qcc-del-set="${esc(s.id)}" data-qcc-del-title="${esc(s.title || s.id)}" aria-label="${esc(t('Xóa bộ test case', 'Delete set'))}">
                                                    <i class="fa-solid fa-trash" aria-hidden="true"></i>
                                                </button>
                                            ` : ''}
                                        </div>
                                    </div>
                                    ${expanded ? renderSetDrawerHtml(s, canWrite) : ''}
                                </div>
                            `;
                        }).join('') : `<div class="qcc-empty">${esc(t('Chưa có bộ test case đã lưu.', 'No saved testcase sets yet.'))}</div>`}
                    </div>
                </div>

                <!-- Column 3: UAT Cycles -->
                <div class="qcc-picker-col">
                    <div class="qcc-col-title">
                        <span><i class="fa-solid fa-clipboard-check" aria-hidden="true"></i> ${esc(t('Chu kỳ UAT', 'UAT Cycles'))}</span>
                        <span class="qcc-pill qcc-pill-neutral">${state.selectedCycleIds.size} / ${state.uatCycles.length}</span>
                    </div>
                    <div class="qcc-scroll-list">
                        ${state.uatCycles.length ? state.uatCycles.map((c) => {
                            const checked = state.selectedCycleIds.has(c.id);
                            return `
                                <div class="qcc-item-row ${checked ? 'is-selected' : ''}">
                                    <label class="qcc-check-label" style="flex:1;align-items:flex-start;min-width:0;">
                                        <input type="checkbox" data-qcc-toggle-cycle="${esc(c.id)}" ${checked ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                                        <div style="min-width:0;">
                                            <div style="font-weight:600;word-break:break-word;">${esc(c.name || c.title || c.id)}</div>
                                            <div class="qcc-btn-row" style="margin-top:0.2rem;gap:0.25rem;">
                                                ${c.cycle_code ? `<span class="qcc-pill qcc-pill-info code-font">${esc(c.cycle_code)}</span>` : ''}
                                                <span class="qcc-pill qcc-pill-neutral">${esc(c.status || 'planned')}</span>
                                            </div>
                                        </div>
                                    </label>
                                </div>
                            `;
                        }).join('') : `<div class="qcc-empty">${esc(t('Chưa có chu kỳ UAT nào.', 'No UAT cycles found.'))}</div>`}
                    </div>
                </div>
            </div>

            <div class="qcc-controls-grid">
                <div class="form-group">
                    <label for="qccCmpTitle">${esc(t('Tiêu đề so sánh (tùy chọn)', 'Comparison Title (optional)'))}</label>
                    <input type="text" id="qccCmpTitle" value="${esc(state.picker.title)}" placeholder="${esc(t('VD: So sánh Sprint 14 Checkout', 'e.g. Sprint 14 Checkout Review'))}" ${!canWrite ? 'disabled' : ''}>
                </div>
                <div class="qcc-range-wrap form-group">
                    <label for="qccThresholdRange">${esc(t('Ngưỡng tương đồng', 'Similarity Threshold'))}: <strong id="qccThresholdVal">${esc(Number(state.picker.threshold).toFixed(2))}</strong></label>
                    <div class="qcc-range-row">
                        <span class="qcc-muted">0.40</span>
                        <input type="range" id="qccThresholdRange" min="0.40" max="0.95" step="0.01" value="${esc(String(state.picker.threshold))}" ${!canWrite ? 'disabled' : ''}>
                        <span class="qcc-muted">0.95</span>
                    </div>
                </div>
                <div class="form-group">
                    <label for="qccStrategySel">${esc(t('Chiến lược khớp', 'Match Strategy'))}</label>
                    <select id="qccStrategySel" ${!canWrite ? 'disabled' : ''}>
                        <option value="hybrid_deterministic"${state.picker.matchStrategy === 'hybrid_deterministic' ? ' selected' : ''}>Hybrid Deterministic</option>
                        <option value="fuzzy_title"${state.picker.matchStrategy === 'fuzzy_title' ? ' selected' : ''}>Fuzzy Title</option>
                        <option value="exact_id"${state.picker.matchStrategy === 'exact_id' ? ' selected' : ''}>Exact Case ID</option>
                        <option value="hybrid_llm"${state.picker.matchStrategy === 'hybrid_llm' ? ' selected' : ''}>Hybrid + LLM Tie-Break</option>
                    </select>
                </div>
                <div style="display:flex;flex-direction:column;gap:0.45rem;align-items:stretch;">
                    <button type="button" class="btn btn-primary" id="qccRunCompareBtn" ${(!canWrite || state.picker.running || !countValid) ? 'disabled' : ''}>
                        <i class="fa-solid fa-code-compare" aria-hidden="true"></i>
                        ${esc(state.picker.running ? t('Đang so sánh...', 'Comparing...') : t('Chạy so sánh', 'Run Comparison'))}
                    </button>
                </div>
            </div>

            <div class="qcc-run-meta-bar">
                <div class="qcc-btn-row" style="gap:0.65rem;">
                    <label class="qcc-check-label">
                        <input type="checkbox" id="qccUseLlmTiebreak" ${state.picker.useLlmTiebreak ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                        ${esc(t('LLM tie-break', 'Use LLM tie-break'))}
                    </label>
                    <span id="qccLlmModeBadge" class="qcc-pill ${llmMeta.cls}" role="status" aria-live="polite">
                        <i class="fa-solid ${llmMeta.icon}" aria-hidden="true"></i> ${esc(llmMeta.text)}
                    </span>
                </div>
                <label class="qcc-check-label">
                    <input type="checkbox" id="qccRunBackgroundCheck" ${state.picker.runInBackground ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                    ${esc(t('Chạy nền (không khóa màn hình, có thể dừng)', 'Run in background (non-blocking, cancellable)'))}
                </label>
            </div>

            <div class="qcc-spec-baseline-bar">
                <div class="form-group" style="margin:0;">
                    <span class="qcc-field-lbl">${esc(t('Chuẩn đối chiếu Spec / BA RTM (tùy chọn)', 'Reference Spec / BA RTM Baseline (optional)', '仕様書 / BA RTM 基準照合 (任意)'))}</span>
                    <label class="qcc-check-label" style="margin-top:0.35rem;">
                        <input type="checkbox" id="qccUseProjectReqs" ${state.picker.useProjectRequirements ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                        <span>${esc(t('Đối chiếu với BA Requirements (RTM) của dự án', 'Cross-check against Project BA Requirements (RTM)', 'プロジェクトBA要件(RTM)と照合'))}</span>
                    </label>
                </div>
                <div class="form-group" style="margin:0;">
                    <label for="qccRefDocSelect">${esc(t('Đối chiếu với tài liệu Spec DMS (tùy chọn)', 'Cross-check against DMS Spec Document (optional)', 'DMS仕様書ドキュメントと照合 (任意)'))}</label>
                    <select id="qccRefDocSelect" class="qcc-input-sm" ${!canWrite ? 'disabled' : ''}>
                        <option value="">${esc(t('— Không chọn tài liệu Spec —', '— No Spec document selected —', '— 仕様書を選択しない —'))}</option>
                        ${state.projectDocs.map((doc) => {
                            const dk = String(doc.doc_key || '');
                            const docTitle = String(doc.title || dk);
                            const display = docTitle !== dk ? `${docTitle} (${dk})` : dk;
                            const roleTag = doc.doc_role ? ` [${doc.doc_role}]` : '';
                            return `<option value="${esc(dk)}"${state.picker.referenceDocKey === dk ? ' selected' : ''}>${esc(display + roleTag)}</option>`;
                        }).join('')}
                    </select>
                </div>
            </div>

            ${state.picker.error ? `<div class="qcc-banner is-danger"><span>${esc(state.picker.error)}</span></div>` : ''}
            ${state.picker.warnings.length ? `
                <div class="qcc-banner is-warn">
                    <span><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(t('Cảnh báo phân tích', 'Warnings'))}: ${esc(state.picker.warnings.slice(0, 8).join('; '))}${state.picker.warnings.length > 8 ? ` (+${state.picker.warnings.length - 8})` : ''}</span>
                </div>
            ` : ''}
        </div>
    `;
}

function renderOverlapAndCoverage(comp) {
    const members = Array.isArray(comp.members) ? comp.members : [];
    const memberKeys = members.map((m) => m.member_key || m.author_member || '');
    const metrics = comp.summary_metrics || {};
    const pairwise = metrics.pairwise_overlap || {};
    const coverage = metrics.member_coverage || {};

    return `
        <div class="qcc-split-2">
            <div class="qcc-panel" style="padding:0.85rem;">
                <h4 class="qcc-panel-title" style="font-size:0.88rem;">
                    <i class="fa-solid fa-table-cells" aria-hidden="true"></i>
                    ${esc(t('Ma trận trùng phủ cặp đôi (%)', 'Pairwise Member Overlap Matrix (%)'))}
                </h4>
                ${memberKeys.length ? `
                    <div class="qcc-table-wrap">
                        <table class="qcc-table">
                            <thead>
                                <tr>
                                    <th>${esc(t('Thành viên', 'Member'))}</th>
                                    ${memberKeys.map((mk) => `<th>${esc(mk)}</th>`).join('')}
                                </tr>
                            </thead>
                            <tbody>
                                ${memberKeys.map((m1) => `
                                    <tr>
                                        <td><strong>${esc(m1)}</strong></td>
                                        ${memberKeys.map((m2) => {
                                            const pct = Number((pairwise[m1] || {})[m2] ?? 0);
                                            return `<td class="qcc-heat-cell ${heatBucketClass(pct)}">${esc(pct.toFixed(1))}%</td>`;
                                        }).join('')}
                                    </tr>
                                `).join('')}
                            </tbody>
                        </table>
                    </div>
                ` : `<div class="qcc-empty">—</div>`}
            </div>

            <div class="qcc-panel" style="padding:0.85rem;">
                <h4 class="qcc-panel-title" style="font-size:0.88rem;">
                    <i class="fa-solid fa-chart-column" aria-hidden="true"></i>
                    ${esc(t('Phân bổ độ phủ theo thành viên', 'Member Coverage Breakdown'))}
                </h4>
                ${members.length ? `
                    <div class="qcc-table-wrap">
                        <table class="qcc-table">
                            <thead>
                                <tr>
                                    <th>${esc(t('Thành viên', 'Member'))}</th>
                                    <th>${esc(t('Thô', 'Raw'))}</th>
                                    <th>${esc(t('Cụm', 'Clusters'))}</th>
                                    <th>${esc(t('Đồng thuận', 'Cons.'))}</th>
                                    <th>${esc(t('Xung đột', 'Conf.'))}</th>
                                    <th>${esc(t('Duy nhất', 'Gaps'))}</th>
                                    <th>${esc(t('Trùng', 'Dup.'))}</th>
                                    <th>${esc(t('Độ phủ', 'Coverage'))}</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${members.map((m) => {
                                    const mk = m.member_key || m.author_member || '';
                                    const cov = coverage[mk] || {};
                                    return `
                                        <tr>
                                            <td>
                                                <div style="font-weight:600;">${esc(mk)}</div>
                                                <div class="qcc-muted">${esc(m.source_type || 'upload')}</div>
                                            </td>
                                            <td>${esc(String(cov.raw_count ?? m.count ?? 0))}</td>
                                            <td>${esc(String(cov.cluster_count ?? 0))}</td>
                                            <td>${esc(String(cov.consensus_count ?? 0))}</td>
                                            <td>${esc(String(cov.conflict_count ?? 0))}</td>
                                            <td>${esc(String(cov.unique_count ?? 0))}</td>
                                            <td>${esc(String(cov.duplicate_count ?? 0))}</td>
                                            <td><strong>${esc(Number(cov.coverage_pct ?? 0).toFixed(1))}%</strong></td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>
                ` : `<div class="qcc-empty">—</div>`}
            </div>
        </div>
    `;
}

function getFilteredClusters(comp) {
    const all = Array.isArray(comp?.clusters) ? comp.clusters : [];
    const tab = state.filterTab;
    const q = state.searchQuery.trim().toLowerCase();

    return all.filter((c) => {
        if (tab === 'conflict' && c.classification !== 'conflict') return false;
        if (tab === 'unique' && c.classification !== 'unique') return false;
        if (tab === 'consensus' && c.classification !== 'consensus') return false;
        if (tab === 'duplicate' && c.classification !== 'duplicate' && !c.has_within_duplicate) return false;
        if (q) {
            const hay = [
                c.cluster_id,
                c.case_id,
                c.title,
                c.priority,
                ...(Array.isArray(c.members) ? c.members : []),
                ...(Array.isArray(c.entries) ? c.entries.map((e) => `${e.title || ''} ${e.expected_result || ''} ${e.case_id || ''}`) : [])
            ].join(' ').toLowerCase();
            if (!hay.includes(q)) return false;
        }
        return true;
    });
}

function renderFieldBlock(label, value, isDiff, isList = false) {
    const cls = `qcc-field-block${isDiff ? ' qcc-diff-hit' : ''}`;
    let contentHtml = '';
    if (isList) {
        const lines = formatListLines(value);
        contentHtml = lines.length
            ? `<ol class="qcc-step-list">${lines.map((ln) => `<li>${esc(ln)}</li>`).join('')}</ol>`
            : `<span class="qcc-muted">(empty)</span>`;
    } else {
        const txt = String(value ?? '').trim();
        contentHtml = txt ? esc(txt) : `<span class="qcc-muted">(empty)</span>`;
    }
    return `
        <div class="${cls}">
            <span class="qcc-field-lbl">${esc(label)}${isDiff ? ' • DIFF' : ''}</span>
            <div class="qcc-field-val">${contentHtml}</div>
        </div>
    `;
}

function renderClusterCard(cluster, allMemberKeys, canWrite) {
    const cid = cluster.cluster_id;
    const cls = String(cluster.classification || 'unique').toLowerCase();
    const entries = Array.isArray(cluster.entries) ? cluster.entries : [];
    const diffs = Array.isArray(cluster.field_diffs) ? cluster.field_diffs : [];
    const diffFields = new Set(diffs.map((d) => String(d.field || '').toLowerCase()));
    const presentMembers = Array.isArray(cluster.members) ? cluster.members : [];
    const missingMembers = allMemberKeys.filter((mk) => !presentMembers.includes(mk));
    const draft = state.draftResolutions[cid] || null;
    const isDirty = state.dirtyResolutionIds.has(cid);
    const chosenAction = draft?.action || '';
    const chosenMember = draft?.chosen_member || '';
    const isCustom = chosenAction === 'merge_custom';
    const customCase = isCustom ? (draft?.merged_case || ensureCustomCaseDraft(cluster)) : null;

    // Group entries by source_member to show side-by-side cleanly
    const entriesByMember = {};
    entries.forEach((entry) => {
        const mk = entry.source_member || entry.author_member || 'member';
        if (!entriesByMember[mk]) entriesByMember[mk] = [];
        entriesByMember[mk].push(entry);
    });
    const displayMembers = Object.keys(entriesByMember).sort();
    const canResolve = canWrite && (cls === 'conflict' || cls === 'unique' || cls === 'duplicate' || entries.length > 1);

    return `
        <div class="qcc-cluster-card is-${esc(cls)}" data-qcc-cluster="${esc(cid)}">
            <div class="qcc-cluster-head">
                <div style="display:flex;flex-direction:column;gap:0.25rem;min-width:0;flex:1;">
                    <div class="qcc-btn-row">
                        <span class="code-font" style="font-weight:700;font-size:0.8rem;">${esc(cid)}</span>
                        <span class="qcc-pill ${statusPillClass(cls)}">${esc(classificationLabel(cls))}</span>
                        <span class="qcc-pill ${priorityPillClass(cluster.priority)}">${esc(cluster.priority || 'P2')}</span>
                        ${cluster.case_id ? `<span class="qcc-pill qcc-pill-neutral code-font">${esc(cluster.case_id)}</span>` : ''}
                        ${cluster.has_within_duplicate ? `<span class="qcc-pill qcc-pill-warn">${esc(t('Trùng nội bộ', 'Within-member dup'))}</span>` : ''}
                        ${chosenAction ? `<span class="qcc-pill qcc-pill-ok"><i class="fa-solid fa-check" aria-hidden="true"></i> ${esc(chosenAction)}${chosenMember ? `: ${esc(chosenMember)}` : ''}${isDirty ? ' *' : ''}</span>` : ''}
                    </div>
                    <div style="font-weight:700;font-size:0.93rem;color:var(--text-primary);">${esc(cluster.title || '')}</div>
                    ${missingMembers.length && cls === 'unique' ? `<div class="qcc-muted">${esc(t('Thiếu ở', 'Missing from'))}: ${esc(missingMembers.join(', '))}</div>` : ''}
                </div>
            </div>

            ${diffs.length ? `
                <div class="qcc-diff-chips">
                    <span class="qcc-muted" style="font-weight:700;">${esc(t('Trường khác biệt', 'Field Diffs'))}:</span>
                    ${diffs.map((d) => `<span class="qcc-pill qcc-pill-warn" title="${esc(d.diff_summary || '')}">${esc(d.field || '')}</span>`).join('')}
                </div>
            ` : ''}

            <div class="qcc-sbs-grid">
                ${displayMembers.map((mk) => {
                    const memberItems = entriesByMember[mk];
                    const item = memberItems[0] || {};
                    const isMemberChosen = chosenAction === 'keep_member' && chosenMember === mk;
                    return `
                        <div class="qcc-member-card ${isMemberChosen ? 'is-chosen' : ''}">
                            <div class="qcc-member-head">
                                <span class="qcc-pill qcc-pill-brand">${esc(mk)}</span>
                                <div class="qcc-btn-row" style="gap:0.25rem;">
                                    ${item.case_id ? `<span class="code-font qcc-muted">${esc(item.case_id)}</span>` : ''}
                                    ${memberItems.length > 1 ? `<span class="qcc-pill qcc-pill-warn">x${memberItems.length}</span>` : ''}
                                </div>
                            </div>
                            ${renderFieldBlock(t('Tiêu đề', 'Title'), item.title, false)}
                            <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.35rem;">
                                ${renderFieldBlock(t('Ưu tiên', 'Priority'), item.priority, diffFields.has('priority'))}
                                ${renderFieldBlock(t('Nghiêm trọng', 'Severity'), item.severity, diffFields.has('severity'))}
                            </div>
                            ${renderFieldBlock(t('Tiền điều kiện', 'Preconditions'), item.preconditions, diffFields.has('preconditions'), true)}
                            ${renderFieldBlock(t('Các bước', 'Steps'), item.steps, diffFields.has('steps'), true)}
                            ${renderFieldBlock(t('Kết quả mong đợi', 'Expected Result'), item.expected_result, diffFields.has('expected_result'))}
                            ${item.notes ? renderFieldBlock(t('Ghi chú', 'Notes'), item.notes, false) : ''}
                        </div>
                    `;
                }).join('')}
            </div>

            ${canResolve ? `
                <div class="qcc-resolver-bar">
                    <div class="qcc-btn-row" style="justify-content:space-between;">
                        <span class="qcc-field-lbl">${esc(t('Phân xử / Chọn phiên bản', 'Resolve Cluster'))}</span>
                        <input type="text" class="qcc-input-sm" style="max-width:260px;" data-qcc-res-note="${esc(cid)}" value="${esc(draft?.note || '')}" placeholder="${esc(t('Ghi chú phân xử (tùy chọn)', 'Resolution note (optional)'))}" aria-label="${esc(t('Ghi chú phân xử', 'Resolution note'))}">
                    </div>
                    <div class="qcc-radio-group" role="radiogroup" aria-label="${esc(t('Chọn hành động phân xử', 'Resolution choice'))} ${esc(cid)}">
                        ${displayMembers.map((mk) => {
                            const active = chosenAction === 'keep_member' && chosenMember === mk;
                            return `
                                <label class="qcc-radio-opt ${active ? 'is-active' : ''}">
                                    <input type="radio" name="qcc_res_${esc(cid)}" data-qcc-res-action="${esc(cid)}" data-action="keep_member" data-member="${esc(mk)}" ${active ? 'checked' : ''}>
                                    <span>${esc(t('Giữ', 'Keep'))} ${esc(mk)}</span>
                                </label>
                            `;
                        }).join('')}
                        <label class="qcc-radio-opt ${isCustom ? 'is-active' : ''}">
                            <input type="radio" name="qcc_res_${esc(cid)}" data-qcc-res-action="${esc(cid)}" data-action="merge_custom" ${isCustom ? 'checked' : ''}>
                            <span>${esc(t('Tùy chỉnh', 'Custom Edit'))}</span>
                        </label>
                        ${displayMembers.length > 1 ? `
                            <label class="qcc-radio-opt ${chosenAction === 'keep_all' ? 'is-active' : ''}">
                                <input type="radio" name="qcc_res_${esc(cid)}" data-qcc-res-action="${esc(cid)}" data-action="keep_all" ${chosenAction === 'keep_all' ? 'checked' : ''}>
                                <span>${esc(t('Giữ tất cả', 'Keep All'))}</span>
                            </label>
                        ` : ''}
                        <label class="qcc-radio-opt ${chosenAction === 'drop' ? 'is-active' : ''}">
                            <input type="radio" name="qcc_res_${esc(cid)}" data-qcc-res-action="${esc(cid)}" data-action="drop" ${chosenAction === 'drop' ? 'checked' : ''}>
                            <span>${esc(t('Loại bỏ', 'Exclude'))}</span>
                        </label>
                    </div>
                    ${isCustom && customCase ? `
                        <div class="qcc-custom-edit-grid">
                            <div class="form-group">
                                <label>${esc(t('Tiêu đề tùy chỉnh', 'Custom Title'))}</label>
                                <input type="text" class="qcc-input-sm" data-qcc-custom-field="${esc(cid)}" data-field="title" value="${esc(customCase.title || '')}">
                            </div>
                            <div class="form-group">
                                <label>${esc(t('Ưu tiên', 'Priority'))}</label>
                                <select class="qcc-input-sm" data-qcc-custom-field="${esc(cid)}" data-field="priority">
                                    ${['P0', 'P1', 'P2', 'P3'].map((p) => `<option value="${p}"${String(customCase.priority || 'P2').toUpperCase() === p ? ' selected' : ''}>${p}</option>`).join('')}
                                </select>
                            </div>
                            <div class="form-group">
                                <label>${esc(t('Tiền điều kiện (mỗi dòng 1 ý)', 'Preconditions (one per line)'))}</label>
                                <textarea rows="2" class="qcc-input-sm" data-qcc-custom-field="${esc(cid)}" data-field="preconditions">${esc(formatListLines(customCase.preconditions).join('\n'))}</textarea>
                            </div>
                            <div class="form-group">
                                <label>${esc(t('Các bước (mỗi dòng 1 bước)', 'Steps (one per line)'))}</label>
                                <textarea rows="2" class="qcc-input-sm" data-qcc-custom-field="${esc(cid)}" data-field="steps">${esc(formatListLines(customCase.steps).join('\n'))}</textarea>
                            </div>
                            <div class="form-group" style="grid-column:1 / -1;">
                                <label>${esc(t('Kết quả mong đợi', 'Expected Result'))}</label>
                                <input type="text" class="qcc-input-sm" data-qcc-custom-field="${esc(cid)}" data-field="expected_result" value="${esc(customCase.expected_result || '')}">
                            </div>
                        </div>
                    ` : ''}
                </div>
            ` : ''}
        </div>
    `;
}

function getSpecCoverage(comp) {
    const sc = comp?.summary_metrics?.spec_coverage;
    if (!sc || typeof sc !== 'object') return null;
    const total = Number(sc.total_requirements ?? 0);
    const reqs = Array.isArray(sc.requirements) ? sc.requirements : [];
    const uncovered = Array.isArray(sc.uncovered_requirements) ? sc.uncovered_requirements : [];
    if (total <= 0 && reqs.length === 0 && uncovered.length === 0) return null;
    return sc;
}

function renderSpecCoveragePanel(specCov, canWrite = canMutateQc()) {
    if (!specCov) return '';
    const rawReqs = Array.isArray(specCov.requirements) && specCov.requirements.length
        ? specCov.requirements
        : (Array.isArray(specCov.uncovered_requirements) ? specCov.uncovered_requirements : []);
    const uncoveredReqs = rawReqs.filter((r) => !r?.covered);
    const coveredReqs = rawReqs.filter((r) => Boolean(r?.covered));
    const orderedReqs = [...uncoveredReqs, ...coveredReqs];

    const totalReqs = Number(specCov.total_requirements ?? orderedReqs.length);
    const coveredCount = Number(specCov.covered_count ?? coveredReqs.length);
    const uncoveredCount = Number(specCov.uncovered_count ?? uncoveredReqs.length);
    const pctText = Number(specCov.spec_coverage_pct ?? 0).toFixed(1);

    const activeFilter = state.specCoverageFilter || 'all';
    const visibleReqs = activeFilter === 'uncovered'
        ? uncoveredReqs
        : (activeFilter === 'covered' ? coveredReqs : orderedReqs);

    return `
        <div class="qcc-spec-panel${uncoveredCount > 0 ? ' has-gaps' : ''}" id="qccSpecCoveragePanel">
            <div class="qcc-panel-head">
                <div class="qcc-btn-row">
                    <h4 class="qcc-panel-title" style="font-size:0.9rem;">
                        <i class="fa-solid fa-bullseye" aria-hidden="true"></i>
                        ${esc(t('Đối chiếu độ phủ Spec / RTM (Spec Coverage Gaps)', 'Spec / RTM Coverage Gaps', '仕様書 / RTM カバレッジギャップ'))}
                    </h4>
                    <span class="qcc-pill ${uncoveredCount > 0 ? 'qcc-pill-warn' : 'qcc-pill-ok'}">
                        Spec Coverage: ${esc(pctText)}% (${esc(String(coveredCount))}/${esc(String(totalReqs))})
                    </span>
                    ${uncoveredCount > 0 ? `
                        <span class="qcc-pill qcc-pill-danger">
                            <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                            ${esc(String(uncoveredCount))} ${esc(t('chưa có Test Case', 'uncovered', '未カバー'))}
                        </span>
                    ` : `
                        <span class="qcc-pill qcc-pill-ok">
                            <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                            ${esc(t('Đã phủ toàn bộ yêu cầu', 'All requirements covered', '全要件カバー済み'))}
                        </span>
                    `}
                </div>
                <div class="qcc-btn-row">
                    ${canWrite ? `
                        <button type="button" class="btn btn-primary btn-sm" data-qcc-action="sync-rtm-links" ${state.syncingRtmLinks ? 'disabled' : ''}>
                            <i class="fa-solid ${state.syncingRtmLinks ? 'fa-spinner fa-spin' : 'fa-link'}" aria-hidden="true"></i>
                            ${esc(state.syncingRtmLinks ? t('Đang đồng bộ...', 'Syncing...', '同期中...') : t('Đồng bộ BA RTM', 'Sync to BA RTM', 'BA RTMに同期'))}
                        </button>
                    ` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" data-qcc-action="toggle-spec-coverage" aria-expanded="${state.specCoverageExpanded ? 'true' : 'false'}">
                        ${esc(state.specCoverageExpanded ? t('Thu gọn', 'Collapse', '折りたたむ') : t('Mở rộng', 'Expand', '展開'))}
                    </button>
                </div>
            </div>

            ${state.specCoverageExpanded ? `
                <div class="qcc-filter-tabs" role="tablist" aria-label="${esc(t('Lọc yêu cầu Spec / RTM', 'Filter Spec / RTM requirements', '仕様/RTM要件フィルター'))}">
                    ${[
                        ['all', t('Tất cả yêu cầu', 'All Requirements', 'すべて'), orderedReqs.length, 'qcc-pill-neutral'],
                        ['uncovered', t('Chưa có Test Case', 'Uncovered Gaps', '未カバー'), uncoveredReqs.length, uncoveredReqs.length > 0 ? 'qcc-pill-danger' : 'qcc-pill-neutral'],
                        ['covered', t('Đã phủ', 'Covered', 'カバー済み'), coveredReqs.length, 'qcc-pill-ok']
                    ].map(([key, label, count, pillCls]) => `
                        <button type="button" role="tab" class="qcc-tab-btn ${activeFilter === key ? 'active' : ''}" aria-selected="${activeFilter === key ? 'true' : 'false'}" data-qcc-spec-filter="${key}">
                            ${esc(label)} <span class="qcc-pill ${pillCls}">${count}</span>
                        </button>
                    `).join('')}
                </div>

                ${visibleReqs.length ? `
                    <div class="qcc-table-wrap">
                        <table class="qcc-table">
                            <thead>
                                <tr>
                                    <th>${esc(t('Mã yêu cầu', 'Req Code', '要件コード'))}</th>
                                    <th>${esc(t('Yêu cầu / Spec', 'Requirement Title', '要件タイトル'))}</th>
                                    <th>${esc(t('Ưu tiên', 'Priority', '優先度'))}</th>
                                    <th>${esc(t('Trạng thái', 'Status', 'ステータス'))}</th>
                                    <th>${esc(t('Thành viên đã viết TC', 'Covered By Members', '担当メンバー'))}</th>
                                    <th>${esc(t('Điểm khớp (Best Score)', 'Best Score', '一致スコア'))}</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${visibleReqs.map((req) => {
                                    const isCovered = Boolean(req?.covered);
                                    const coveredBy = Array.isArray(req?.covered_by_members) ? req.covered_by_members.filter(Boolean) : [];
                                    const matchedClusters = Array.isArray(req?.matched_cluster_ids) ? req.matched_cluster_ids.filter(Boolean) : [];
                                    const bestScoreNum = Number(req?.best_score ?? 0);
                                    const bestScorePct = Math.round(bestScoreNum * 100);
                                    return `
                                        <tr class="${isCovered ? '' : 'qcc-spec-row-uncovered'}">
                                            <td><span class="code-font" style="font-weight:700;">${esc(req?.req_code || '—')}</span></td>
                                            <td>
                                                <div style="font-weight:600;color:var(--text-primary);">${esc(req?.title || '')}</div>
                                                ${matchedClusters.length ? `<div class="qcc-muted code-font" style="margin-top:0.15rem;">${esc(t('Cụm khớp', 'Clusters', 'クラスタ'))}: ${esc(matchedClusters.join(', '))}</div>` : ''}
                                            </td>
                                            <td><span class="qcc-pill ${priorityPillClass(req?.priority)}">${esc(req?.priority || 'P2')}</span></td>
                                            <td>
                                                ${isCovered
                                                    ? `<span class="qcc-pill qcc-pill-ok"><i class="fa-solid fa-circle-check" aria-hidden="true"></i> ${esc(t('Đã phủ', 'Covered', 'カバー済み'))}</span>`
                                                    : `<span class="qcc-pill qcc-pill-danger"><i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i> ${esc(t('Thiếu Test Case', 'Uncovered', '未カバー'))}</span>`}
                                            </td>
                                            <td>
                                                ${isCovered && coveredBy.length
                                                    ? `<div class="qcc-badge-wrap">${coveredBy.map((mk) => `<span class="qcc-pill qcc-pill-brand">${esc(mk)}</span>`).join('')}</div>`
                                                    : `<span class="qcc-spec-gap-msg"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(t('Chưa có thành viên nào viết Test Case', 'No member has written a Test Case yet', 'テストケースを作成したメンバーがいません'))}</span>`}
                                            </td>
                                            <td>
                                                <strong>${esc(bestScoreNum.toFixed(2))}</strong>
                                                <span class="qcc-muted">(${esc(String(bestScorePct))}%)</span>
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>
                ` : `<div class="qcc-empty">${esc(t('Không có yêu cầu nào khớp bộ lọc.', 'No requirements match this filter.', '該当する要件はありません。'))}</div>`}
            ` : ''}
        </div>
    `;
}

function renderResultsDashboard(comp, canWrite) {
    const compId = comp.id || comp.comparison_id;
    const m = comp.summary_metrics || {};
    const specCov = getSpecCoverage(comp);
    const specTotal = specCov ? Number(specCov.total_requirements ?? 0) : 0;
    const specCovered = specCov ? Number(specCov.covered_count ?? 0) : 0;
    const specUncovered = specCov ? Number(specCov.uncovered_count ?? Math.max(0, specTotal - specCovered)) : 0;
    const specPctText = specCov ? Number(specCov.spec_coverage_pct ?? 0).toFixed(1) : '0.0';
    const members = Array.isArray(comp.members) ? comp.members : [];
    const allMemberKeys = members.map((x) => x.member_key || x.author_member || '');
    const allClusters = Array.isArray(comp.clusters) ? comp.clusters : [];
    const filtered = getFilteredClusters(comp);
    const totalDupCount = allClusters.filter((c) => c.classification === 'duplicate' || c.has_within_duplicate).length;
    const unresolvedConflicts = allClusters.filter(
        (c) => c.classification === 'conflict' && !(state.draftResolutions[c.cluster_id]?.action)
    ).length;
    const canExport = isExportAllowed();
    const xlsxTemplates = state.qcTemplates.filter((tp) => String(tp.format_type || '').toLowerCase() === 'xlsx');

    return `
        <div class="qcc-panel">
            <div class="qcc-panel-head">
                <div>
                    <div class="qcc-btn-row">
                        <h3 class="qcc-panel-title">
                            <i class="fa-solid fa-chart-pie" aria-hidden="true"></i>
                            ${esc(comp.title || compId)}
                        </h3>
                        <span class="qcc-pill ${statusPillClass(comp.status)}">${esc(comp.status || 'completed')}</span>
                        <span class="qcc-pill qcc-pill-neutral code-font">${esc(comp.match_strategy || 'hybrid_deterministic')} @ ${esc(Number(comp.similarity_threshold || 0.65).toFixed(2))}</span>
                        ${m.uses_llm
                            ? `<span class="qcc-pill qcc-pill-warn" data-qcc-llm-result="true"><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(t(`LLM Tie-Break: ${Number(m.llm_calls_used ?? 0)} lượt`, `LLM Tie-Break: ${Number(m.llm_calls_used ?? 0)} call(s)`))}</span>`
                            : `<span class="qcc-pill qcc-pill-ok" data-qcc-llm-result="true"><i class="fa-solid fa-bolt" aria-hidden="true"></i> ${esc(t('Không dùng LLM', 'No LLM Used'))}</span>`}
                        ${specCov ? `
                            <span class="qcc-pill ${specUncovered > 0 ? 'qcc-pill-warn' : 'qcc-pill-ok'}" data-qcc-spec-kpi="summary">
                                <i class="fa-solid fa-bullseye" aria-hidden="true"></i>
                                Spec Coverage: ${esc(specPctText)}% (${esc(String(specCovered))}/${esc(String(specTotal))})
                            </span>
                            ${specUncovered > 0 ? `
                                <span class="qcc-pill qcc-pill-danger" data-qcc-spec-kpi="uncovered">
                                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                                    ${esc(String(specUncovered))} ${esc(t('chưa phủ', 'uncovered', '未カバー'))}
                                </span>
                            ` : ''}
                        ` : ''}
                    </div>
                    <div class="qcc-muted" style="margin-top:0.2rem;">
                        ID: <span class="code-font">${esc(compId)}</span> · ${esc(t('Thành viên', 'Members'))}: ${esc(allMemberKeys.join(', '))}
                    </div>
                </div>
                <button type="button" class="btn btn-secondary btn-sm" data-qcc-action="close-comparison">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i> ${esc(t('Đóng kết quả', 'Close'))}
                </button>
            </div>

            ${Array.isArray(comp.warnings) && comp.warnings.length ? `
                <div class="qcc-banner is-warn">
                    <span><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(comp.warnings.slice(0, 6).join('; '))}</span>
                </div>
            ` : ''}

            <!-- KPI Strip -->
            <div class="qcc-kpi-strip">
                <div class="qcc-kpi-card">
                    <div class="qcc-kpi-label">${esc(t('Điểm đồng thuận', 'Agreement Score'))}</div>
                    <div class="qcc-kpi-val" style="color:var(--brand);">${esc(Number(m.agreement_score ?? 0).toFixed(1))}%</div>
                    <div class="qcc-kpi-sub">${esc(String(m.total_raw ?? 0))} ${esc(t('tổng case thô', 'raw cases'))}</div>
                </div>
                <div class="qcc-kpi-card">
                    <div class="qcc-kpi-label">${esc(t('Tổng cụm', 'Total Clusters'))}</div>
                    <div class="qcc-kpi-val">${esc(String(m.total_clusters ?? allClusters.length))}</div>
                    <div class="qcc-kpi-sub">${members.length} ${esc(t('nguồn', 'sources'))}</div>
                </div>
                <div class="qcc-kpi-card">
                    <div class="qcc-kpi-label">${esc(t('Đồng thuận', 'Consensus'))}</div>
                    <div class="qcc-kpi-val" style="color:var(--success);">${esc(String(m.consensus_count ?? 0))}</div>
                    <div class="qcc-kpi-sub">${esc(t('Khớp hoàn toàn', 'Matched'))}</div>
                </div>
                <div class="qcc-kpi-card">
                    <div class="qcc-kpi-label">${esc(t('Xung đột', 'Conflicts'))}</div>
                    <div class="qcc-kpi-val" style="color:var(--danger);">${esc(String(m.conflict_count ?? 0))}</div>
                    <div class="qcc-kpi-sub">${unresolvedConflicts} ${esc(t('chưa xử lý', 'unresolved'))}</div>
                </div>
                <div class="qcc-kpi-card">
                    <div class="qcc-kpi-label">${esc(t('Thiếu phủ (Duy nhất)', 'Coverage Gaps'))}</div>
                    <div class="qcc-kpi-val" style="color:var(--info);">${esc(String(m.unique_count ?? 0))}</div>
                    <div class="qcc-kpi-sub">${esc(t('Chỉ 1 thành viên có', 'Single-member'))}</div>
                </div>
                <div class="qcc-kpi-card">
                    <div class="qcc-kpi-label">${esc(t('Trùng lặp', 'Duplicates'))}</div>
                    <div class="qcc-kpi-val" style="color:var(--amber);">${esc(String((m.duplicate_cluster_count ?? 0) + (m.duplicate_within_member_count ?? 0)))}</div>
                    <div class="qcc-kpi-sub">${esc(String(m.duplicate_within_member_count ?? 0))} ${esc(t('nội bộ', 'within-member'))}</div>
                </div>
                ${specCov ? `
                    <div class="qcc-kpi-card">
                        <div class="qcc-kpi-label">${esc(t('Độ phủ Spec / RTM', 'Spec Coverage'))}</div>
                        <div class="qcc-kpi-val" style="color:${specUncovered > 0 ? 'var(--danger)' : 'var(--success)'};">${esc(specPctText)}%</div>
                        <div class="qcc-kpi-sub">
                            ${esc(String(specCovered))}/${esc(String(specTotal))}
                            ${specUncovered > 0 ? `<span class="qcc-pill qcc-pill-danger" style="margin-left:0.25rem;">${esc(String(specUncovered))} ${esc(t('chưa phủ', 'uncovered', '未カバー'))}</span>` : ''}
                        </div>
                    </div>
                ` : ''}
            </div>

            ${specCov ? renderSpecCoveragePanel(specCov, canWrite) : ''}

            ${renderOverlapAndCoverage(comp)}

            <!-- Merge Golden Suite & Export Bar -->
            <div class="qcc-action-bar">
                <div class="qcc-picker-col">
                    <div class="qcc-col-title">
                        <span><i class="fa-solid fa-code-merge" aria-hidden="true"></i> ${esc(t('Gộp Golden Suite', 'Merge Golden Suite'))}</span>
                        ${comp.merged_set_id ? `<span class="qcc-pill qcc-pill-ok code-font">${esc(comp.merged_set_id)}</span>` : ''}
                    </div>
                    <div class="qcc-form-inline">
                        <div class="form-group">
                            <label for="qccMergeTitle">${esc(t('Tên bộ Golden Suite', 'Merged Set Title'))}</label>
                            <input type="text" id="qccMergeTitle" class="qcc-input-sm" value="${esc(state.merge.title)}" ${!canWrite ? 'disabled' : ''}>
                        </div>
                        <div class="form-group">
                            <label for="qccMergeStrategy">${esc(t('Xử lý xung đột mặc định', 'Default Conflict Strategy'))}</label>
                            <select id="qccMergeStrategy" class="qcc-input-sm" ${!canWrite ? 'disabled' : ''}>
                                <option value="highest_priority"${state.merge.defaultConflictStrategy === 'highest_priority' ? ' selected' : ''}>Highest Priority</option>
                                <option value="majority"${state.merge.defaultConflictStrategy === 'majority' ? ' selected' : ''}>Majority Vote</option>
                                <option value="skip_unresolved"${state.merge.defaultConflictStrategy === 'skip_unresolved' ? ' selected' : ''}>Skip Unresolved</option>
                            </select>
                        </div>
                    </div>
                    <div class="qcc-form-inline">
                        <div class="form-group">
                            <label for="qccMergeCycleSel">${esc(t('Đẩy vào chu kỳ UAT (tùy chọn)', 'Push to UAT Cycle (optional)'))}</label>
                            <select id="qccMergeCycleSel" class="qcc-input-sm" ${!canWrite ? 'disabled' : ''}>
                                <option value="">${esc(t('— Chỉ lưu bộ Test Case —', '— Save Golden Set only —'))}</option>
                                ${state.uatCycles.map((cy) => `<option value="${esc(cy.id)}"${state.merge.pushToCycleId === cy.id ? ' selected' : ''}>${esc(cy.cycle_code || cy.id)} — ${esc(cy.name || cy.title || '')}</option>`).join('')}
                            </select>
                        </div>
                        <div style="display:flex;flex-direction:column;justify-content:flex-end;gap:0.3rem;">
                            <label class="qcc-check-label">
                                <input type="checkbox" id="qccMergeUnanimous" ${state.merge.includeUnanimous ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                                ${esc(t('Gồm đồng thuận', 'Include unanimous'))}
                            </label>
                            <label class="qcc-check-label">
                                <input type="checkbox" id="qccMergeUnique" ${state.merge.includeUnique ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                                ${esc(t('Gồm thiếu phủ (unique)', 'Include unique gaps'))}
                            </label>
                        </div>
                    </div>
                    <div class="qcc-btn-row" style="justify-content:space-between;">
                        <span class="qcc-muted">${state.dirtyResolutionIds.size ? esc(t('Sẽ tự động lưu phân xử khi gộp', 'Unsaved resolutions will auto-save on merge')) : ''}</span>
                        <button type="button" class="btn btn-primary btn-sm" id="qccMergeBtn" ${(!canWrite || state.merge.running || state.savingResolutions) ? 'disabled' : ''}>
                            <i class="fa-solid fa-code-merge" aria-hidden="true"></i>
                            ${esc(state.merge.running ? t('Đang gộp...', 'Merging...') : t('Gộp Golden Suite', 'Merge Golden Suite'))}
                        </button>
                    </div>
                    ${state.merge.error ? `<div class="qcc-banner is-danger"><span>${esc(state.merge.error)}</span></div>` : ''}
                    ${state.merge.result ? `
                        <div class="qcc-banner is-ok">
                            <span>
                                <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                                ${esc(t('Đã gộp', 'Merged'))} <strong>${esc(String(state.merge.result.merged_count ?? 0))}</strong> TCs · Set <span class="code-font">${esc(state.merge.result.merged_set_id || '')}</span>
                                ${state.merge.result.pushed_cycle_id ? ` · ${esc(t('Đã đẩy UAT', 'Pushed to UAT'))} (+${esc(String(state.merge.result.added_executions_count ?? 0))})` : ''}
                            </span>
                        </div>
                    ` : ''}
                </div>

                <div class="qcc-picker-col">
                    <div class="qcc-col-title">
                        <span><i class="fa-solid fa-file-export" aria-hidden="true"></i> ${esc(t('Xuất báo cáo / Template', 'Export Report / Template'))}</span>
                    </div>
                    <div class="qcc-form-inline">
                        <div class="form-group">
                            <label for="qccExportFmtSel">${esc(t('Định dạng', 'Format'))}</label>
                            <select id="qccExportFmtSel" class="qcc-input-sm" ${!canExport ? 'disabled' : ''}>
                                <option value="xlsx"${state.exp.format === 'xlsx' ? ' selected' : ''}>Excel (.xlsx)</option>
                                <option value="md"${state.exp.format === 'md' ? ' selected' : ''}>Markdown (.md)</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label for="qccExportTplSel">${esc(t('Template QC (.xlsx)', 'QC Template (.xlsx)'))}</label>
                            <select id="qccExportTplSel" class="qcc-input-sm" ${(!canExport || state.exp.format !== 'xlsx') ? 'disabled' : ''}>
                                <option value="">${esc(t('— Báo cáo 5 sheet mặc định —', '— Default 5-sheet report —'))}</option>
                                ${xlsxTemplates.map((tp) => `<option value="${esc(tp.id)}"${state.exp.templateId === tp.id ? ' selected' : ''}>${esc(tp.title || tp.template_key)}${tp.is_default ? ' (Default)' : ''}</option>`).join('')}
                            </select>
                        </div>
                    </div>
                    <label class="qcc-check-label">
                        <input type="checkbox" id="qccExportMergedOnly" ${state.exp.includeMergedOnly ? 'checked' : ''} ${!canExport ? 'disabled' : ''}>
                        ${esc(t('Chỉ xuất danh sách Golden Suite đã gộp', 'Include merged Golden Suite only'))}
                    </label>
                    <div class="qcc-btn-row" style="justify-content:flex-end;margin-top:auto;">
                        <button type="button" class="btn btn-primary btn-sm" id="qccExportBtn" ${(!canExport || state.exp.running) ? 'disabled' : ''}>
                            <i class="fa-solid fa-download" aria-hidden="true"></i>
                            ${esc(state.exp.running ? t('Đang xuất...', 'Exporting...') : t('Tải báo cáo', 'Export'))}
                        </button>
                    </div>
                    ${state.exp.error ? `<div class="qcc-banner is-danger"><span>${esc(state.exp.error)}</span></div>` : ''}
                </div>
            </div>

            <!-- Filter Tabs & Search -->
            <div class="qcc-filter-bar">
                <div class="qcc-filter-tabs" role="tablist" aria-label="${esc(t('Lọc cụm so sánh', 'Filter comparison clusters'))}">
                    ${[
                        ['all', t('Tất cả', 'All'), allClusters.length],
                        ['conflict', t('Xung đột', 'Conflicts'), Number(m.conflict_count ?? allClusters.filter((c) => c.classification === 'conflict').length)],
                        ['unique', t('Thiếu phủ', 'Coverage Gaps'), Number(m.unique_count ?? allClusters.filter((c) => c.classification === 'unique').length)],
                        ['consensus', t('Đồng thuận', 'Consensus'), Number(m.consensus_count ?? allClusters.filter((c) => c.classification === 'consensus').length)],
                        ['duplicate', t('Trùng lặp', 'Duplicates'), totalDupCount]
                    ].map(([key, label, count]) => `
                        <button type="button" role="tab" class="qcc-tab-btn ${state.filterTab === key ? 'active' : ''}" aria-selected="${state.filterTab === key}" data-qcc-filter="${key}">
                            ${esc(label)} <span class="qcc-pill qcc-pill-neutral">${count}</span>
                        </button>
                    `).join('')}
                </div>
                <input type="search" id="qccSearchInput" class="qcc-search-input" value="${esc(state.searchQuery)}" placeholder="${esc(t('Tìm cluster, ID, tiêu đề, thành viên...', 'Search cluster, case ID, title, member...'))}" aria-label="${esc(t('Tìm kiếm cụm', 'Search clusters'))}">
            </div>

            <!-- Cluster Cards -->
            <div class="qcc-cluster-list">
                ${filtered.length
                    ? filtered.map((c) => renderClusterCard(c, allMemberKeys, canWrite)).join('')
                    : `<div class="qcc-empty">${esc(t('Không có cụm test case nào khớp bộ lọc hiện tại.', 'No testcase clusters match the active filter.'))}</div>`}
            </div>

            ${canWrite && state.dirtyResolutionIds.size > 0 ? `
                <div class="qcc-save-bar">
                    <span>
                        <i class="fa-solid fa-pen-to-square" aria-hidden="true"></i>
                        <strong>${state.dirtyResolutionIds.size}</strong> ${esc(t('thay đổi phân xử chưa lưu', 'unsaved resolution change(s)'))}
                    </span>
                    <div class="qcc-btn-row">
                        <button type="button" class="btn btn-secondary btn-sm" id="qccDiscardResBtn" ${state.savingResolutions ? 'disabled' : ''}>
                            ${esc(t('Hoàn tác', 'Revert'))}
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" id="qccSaveResBtn" ${state.savingResolutions ? 'disabled' : ''}>
                            <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i>
                            ${esc(state.savingResolutions ? t('Đang lưu...', 'Saving...') : t('Lưu phân xử', 'Save Resolutions'))}
                        </button>
                    </div>
                </div>
            ` : ''}
        </div>
    `;
}

function render() {
    if (!hostContainer) return;
    injectStyles();

    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `<div class="qcc-panel"><div class="qcc-banner is-warn"><span>${esc(t('Tài khoản Client Portal không có quyền truy cập công cụ so sánh test case.', 'QC Compare is restricted for Client Portal accounts.'))}</span></div></div>`;
        return;
    }

    const canWrite = canMutateQc();
    const headerHtml = embeddedHideHeader ? '' : `
        <div class="view-header qcc-header-row">
            <div>
                <h2>${esc(t('So sánh Test Case nhiều thành viên', 'Multi-Member Test Case Compare', '複数メンバーテストケース比較'))}</h2>
                <p class="description-text">${esc(t('So sánh 2–20 bộ test case (XLSX/CSV/JSON/MD/DOCX, bộ đã lưu, chu kỳ UAT), phát hiện xung đột, gộp Golden Suite và xuất theo template.', 'Compare 2–20 member testcase sources, resolve field-level conflicts side-by-side, merge a Golden Suite, and export to XLSX/MD or uploaded QC templates.'))}</p>
            </div>
            <div class="qcc-btn-row">
                <span class="qcc-pill"><i class="fa-solid fa-folder-open" aria-hidden="true"></i> ${esc(state.projectId)}</span>
                <span class="qcc-pill"><i class="fa-solid fa-code-branch" aria-hidden="true"></i> ${esc(state.branch)}</span>
            </div>
        </div>
    `;

    hostContainer.innerHTML = `
        <div class="qcc-shell">
            ${headerHtml}
            ${state.metaError ? `<div class="qcc-banner is-danger"><span>${esc(state.metaError)}</span></div>` : ''}
            ${renderSourcePickerPanel(canWrite)}
            ${state.activeLoading ? `<div class="qcc-panel"><div class="qcc-empty"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(t('Đang tải kết quả so sánh...', 'Loading comparison...'))}</div></div>` : ''}
            ${state.activeError ? `<div class="qcc-banner is-danger"><span>${esc(state.activeError)}</span></div>` : ''}
            ${state.activeComparison ? renderResultsDashboard(state.activeComparison, canWrite) : ''}
            ${renderHistoryPanel(canWrite)}
        </div>
    `;

    bindEvents();
}

async function syncToBaRtmLinks() {
    if (PBWorkbench.isPortalOnly() || !canMutateQc() || state.syncingRtmLinks) return;
    state.syncingRtmLinks = true;
    render();
    try {
        const branch = state.branch && state.branch !== '%' ? state.branch : 'main';
        const res = await PBWorkbench.apiJson('/ba/rtm/auto-link', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                branch
            })
        });
        const totalSynced = Number(res?.total_links_synced ?? 0);
        const covBefore = Number(res?.requirements_covered_before ?? 0);
        const covAfter = Number(res?.requirements_covered_after ?? 0);
        PBWorkbench.showToast(
            t(
                `Đã đồng bộ ${totalSynced} liên kết vào BA RTM — Độ phủ: ${covBefore} -> ${covAfter} yêu cầu.`,
                `Synced ${totalSynced} link(s) to BA RTM — Coverage: ${covBefore} -> ${covAfter} requirement(s).`,
                `BA RTMに${totalSynced}件のリンクを同期しました — カバレッジ: ${covBefore} -> ${covAfter}件。`
            ),
            totalSynced > 0 || covAfter > covBefore ? 'success' : 'info'
        );
    } catch (err) {
        PBWorkbench.showToast(
            err?.message || t('Đồng bộ BA RTM thất bại.', 'Failed to sync links to BA RTM.'),
            'error'
        );
    } finally {
        state.syncingRtmLinks = false;
        render();
    }
}

function bindEvents() {
    if (!hostContainer) return;

    // Header / global actions
    hostContainer.querySelector('[data-qcc-action="refresh-all"]')?.addEventListener('click', () => {
        loadAllMetadata();
    });
    hostContainer.querySelector('[data-qcc-action="toggle-history"]')?.addEventListener('click', () => {
        state.historyExpanded = !state.historyExpanded;
        render();
    });
    hostContainer.querySelector('[data-qcc-action="close-comparison"]')?.addEventListener('click', () => {
        state.activeComparison = null;
        state.draftResolutions = {};
        state.dirtyResolutionIds.clear();
        render();
    });

    // Dropzone & multi-file upload
    const dropzone = hostContainer.querySelector('#qccDropzone');
    const fileInput = hostContainer.querySelector('#qccFileInput');
    dropzone?.addEventListener('click', () => {
        if (canMutateQc()) fileInput?.click();
    });
    dropzone?.addEventListener('keydown', (e) => {
        if ((e.key === 'Enter' || e.key === ' ') && canMutateQc()) {
            e.preventDefault();
            fileInput?.click();
        }
    });
    dropzone?.addEventListener('dragover', (e) => {
        e.preventDefault();
        if (canMutateQc()) dropzone.classList.add('is-dragover');
    });
    dropzone?.addEventListener('dragleave', () => dropzone.classList.remove('is-dragover'));
    dropzone?.addEventListener('drop', (e) => {
        e.preventDefault();
        dropzone.classList.remove('is-dragover');
        if (canMutateQc() && e.dataTransfer?.files?.length) stageFiles(e.dataTransfer.files);
    });
    fileInput?.addEventListener('change', (e) => {
        if (e.target.files?.length) {
            stageFiles(e.target.files);
            e.target.value = '';
        }
    });

    // Sample template download bar
    hostContainer.querySelector('#qccSampleLangSel')?.addEventListener('change', (e) => {
        state.sampleLang = clampSampleLang(e.target.value);
    });
    hostContainer.querySelector('#qccSampleXlsxBtn')?.addEventListener('click', () => {
        downloadSampleTemplate('xlsx');
    });
    hostContainer.querySelector('#qccSampleCsvBtn')?.addEventListener('click', () => {
        downloadSampleTemplate('csv');
    });

    // Staged files controls
    hostContainer.querySelectorAll('[data-qcc-file-author]').forEach((input) => {
        input.addEventListener('input', (e) => {
            const uid = input.getAttribute('data-qcc-file-author');
            const entry = state.stagedFiles.find((f) => f.uid === uid);
            if (entry) entry.authorMember = e.target.value;
        });
    });
    hostContainer.querySelectorAll('[data-qcc-save-file]').forEach((btn) => {
        btn.addEventListener('click', () => saveStagedFileAsSet(btn.getAttribute('data-qcc-save-file')));
    });
    hostContainer.querySelectorAll('[data-qcc-remove-file]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const uid = btn.getAttribute('data-qcc-remove-file');
            state.stagedFiles = state.stagedFiles.filter((f) => f.uid !== uid);
            render();
        });
    });

    // Background jobs bar actions
    bindJobsBarEvents(hostContainer.querySelector('#qccJobsBar'));

    // Saved sets, expand drawer, filter, add/remove test cases & delete
    hostContainer.querySelectorAll('[data-qcc-toggle-set]').forEach((chk) => {
        chk.addEventListener('change', (e) => {
            const sid = chk.getAttribute('data-qcc-toggle-set');
            if (e.target.checked) state.selectedSetIds.add(sid);
            else state.selectedSetIds.delete(sid);
            render();
        });
    });
    hostContainer.querySelectorAll('[data-qcc-expand-set]').forEach((btn) => {
        btn.addEventListener('click', () => {
            toggleExpandSet(btn.getAttribute('data-qcc-expand-set'));
        });
    });
    hostContainer.querySelectorAll('[data-qcc-refresh-set]').forEach((btn) => {
        btn.addEventListener('click', () => {
            fetchSetDetails(btn.getAttribute('data-qcc-refresh-set'));
        });
    });
    hostContainer.querySelectorAll('[data-qcc-set-filter]').forEach((input) => {
        input.addEventListener('input', (e) => {
            const sid = input.getAttribute('data-qcc-set-filter');
            if (!sid) return;
            state.setFilters[sid] = e.target.value;
            patchSetDrawerTableDom(sid);
        });
    });
    hostContainer.querySelectorAll('[data-qcc-remove-tc-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
            removeTestCaseFromSet(
                btn.getAttribute('data-qcc-remove-tc-set'),
                Number(btn.getAttribute('data-qcc-remove-tc-idx'))
            );
        });
    });
    hostContainer.querySelectorAll('[data-qcc-toggle-add-tc]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const sid = btn.getAttribute('data-qcc-toggle-add-tc');
            if (!sid) return;
            if (state.setAddOpenIds.has(sid)) {
                state.setAddOpenIds.delete(sid);
            } else {
                state.setAddOpenIds.add(sid);
                ensureSetAddDraft(sid);
            }
            render();
        });
    });
    hostContainer.querySelectorAll('[data-qcc-add-field]').forEach((el) => {
        const handler = (e) => {
            const sid = el.getAttribute('data-set-id');
            const field = el.getAttribute('data-qcc-add-field');
            if (!sid || !field) return;
            const draft = ensureSetAddDraft(sid);
            draft[field] = e.target.value;
        };
        el.addEventListener('input', handler);
        el.addEventListener('change', handler);
    });
    hostContainer.querySelectorAll('[data-qcc-submit-add-tc]').forEach((btn) => {
        btn.addEventListener('click', () => {
            addTestCaseToSet(btn.getAttribute('data-qcc-submit-add-tc'));
        });
    });
    hostContainer.querySelectorAll('[data-qcc-del-set]').forEach((btn) => {
        btn.addEventListener('click', () => {
            deleteSavedSet(btn.getAttribute('data-qcc-del-set'), btn.getAttribute('data-qcc-del-title'));
        });
    });

    // UAT cycles toggle
    hostContainer.querySelectorAll('[data-qcc-toggle-cycle]').forEach((chk) => {
        chk.addEventListener('change', (e) => {
            const cid = chk.getAttribute('data-qcc-toggle-cycle');
            if (e.target.checked) state.selectedCycleIds.add(cid);
            else state.selectedCycleIds.delete(cid);
            render();
        });
    });

    // Comparison controls
    hostContainer.querySelector('#qccCmpTitle')?.addEventListener('input', (e) => {
        state.picker.title = e.target.value;
    });
    hostContainer.querySelector('#qccThresholdRange')?.addEventListener('input', (e) => {
        const val = Number(e.target.value);
        state.picker.threshold = Number.isFinite(val) ? val : 0.65;
        const readout = hostContainer.querySelector('#qccThresholdVal');
        if (readout) readout.textContent = state.picker.threshold.toFixed(2);
    });
    hostContainer.querySelector('#qccStrategySel')?.addEventListener('change', (e) => {
        state.picker.matchStrategy = e.target.value;
        updateLlmModeBadgeDom();
    });
    hostContainer.querySelector('#qccUseLlmTiebreak')?.addEventListener('change', (e) => {
        state.picker.useLlmTiebreak = e.target.checked;
        updateLlmModeBadgeDom();
    });
    hostContainer.querySelector('#qccRunBackgroundCheck')?.addEventListener('change', (e) => {
        state.picker.runInBackground = e.target.checked;
    });
    hostContainer.querySelector('#qccUseProjectReqs')?.addEventListener('change', (e) => {
        state.picker.useProjectRequirements = e.target.checked;
    });
    hostContainer.querySelector('#qccRefDocSelect')?.addEventListener('change', (e) => {
        state.picker.referenceDocKey = e.target.value || '';
    });
    hostContainer.querySelector('#qccRunCompareBtn')?.addEventListener('click', runComparison);

    // Spec / RTM coverage panel controls
    hostContainer.querySelector('[data-qcc-action="sync-rtm-links"]')?.addEventListener('click', () => {
        syncToBaRtmLinks();
    });
    hostContainer.querySelector('[data-qcc-action="toggle-spec-coverage"]')?.addEventListener('click', () => {
        state.specCoverageExpanded = !state.specCoverageExpanded;
        render();
    });
    hostContainer.querySelectorAll('[data-qcc-spec-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
            state.specCoverageFilter = btn.getAttribute('data-qcc-spec-filter') || 'all';
            render();
        });
    });

    // History table actions
    hostContainer.querySelectorAll('[data-qcc-open-cmp]').forEach((btn) => {
        btn.addEventListener('click', () => openComparison(btn.getAttribute('data-qcc-open-cmp')));
    });
    hostContainer.querySelectorAll('[data-qcc-del-cmp]').forEach((btn) => {
        btn.addEventListener('click', () => {
            deleteSavedComparison(btn.getAttribute('data-qcc-del-cmp'), btn.getAttribute('data-qcc-del-title'));
        });
    });

    // Filter tabs & search
    hostContainer.querySelectorAll('[data-qcc-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
            state.filterTab = btn.getAttribute('data-qcc-filter') || 'all';
            render();
        });
    });
    const searchEl = hostContainer.querySelector('#qccSearchInput');
    searchEl?.addEventListener('input', (e) => {
        const pos = e.target.selectionStart;
        state.searchQuery = e.target.value;
        render();
        const nextSearch = hostContainer?.querySelector('#qccSearchInput');
        if (nextSearch) {
            nextSearch.focus();
            try { nextSearch.setSelectionRange(pos, pos); } catch (_) { /* ignore */ }
        }
    });

    // Conflict resolution controls
    hostContainer.querySelectorAll('[data-qcc-res-action]').forEach((radio) => {
        radio.addEventListener('change', () => {
            const cid = radio.getAttribute('data-qcc-res-action');
            const action = radio.getAttribute('data-action');
            const member = radio.getAttribute('data-member') || '';
            const cluster = (state.activeComparison?.clusters || []).find((c) => c.cluster_id === cid);
            const prevNote = state.draftResolutions[cid]?.note || '';
            const nextDraft = {
                cluster_id: cid,
                action,
                chosen_member: action === 'keep_member' ? member : '',
                note: prevNote,
                merged_case: action === 'merge_custom' && cluster ? ensureCustomCaseDraft(cluster) : null
            };
            state.draftResolutions[cid] = nextDraft;
            state.dirtyResolutionIds.add(cid);
            render();
        });
    });
    hostContainer.querySelectorAll('[data-qcc-res-note]').forEach((input) => {
        input.addEventListener('input', (e) => {
            const cid = input.getAttribute('data-qcc-res-note');
            if (!state.draftResolutions[cid]) {
                state.draftResolutions[cid] = { cluster_id: cid, action: '', chosen_member: '', note: '', merged_case: null };
            }
            state.draftResolutions[cid].note = e.target.value;
            if (state.draftResolutions[cid].action) {
                state.dirtyResolutionIds.add(cid);
            }
        });
    });
    hostContainer.querySelectorAll('[data-qcc-custom-field]').forEach((el) => {
        el.addEventListener('input', (e) => {
            const cid = el.getAttribute('data-qcc-custom-field');
            const field = el.getAttribute('data-field');
            const cluster = (state.activeComparison?.clusters || []).find((c) => c.cluster_id === cid);
            if (!state.draftResolutions[cid]) return;
            if (!state.draftResolutions[cid].merged_case && cluster) {
                state.draftResolutions[cid].merged_case = ensureCustomCaseDraft(cluster);
            }
            if (!state.draftResolutions[cid].merged_case) return;
            state.draftResolutions[cid].merged_case[field] = e.target.value;
            state.dirtyResolutionIds.add(cid);
        });
    });
    hostContainer.querySelector('#qccSaveResBtn')?.addEventListener('click', saveResolutions);
    hostContainer.querySelector('#qccDiscardResBtn')?.addEventListener('click', () => {
        hydrateDraftResolutions(state.activeComparison);
        render();
    });

    // Merge Golden Suite controls
    hostContainer.querySelector('#qccMergeTitle')?.addEventListener('input', (e) => { state.merge.title = e.target.value; });
    hostContainer.querySelector('#qccMergeStrategy')?.addEventListener('change', (e) => { state.merge.defaultConflictStrategy = e.target.value; });
    hostContainer.querySelector('#qccMergeCycleSel')?.addEventListener('change', (e) => { state.merge.pushToCycleId = e.target.value; });
    hostContainer.querySelector('#qccMergeUnanimous')?.addEventListener('change', (e) => { state.merge.includeUnanimous = e.target.checked; });
    hostContainer.querySelector('#qccMergeUnique')?.addEventListener('change', (e) => { state.merge.includeUnique = e.target.checked; });
    hostContainer.querySelector('#qccMergeBtn')?.addEventListener('click', runMergeGoldenSuite);

    // Export controls
    hostContainer.querySelector('#qccExportFmtSel')?.addEventListener('change', (e) => {
        state.exp.format = e.target.value;
        render();
    });
    hostContainer.querySelector('#qccExportTplSel')?.addEventListener('change', (e) => {
        state.exp.templateId = e.target.value;
    });
    hostContainer.querySelector('#qccExportMergedOnly')?.addEventListener('change', (e) => {
        state.exp.includeMergedOnly = e.target.checked;
    });
    hostContainer.querySelector('#qccExportBtn')?.addEventListener('click', runExportComparison);
}

// =========================================================================
// Lifecycle & Exports
// =========================================================================

function syncContextFields(ctx = {}) {
    const nextProj = ctx.projectId || state.projectId || 'default';
    const nextSrc = ctx.sourceId !== undefined ? (ctx.sourceId || '') : state.sourceId;
    const rawBr = ctx.branch !== undefined ? ctx.branch : state.branch;
    const nextBr = rawBr === '%' ? 'main' : (rawBr || 'main');
    const changed = nextProj !== state.projectId || nextSrc !== state.sourceId || nextBr !== state.branch;
    if (changed) {
        stopJobPolling();
        state.projectId = nextProj;
        state.sourceId = nextSrc;
        state.branch = nextBr;
        state.activeComparison = null;
        state.activeJobs = [];
        state.dismissedJobIds.clear();
        state.expandedSetIds.clear();
        state.setDetailsById = {};
        state.setFilters = {};
        state.setAddOpenIds.clear();
        state.setAddDrafts = {};
        state.setMutatingIds.clear();
        state.draftResolutions = {};
        state.dirtyResolutionIds.clear();
        state.selectedSetIds.clear();
        state.selectedCycleIds.clear();
        state.projectDocs = [];
        state.picker.referenceDocKey = '';
        state.specCoverageExpanded = true;
        state.specCoverageFilter = 'all';
        state.merge.result = null;
    }
    return changed;
}

function bindLifecycleCleanup() {
    if (lifecycleCleanupBound || typeof window === 'undefined') return;
    lifecycleCleanupBound = true;
    window.addEventListener('pagehide', stopJobPolling);
    window.addEventListener('beforeunload', stopJobPolling);
}

export async function mountEmbedded(containerEl, opts = {}) {
    if (!containerEl) return;
    bindLifecycleCleanup();
    isEmbedded = true;
    embeddedHideHeader = opts.hideHeader !== false;
    hostContainer = containerEl;
    injectStyles();
    const ctx = PBWorkbench.getContext();
    const changed = syncContextFields({
        projectId: opts.projectId || ctx.projectId || 'default',
        sourceId: opts.sourceId !== undefined ? opts.sourceId : (ctx.sourceId || ''),
        branch: opts.branch || ctx.branch || 'main'
    });
    render();
    if (changed || (!state.sets.length && !state.history.length && !state.loadingMeta)) {
        await loadAllMetadata();
    } else {
        await loadActiveJobs();
    }
    if (opts.comparisonId) {
        await openComparison(opts.comparisonId);
    }
}

export async function onActivate(payload = {}) {
    bindLifecycleCleanup();
    isEmbedded = false;
    embeddedHideHeader = false;
    if (payload.container) {
        hostContainer = payload.container;
    } else if (!hostContainer || !hostContainer.isConnected) {
        hostContainer = document.getElementById(HOST_ID);
    }

    const ctx = payload.context || PBWorkbench.getContext();
    syncContextFields(ctx);
    render();
    await loadAllMetadata();

    const sp = payload.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null);
    const cmpParam = sp?.get('comparison_id') || sp?.get('id');
    if (cmpParam) {
        await openComparison(cmpParam);
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById(HOST_ID);
    }
}

PBWorkbench.registerTabHooks(HOST_ID, onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const changed = syncContextFields(nextCtx || {});
    if (!changed) return;
    const isVisible = hostContainer && hostContainer.isConnected && (
        isEmbedded
            ? Boolean(hostContainer.closest('.tab-content.active'))
            : hostContainer.classList.contains('active')
    );
    if (isVisible) {
        loadAllMetadata();
    }
});

const PBQcCompare = { init, onActivate, mountEmbedded, openComparison, refreshSets, stopPolling: stopJobPolling };

if (typeof window !== 'undefined') {
    window.PBQcCompare = PBQcCompare;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBQcCompare = PBQcCompare;
}

export default PBQcCompare;
