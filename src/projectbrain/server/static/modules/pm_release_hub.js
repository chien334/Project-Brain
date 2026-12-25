/**
 * ProjectBrain v3.1 — PM Release Hub (`pm_release_hub.js`)
 *
 * Implements M6 (`/app/pm/release-hub` & `/app/pm/release-notes`, `AC-PM-01..03`):
 * - Release Readiness Gate (`GET /pm/release-readiness`):
 *   0-100 SVG score gauge, `GO` / `GO (With N Waivers)` / `CONDITIONAL_GO` / `NO-GO`
 *   verdict badge, `trend_delta`, segmented `P0..P3` & `blocked_pct` UAT progress,
 *   parallel QC Sign-off & Client UAT Sign-off indicators, blockers with owner,
 *   and Governed Waiver modal (`POST /pm/release-readiness/waive`) with dual
 *   sign-off enforcement for `critical` blockers.
 * - Automated Release Notes Generator (`POST /pm/release-notes/generate`):
 *   Technical vs Client Summary (`client_summary`) preview tabs rendered via
 *   `PBWorkbench.renderSafeMarkdown`, `save_as_doc` toggle, and lazy
 *   `./feedback_widget.js` mount.
 * - Risk & Drift Radar (`GET /pm/risk-radar`):
 *   Stale docs, drifted contracts, untested P0 requirements, open critical RCAs,
 *   stale translations, and M8 `needs_revalidation` learned rules.
 * - Project-Jailed Office Export Hub (`GET /kb/exports/list`, `POST /kb/export`,
 *   `GET /kb/exports/download`):
 *   1-click download for `.docx` Spec, `.xlsx` Traceability Matrix, `.pptx`
 *   Executive Deck, and Wiki Markdown.
 */

import { PBWorkbench } from './workbench_bridge.js';
import { t, getLocale, setLocale, subscribeLocale, renderLocaleSwitcherHtml } from './i18n.js';

const STYLE_ID = 'pbPmReleaseHubStyles';
const WAIVER_DIALOG_ID = 'pbPmWaiverDialog';
const PRIORITIES = ['P0', 'P1', 'P2', 'P3'];
const esc = (v) => PBWorkbench.escapeHTML(v);

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let lazyFeedbackPromise = null;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeSubTab: 'gate', // gate | notes | radar | exports
    gateForm: {
        releaseTag: 'v1.0.0',
        previousReleaseTag: ''
    },
    readiness: null,
    loadingReadiness: false,
    readinessError: '',

    notesForm: {
        releaseTag: 'v1.0.0',
        previousReleaseTag: '',
        title: '',
        docKey: '',
        saveAsDoc: false,
        templateId: ''
    },
    releaseTemplates: [],
    loadingReleaseTemplates: false,
    exportingTemplate: false,
    notesResult: null,
    notesPreviewTab: 'technical', // technical | client
    generatingNotes: false,
    notesError: '',

    radar: null,
    loadingRadar: false,
    radarError: '',

    exportsList: [],
    loadingExports: false,
    generatingExports: false,
    exportFormats: {
        docx: true,
        xlsx: true,
        pptx: true,
        wiki: true
    },
    exportsError: '',
    downloadingFilename: ''
};

