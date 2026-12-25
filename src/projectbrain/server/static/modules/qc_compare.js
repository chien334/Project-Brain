/**
 * ProjectBrain — Multi-Member Test Case Compare (`qc_compare.js`)
 *
 * Host section: `#qcCompareTab` (standalone route `/app/qa/compare`)
 * Embedded mode: `mountEmbedded(containerEl, opts)` inside `qc_workbench.js` Compare sub-tab.
 * Exports `window.PBQcCompare = { init, onActivate, mountEmbedded, openComparison, refreshSets }`.
 *
 * Backend contracts (`routes/qa_uat.py` + `graphify_engine/qc_compare.py`):
 * - `GET    /qa/testcase-sets?project_id=...`
 * - `GET    /qa/testcase-sets/sample?format=xlsx|csv&lang=vi|en|ja`
 * - `POST   /qa/testcase-sets/upload` (multipart)
 * - `DELETE /qa/testcase-sets/{set_id}?project_id=...`
 * - `GET    /qa/uat/cycles?project_id=...`
 * - `POST   /qa/compare` (multipart when files staged, JSON otherwise)
 * - `GET    /qa/comparisons?project_id=...`
 * - `GET    /qa/comparisons/{comparison_id}?project_id=...`
 * - `PATCH  /qa/comparisons/{comparison_id}/resolutions`
 * - `POST   /qa/comparisons/{comparison_id}/merge`
 * - `POST   /qa/comparisons/{comparison_id}/export` (blob download)
 * - `DELETE /qa/comparisons/{comparison_id}?project_id=...`
 * - `GET    /templates?project_id=...&category=qc`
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
        @media (max-width: 1080px) {
            .qcc-picker-grid, .qcc-action-bar { grid-template-columns: 1fr; }
            .qcc-controls-grid { grid-template-columns: 1fr 1fr; }
        }
        @media (max-width: 720px) {
            .qcc-split-2, .qcc-controls-grid, .qcc-custom-edit-grid, .qcc-form-inline { grid-template-columns: 1fr; }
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

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    loadingMeta: false,
    metaError: '',
    sets: [],
    uatCycles: [],
    qcTemplates: [],
    history: [],
    historyExpanded: true,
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
        running: false,
        error: '',
        warnings: []
    },
    // Active comparison dashboard state
    activeComparison: null,
    activeLoading: false,
    activeError: '',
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

export async function refreshSets() {
    if (!state.projectId || PBWorkbench.isPortalOnly()) return [];
    try {
        const res = await PBWorkbench.apiJson(`/qa/testcase-sets?${buildQs({ limit: 200 })}`);
        const sets = Array.isArray(res?.sets) ? res.sets : [];
        state.sets = sets;
        // Prune deleted set selections
        const validIds = new Set(sets.map((s) => s.id));
        for (const id of Array.from(state.selectedSetIds)) {
            if (!validIds.has(id)) state.selectedSetIds.delete(id);
        }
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
        const [setsRes, cyclesRes, cmpRes, tplRes] = await Promise.all([
            PBWorkbench.apiJson(`/qa/testcase-sets?${buildQs({ limit: 200 })}`).catch(() => ({ sets: [] })),
            PBWorkbench.apiJson(`/qa/uat/cycles?project_id=${encodeURIComponent(state.projectId)}`).catch(() => ({ cycles: [] })),
            PBWorkbench.apiJson(`/qa/comparisons?${buildQs({ limit: 100 })}`).catch(() => ({ comparisons: [] })),
            PBWorkbench.apiJson(`/templates?project_id=${encodeURIComponent(state.projectId)}&category=qc`).catch(() => ({ templates: [] }))
        ]);
        state.sets = Array.isArray(setsRes?.sets) ? setsRes.sets : [];
        state.uatCycles = Array.isArray(cyclesRes) ? cyclesRes : (Array.isArray(cyclesRes?.cycles) ? cyclesRes.cycles : []);
        state.history = Array.isArray(cmpRes?.comparisons) ? cmpRes.comparisons : [];
        state.qcTemplates = Array.isArray(tplRes?.templates) ? tplRes.templates : [];

        const validSetIds = new Set(state.sets.map((s) => s.id));
        for (const id of Array.from(state.selectedSetIds)) {
            if (!validSetIds.has(id)) state.selectedSetIds.delete(id);
        }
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
    } catch (err) {
        state.metaError = err?.message || t('Không tải được dữ liệu so sánh.', 'Failed to load compare metadata.');
    } finally {
        state.loadingMeta = false;
        render();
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
        PBWorkbench.showToast(t('Đã xóa bộ test case.', 'Deleted testcase set.'), 'success');
        await refreshSets();
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Xóa thất bại.', 'Failed to delete set.'), 'error');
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
    const metaPayload = {
        project_id: state.projectId,
        branch: state.branch || 'main',
        source_id: state.sourceId || '__default__',
        title: state.picker.title.trim() || undefined,
        set_ids: setIds,
        cycle_ids: cycleIds,
        similarity_threshold: Number(state.picker.threshold) || 0.65,
        match_strategy: state.picker.matchStrategy || 'hybrid_deterministic',
        use_llm_tiebreak: Boolean(state.picker.useLlmTiebreak)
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

        state.activeComparison = data;
        state.picker.warnings = Array.isArray(data?.warnings) ? data.warnings : [];
        state.merge.title = data?.title ? `${data.title} — Golden Suite` : 'Golden Suite';
        state.merge.result = null;
        state.merge.error = '';
        state.exp.error = '';
        state.filterTab = Number(data?.summary_metrics?.conflict_count || 0) > 0 ? 'conflict' : 'all';
        state.searchQuery = '';
        hydrateDraftResolutions(data);
        PBWorkbench.showToast(
            `${t('Đã hoàn tất so sánh', 'Comparison completed')}: ${data?.summary_metrics?.total_clusters || 0} ${t('cụm', 'clusters')}`,
            'success'
        );
        // Refresh history list in background
        PBWorkbench.apiJson(`/qa/comparisons?${buildQs({ limit: 100 })}`)
            .then((res) => {
                state.history = Array.isArray(res?.comparisons) ? res.comparisons : [];
                render();
            })
            .catch(() => {});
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
    if (!comp || !compId || state.savingResolutions) return;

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
        return;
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
    } catch (err) {
        PBWorkbench.showToast(err?.message || t('Lưu phân xử thất bại.', 'Failed to save resolutions.'), 'error');
    } finally {
        state.savingResolutions = false;
        render();
    }
}

async function runMergeGoldenSuite() {
    const comp = state.activeComparison;
    const compId = comp?.id || comp?.comparison_id;
    if (!comp || !compId || state.merge.running) return;

    if (state.dirtyResolutionIds.size > 0) {
        PBWorkbench.showToast(
            t('Lưu các thay đổi phân xử trước khi gộp Golden Suite.', 'Save pending resolutions before merging Golden Suite.'),
            'warning'
        );
        return;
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
                                        <td><strong>${esc(String(m.agreement_score ?? 0))}%</strong></td>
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

function renderSourcePickerPanel(canWrite) {
    const total = getTotalSelectedSources();
    const countValid = total >= MIN_SOURCES && total <= MAX_SOURCES;
    const countPillCls = countValid ? 'qcc-pill-ok' : (total > MAX_SOURCES ? 'qcc-pill-danger' : 'qcc-pill-warn');
    const activeSampleLang = clampSampleLang(state.sampleLang || getLocale());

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

            ${!canWrite ? `
                <div class="qcc-banner is-info">
                    <span><i class="fa-solid fa-eye" aria-hidden="true"></i> ${esc(t('Chế độ chỉ đọc: bạn có thể xem lịch sử và xuất báo cáo so sánh, nhưng không thể tạo hoặc phân xử.', 'Read-only mode: you can view saved comparisons and export reports, but cannot run comparisons or edit resolutions.'))}</span>
                </div>
            ` : ''}

            <div class="qcc-picker-grid">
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
                <div class="qcc-picker-col">
                    <div class="qcc-col-title">
                        <span><i class="fa-solid fa-database" aria-hidden="true"></i> ${esc(t('Bộ Test Case đã lưu', 'Saved Test Case Sets'))}</span>
                        <span class="qcc-pill qcc-pill-neutral">${state.selectedSetIds.size} / ${state.sets.length}</span>
                    </div>
                    <div class="qcc-scroll-list">
                        ${state.sets.length ? state.sets.map((s) => {
                            const checked = state.selectedSetIds.has(s.id);
                            return `
                                <div class="qcc-item-row ${checked ? 'is-selected' : ''}">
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
                                    ${canWrite ? `
                                        <button type="button" class="btn btn-secondary btn-sm" data-qcc-del-set="${esc(s.id)}" data-qcc-del-title="${esc(s.title || s.id)}" aria-label="${esc(t('Xóa bộ test case', 'Delete set'))}">
                                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                                        </button>
                                    ` : ''}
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
                <div style="display:flex;flex-direction:column;gap:0.45rem;">
                    <label class="qcc-check-label">
                        <input type="checkbox" id="qccUseLlmTiebreak" ${state.picker.useLlmTiebreak ? 'checked' : ''} ${!canWrite ? 'disabled' : ''}>
                        ${esc(t('LLM tie-break', 'Use LLM tie-break'))}
                    </label>
                    <button type="button" class="btn btn-primary" id="qccRunCompareBtn" ${(!canWrite || state.picker.running || !countValid) ? 'disabled' : ''}>
                        <i class="fa-solid fa-code-compare" aria-hidden="true"></i>
                        ${esc(state.picker.running ? t('Đang so sánh...', 'Comparing...') : t('Chạy so sánh', 'Run Comparison'))}
                    </button>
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

function renderResultsDashboard(comp, canWrite) {
    const compId = comp.id || comp.comparison_id;
    const m = comp.summary_metrics || {};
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
            </div>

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
                        <span class="qcc-muted">${state.dirtyResolutionIds.size ? esc(t('Lưu phân xử trước khi gộp', 'Save resolutions first')) : ''}</span>
                        <button type="button" class="btn btn-primary btn-sm" id="qccMergeBtn" ${(!canWrite || state.merge.running) ? 'disabled' : ''}>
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

    // Saved sets & delete
    hostContainer.querySelectorAll('[data-qcc-toggle-set]').forEach((chk) => {
        chk.addEventListener('change', (e) => {
            const sid = chk.getAttribute('data-qcc-toggle-set');
            if (e.target.checked) state.selectedSetIds.add(sid);
            else state.selectedSetIds.delete(sid);
            render();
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
    });
    hostContainer.querySelector('#qccUseLlmTiebreak')?.addEventListener('change', (e) => {
        state.picker.useLlmTiebreak = e.target.checked;
    });
    hostContainer.querySelector('#qccRunCompareBtn')?.addEventListener('click', runComparison);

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
        state.projectId = nextProj;
        state.sourceId = nextSrc;
        state.branch = nextBr;
        state.activeComparison = null;
        state.draftResolutions = {};
        state.dirtyResolutionIds.clear();
        state.selectedSetIds.clear();
        state.selectedCycleIds.clear();
        state.merge.result = null;
    }
    return changed;
}

export async function mountEmbedded(containerEl, opts = {}) {
    if (!containerEl) return;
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
    }
    if (opts.comparisonId) {
        await openComparison(opts.comparisonId);
    }
}

export async function onActivate(payload = {}) {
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

const PBQcCompare = { init, onActivate, mountEmbedded, openComparison, refreshSets };

if (typeof window !== 'undefined') {
    window.PBQcCompare = PBQcCompare;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBQcCompare = PBQcCompare;
}

export default PBQcCompare;