function effectiveBranch() {
    return state.branch && state.branch !== '%' ? state.branch : 'main';
}

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .pm-shell { display: flex; flex-direction: column; gap: 1rem; }
        .pm-header-bar { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .pm-header-actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .pm-subtabs { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.5rem; }
        .pm-subtab-btn {
            display: inline-flex; align-items: center; gap: 0.45rem;
            padding: 0.48rem 0.85rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            color: var(--text-muted); font-size: 0.83rem; font-weight: 600; cursor: pointer;
            transition: all var(--transition);
        }
        .pm-subtab-btn:hover { color: var(--text-primary); border-color: var(--border-strong); background: var(--bg-elevated); }
        .pm-subtab-btn.is-active { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 45%, transparent); }
        .pm-count-badge {
            display: inline-flex; align-items: center; justify-content: center;
            min-width: 1.25rem; height: 1.25rem; padding: 0 0.35rem; border-radius: 999px;
            font-size: 0.7rem; font-weight: 700; font-family: var(--font-mono);
            background: var(--bg-elevated); color: var(--text-primary);
        }
        .pm-toolbar { display: flex; align-items: flex-end; gap: 0.75rem; flex-wrap: wrap; }
        .pm-field { display: flex; flex-direction: column; gap: 0.25rem; min-width: 165px; }
        .pm-field label { font-size: 0.74rem; font-weight: 600; color: var(--text-muted); }
        .pm-input, .pm-select, .pm-textarea {
            padding: 0.45rem 0.65rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            color: var(--text-primary); font-size: 0.84rem; font-family: var(--font-sans);
        }
        .pm-input:focus, .pm-select:focus, .pm-textarea:focus { outline: 2px solid color-mix(in oklab, var(--brand) 35%, transparent); border-color: var(--brand); }
        .pm-gate-hero { display: grid; grid-template-columns: minmax(240px, 310px) minmax(0, 1fr); gap: 1rem; align-items: stretch; }
        .pm-gauge-card {
            display: flex; flex-direction: column; align-items: center; justify-content: center;
            gap: 0.6rem; padding: 1.15rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
        }
        .pm-gauge-wrap { position: relative; width: 144px; height: 144px; display: grid; place-items: center; }
        .pm-gauge-svg { width: 144px; height: 144px; transform: rotate(-90deg); }
        .pm-gauge-track { fill: none; stroke: var(--bg-elevated); stroke-width: 11; }
        .pm-gauge-fill { fill: none; stroke-width: 11; stroke-linecap: round; transition: stroke-dashoffset 280ms ease; }
        .pm-gauge-center { position: absolute; display: flex; flex-direction: column; align-items: center; text-align: center; }
        .pm-gauge-num { font-size: 2rem; font-weight: 800; font-family: var(--font-mono); line-height: 1; color: var(--text-primary); }
        .pm-gauge-sub { font-size: 0.7rem; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.06em; margin-top: 0.2rem; }
        .pm-pill {
            display: inline-flex; align-items: center; gap: 0.3rem;
            padding: 0.2rem 0.6rem; border-radius: 999px; font-size: 0.74rem; font-weight: 700;
            border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
        }
        .pm-pill-go { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 40%, transparent); }
        .pm-pill-waiver { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 40%, transparent); }
        .pm-pill-cond { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 40%, transparent); }
        .pm-pill-nogo { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 40%, transparent); }
        .pm-prio-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0.65rem; }
        .pm-prio-card { padding: 0.65rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.35rem; }
        .pm-seg-bar { height: 9px; border-radius: 999px; overflow: hidden; display: flex; background: var(--bg-elevated); border: 1px solid var(--border-subtle); }
        .pm-seg-pass { background: var(--success); }
        .pm-seg-retest { background: var(--info); }
        .pm-seg-blocked { background: var(--amber); }
        .pm-seg-fail { background: var(--danger); }
        .pm-seg-pending { background: var(--border-strong); }
        .pm-signoff-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.75rem; }
        .pm-signoff-card { padding: 0.75rem 0.9rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-elevated); display: flex; flex-direction: column; gap: 0.3rem; }
        .pm-dims-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 0.6rem; }
        .pm-dim-card { padding: 0.6rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.25rem; }
        .pm-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .pm-table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
        .pm-table th, .pm-table td { padding: 0.55rem 0.65rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
        .pm-table th { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); background: var(--bg-elevated); }
        .pm-md-preview {
            padding: 1rem 1.15rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            line-height: 1.6; font-size: 0.88rem; overflow-x: auto;
        }
        .pm-md-preview h1, .pm-md-preview h2, .pm-md-preview h3 { margin-top: 0.85rem; margin-bottom: 0.4rem; }
        .pm-md-preview table { width: 100%; border-collapse: collapse; margin: 0.6rem 0; }
        .pm-md-preview th, .pm-md-preview td { border: 1px solid var(--border-subtle); padding: 0.4rem 0.55rem; }
        .pm-radar-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 0.85rem; }
        .pm-radar-list { display: flex; flex-direction: column; gap: 0.45rem; max-height: 290px; overflow-y: auto; }
        .pm-radar-item { padding: 0.55rem 0.65rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.25rem; font-size: 0.8rem; }
        .pm-export-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 0.75rem; }
        .pm-export-card { padding: 0.85rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; justify-content: space-between; gap: 0.65rem; }
        .pm-alert-warn { padding: 0.65rem 0.8rem; border-radius: var(--radius-sm); background: var(--amber-tint); border: 1px solid color-mix(in oklab, var(--amber) 35%, transparent); color: var(--text-primary); font-size: 0.82rem; }
        .pm-alert-err { padding: 0.65rem 0.8rem; border-radius: var(--radius-sm); background: var(--danger-tint); border: 1px solid color-mix(in oklab, var(--danger) 35%, transparent); color: var(--danger); font-size: 0.82rem; }
        @media (max-width: 960px) { .pm-gate-hero, .pm-signoff-grid { grid-template-columns: 1fr; } }
    `;
    document.head.appendChild(style);
}

function formatTs(ts) {
    if (!ts) return '—';
    const num = Number(ts);
    const dt = Number.isFinite(num) && num > 0
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(ts);
    return Number.isNaN(dt.getTime()) ? String(ts) : dt.toLocaleString();
}

function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '—';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function getWaiverDialog() {
    let dlg = document.getElementById(WAIVER_DIALOG_ID);
    if (!dlg) {
        dlg = document.createElement('dialog');
        dlg.id = WAIVER_DIALOG_ID;
        dlg.className = 'wb-dialog';
        document.body.appendChild(dlg);
    }
    return dlg;
}

function extractVerdictMeta(readiness) {
    const rawVerdict = String(readiness?.verdict || readiness?.decision || readiness?.status || 'NO_GO').trim();
    const upper = rawVerdict.toUpperCase();
    const waivers = Array.isArray(readiness?.waivers)
        ? readiness.waivers
        : (Array.isArray(readiness?.active_waivers) ? readiness.active_waivers : []);
    const waiverCount = Number(readiness?.active_waiver_count ?? readiness?.waiver_count ?? waivers.length) || 0;

    if (upper.includes('NO_GO') || upper.includes('NO-GO')) {
        return { label: t('pm.gate.verdict.noGo', 'NO-GO'), cls: 'pm-pill-nogo', color: 'var(--danger)' };
    }
    if (upper.includes('CONDITIONAL')) {
        return { label: t('pm.gate.verdict.conditional', 'CONDITIONAL GO'), cls: 'pm-pill-cond', color: 'var(--amber)' };
    }
    if (upper.includes('WAIVER') || (upper === 'GO' && waiverCount > 0)) {
        return {
            label: rawVerdict.toLowerCase().includes('waiver')
                ? rawVerdict
                : t('pm.gate.verdict.goWaivers', { count: waiverCount }, `GO (With ${waiverCount} Waivers)`),
            cls: 'pm-pill-waiver',
            color: 'var(--info)'
        };
    }
    if (upper === 'GO') {
        return { label: t('pm.gate.verdict.go', 'GO'), cls: 'pm-pill-go', color: 'var(--success)' };
    }
    return { label: rawVerdict, cls: 'pm-pill-cond', color: 'var(--amber)' };
}

function severityPillClass(severity) {
    const s = String(severity || '').toLowerCase();
    if (s === 'critical' || s === 'p0' || s === 'high') return 'pm-pill-nogo';
    if (s === 'medium' || s === 'p1') return 'pm-pill-cond';
    if (s === 'low' || s === 'p2') return 'pm-pill-waiver';
    return 'pm-pill-go';
}

function signoffBadgeMeta(status) {
    const s = String(status || '').toLowerCase();
    if (s === 'approved' || s === 'signed_off' || s === 'go') return { cls: 'pm-pill-go', label: s.toUpperCase() };
    if (s === 'conditional' || s === 'signoff_ready') return { cls: 'pm-pill-cond', label: s.toUpperCase() };
    if (s === 'rejected' || s === 'failed') return { cls: 'pm-pill-nogo', label: s.toUpperCase() };
    return { cls: '', label: t('pm.gate.pending', 'Pending') };
}

// =========================================================================
// Data Loaders
// =========================================================================

async function loadReleaseReadiness() {
    if (PBWorkbench.isPortalOnly()) return;
    state.loadingReadiness = true;
    state.readinessError = '';
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: effectiveBranch()
        });
        if (state.gateForm.releaseTag.trim()) {
            params.set('release_tag', state.gateForm.releaseTag.trim());
        }
        if (state.gateForm.previousReleaseTag.trim()) {
            params.set('previous_release_tag', state.gateForm.previousReleaseTag.trim());
        }
        state.readiness = await PBWorkbench.apiJson(`/pm/release-readiness?${params.toString()}`);
    } catch (err) {
        state.readinessError = err?.message || 'Failed to compute release readiness gate.';
        state.readiness = null;
    } finally {
        state.loadingReadiness = false;
        renderMain();
    }
}

async function loadRiskRadar() {
    if (PBWorkbench.isPortalOnly()) return;
    state.loadingRadar = true;
    state.radarError = '';
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: effectiveBranch()
        });
        state.radar = await PBWorkbench.apiJson(`/pm/risk-radar?${params.toString()}`);
    } catch (err) {
        state.radarError = err?.message || 'Failed to load Risk & Drift Radar.';
        state.radar = null;
    } finally {
        state.loadingRadar = false;
        renderMain();
    }
}

async function loadExportsList() {
    if (PBWorkbench.isPortalOnly()) return;
    state.loadingExports = true;
    state.exportsError = '';
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default'
        });
        const data = await PBWorkbench.apiJson(`/kb/exports/list?${params.toString()}`);
        state.exportsList = Array.isArray(data)
            ? data
            : (Array.isArray(data?.exports) ? data.exports : (Array.isArray(data?.files) ? data.files : []));
    } catch (err) {
        state.exportsError = err?.message || 'Failed to list project KB exports.';
        state.exportsList = [];
    } finally {
        state.loadingExports = false;
        renderMain();
    }
}

async function loadReleaseTemplates() {
    if (PBWorkbench.isPortalOnly()) return;
    state.loadingReleaseTemplates = true;
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            active_only: 'true'
        });
        const data = await PBWorkbench.apiJson(`/templates?${params.toString()}`);
        const raw = Array.isArray(data?.templates)
            ? data.templates
            : (Array.isArray(data) ? data : []);
        state.releaseTemplates = raw.filter((tpl) => {
            const cat = String(tpl?.category || '').trim().toLowerCase();
            const persona = String(tpl?.target_persona || '').trim().toLowerCase();
            const role = String(tpl?.doc_role || '').trim().toLowerCase();
            return (
                cat === 'pm' ||
                cat === 'general' ||
                persona === 'pm' ||
                persona === 'general' ||
                role === 'release_notes'
            );
        });
        if (
            state.notesForm.templateId &&
            !state.releaseTemplates.some((tpl) => String(tpl?.id || '') === state.notesForm.templateId)
        ) {
            state.notesForm.templateId = '';
        }
    } catch {
        state.releaseTemplates = [];
    } finally {
        state.loadingReleaseTemplates = false;
        if (state.activeSubTab === 'notes') {
            renderMain();
        }
    }
}

async function runGenerateReleaseNotes() {
    if (PBWorkbench.isPortalOnly()) return;
    state.generatingNotes = true;
    state.notesError = '';
    renderMain();
    try {
        const toTag = state.notesForm.releaseTag.trim() || state.gateForm.releaseTag.trim() || 'v1.0.0';
        const fromTag = state.notesForm.previousReleaseTag.trim() || state.gateForm.previousReleaseTag.trim() || 'initial';
        const selectedTemplateId = String(state.notesForm.templateId || '').trim();
        const payload = {
            project_id: state.projectId || 'default',
            branch: effectiveBranch(),
            from_ref: fromTag,
            to_ref: toTag,
            release_tag: toTag,
            save_as_doc: Boolean(state.notesForm.saveAsDoc),
            doc_key: state.notesForm.docKey.trim() || undefined
        };
        if (selectedTemplateId) {
            payload.template_id = selectedTemplateId;
        }
        const res = await PBWorkbench.apiJson('/pm/release-notes/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        state.notesResult = res;
        PBWorkbench.showToast('Release notes generated.', 'success', 3200);
    } catch (err) {
        state.notesError = err?.message || 'Failed to generate release notes.';
        PBWorkbench.showToast(state.notesError, 'error');
    } finally {
        state.generatingNotes = false;
        renderMain();
    }
}

async function exportReleaseNotesWithTemplate() {
    if (PBWorkbench.isPortalOnly() || state.exportingTemplate) return;
    const templateId = String(state.notesForm.templateId || '').trim();
    const res = state.notesResult;
    if (!templateId || !res) return;

    const technicalMd = res.technical_markdown || res.technical_notes || res.markdown || res.release_notes || '';
    const releaseTag = state.notesForm.releaseTag.trim() || state.gateForm.releaseTag.trim() || 'v1.0.0';
    const title = state.notesForm.title.trim() || `Release Notes ${releaseTag}`;

    state.exportingTemplate = true;
    renderMain();
    try {
        const resp = await PBWorkbench.apiFetch(`/templates/${encodeURIComponent(templateId)}/render-export`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                title,
                markdown_content: technicalMd,
                output_format: 'native'
            })
        });
        if (!resp.ok) {
            const msg = await PBWorkbench.extractApiError(resp, `Template export failed (${resp.status})`);
            throw new Error(msg);
        }
        const blob = await resp.blob();
        let filename = `release-notes-${releaseTag}`;
        const cd = resp.headers.get('content-disposition') || '';
        const m = cd.match(/filename\*?=(?:UTF-8''|")?([^";\n]+)/i);
        if (m && m[1]) {
            try {
                filename = decodeURIComponent(m[1].replace(/"/g, '').trim());
            } catch {
                filename = m[1].replace(/"/g, '').trim();
            }
        } else {
            const matchedTpl = state.releaseTemplates.find((tpl) => String(tpl?.id || '') === templateId);
            const ext = String(matchedTpl?.format_type || 'md').toLowerCase() === 'docx' ? 'docx' : 'md';
            filename = `${filename}.${ext}`;
        }
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        PBWorkbench.showToast(`Downloaded ${filename}`, 'success', 2800);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to export release notes with template.', 'error');
    } finally {
        state.exportingTemplate = false;
        renderMain();
    }
}

async function runKbExport() {
    if (PBWorkbench.isPortalOnly()) return;
    const formats = Object.entries(state.exportFormats)
        .filter(([, enabled]) => Boolean(enabled))
        .map(([fmt]) => fmt);
    if (formats.length === 0) {
        PBWorkbench.showToast('Select at least one export format.', 'warning');
        return;
    }
    state.generatingExports = true;
    state.exportsError = '';
    renderMain();
    try {
        await PBWorkbench.apiJson('/kb/export', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                branch: effectiveBranch(),
                workspace_path: '.',
                formats
            })
        });
        PBWorkbench.showToast('Office & Wiki exports generated.', 'success', 3200);
        await loadExportsList();
    } catch (err) {
        state.exportsError = err?.message || 'Failed to generate Office exports.';
        PBWorkbench.showToast(state.exportsError, 'error');
    } finally {
        state.generatingExports = false;
        renderMain();
    }
}

async function downloadExportFile(filename) {
    if (!filename || PBWorkbench.isPortalOnly()) return;
    state.downloadingFilename = filename;
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            filename: String(filename)
        });
        const res = await PBWorkbench.apiFetch(`/kb/exports/download?${params.toString()}`);
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `Download failed (${res.status})`);
            throw new Error(msg);
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = String(filename).split('/').pop() || 'export';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        PBWorkbench.showToast(`Downloaded ${a.download}`, 'success', 2600);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to download export.', 'error');
    } finally {
        state.downloadingFilename = '';
        renderMain();
    }
}

async function mountNotesFeedbackWidget() {
    const slot = hostContainer?.querySelector('#pmNotesFeedbackSlot');
    const res = state.notesResult;
    if (!slot || !res) return;

    try {
        if (!lazyFeedbackPromise) {
            lazyFeedbackPromise = import('./feedback_widget.js').catch(() => null);
        }
        const mod = await lazyFeedbackPromise;
        const mountFn = mod?.mountFeedbackWidget || mod?.renderFeedbackWidget || mod?.default?.mountFeedbackWidget || mod?.default;
        if (typeof mountFn !== 'function') return;

        const technicalMd = res.technical_markdown || res.technical_notes || res.markdown || res.release_notes || '';
        const clientMd = res.client_summary || res.client_markdown || '';
        const activeAnswer = state.notesPreviewTab === 'client' ? (clientMd || technicalMd) : (technicalMd || clientMd);
        const savedDoc = res.saved_document || res.saved_doc || null;

        mountFn(slot, {
            projectId: state.projectId || 'default',
            sourceId: state.sourceId || '__default__',
            branch: effectiveBranch(),
            sourceSurface: 'pm_release_notes',
            queryText: `Release Notes ${state.notesForm.releaseTag || ''} (prev: ${state.notesForm.previousReleaseTag || 'none'})`,
            aiAnswer: activeAnswer,
            aiOriginalAnswer: activeAnswer,
            providerUsed: res.provider_used || '',
            modelUsed: res.model_used || '',
            appliedLearnedRules: Array.isArray(res.applied_learned_rules) ? res.applied_learned_rules : [],
            sourceMemoryIds: Array.isArray(res.source_memory_ids) ? res.source_memory_ids : [],
            docKey: savedDoc?.doc_key || res.doc_key || '',
            docVersion: savedDoc?.version || res.doc_version || ''
        });
    } catch (err) {
        console.warn('PM Release Hub feedback widget lazy mount skipped:', err);
    }
}

// =========================================================================
// Create Waiver Modal (`POST /pm/release-readiness/waive`)
// =========================================================================

function openWaiverModal(prefill = {}) {
    if (PBWorkbench.isPortalOnly()) return;
    const dlg = getWaiverDialog();
    const account = PBWorkbench.getAccount();
    const currentUser = account?.username || '';
    const defaultDate = new Date(Date.now() + 7 * 86400 * 1000).toISOString().slice(0, 10);
    const initialSeverity = String(prefill.severity || 'high').toLowerCase();
    const releaseTag = prefill.release_tag || state.gateForm.releaseTag || 'v3.1.0';
    const blockerKey = prefill.blocker_key || prefill.code || prefill.id || '';

    dlg.innerHTML = `
        <div class="dialog-header" style="display:flex;align-items:center;justify-content:space-between;gap:1rem;padding:0.9rem 1.15rem;border-bottom:1px solid var(--border-subtle);">
            <h3 style="margin:0;font-size:1rem;"><i class="fa-solid fa-file-shield" aria-hidden="true" style="color:var(--amber);"></i> ${esc(t('pm.waiver.modalTitle', 'Create Governed Release Waiver'))}</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="pmWaiverCloseBtn" aria-label="${esc(t('common.close', 'Close'))}"><i class="fa-solid fa-xmark"></i></button>
        </div>
        <form id="pmWaiverForm" style="padding:1rem 1.15rem;display:flex;flex-direction:column;gap:0.75rem;min-width:min(540px, 92vw);">
            <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0.65rem;">
                <div class="pm-field">
                    <label for="pmWaiveReleaseTag">${esc(t('pm.gate.releaseTag', 'Release Tag'))} *</label>
                    <input id="pmWaiveReleaseTag" class="pm-input" required value="${esc(releaseTag)}" />
                </div>
                <div class="pm-field">
                    <label for="pmWaiveSeverity">${esc(t('common.severity', 'Severity'))} *</label>
                    <select id="pmWaiveSeverity" class="pm-select" required>
                        <option value="critical"${initialSeverity === 'critical' ? ' selected' : ''}>critical (Dual Sign-off)</option>
                        <option value="high"${initialSeverity === 'high' ? ' selected' : ''}>high</option>
                        <option value="medium"${initialSeverity === 'medium' ? ' selected' : ''}>medium</option>
                        <option value="low"${initialSeverity === 'low' ? ' selected' : ''}>low</option>
                    </select>
                </div>
            </div>
            <div class="pm-field">
                <label for="pmWaiveBlockerKey">${esc(t('pm.waiver.blockerKey', 'Blocker Key'))} *</label>
                <input id="pmWaiveBlockerKey" class="pm-input" required value="${esc(blockerKey)}" placeholder="e.g. open_critical_rca / p0_uat_fail / stale_docs" />
            </div>
            <div class="pm-field">
                <label for="pmWaiveReason">${esc(t('pm.waiver.reason', 'Justification / Reason'))} *</label>
                <textarea id="pmWaiveReason" class="pm-textarea" rows="3" required placeholder="Explain why this blocker is temporarily waived for this release..."></textarea>
            </div>
            <div class="pm-field">
                <label for="pmWaiveMitigation">${esc(t('pm.waiver.mitigation', 'Mitigation Plan'))} *</label>
                <textarea id="pmWaiveMitigation" class="pm-textarea" rows="2" required placeholder="Describe rollback, monitoring, or hotfix schedule..."></textarea>
            </div>
            <div class="pm-field">
                <label for="pmWaiveExpiresAt">${esc(t('pm.waiver.expiresAt', 'Expires At'))} *</label>
                <input id="pmWaiveExpiresAt" type="date" class="pm-input" required value="${esc(defaultDate)}" />
            </div>

            <div id="pmWaiveDualBox" class="pm-alert-warn" style="display:${initialSeverity === 'critical' ? 'flex' : 'none'};flex-direction:column;gap:0.55rem;">
                <div><i class="fa-solid fa-user-lock" aria-hidden="true"></i> <strong>${esc(t('pm.waiver.dualNotice', 'Critical blockers require dual sign-off from a different Tech Lead or Admin account.'))}</strong></div>
                <div class="pm-field">
                    <label for="pmWaiveCoApprover">${esc(t('pm.waiver.coApprover', 'Co-Approver Username (Tech Lead / Admin)'))} *</label>
                    <input id="pmWaiveCoApprover" class="pm-input" placeholder="e.g. tech_lead_an (must differ from ${esc(currentUser || 'current user')})" />
                </div>
                <div class="pm-field">
                    <label for="pmWaiveCoNotes">${esc(t('pm.waiver.coNotes', 'Co-Approval Notes'))}</label>
                    <input id="pmWaiveCoNotes" class="pm-input" placeholder="Dual review confirmation note..." />
                </div>
            </div>

            <div style="display:flex;justify-content:flex-end;gap:0.5rem;padding-top:0.35rem;border-top:1px solid var(--border-subtle);">
                <button type="button" class="btn btn-secondary btn-sm" id="pmWaiverCancelBtn">${esc(t('common.cancel', 'Cancel'))}</button>
                <button type="submit" class="btn btn-primary btn-sm" id="pmWaiverSubmitBtn">
                    <i class="fa-solid fa-check" aria-hidden="true"></i> ${esc(t('pm.waiver.submit', 'Approve & Record Waiver'))}
                </button>
            </div>
        </form>
    `;

    const sevSelect = dlg.querySelector('#pmWaiveSeverity');
    const dualBox = dlg.querySelector('#pmWaiveDualBox');
    const coInput = dlg.querySelector('#pmWaiveCoApprover');
    const syncDual = () => {
        const isCrit = sevSelect?.value === 'critical';
        if (dualBox) dualBox.style.display = isCrit ? 'flex' : 'none';
        if (coInput) coInput.required = isCrit;
    };
    sevSelect?.addEventListener('change', syncDual);
    syncDual();

    dlg.querySelector('#pmWaiverCloseBtn')?.addEventListener('click', () => dlg.close());
    dlg.querySelector('#pmWaiverCancelBtn')?.addEventListener('click', () => dlg.close());

    dlg.querySelector('#pmWaiverForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const severity = sevSelect?.value || 'high';
        const coApprovedBy = (dlg.querySelector('#pmWaiveCoApprover')?.value || '').trim();
        if (severity === 'critical') {
            if (!coApprovedBy) {
                PBWorkbench.showToast('Critical blockers require a Co-Approver username.', 'warning');
                return;
            }
            if (currentUser && coApprovedBy.toLowerCase() === currentUser.toLowerCase()) {
                PBWorkbench.showToast('Dual sign-off requires a different Tech Lead or Admin account.', 'warning');
                return;
            }
        }

        const submitBtn = dlg.querySelector('#pmWaiverSubmitBtn');
        if (submitBtn) submitBtn.disabled = true;

        try {
            const payload = {
                project_id: state.projectId || 'default',
                branch: effectiveBranch(),
                release_tag: (dlg.querySelector('#pmWaiveReleaseTag')?.value || '').trim(),
                blocker_key: (dlg.querySelector('#pmWaiveBlockerKey')?.value || '').trim(),
                blocker_id: prefill.id || prefill.blocker_id || undefined,
                severity,
                reason: (dlg.querySelector('#pmWaiveReason')?.value || '').trim(),
                mitigation_plan: (dlg.querySelector('#pmWaiveMitigation')?.value || '').trim(),
                expires_at: (dlg.querySelector('#pmWaiveExpiresAt')?.value || '').trim(),
                co_approved_by: severity === 'critical' ? coApprovedBy : (coApprovedBy || undefined),
                co_approval_notes: (dlg.querySelector('#pmWaiveCoNotes')?.value || '').trim() || undefined
            };
            await PBWorkbench.apiJson('/pm/release-readiness/waive', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            dlg.close();
            PBWorkbench.showToast('Governed waiver recorded. Re-evaluating release gate...', 'success', 3500);
            await loadReleaseReadiness();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to record waiver.', 'error');
            if (submitBtn) submitBtn.disabled = false;
        }
    });

    dlg.showModal();
}

// =========================================================================
// Renderers
// =========================================================================

function renderGatePanelHtml() {
    const r = state.readiness;
    const rawScore = Number(r?.score ?? r?.readiness_score ?? r?.overall_score ?? 0);
    const score = Number.isFinite(rawScore) ? Math.max(0, Math.min(100, Math.round(rawScore * 10) / 10)) : 0;
    const radius = 56;
    const circ = 2 * Math.PI * radius;
    const dashOffset = circ * (1 - score / 100);
    const verdictMeta = extractVerdictMeta(r || {});

    const trendRaw = r?.trend_delta;
    const trendNum = trendRaw !== null && trendRaw !== undefined && trendRaw !== '' ? Number(trendRaw) : null;
    const trendHtml = Number.isFinite(trendNum)
        ? `<span class="pm-pill ${trendNum >= 0 ? 'pm-pill-go' : 'pm-pill-nogo'}">
                <i class="fa-solid ${trendNum >= 0 ? 'fa-arrow-trend-up' : 'fa-arrow-trend-down'}" aria-hidden="true"></i>
                ${esc(`${trendNum >= 0 ? '+' : ''}${trendNum.toFixed(1)} pts`)}
                ${state.gateForm.previousReleaseTag ? esc(` ${t('pm.gate.trendVsPrev', { tag: state.gateForm.previousReleaseTag }, `vs ${state.gateForm.previousReleaseTag}`)}`) : ''}
           </span>`
        : '';

    const uatMetrics = r?.uat_metrics || r?.uat || {};
    const byPrio = uatMetrics.by_priority || r?.by_priority || r?.priority_breakdown || {};
    const blockedPct = Number(uatMetrics.blocked_pct ?? r?.blocked_pct ?? 0);

    const qcSignoff = r?.qc_signoff || uatMetrics.qc_signoff || {
        status: r?.qc_signoff_status,
        signoff_by: r?.qc_signoff_by || r?.signoff_by,
        signoff_at: r?.qc_signoff_at || r?.signoff_at,
        signoff_notes: r?.qc_signoff_notes
    };
    const clientSignoff = r?.client_signoff || uatMetrics.client_signoff || {
        status: r?.client_signoff_status,
        client_signoff_by: r?.client_signoff_by,
        client_signoff_at: r?.client_signoff_at,
        client_signoff_notes: r?.client_signoff_notes
    };

    const qcBadge = signoffBadgeMeta(qcSignoff?.status || (qcSignoff?.signed_off ? 'signed_off' : 'pending'));
    const clientBadge = signoffBadgeMeta(clientSignoff?.status || (clientSignoff?.approved ? 'approved' : 'pending'));

    const blockers = Array.isArray(r?.blockers) ? r.blockers : [];
    const waivers = Array.isArray(r?.waivers) ? r.waivers : (Array.isArray(r?.active_waivers) ? r.active_waivers : []);
    const rawDimsSource = r?.dimensions || r?.breakdown;
    const dimLabelMap = {
        uat: 'UAT Execution',
        doc_approval: 'Doc Approval',
        rtm_coverage: 'RTM Coverage',
        kb_freshness: 'KB Freshness',
        cross_source_contracts: 'Cross-Source Contracts',
        open_critical_rca: 'Open Critical RCA'
    };
    const dims = Array.isArray(rawDimsSource)
        ? rawDimsSource
        : (rawDimsSource && typeof rawDimsSource === 'object'
            ? Object.entries(rawDimsSource).map(([k, v]) => (
                typeof v === 'object' && v !== null
                    ? { key: k, name: dimLabelMap[k] || k, ...v }
                    : { key: k, name: dimLabelMap[k] || k, score: v }
            ))
            : []);

    const prioCardsHtml = PRIORITIES.map((p) => {
        const row = byPrio[p] || byPrio[p.toLowerCase()] || {};
        const total = Number(row.total ?? 0);
        const passed = Number(row.passed ?? row.pass ?? 0);
        const failed = Number(row.failed ?? row.fail ?? row.failure_count ?? 0);
        const blocked = Number(row.blocked ?? 0);
        const retest = Number(row.retest_ready ?? 0);
        const pending = Math.max(0, total - passed - failed - blocked - retest);
        const passRate = row.pass_rate !== null && row.pass_rate !== undefined
            ? `${Number(row.pass_rate).toFixed(1)}%`
            : (total > 0 ? `${Math.round((passed / total) * 100)}%` : '—');
        const pct = (n) => (total > 0 ? `${((n / total) * 100).toFixed(1)}%` : '0%');

        return `
            <div class="pm-prio-card">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;">
                    <span class="pm-pill ${severityPillClass(p)}">${esc(p)}</span>
                    <strong style="font-family:var(--font-mono);font-size:0.86rem;">${esc(passRate)}</strong>
                </div>
                <div class="pm-seg-bar" title="${esc(`${passed} pass, ${failed} fail, ${blocked} blocked, ${retest} retest`)}">
                    <span class="pm-seg-pass" style="width:${pct(passed)}"></span>
                    <span class="pm-seg-retest" style="width:${pct(retest)}"></span>
                    <span class="pm-seg-blocked" style="width:${pct(blocked)}"></span>
                    <span class="pm-seg-fail" style="width:${pct(failed)}"></span>
                    <span class="pm-seg-pending" style="width:${pct(pending)}"></span>
                </div>
                <div style="font-size:0.72rem;color:var(--text-muted);display:flex;justify-content:space-between;">
                    <span>Pass: ${esc(passed)}/${esc(total)}</span>
                    <span>Fail: ${esc(failed)} · Blk: ${esc(blocked)}</span>
                </div>
            </div>
        `;
    }).join('');

    return `
        <div class="card">
            <form id="pmGateFilterForm" class="pm-toolbar">
                <div class="pm-field">
                    <label for="pmGateReleaseTag">${esc(t('pm.gate.releaseTag', 'Release Tag'))}</label>
                    <input id="pmGateReleaseTag" class="pm-input" value="${esc(state.gateForm.releaseTag)}" placeholder="v1.0.0" />
                </div>
                <div class="pm-field">
                    <label for="pmGatePrevTag">${esc(t('pm.gate.prevReleaseTag', 'Previous Release Tag'))}</label>
                    <input id="pmGatePrevTag" class="pm-input" value="${esc(state.gateForm.previousReleaseTag)}" placeholder="v0.9.0 (optional)" />
                </div>
                <button type="submit" class="btn btn-primary btn-sm" ${state.loadingReadiness ? 'disabled' : ''}>
                    <i class="fa-solid ${state.loadingReadiness ? 'fa-spinner fa-spin' : 'fa-gauge-high'}" aria-hidden="true"></i>
                    ${esc(t('pm.gate.evaluate', 'Evaluate Gate'))}
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-pm-action="open-waiver">
                    <i class="fa-solid fa-file-shield" aria-hidden="true"></i>
                    ${esc(t('pm.gate.createWaiver', 'Create Waiver'))}
                </button>
            </form>
        </div>

        ${state.readinessError ? `<div class="pm-alert-err">${esc(state.readinessError)}</div>` : ''}

        ${state.loadingReadiness && !r ? `<div class="card"><div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(t('common.loading', 'Loading...'))}</div></div>` : ''}

        ${r ? `
            <div class="pm-gate-hero">
                <div class="pm-gauge-card">
                    <div class="pm-gauge-wrap" role="img" aria-label="${esc(`${t('pm.gate.score', 'Readiness Score')}: ${score}/100`)}">
                        <svg class="pm-gauge-svg" viewBox="0 0 144 144">
                            <circle class="pm-gauge-track" cx="72" cy="72" r="${radius}"></circle>
                            <circle class="pm-gauge-fill" cx="72" cy="72" r="${radius}"
                                stroke="${esc(verdictMeta.color)}"
                                stroke-dasharray="${circ.toFixed(2)}"
                                stroke-dashoffset="${dashOffset.toFixed(2)}"></circle>
                        </svg>
                        <div class="pm-gauge-center">
                            <span class="pm-gauge-num">${esc(score)}</span>
                            <span class="pm-gauge-sub">/ 100</span>
                        </div>
                    </div>
                    <span class="pm-pill ${esc(verdictMeta.cls)}" style="font-size:0.84rem;padding:0.28rem 0.85rem;">${esc(verdictMeta.label)}</span>
                    ${trendHtml}
                    <div style="font-size:0.74rem;color:var(--text-muted);text-align:center;">
                        ${esc(t('pm.gate.blockedPct', 'Blocked Rate'))}: <strong style="color:${blockedPct > 10 ? 'var(--danger)' : 'var(--text-primary)'};">${esc(blockedPct.toFixed(1))}%</strong>
                    </div>
                </div>

                <div class="card" style="display:flex;flex-direction:column;gap:0.85rem;">
                    <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.5rem;">
                        <h3 style="margin:0;font-size:0.96rem;"><i class="fa-solid fa-layer-group" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.gate.uatSegmented', 'Segmented UAT Progress (P0–P3)'))}</h3>
                        <span style="font-size:0.75rem;color:var(--text-muted);">${esc(t('common.branch', 'Branch'))}: <code>${esc(effectiveBranch())}</code></span>
                    </div>
                    <div class="pm-prio-grid">${prioCardsHtml}</div>

                    <div class="pm-signoff-grid">
                        <div class="pm-signoff-card">
                            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;">
                                <strong style="font-size:0.83rem;"><i class="fa-solid fa-flask-vial" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.gate.qcSignoff', 'Internal QC Sign-Off'))}</strong>
                                <span class="pm-pill ${esc(qcBadge.cls)}">${esc(qcBadge.label)}</span>
                            </div>
                            <div style="font-size:0.76rem;color:var(--text-muted);">
                                ${esc(t('pm.gate.signedBy', 'Signed by'))}: <strong>${esc(qcSignoff?.signoff_by || qcSignoff?.by || '—')}</strong>
                                ${qcSignoff?.signoff_at || qcSignoff?.at ? ` · ${esc(formatTs(qcSignoff.signoff_at || qcSignoff.at))}` : ''}
                            </div>
                            ${qcSignoff?.signoff_notes || qcSignoff?.notes ? `<div style="font-size:0.76rem;">${esc(qcSignoff.signoff_notes || qcSignoff.notes)}</div>` : ''}
                        </div>
                        <div class="pm-signoff-card">
                            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;">
                                <strong style="font-size:0.83rem;"><i class="fa-solid fa-building-user" aria-hidden="true" style="color:var(--info);"></i> ${esc(t('pm.gate.clientSignoff', 'Client UAT Sign-Off'))}</strong>
                                <span class="pm-pill ${esc(clientBadge.cls)}">${esc(clientBadge.label)}</span>
                            </div>
                            <div style="font-size:0.76rem;color:var(--text-muted);">
                                ${esc(t('pm.gate.signedBy', 'Signed by'))}: <strong>${esc(clientSignoff?.client_signoff_by || clientSignoff?.by || '—')}</strong>
                                ${clientSignoff?.client_signoff_at || clientSignoff?.at ? ` · ${esc(formatTs(clientSignoff.client_signoff_at || clientSignoff.at))}` : ''}
                            </div>
                            ${clientSignoff?.client_signoff_notes || clientSignoff?.notes ? `<div style="font-size:0.76rem;">${esc(clientSignoff.client_signoff_notes || clientSignoff.notes)}</div>` : ''}
                        </div>
                    </div>
                </div>
            </div>

            ${dims.length > 0 ? `
                <div class="card">
                    <h3 style="margin:0 0 0.65rem 0;font-size:0.94rem;"><i class="fa-solid fa-sliders" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.gate.breakdown', 'Score Dimensions'))}</h3>
                    <div class="pm-dims-grid">
                        ${dims.map((d) => {
                            const name = d.label || d.name || d.key || 'Dimension';
                            const val = d.score ?? d.value ?? 0;
                            const weight = d.weight !== undefined ? ` (${Math.round(Number(d.weight) <= 1 ? Number(d.weight) * 100 : Number(d.weight))}%)` : '';
                            return `
                                <div class="pm-dim-card">
                                    <span style="font-size:0.75rem;color:var(--text-muted);font-weight:600;">${esc(name)}${esc(weight)}</span>
                                    <strong style="font-size:1.1rem;font-family:var(--font-mono);">${esc(typeof val === 'number' ? val.toFixed(1) : val)}</strong>
                                </div>
                            `;
                        }).join('')}
                    </div>
                </div>
            ` : ''}

            <div class="card">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;margin-bottom:0.65rem;flex-wrap:wrap;">
                    <h3 style="margin:0;font-size:0.95rem;"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true" style="color:var(--amber);"></i> ${esc(t('pm.gate.blockers', 'Release Blockers'))} (${esc(blockers.length)})</h3>
                </div>
                ${blockers.length === 0 ? `<div class="placeholder-item">${esc(t('pm.gate.noBlockers', 'No release blockers detected.'))}</div>` : `
                    <div class="pm-table-wrap">
                        <table class="pm-table">
                            <thead>
                                <tr>
                                    <th>${esc(t('common.severity', 'Severity'))}</th>
                                    <th>${esc(t('pm.waiver.blockerKey', 'Blocker Key'))}</th>
                                    <th>Detail</th>
                                    <th>${esc(t('common.owner', 'Owner'))}</th>
                                    <th>${esc(t('common.status', 'Status'))}</th>
                                    <th>${esc(t('common.actions', 'Actions'))}</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${blockers.map((b, idx) => {
                                    const sev = String(b.severity || 'high').toLowerCase();
                                    const bKey = b.blocker_key || b.code || b.key || b.id || `blocker_${idx + 1}`;
                                    const owner = b.risk_owner || b.owner || b.assignee || 'unassigned';
                                    const isWaived = Boolean(b.waived || b.waiver);
                                    const detail = b.message || b.title || b.description || bKey;
                                    return `
                                        <tr>
                                            <td><span class="pm-pill ${esc(severityPillClass(sev))}">${esc(sev.toUpperCase())}</span></td>
                                            <td><code>${esc(bKey)}</code></td>
                                            <td>${esc(detail)}</td>
                                            <td><code>@${esc(owner)}</code></td>
                                            <td>${isWaived
                                                ? `<span class="pm-pill pm-pill-waiver">${esc(t('pm.gate.waived', 'Waived'))}</span>`
                                                : `<span class="pm-pill pm-pill-nogo">OPEN</span>`}</td>
                                            <td>
                                                ${!isWaived ? `
                                                    <button type="button" class="btn btn-secondary btn-sm"
                                                        data-pm-action="waive-blocker"
                                                        data-blocker-key="${esc(bKey)}"
                                                        data-blocker-id="${esc(b.id || b.blocker_id || '')}"
                                                        data-blocker-severity="${esc(sev)}">
                                                        <i class="fa-solid fa-file-shield" aria-hidden="true"></i> ${esc(t('pm.gate.createWaiver', 'Create Waiver'))}
                                                    </button>
                                                ` : `<span style="font-size:0.75rem;color:var(--text-muted);">${esc(b.waiver?.expires_at ? `exp: ${b.waiver.expires_at}` : 'Active waiver')}</span>`}
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>
                `}
            </div>

            <div class="card">
                <h3 style="margin:0 0 0.65rem 0;font-size:0.95rem;"><i class="fa-solid fa-file-signature" aria-hidden="true" style="color:var(--info);"></i> ${esc(t('pm.gate.waivers', 'Governed Waivers'))} (${esc(waivers.length)})</h3>
                ${waivers.length === 0 ? `<div class="placeholder-item">${esc(t('pm.gate.noWaivers', 'No active waivers for this release.'))}</div>` : `
                    <div class="pm-table-wrap">
                        <table class="pm-table">
                            <thead>
                                <tr>
                                    <th>${esc(t('pm.waiver.blockerKey', 'Blocker Key'))}</th>
                                    <th>${esc(t('common.severity', 'Severity'))}</th>
                                    <th>${esc(t('pm.waiver.reason', 'Reason'))}</th>
                                    <th>${esc(t('pm.waiver.mitigation', 'Mitigation Plan'))}</th>
                                    <th>Approvers</th>
                                    <th>${esc(t('pm.waiver.expiresAt', 'Expires At'))}</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${waivers.map((w) => `
                                    <tr>
                                        <td><code>${esc(w.blocker_key || w.code || '—')}</code></td>
                                        <td><span class="pm-pill ${esc(severityPillClass(w.severity))}">${esc(String(w.severity || 'high').toUpperCase())}</span></td>
                                        <td>${esc(w.reason || '—')}</td>
                                        <td>${esc(w.mitigation_plan || '—')}</td>
                                        <td>
                                            <code>@${esc(w.approved_by || w.created_by || '—')}</code>
                                            ${w.co_approved_by ? `<br><small style="color:var(--text-muted);">Co: <code>@${esc(w.co_approved_by)}</code></small>` : ''}
                                        </td>
                                        <td>${esc(formatTs(w.expires_at))}</td>
                                    </tr>
                                `).join('')}
                            </tbody>
                        </table>
                    </div>
                `}
            </div>
        ` : ''}
    `;
}

function renderReleaseNotesPanelHtml() {
    const res = state.notesResult;
    const technicalMd = res?.technical_markdown || res?.technical_notes || res?.markdown || res?.release_notes || '';
    const clientMd = res?.client_summary || res?.client_markdown || '';
    const activeMd = state.notesPreviewTab === 'client' ? (clientMd || technicalMd) : (technicalMd || clientMd);
    const savedDoc = res?.saved_document || res?.saved_doc || null;
    const tplApplied = res?.template_applied && typeof res.template_applied === 'object' ? res.template_applied : null;
    const selectedTemplateId = String(state.notesForm.templateId || '').trim();
    const canExportTemplate = Boolean(selectedTemplateId && res && (technicalMd || clientMd));

    return `
        <div class="card">
            <h3 style="margin:0 0 0.75rem 0;font-size:0.98rem;"><i class="fa-solid fa-scroll" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.notes.title', 'Automated Release Notes & Client Summary'))}</h3>
            <form id="pmReleaseNotesForm" style="display:flex;flex-direction:column;gap:0.75rem;">
                <div class="pm-toolbar">
                    <div class="pm-field">
                        <label for="pmNotesReleaseTag">${esc(t('pm.gate.releaseTag', 'Release Tag'))}</label>
                        <input id="pmNotesReleaseTag" class="pm-input" value="${esc(state.notesForm.releaseTag)}" placeholder="v1.0.0" required />
                    </div>
                    <div class="pm-field">
                        <label for="pmNotesPrevTag">${esc(t('pm.gate.prevReleaseTag', 'Previous Release Tag'))}</label>
                        <input id="pmNotesPrevTag" class="pm-input" value="${esc(state.notesForm.previousReleaseTag)}" placeholder="v0.9.0 (optional)" />
                    </div>
                    <div class="pm-field">
                        <label for="pmNotesTitle">Title (optional)</label>
                        <input id="pmNotesTitle" class="pm-input" value="${esc(state.notesForm.title)}" placeholder="Release v1.0.0 Summary" />
                    </div>
                    <div class="pm-field">
                        <label for="pmNotesDocKey">${esc(t('pm.notes.docKey', 'Document Key (optional)'))}</label>
                        <input id="pmNotesDocKey" class="pm-input" value="${esc(state.notesForm.docKey)}" placeholder="release-notes-v1-0-0" />
                    </div>
                    <div class="pm-field">
                        <label for="pmReleaseTemplateSelect">Template</label>
                        <select id="pmReleaseTemplateSelect" class="pm-select" aria-label="Release Notes Template">
                            <option value="">Mặc định hệ thống (Built-in)</option>
                            ${(state.releaseTemplates || []).map((tpl) => {
                                const tplId = String(tpl?.id || '');
                                const parts = [tpl?.title || tpl?.template_key || tplId];
                                const fmt = String(tpl?.format_type || '').trim().toLowerCase();
                                if (fmt) parts.push(`(.${fmt})`);
                                if (tpl?.is_default) parts.push('[Default]');
                                if (tpl?.version) parts.push(`v${tpl.version}`);
                                return `<option value="${esc(tplId)}"${selectedTemplateId === tplId ? ' selected' : ''}>${esc(parts.join(' '))}</option>`;
                            }).join('')}
                        </select>
                    </div>
                </div>
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                    <label style="display:inline-flex;align-items:center;gap:0.45rem;font-size:0.84rem;cursor:pointer;">
                        <input type="checkbox" id="pmNotesSaveAsDoc" ${state.notesForm.saveAsDoc ? 'checked' : ''} />
                        <span>${esc(t('pm.notes.saveAsDoc', 'Save as Versioned Document (doc_role: release_notes)'))}</span>
                    </label>
                    <button type="submit" class="btn btn-primary btn-sm" ${state.generatingNotes ? 'disabled' : ''}>
                        <i class="fa-solid ${state.generatingNotes ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i>
                        ${esc(state.generatingNotes ? t('pm.notes.generating', 'Generating...') : t('pm.notes.generate', 'Generate Release Notes'))}
                    </button>
                </div>
            </form>
        </div>

        ${state.notesError ? `<div class="pm-alert-err">${esc(state.notesError)}</div>` : ''}

        ${res ? `
            <div class="card" style="display:flex;flex-direction:column;gap:0.75rem;">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                    <div style="display:flex;align-items:center;gap:0.4rem;">
                        <button type="button" class="pm-subtab-btn ${state.notesPreviewTab === 'technical' ? 'is-active' : ''}" data-pm-action="notes-tab" data-tab="technical">
                            <i class="fa-solid fa-code" aria-hidden="true"></i> ${esc(t('pm.notes.tabTechnical', 'Technical Release Notes'))}
                        </button>
                        <button type="button" class="pm-subtab-btn ${state.notesPreviewTab === 'client' ? 'is-active' : ''}" data-pm-action="notes-tab" data-tab="client">
                            <i class="fa-solid fa-building-user" aria-hidden="true"></i> ${esc(t('pm.notes.tabClient', 'Client Summary (client_visible)'))}
                        </button>
                    </div>
                    <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                        ${tplApplied ? `<span class="pm-pill pm-pill-waiver" data-pm-template-applied="true"><i class="fa-solid fa-file-invoice" aria-hidden="true"></i> Template: ${esc(tplApplied.title || tplApplied.template_key || tplApplied.id || '')}${tplApplied.version ? ` v${esc(tplApplied.version)}` : ''}</span>` : ''}
                        ${res.provider_used ? `<span class="pm-pill">${esc(res.provider_used)}</span>` : ''}
                        ${savedDoc ? `<span class="pm-pill pm-pill-go">Saved: ${esc(savedDoc.doc_key)}@${esc(savedDoc.version || 'v1')} (${esc(savedDoc.approval_status || savedDoc.status || 'saved')})</span>` : ''}
                        ${canExportTemplate ? `
                            <button type="button" id="pmReleaseExportTemplateBtn" class="btn btn-secondary btn-sm" data-pm-action="export-release-template" ${state.exportingTemplate ? 'disabled' : ''}>
                                <i class="fa-solid ${state.exportingTemplate ? 'fa-spinner fa-spin' : 'fa-file-export'}" aria-hidden="true"></i>
                                ${esc(state.exportingTemplate ? 'Đang xuất...' : 'Xuất theo Template (.docx/.md)')}
                            </button>
                        ` : ''}
                    </div>
                </div>

                <div class="pm-md-preview">${activeMd ? PBWorkbench.renderSafeMarkdown(activeMd) : `<div class="placeholder-item">${esc(t('common.empty', 'No items found.'))}</div>`}</div>

                <div>
                    <div style="font-size:0.76rem;font-weight:600;color:var(--text-muted);margin-bottom:0.25rem;">
                        <i class="fa-solid fa-comment-dots" aria-hidden="true"></i> ${esc(t('pm.notes.feedbackTitle', 'AI Output Feedback & Attribution'))}
                    </div>
                    <div id="pmNotesFeedbackSlot"></div>
                </div>
            </div>
        ` : ''}
    `;
}

function renderRadarCategoryCard(title, icon, items, { emptyMsg = 'None detected.', routeLink = '' } = {}) {
    const list = Array.isArray(items) ? items : [];
    return `
        <div class="card" style="display:flex;flex-direction:column;gap:0.6rem;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;">
                <h4 style="margin:0;font-size:0.9rem;">
                    <i class="fa-solid ${esc(icon)}" aria-hidden="true" style="color:${list.length > 0 ? 'var(--amber)' : 'var(--success)'};"></i>
                    ${esc(title)}
                </h4>
                <div style="display:flex;align-items:center;gap:0.35rem;">
                    <span class="pm-pill ${list.length > 0 ? 'pm-pill-cond' : 'pm-pill-go'}">${esc(list.length)}</span>
                    ${(routeLink && list.length > 0) ? `<button type="button" class="btn btn-secondary btn-sm" data-pm-action="navigate" data-route="${esc(routeLink)}">Open</button>` : ''}
                </div>
            </div>
            <div class="pm-radar-list">
                ${list.length === 0 ? `<div class="placeholder-item" style="font-size:0.8rem;">${esc(emptyMsg)}</div>` : list.map((item) => {
                    const label = item.title || item.doc_key || item.req_code || item.rule_code || item.incident_key || item.relation_id || item.id || 'Item';
                    const sub = item.reason || item.summary || item.message || item.verified_correction || item.target_doc_key || '';
                    const owner = item.risk_owner || item.owner || item.responsible_owner || item.assigned_to || '';
                    const sev = item.severity || item.priority || '';
                    return `
                        <div class="pm-radar-item">
                            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.35rem;">
                                <strong>${esc(label)}</strong>
                                ${sev ? `<span class="pm-pill ${esc(severityPillClass(sev))}">${esc(sev)}</span>` : ''}
                            </div>
                            ${sub ? `<div style="color:var(--text-muted);">${esc(sub)}</div>` : ''}
                            ${owner ? `<div style="font-size:0.72rem;color:var(--text-muted);">${esc(t('common.owner', 'Owner'))}: <code>@${esc(owner)}</code></div>` : ''}
                        </div>
                    `;
                }).join('')}
            </div>
        </div>
    `;
}

function renderRadarPanelHtml() {
    const rad = state.radar;
    const staleDocs = rad?.stale_docs || [];
    const drifted = rad?.drifted_contracts || rad?.drifted_relations || [];
    const untestedP0 = rad?.untested_p0_reqs || rad?.untested_p0 || [];
    const criticalRcas = rad?.open_critical_rcas || rad?.critical_rcas || [];
    const revalidationRules = rad?.needs_revalidation_rules || rad?.m8_needs_revalidation || rad?.learned_rules_needing_revalidation || [];
    const staleTrans = rad?.stale_translations || [];
    const outdatedFeedback = rad?.outdated_doc_feedback || rad?.m8_outdated_feedback || [];

    return `
        <div class="card" style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
            <div>
                <h3 style="margin:0;font-size:0.96rem;"><i class="fa-solid fa-radar" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.radar.title', 'Risk & Drift Radar'))}</h3>
                <p class="description-text" style="margin:0.15rem 0 0 0;">Live cross-layer risks across DMS, BA Requirements, OpenAPI contracts, QC RCA, and M8 Learned Rules.</p>
            </div>
            <button type="button" class="btn btn-secondary btn-sm" data-pm-action="refresh-radar" ${state.loadingRadar ? 'disabled' : ''}>
                <i class="fa-solid ${state.loadingRadar ? 'fa-spinner fa-spin' : 'fa-rotate'}" aria-hidden="true"></i> ${esc(t('common.refresh', 'Refresh'))}
            </button>
        </div>

        ${state.radarError ? `<div class="pm-alert-err">${esc(state.radarError)}</div>` : ''}

        ${state.loadingRadar && !rad ? `<div class="card"><div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(t('common.loading', 'Loading...'))}</div></div>` : ''}

        ${rad ? `
            <div class="pm-radar-grid">
                ${renderRadarCategoryCard(t('pm.radar.staleDocs', 'Stale Documents'), 'fa-file-circle-exclamation', staleDocs, { routeLink: '/app/docs' })}
                ${renderRadarCategoryCard(t('pm.radar.driftedContracts', 'Drifted Contracts'), 'fa-link-slash', drifted, { routeLink: '/app/workspace/sources' })}
                ${renderRadarCategoryCard(t('pm.radar.untestedP0', 'Untested P0 Requirements'), 'fa-list-check', untestedP0, { routeLink: '/app/ba/rtm' })}
                ${renderRadarCategoryCard(t('pm.radar.openCriticalRcas', 'Open Critical RCAs'), 'fa-bug-slash', criticalRcas, { routeLink: '/app/qa/rca' })}
                ${renderRadarCategoryCard(t('pm.radar.needsRevalidation', 'M8 Rules Needing Revalidation'), 'fa-brain', revalidationRules, { routeLink: '/app/learning' })}
                ${renderRadarCategoryCard(t('pm.radar.staleTranslations', 'Stale Translations'), 'fa-language', staleTrans, { routeLink: '/app/docs' })}
                ${outdatedFeedback.length > 0 ? renderRadarCategoryCard(t('pm.radar.outdatedFeedback', 'Outdated-Doc Feedback'), 'fa-flag', outdatedFeedback, { routeLink: '/app/learning' }) : ''}
            </div>
        ` : ''}
    `;
}

function classifyExportPreset(files) {
    const findMatch = (ext) => files.find(f => String(f.filename || f.name || '').toLowerCase().endsWith(ext));
    return [
        { key: 'docx', label: t('pm.exports.docx', 'Architecture Spec (.docx)'), icon: 'fa-file-word', file: findMatch('.docx') },
        { key: 'xlsx', label: t('pm.exports.xlsx', 'Traceability Matrix (.xlsx)'), icon: 'fa-file-excel', file: findMatch('.xlsx') },
        { key: 'pptx', label: t('pm.exports.pptx', 'Executive Deck (.pptx)'), icon: 'fa-file-powerpoint', file: findMatch('.pptx') },
        { key: 'wiki', label: t('pm.exports.wiki', 'Wiki Markdown (.md)'), icon: 'fa-file-lines', file: findMatch('.md') || findMatch('.zip') }
    ];
}

function renderExportsPanelHtml() {
    const files = Array.isArray(state.exportsList) ? state.exportsList : [];
    const presets = classifyExportPreset(files);

    return `
        <div class="card" style="display:flex;flex-direction:column;gap:0.85rem;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                <div>
                    <h3 style="margin:0;font-size:0.96rem;"><i class="fa-solid fa-box-archive" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.exports.title', 'Project-Jailed Office Export Hub'))}</h3>
                    <p class="description-text" style="margin:0.15rem 0 0 0;">Isolated exports stored under project-scoped KB storage.</p>
                </div>
                <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                    <button type="button" class="btn btn-secondary btn-sm" data-pm-action="refresh-exports" ${state.loadingExports ? 'disabled' : ''}>
                        <i class="fa-solid ${state.loadingExports ? 'fa-spinner fa-spin' : 'fa-rotate'}" aria-hidden="true"></i> ${esc(t('common.refresh', 'Refresh'))}
                    </button>
                    <button type="button" class="btn btn-primary btn-sm" data-pm-action="generate-exports" ${state.generatingExports ? 'disabled' : ''}>
                        <i class="fa-solid ${state.generatingExports ? 'fa-spinner fa-spin' : 'fa-file-export'}" aria-hidden="true"></i>
                        ${esc(state.generatingExports ? t('pm.exports.generating', 'Exporting...') : t('pm.exports.generateBtn', 'Generate Exports'))}
                    </button>
                </div>
            </div>

            <div style="display:flex;align-items:center;gap:1rem;flex-wrap:wrap;font-size:0.82rem;">
                ${['docx', 'xlsx', 'pptx', 'wiki'].map((fmt) => `
                    <label style="display:inline-flex;align-items:center;gap:0.35rem;cursor:pointer;">
                        <input type="checkbox" data-pm-export-fmt="${esc(fmt)}" ${state.exportFormats[fmt] ? 'checked' : ''} />
                        <span>${esc(fmt.toUpperCase())}</span>
                    </label>
                `).join('')}
            </div>

            ${state.exportsError ? `<div class="pm-alert-err">${esc(state.exportsError)}</div>` : ''}

            <div class="pm-export-cards">
                ${presets.map((p) => {
                    const fname = p.file?.filename || p.file?.name || '';
                    const isBusy = Boolean(fname && state.downloadingFilename === fname);
                    return `
                        <div class="pm-export-card">
                            <div>
                                <div style="display:flex;align-items:center;gap:0.45rem;font-weight:700;font-size:0.86rem;">
                                    <i class="fa-solid ${esc(p.icon)}" aria-hidden="true" style="color:var(--brand);"></i>
                                    <span>${esc(p.label)}</span>
                                </div>
                                <div style="font-size:0.75rem;color:var(--text-muted);margin-top:0.25rem;">
                                    ${fname ? `<code>${esc(fname)}</code> · ${esc(formatBytes(p.file?.size_bytes || p.file?.size))}` : 'Not generated yet'}
                                </div>
                            </div>
                            ${fname ? `
                                <button type="button" class="btn btn-primary btn-sm"
                                    data-pm-action="download-export" data-filename="${esc(fname)}"
                                    ${isBusy ? 'disabled' : ''}>
                                    <i class="fa-solid ${isBusy ? 'fa-spinner fa-spin' : 'fa-download'}" aria-hidden="true"></i>
                                    ${esc(t('common.download', 'Download'))}
                                </button>
                            ` : `
                                <button type="button" class="btn btn-secondary btn-sm"
                                    data-pm-action="generate-exports"
                                    ${state.generatingExports ? 'disabled' : ''}>
                                    <i class="fa-solid ${state.generatingExports ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i>
                                    Generate
                                </button>
                            `}
                        </div>
                    `;
                }).join('')}
            </div>
        </div>

        <div class="card">
            <h4 style="margin:0 0 0.6rem 0;font-size:0.9rem;">${esc(t('pm.exports.availableFiles', 'Available Project Exports'))} (${esc(files.length)})</h4>
            ${files.length === 0 ? `<div class="placeholder-item">${esc(t('pm.exports.noFiles', 'No export files generated yet for this project.'))}</div>` : `
                <div class="pm-table-wrap">
                    <table class="pm-table">
                        <thead>
                            <tr>
                                <th>Filename</th>
                                <th>Format</th>
                                <th>Size</th>
                                <th>${esc(t('common.updatedAt', 'Updated'))}</th>
                                <th>${esc(t('common.actions', 'Actions'))}</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${files.map((f) => {
                                const fname = f.filename || f.name || '';
                                const dlParams = new URLSearchParams({
                                    project_id: state.projectId || 'default',
                                    filename: fname
                                });
                                const dlHref = `/kb/exports/download?${dlParams.toString()}`;
                                return `
                                    <tr>
                                        <td><code>${esc(fname)}</code></td>
                                        <td><span class="pm-pill">${esc(String(f.format || fname.split('.').pop() || '').toUpperCase())}</span></td>
                                        <td>${esc(formatBytes(f.size_bytes || f.size))}</td>
                                        <td>${esc(formatTs(f.modified_at || f.updated_at))}</td>
                                        <td>
                                            <div style="display:inline-flex;gap:0.35rem;align-items:center;">
                                                <button type="button" class="btn btn-secondary btn-sm" data-pm-action="download-export" data-filename="${esc(fname)}">
                                                    <i class="fa-solid fa-download" aria-hidden="true"></i> ${esc(t('common.download', 'Download'))}
                                                </button>
                                                <a href="${esc(dlHref)}" download="${esc(fname)}" class="btn btn-secondary btn-sm" title="Direct download link">
                                                    <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i>
                                                </a>
                                            </div>
                                        </td>
                                    </tr>
                                `;
                            }).join('')}
                        </tbody>
                    </table>
                </div>
            `}
        </div>
    `;
}

function renderMain() {
    if (!hostContainer) return;

    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `
            <div class="card">
                <div class="pm-alert-warn">
                    <i class="fa-solid fa-lock" aria-hidden="true"></i>
                    ${esc(t('pm.portalRestricted', 'PM Release Hub is restricted to internal project members.'))}
                </div>
            </div>
        `;
        return;
    }

    const blockersCount = Array.isArray(state.readiness?.blockers) ? state.readiness.blockers.length : 0;
    const rad = state.radar || {};
    const radarCount = (rad.stale_docs?.length || 0)
        + ((rad.drifted_contracts || rad.drifted_relations)?.length || 0)
        + ((rad.untested_p0_reqs || rad.untested_p0)?.length || 0)
        + ((rad.open_critical_rcas || rad.critical_rcas)?.length || 0)
        + ((rad.needs_revalidation_rules || rad.m8_needs_revalidation)?.length || 0);

    let bodyHtml = '';
    if (state.activeSubTab === 'gate') bodyHtml = renderGatePanelHtml();
    else if (state.activeSubTab === 'notes') bodyHtml = renderReleaseNotesPanelHtml();
    else if (state.activeSubTab === 'radar') bodyHtml = renderRadarPanelHtml();
    else bodyHtml = renderExportsPanelHtml();

    hostContainer.innerHTML = `
        <div class="pm-shell">
            <div class="view-header pm-header-bar">
                <div>
                    <h2><i class="fa-solid fa-rocket" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('pm.title', 'PM Release Hub'))}</h2>
                    <p class="description-text">${esc(t('pm.subtitle', 'Segmented P0–P3 release readiness gate, governed waivers, automated release notes, risk radar, and jailed Office exports.'))}</p>
                </div>
                <div class="pm-header-actions">
                    <span class="pm-pill">${esc(t('common.project', 'Project'))}: <code>${esc(state.projectId)}</code></span>
                    ${renderLocaleSwitcherHtml({ id: 'pmHubLocaleSelect', current: getLocale() })}
                </div>
            </div>

            <div class="pm-subtabs" role="tablist" aria-label="PM Release Hub Sections">
                <button type="button" class="pm-subtab-btn ${state.activeSubTab === 'gate' ? 'is-active' : ''}" data-pm-action="switch-tab" data-tab="gate">
                    <i class="fa-solid fa-shield-check" aria-hidden="true"></i>
                    ${esc(t('pm.tab.gate', 'Release Readiness Gate'))}
                    <span class="pm-count-badge">${esc(blockersCount)}</span>
                </button>
                <button type="button" class="pm-subtab-btn ${state.activeSubTab === 'notes' ? 'is-active' : ''}" data-pm-action="switch-tab" data-tab="notes">
                    <i class="fa-solid fa-scroll" aria-hidden="true"></i>
                    ${esc(t('pm.tab.notes', 'Auto Release Notes'))}
                </button>
                <button type="button" class="pm-subtab-btn ${state.activeSubTab === 'radar' ? 'is-active' : ''}" data-pm-action="switch-tab" data-tab="radar">
                    <i class="fa-solid fa-radar" aria-hidden="true"></i>
                    ${esc(t('pm.tab.radar', 'Risk & Drift Radar'))}
                    <span class="pm-count-badge">${esc(radarCount)}</span>
                </button>
                <button type="button" class="pm-subtab-btn ${state.activeSubTab === 'exports' ? 'is-active' : ''}" data-pm-action="switch-tab" data-tab="exports">
                    <i class="fa-solid fa-box-archive" aria-hidden="true"></i>
                    ${esc(t('pm.tab.exports', 'Office Export Hub'))}
                    <span class="pm-count-badge">${esc(state.exportsList.length)}</span>
                </button>
            </div>

            ${bodyHtml}
        </div>
    `;

    if (state.activeSubTab === 'notes' && state.notesResult && !state.generatingNotes) {
        mountNotesFeedbackWidget();
    }
}

// =========================================================================
// Event Binding & Lifecycle
// =========================================================================

function bindEvents(container) {
    if (!container || container.dataset.pmBound === 'true') return;
    container.dataset.pmBound = 'true';

    container.addEventListener('change', (e) => {
        if (e.target.matches('[data-pb-locale-select]')) {
            setLocale(e.target.value);
            return;
        }
        const fmt = e.target.getAttribute('data-pm-export-fmt');
        if (fmt) {
            state.exportFormats[fmt] = Boolean(e.target.checked);
        }
        if (e.target.id === 'pmNotesSaveAsDoc') {
            state.notesForm.saveAsDoc = Boolean(e.target.checked);
        }
        if (e.target.id === 'pmReleaseTemplateSelect') {
            state.notesForm.releaseTag = container.querySelector('#pmNotesReleaseTag')?.value?.trim() || state.notesForm.releaseTag;
            state.notesForm.previousReleaseTag = container.querySelector('#pmNotesPrevTag')?.value?.trim() ?? state.notesForm.previousReleaseTag;
            state.notesForm.title = container.querySelector('#pmNotesTitle')?.value?.trim() ?? state.notesForm.title;
            state.notesForm.docKey = container.querySelector('#pmNotesDocKey')?.value?.trim() ?? state.notesForm.docKey;
            state.notesForm.saveAsDoc = Boolean(container.querySelector('#pmNotesSaveAsDoc')?.checked);
            state.notesForm.templateId = e.target.value || '';
            renderMain();
        }
    });

    container.addEventListener('submit', async (e) => {
        if (e.target.id === 'pmGateFilterForm') {
            e.preventDefault();
            state.gateForm.releaseTag = container.querySelector('#pmGateReleaseTag')?.value?.trim() || 'v3.1.0';
            state.gateForm.previousReleaseTag = container.querySelector('#pmGatePrevTag')?.value?.trim() || '';
            await loadReleaseReadiness();
        } else if (e.target.id === 'pmReleaseNotesForm') {
            e.preventDefault();
            state.notesForm.releaseTag = container.querySelector('#pmNotesReleaseTag')?.value?.trim() || 'v3.1.0';
            state.notesForm.previousReleaseTag = container.querySelector('#pmNotesPrevTag')?.value?.trim() || '';
            state.notesForm.title = container.querySelector('#pmNotesTitle')?.value?.trim() || '';
            state.notesForm.docKey = container.querySelector('#pmNotesDocKey')?.value?.trim() || '';
            state.notesForm.saveAsDoc = Boolean(container.querySelector('#pmNotesSaveAsDoc')?.checked);
            state.notesForm.templateId = container.querySelector('#pmReleaseTemplateSelect')?.value?.trim() || '';
            await runGenerateReleaseNotes();
        }
    });

    container.addEventListener('click', async (e) => {
        const btn = e.target?.closest?.('[data-pm-action]');
        if (!btn || !container.contains(btn)) return;
        const action = btn.getAttribute('data-pm-action');

        if (action === 'switch-tab') {
            const tab = btn.getAttribute('data-tab') || 'gate';
            state.activeSubTab = tab;
            renderMain();
            if (tab === 'gate' && !state.readiness && !state.loadingReadiness) {
                await loadReleaseReadiness();
            } else if (tab === 'notes' && !state.loadingReleaseTemplates) {
                await loadReleaseTemplates();
            } else if (tab === 'radar' && !state.radar && !state.loadingRadar) {
                await loadRiskRadar();
            } else if (tab === 'exports' && !state.loadingExports) {
                await loadExportsList();
            }
        } else if (action === 'open-waiver') {
            openWaiverModal({ release_tag: state.gateForm.releaseTag });
        } else if (action === 'waive-blocker') {
            openWaiverModal({
                release_tag: state.gateForm.releaseTag,
                blocker_key: btn.getAttribute('data-blocker-key') || '',
                id: btn.getAttribute('data-blocker-id') || '',
                severity: btn.getAttribute('data-blocker-severity') || 'high'
            });
        } else if (action === 'notes-tab') {
            state.notesPreviewTab = btn.getAttribute('data-tab') === 'client' ? 'client' : 'technical';
            renderMain();
        } else if (action === 'export-release-template') {
            await exportReleaseNotesWithTemplate();
        } else if (action === 'refresh-radar') {
            await loadRiskRadar();
        } else if (action === 'refresh-exports') {
            await loadExportsList();
        } else if (action === 'generate-exports') {
            await runKbExport();
        } else if (action === 'download-export') {
            const fname = btn.getAttribute('data-filename');
            if (fname) await downloadExportFile(fname);
        } else if (action === 'navigate') {
            const route = btn.getAttribute('data-route');
            if (route) PBWorkbench.navigateTo(route);
        }
    });
}

async function onActivate(payload = {}) {
    injectStyles();
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('pmReleaseHubTab');
        if (hostContainer) bindEvents(hostContainer);
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx.projectId || 'default';
    const nextSrc = ctx.sourceId || '';
    const nextBr = ctx.branch || 'main';
    const ctxChanged = state.projectId !== nextProj || state.sourceId !== nextSrc || state.branch !== nextBr;

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;

    const searchParams = payload.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : new URLSearchParams());
    const viewParam = searchParams.get('view') || searchParams.get('tab');
    const routePath = payload.route?.path || (typeof window !== 'undefined' ? window.location.pathname : '');
    if (routePath === '/app/pm/release-notes' || viewParam === 'notes' || viewParam === 'release-notes') {
        state.activeSubTab = 'notes';
    } else if (viewParam === 'radar') {
        state.activeSubTab = 'radar';
    } else if (viewParam === 'exports') {
        state.activeSubTab = 'exports';
    }

    if (PBWorkbench.isPortalOnly()) {
        renderMain();
        return;
    }

    if (ctxChanged || contextDirty || !state.readiness) {
        contextDirty = false;
        renderMain();
        await Promise.allSettled([
            loadReleaseReadiness(),
            loadRiskRadar(),
            loadExportsList(),
            loadReleaseTemplates()
        ]);
    } else {
        renderMain();
        if (state.activeSubTab === 'notes' && !state.loadingReleaseTemplates) {
            await loadReleaseTemplates();
        }
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        injectStyles();
        hostContainer = container || (typeof document !== 'undefined' ? document.getElementById('pmReleaseHubTab') : null);
        if (hostContainer) {
            bindEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('pmReleaseHubTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';
    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) return;

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.readiness = null;
    state.radar = null;
    state.exportsList = [];
    state.releaseTemplates = [];
    state.notesForm.templateId = '';
    contextDirty = true;

    const tabEl = hostContainer || (typeof document !== 'undefined' ? document.getElementById('pmReleaseHubTab') : null);
    if (tabEl && tabEl.classList.contains('active') && !PBWorkbench.isPortalOnly()) {
        contextDirty = false;
        Promise.allSettled([loadReleaseReadiness(), loadRiskRadar(), loadExportsList(), loadReleaseTemplates()]);
    }
});

subscribeLocale(() => {
    const tabEl = hostContainer || (typeof document !== 'undefined' ? document.getElementById('pmReleaseHubTab') : null);
    if (tabEl && tabEl.classList.contains('active')) {
        renderMain();
    }
});

export { onActivate };
export default { init, onActivate };
