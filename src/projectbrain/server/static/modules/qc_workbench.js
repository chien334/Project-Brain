/**
 * ProjectBrain v3.1 — QC / QA Workbench (`qc_workbench.js`)
 *
 * Implements `/app/qa/workbench` (and `/app/qa/diff-to-tests` alias) with zero raw `<pre>` JSON
 * primary views:
 * - Sub-tab 1: Legacy Testcase ETL Importer (`POST /v3/etl/ingest`)
 * - Sub-tab 2: State & Screen Flow Visualizer (`GET /v3/flow-graph` + `vis.Network` DOM tooltips)
 * - Sub-tab 3: AI Test Oracle Judge (`POST /v3/oracle/context` + M8 hints + lazy `feedback_widget.js`)
 * - Sub-tab 4: Diff-to-Testcase Generator (`POST /qa/suggest-testcases-from-diff` + 1-click UAT add + lazy `feedback_widget.js`)
 * - Sub-tab 5: Test DAG & UDCP Script Cache Inspector (`/v3/planner/test-dag`, `/v3/script-cache/lookup`)
 * - Sub-tab 6: Multi-Member Test Case Compare (lazy `qc_compare.js` embedded view)
 */

import { PBWorkbench } from './workbench_bridge.js';

const STYLE_ID = 'pbQcWorkbenchStyles';
const DIALOG_ID = 'qcWorkbenchActionDialog';
const esc = (v) => PBWorkbench.escapeHTML(v);

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let flowNetwork = null;
let lazyFeedbackModulePromise = null;
let lazyCompareModulePromise = null;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeSubTab: 'etl', // etl | flow | oracle | diff | dag | compare
    // Sub-tab 1: ETL Importer
    etl: {
        fileName: '',
        filePath: '',
        formatHint: 'auto',
        versionTag: '',
        content: '',
        extractFlow: true,
        syncToStore: true,
        loading: false,
        sampleDownloading: '',
        error: '',
        result: null,
        selectedIntentIdx: null
    },
    // Sub-tab 2: Flow Graph
    flow: {
        versionTag: '',
        backend: '',
        physicsEnabled: true,
        loading: false,
        error: '',
        nodes: [],
        edges: [],
        selectedNode: null,
        selectedEdge: null
    },
    // Sub-tab 3: AI Test Oracle
    oracle: {
        docKey: '',
        docVersion: '',
        versionTag: '',
        testIntentId: '',
        screenId: '',
        symbols: '',
        powerBudgetMa: '',
        observedState: '',
        hardfaultCfsr: '',
        powerMaPeak: '',
        crashDetected: false,
        httpResponsesText: '200 /api/v1/health',
        srsCriteriaText: '',
        logsText: '',
        loading: false,
        error: '',
        result: null
    },
    // Sub-tab 4: Diff-to-Testcase
    diff: {
        docs: [],
        docVersions: [],
        docKey: '',
        fromVersion: '',
        toVersion: '',
        sourceId: '',
        useLlm: true,
        maxCases: 20,
        diffText: '',
        loading: false,
        error: '',
        result: null,
        selectedDraftIndices: new Set(),
        uatCycles: [],
        qcTemplates: [],
        templateId: '',
        exportLoading: false
    },
    // Sub-tab 5: Test DAG & UDCP Script Cache
    dag: {
        changedFilesText: '',
        versionTag: '',
        dagLoading: false,
        dagError: '',
        dagResult: null,
        cacheIntentId: '',
        cachePlatform: 'web',
        cacheBuildVersion: 'v1.0.0',
        cacheIncludeInvalidated: false,
        cacheLoading: false,
        cacheError: '',
        cacheResult: null
    }
};

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .qc-shell { display: flex; flex-direction: column; gap: 1rem; }
        .qc-header-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .qc-subnav { display: flex; gap: 0.45rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.6rem; }
        .qc-subnav-btn { display: inline-flex; align-items: center; gap: 0.45rem; padding: 0.45rem 0.85rem; border-radius: var(--radius-sm); border: 1px solid transparent; background: transparent; color: var(--text-muted); font-size: 0.84rem; font-weight: 600; cursor: pointer; }
        .qc-subnav-btn:hover { background: var(--bg-elevated); color: var(--text-primary); }
        .qc-subnav-btn.active { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 35%, transparent); }
        .qc-grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; }
        .qc-grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.75rem; }
        .qc-kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 0.65rem; }
        .qc-kpi-box { background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.65rem 0.85rem; }
        .qc-kpi-label { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); }
        .qc-kpi-val { font-size: 1.15rem; font-weight: 700; margin-top: 0.2rem; }
        .qc-dropzone { border: 2px dashed var(--border-strong); border-radius: var(--radius-md); padding: 1.25rem; text-align: center; background: var(--bg-canvas); cursor: pointer; transition: border-color 0.15s ease, background 0.15s ease; }
        .qc-dropzone.is-dragover { border-color: var(--brand); background: var(--brand-tint); }
        .qc-pill { display: inline-flex; align-items: center; gap: 0.3rem; padding: 0.14rem 0.5rem; border-radius: 999px; font-size: 0.72rem; font-weight: 600; border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); }
        .qc-pill-p0, .qc-pill-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 35%, transparent); }
        .qc-pill-p1, .qc-pill-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 35%, transparent); }
        .qc-pill-p2, .qc-pill-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 35%, transparent); }
        .qc-pill-p3, .qc-pill-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 35%, transparent); }
        .qc-banner { padding: 0.75rem 0.95rem; border-radius: var(--radius-md); border: 1px solid var(--border-subtle); background: var(--bg-elevated); display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .qc-banner.is-info { border-color: color-mix(in oklab, var(--info) 40%, transparent); background: var(--info-tint); }
        .qc-banner.is-warn { border-color: color-mix(in oklab, var(--amber) 40%, transparent); background: var(--amber-tint); }
        .qc-banner.is-danger { border-color: color-mix(in oklab, var(--danger) 40%, transparent); background: var(--danger-tint); }
        .qc-banner.is-ok { border-color: color-mix(in oklab, var(--success) 40%, transparent); background: var(--success-tint); }
        .qc-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .qc-table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
        .qc-table th, .qc-table td { padding: 0.55rem 0.7rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
        .qc-table th { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); background: var(--bg-elevated); }
        .qc-table tbody tr:last-child td { border-bottom: none; }
        .qc-flow-split { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 1rem; align-items: stretch; }
        .qc-flow-canvas { height: 480px; width: 100%; border: 1px solid var(--border-subtle); border-radius: var(--radius-md); background: var(--bg-canvas); }
        .qc-vis-tooltip { padding: 0.45rem 0.6rem; font-size: 0.76rem; line-height: 1.4; max-width: 280px; }
        .qc-vis-tooltip-row { margin-top: 0.2rem; word-break: break-word; }
        .qc-vis-tooltip-k { font-weight: 600; opacity: 0.8; }
        .qc-verdict-box { display: flex; align-items: center; justify-content: space-between; gap: 1rem; padding: 1rem 1.15rem; border-radius: var(--radius-md); border: 1px solid var(--border-subtle); flex-wrap: wrap; }
        .qc-verdict-badge { font-size: 1.05rem; font-weight: 800; padding: 0.35rem 0.9rem; border-radius: var(--radius-sm); letter-spacing: 0.04em; }
        .qc-draft-card { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 0.9rem 1rem; background: var(--bg-surface); display: flex; flex-direction: column; gap: 0.6rem; }
        .qc-draft-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .qc-step-list { margin: 0; padding-left: 1.2rem; font-size: 0.8rem; color: var(--text-primary); }
        .qc-step-list li { margin-bottom: 0.2rem; }
        @media (max-width: 960px) { .qc-grid-2, .qc-grid-3, .qc-flow-split { grid-template-columns: 1fr; } }
    `;
    document.head.appendChild(style);
}

function getActionDialog() {
    let dlg = document.getElementById(DIALOG_ID);
    if (!dlg) {
        dlg = document.createElement('dialog');
        dlg.id = DIALOG_ID;
        dlg.className = 'dh-dialog';
        document.body.appendChild(dlg);
    }
    return dlg;
}

function priorityClass(prio) {
    const p = String(prio || 'P1').toUpperCase();
    if (p === 'P0') return 'qc-pill-p0';
    if (p === 'P1') return 'qc-pill-p1';
    if (p === 'P2') return 'qc-pill-p2';
    return 'qc-pill-p3';
}

function severityClass(sev) {
    const s = String(sev || 'medium').toLowerCase();
    if (s === 'critical' || s === 'error') return 'qc-pill-danger';
    if (s === 'high' || s === 'warning' || s === 'warn') return 'qc-pill-warn';
    if (s === 'medium') return 'qc-pill-info';
    return 'qc-pill-ok';
}

function buildFlowTooltip(titleText, rows) {
    if (typeof document === 'undefined') return '';
    const root = PBWorkbench.createSafeTextNode('div', '', 'qc-vis-tooltip');
    root.appendChild(PBWorkbench.createSafeTextNode('strong', titleText || 'Flow Node'));
    (rows || []).forEach(([label, val]) => {
        if (val === undefined || val === null || val === '') return;
        const line = PBWorkbench.createSafeTextNode('div', '', 'qc-vis-tooltip-row');
        line.appendChild(PBWorkbench.createSafeTextNode('span', `${label}: `, 'qc-vis-tooltip-k'));
        line.appendChild(PBWorkbench.createSafeTextNode('code', String(val), 'qc-vis-tooltip-v'));
        root.appendChild(line);
    });
    return root;
}

async function loadLazyFeedbackModule() {
    if (!lazyFeedbackModulePromise) {
        lazyFeedbackModulePromise = import('./feedback_widget.js').catch(() => null);
    }
    return lazyFeedbackModulePromise;
}

async function loadLazyCompareModule() {
    if (typeof window !== 'undefined' && window.PBQcCompare && typeof window.PBQcCompare.mountEmbedded === 'function') {
        return window.PBQcCompare;
    }
    if (!lazyCompareModulePromise) {
        lazyCompareModulePromise = import('./qc_compare.js').catch(() => null);
    }
    const mod = await lazyCompareModulePromise;
    return mod?.default || mod || (typeof window !== 'undefined' ? window.PBQcCompare : null);
}

async function mountCompareSubTab() {
    const mountEl = hostContainer?.querySelector('#qcCompareEmbeddedMount');
    if (!mountEl) return;
    const mod = await loadLazyCompareModule();
    if (!mod || typeof mod.mountEmbedded !== 'function') {
        mountEl.innerHTML = `<div class="qc-banner is-danger"><span>Failed to load Compare Members module.</span></div>`;
        return;
    }
    await mod.mountEmbedded(mountEl, {
        projectId: state.projectId,
        branch: state.branch,
        sourceId: state.sourceId,
        hideHeader: true
    });
}

function parseDownloadFilename(headerVal, fallback) {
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
    return mPlain && mPlain[1] ? mPlain[1].trim() : fallback;
}

function getEtlSampleLang() {
    try {
        const raw = window?.PBI18n?.getLocale?.()
            || window?.PB_I18N?.getLocale?.()
            || (typeof localStorage !== 'undefined' ? localStorage.getItem('pb_locale') : '')
            || 'vi';
        const loc = String(raw).trim().toLowerCase();
        if (loc.startsWith('en')) return 'en';
        if (loc.startsWith('ja')) return 'ja';
    } catch (_) {
        // Ignore storage errors
    }
    return 'vi';
}

async function downloadEtlSample(format) {
    const fmt = format === 'csv' ? 'csv' : 'xlsx';
    if (state.etl.sampleDownloading) return;
    const lang = getEtlSampleLang();
    state.etl.sampleDownloading = fmt;
    renderTab();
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
        const filename = parseDownloadFilename(res.headers.get('content-disposition'), fallbackName);
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        a.rel = 'noopener';
        document.body.appendChild(a);
        a.click();
        setTimeout(() => {
            a.remove();
            URL.revokeObjectURL(url);
        }, 1000);
        PBWorkbench.showToast(`Downloaded ${filename}`, 'success');
    } catch (err) {
        PBWorkbench.showToast(err?.message || `Failed to download sample (.${fmt}).`, 'error');
    } finally {
        state.etl.sampleDownloading = '';
        renderTab();
    }
}

function normalizeDraftStepList(steps) {
    if (!Array.isArray(steps)) return [];
    return steps.map((s) => {
        if (typeof s === 'string') return s.trim();
        if (s && typeof s === 'object') {
            const act = String(s.action || '').trim();
            const tgt = String(s.target_intent || s.description || s.step || '').trim();
            if (act && tgt && act.toLowerCase() !== tgt.toLowerCase()) return `[${act}] ${tgt}`;
            return tgt || act;
        }
        return String(s || '').trim();
    }).filter(Boolean);
}

function normalizeDraftExpected(tc) {
    const explicit = String(tc?.expected_result || '').trim();
    if (explicit) return explicit;
    const asserts = Array.isArray(tc?.expected_oracle_assertions) ? tc.expected_oracle_assertions : [];
    return asserts.map((a) => `${a.assertion_type}: ${a.expected_value}`).join('; ') || String(tc?.description || '');
}

async function mountFeedbackWidget(mountEl, opts = {}) {
    if (!mountEl) return;
    const mod = await loadLazyFeedbackModule();
    if (mod) {
        const mountFn =
            mod.mountFeedbackWidget ||
            mod.renderFeedbackWidget ||
            mod.createFeedbackWidget ||
            mod.init ||
            (typeof mod.default === 'function' ? mod.default : mod.default?.mount);
        if (typeof mountFn === 'function') {
            try {
                await mountFn(mountEl, opts);
                return;
            } catch (err) {
                console.warn('feedback_widget mount failed, using fallback:', err);
            }
        }
    }
    renderFallbackFeedbackWidget(mountEl, opts);
}

function renderFallbackFeedbackWidget(mountEl, opts = {}) {
    const portalOnly = PBWorkbench.isPortalOnly();
    const rules = Array.isArray(opts.appliedLearnedRules) ? opts.appliedLearnedRules : [];
    const rulesHtml = rules.length
        ? `<div class="qc-inline-row" style="display:flex;gap:0.4rem;flex-wrap:wrap;margin-bottom:0.55rem;">
            ${rules.map(r => `
                <span class="qc-pill qc-pill-info" title="${esc(r.verified_correction || '')}">
                    <i class="fa-solid fa-graduation-cap" aria-hidden="true"></i>
                    ${esc(r.rule_code || r.rule_id || 'LR')} · By @${esc(r.contributed_by || 'unknown')} · Approved @${esc(r.approved_by || 'reviewer')}
                </span>
            `).join('')}
        </div>`
        : '';

    mountEl.innerHTML = `
        <div class="card" style="padding:0.75rem 0.9rem;background:var(--bg-elevated);">
            ${rulesHtml}
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.65rem;flex-wrap:wrap;">
                <span class="description-text" style="margin:0;font-size:0.8rem;">
                    <i class="fa-solid fa-brain" aria-hidden="true"></i> AI Quality &amp; Self-Learning Feedback
                </span>
                <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                    ${!portalOnly && rules.length ? `<button type="button" class="btn btn-secondary btn-sm" data-fb-action="helpful"><i class="fa-solid fa-thumbs-up" aria-hidden="true"></i> Accurate</button>` : ''}
                    <button type="button" class="btn btn-amber btn-sm" data-fb-action="toggle-report">
                        <i class="fa-solid fa-thumbs-down" aria-hidden="true"></i> Report Issue / Teach AI
                    </button>
                </div>
            </div>
            <form class="stack-form" data-fb-form hidden style="margin-top:0.65rem;">
                <div class="qc-grid-2">
                    <div class="form-group">
                        <label>Feedback Type</label>
                        <select data-fb-type>
                            <option value="wrong_fact">Wrong Fact / Rule</option>
                            <option value="missing_context">Missing Context</option>
                            <option value="domain_rule">Domain / QA Rule</option>
                            <option value="outdated_doc">Outdated Document</option>
                            <option value="hallucination">Hallucination</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>Responsible Owner (optional)</label>
                        <input type="text" data-fb-owner placeholder="@qa_lead or @dev_owner">
                    </div>
                </div>
                <div class="form-group">
                    <label>Correction / Expected Knowledge</label>
                    <textarea rows="2" required data-fb-text placeholder="Describe what should be corrected so future AI runs apply it after review..."></textarea>
                </div>
                <div style="display:flex;justify-content:flex-end;gap:0.45rem;">
                    <button type="button" class="btn btn-secondary btn-sm" data-fb-action="cancel-report">Cancel</button>
                    <button type="submit" class="btn btn-primary btn-sm">Submit for Review</button>
                </div>
            </form>
        </div>
    `;

    const form = mountEl.querySelector('[data-fb-form]');
    mountEl.querySelector('[data-fb-action="toggle-report"]')?.addEventListener('click', () => {
        if (form) form.hidden = !form.hidden;
    });
    mountEl.querySelector('[data-fb-action="cancel-report"]')?.addEventListener('click', () => {
        if (form) form.hidden = true;
    });
    mountEl.querySelector('[data-fb-action="helpful"]')?.addEventListener('click', async () => {
        const firstRule = rules[0];
        if (!firstRule) return;
        const rid = firstRule.rule_id || firstRule.id;
        if (!rid) return;
        try {
            await PBWorkbench.apiJson(`/learning/rules/${encodeURIComponent(rid)}/rate`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: opts.projectId || state.projectId,
                    outcome: 'helpful',
                    source_surface: opts.sourceSurface || 'ai_oracle'
                })
            });
            PBWorkbench.showToast('Recorded positive rule confirmation.', 'success');
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to record rating.', 'error');
        }
    });
    form?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const text = mountEl.querySelector('[data-fb-text]')?.value?.trim() || '';
        if (!text) return;
        try {
            await PBWorkbench.apiJson('/learning/feedback', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: opts.projectId || state.projectId,
                    source_id: state.sourceId || '__default__',
                    branch: state.branch || 'main',
                    source_surface: opts.sourceSurface || 'ai_oracle',
                    feedback_type: mountEl.querySelector('[data-fb-type]')?.value || 'domain_rule',
                    doc_key: opts.docKey || undefined,
                    doc_version: opts.docVersion || undefined,
                    query_text: opts.queryText || '',
                    ai_original_answer: opts.aiOriginalAnswer || '',
                    user_correction_text: text,
                    responsible_owner: mountEl.querySelector('[data-fb-owner]')?.value?.trim() || undefined
                })
            });
            form.hidden = true;
            mountEl.querySelector('[data-fb-text]').value = '';
            PBWorkbench.showToast('Feedback submitted to M8 Review Queue.', 'success');
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to submit feedback.', 'error');
        }
    });
}

// =========================================================================
// Sub-tab 1: Legacy Testcase ETL Importer
// =========================================================================

function renderEtlSubTab() {
    const etl = state.etl;
    const res = etl.result;
    const intents = Array.isArray(res?.canonical_intents) ? res.canonical_intents : [];
    const errorRules = Array.isArray(res?.error_rules) ? res.error_rules : [];
    const flowNodes = Array.isArray(res?.flow_nodes) ? res.flow_nodes : [];
    const flowEdges = Array.isArray(res?.flow_edges) ? res.flow_edges : [];

    return `
        <div class="card stack-form">
            <div class="qc-header-row">
                <div>
                    <h3><i class="fa-solid fa-file-import" aria-hidden="true"></i> Legacy Testcase &amp; Spec ETL Importer</h3>
                    <p class="description-text">Drop or select CSV, XLSX, TestRail JSON/XML (XXE-safe defusedxml), OpenAPI, or Datasheet files to extract CanonicalTestIntents.</p>
                </div>
                ${res ? `<span class="qc-pill qc-pill-ok"><i class="fa-solid fa-plug" aria-hidden="true"></i> ${esc(res.plugin_id || 'etl')}</span>` : ''}
            </div>

            <div id="qcEtlDropzone" class="qc-dropzone" tabindex="0" role="button" aria-label="Drop testcase file here or click to browse">
                <i class="fa-solid fa-cloud-arrow-up" style="font-size:1.75rem;color:var(--brand);" aria-hidden="true"></i>
                <div style="font-weight:600;margin-top:0.4rem;">
                    ${etl.fileName ? `Selected: <span class="code-font">${esc(etl.fileName)}</span>` : 'Drag &amp; drop CSV, XLSX, TestRail JSON/XML, OpenAPI, or Markdown here'}
                </div>
                <div class="description-text" style="margin-top:0.2rem;">Or click to choose a local file (also supports workspace file path below for binary .xlsx)</div>
                <input type="file" id="qcEtlFileInput" accept=".csv,.xlsx,.json,.xml,.yaml,.yml,.md,.txt,.ui" hidden>
            </div>

            <div class="qc-grid-3">
                <div class="form-group">
                    <label for="qcEtlFormatHint">Format Hint</label>
                    <select id="qcEtlFormatHint">
                        <option value="auto"${etl.formatHint === 'auto' ? ' selected' : ''}>Auto-detect</option>
                        <option value="csv"${etl.formatHint === 'csv' ? ' selected' : ''}>CSV Testcases</option>
                        <option value="xlsx"${etl.formatHint === 'xlsx' ? ' selected' : ''}>Excel (.xlsx)</option>
                        <option value="testrail_json"${etl.formatHint === 'testrail_json' ? ' selected' : ''}>TestRail JSON</option>
                        <option value="testrail_xml"${etl.formatHint === 'testrail_xml' ? ' selected' : ''}>TestRail XML</option>
                        <option value="openapi"${etl.formatHint === 'openapi' ? ' selected' : ''}>OpenAPI / Swagger</option>
                        <option value="datasheet"${etl.formatHint === 'datasheet' ? ' selected' : ''}>Hardware Datasheet / UI</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="qcEtlVersionTag">Version Tag (optional)</label>
                    <input type="text" id="qcEtlVersionTag" class="code-font" value="${esc(etl.versionTag)}" placeholder="e.g. v3.1.0-rc1">
                </div>
                <div class="form-group">
                    <label for="qcEtlFilePath">Workspace File Path (for server-side .xlsx/binary)</label>
                    <input type="text" id="qcEtlFilePath" class="code-font" value="${esc(etl.filePath)}" placeholder="e.g. fixtures/legacy_cases.xlsx">
                </div>
            </div>

            <div class="form-group">
                <label for="qcEtlInlineContent">Inline Content Preview / Paste (CSV / JSON / XML / Spec)</label>
                <textarea id="qcEtlInlineContent" class="code-font" rows="4" placeholder="Paste CSV rows, TestRail JSON/XML, or OpenAPI spec...">${esc(etl.content)}</textarea>
            </div>

            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                <div style="display:flex;align-items:center;gap:1rem;flex-wrap:wrap;">
                    <label style="display:inline-flex;align-items:center;gap:0.4rem;font-size:0.82rem;">
                        <input type="checkbox" id="qcEtlExtractFlow" ${etl.extractFlow ? 'checked' : ''}> Extract State/Screen Flow
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:0.4rem;font-size:0.82rem;">
                        <input type="checkbox" id="qcEtlSyncStore" ${etl.syncToStore ? 'checked' : ''}> Sync Graph Delta to Store
                    </label>
                </div>
                <div style="display:flex;gap:0.5rem;flex-wrap:wrap;">
                    <button type="button" class="btn btn-secondary btn-sm" id="qcEtlSampleBtn">Load Sample CSV</button>
                    <button type="button" class="btn btn-secondary btn-sm" id="qcEtlDownloadXlsxBtn" ${etl.sampleDownloading ? 'disabled' : ''}>
                        <i class="fa-solid fa-file-excel" aria-hidden="true"></i> ${etl.sampleDownloading === 'xlsx' ? 'Downloading...' : 'Download Sample (.xlsx)'}
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" id="qcEtlDownloadCsvBtn" ${etl.sampleDownloading ? 'disabled' : ''}>
                        <i class="fa-solid fa-file-csv" aria-hidden="true"></i> ${etl.sampleDownloading === 'csv' ? 'Downloading...' : 'Download Sample (.csv)'}
                    </button>
                    <button type="button" class="btn btn-primary" id="qcEtlRunBtn" ${etl.loading ? 'disabled' : ''}>
                        <i class="fa-solid fa-play" aria-hidden="true"></i> ${etl.loading ? 'Ingesting...' : 'Run ETL Importer'}
                    </button>
                </div>
            </div>

            ${etl.error ? `<div class="qc-banner is-danger"><span>${esc(etl.error)}</span></div>` : ''}
        </div>

        ${res ? `
            <div class="qc-kpi-row">
                <div class="qc-kpi-box">
                    <div class="qc-kpi-label">Parser Plugin</div>
                    <div class="qc-kpi-val code-font" style="font-size:0.95rem;">${esc(res.plugin_id || 'auto')}</div>
                </div>
                <div class="qc-kpi-box">
                    <div class="qc-kpi-label">Canonical Test Intents</div>
                    <div class="qc-kpi-val">${intents.length}</div>
                </div>
                <div class="qc-kpi-box">
                    <div class="qc-kpi-label">Error Rules</div>
                    <div class="qc-kpi-val">${errorRules.length}</div>
                </div>
                <div class="qc-kpi-box">
                    <div class="qc-kpi-label">Flow Nodes / Edges</div>
                    <div class="qc-kpi-val">${flowNodes.length} / ${flowEdges.length}</div>
                </div>
                <div class="qc-kpi-box">
                    <div class="qc-kpi-label">Graph Store Sync</div>
                    <div class="qc-kpi-val">${res.sync_result ? 'Synced' : 'Preview Only'}</div>
                </div>
            </div>

            <div class="card">
                <div class="qc-header-row" style="margin-bottom:0.65rem;">
                    <h3>Parsed CanonicalTestIntent Table (${intents.length})</h3>
                    <span class="description-text" style="margin:0;">Source: <code class="code-font">${esc(res.source_name || etl.fileName || 'inline')}</code></span>
                </div>
                ${intents.length ? `
                    <div class="qc-table-wrap">
                        <table class="qc-table">
                            <thead>
                                <tr>
                                    <th>Intent ID</th>
                                    <th>Title &amp; Description</th>
                                    <th>Priority</th>
                                    <th>Preconditions</th>
                                    <th>Steps</th>
                                    <th>Expected Assertions</th>
                                    <th>Platforms / Tags</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${intents.map((it, idx) => {
                                    const pre = Array.isArray(it.preconditions) ? it.preconditions : [];
                                    const steps = Array.isArray(it.steps) ? it.steps : [];
                                    const asserts = Array.isArray(it.expected_oracle_assertions) ? it.expected_oracle_assertions : [];
                                    const platforms = Array.isArray(it.target_platforms) ? it.target_platforms : [];
                                    const tags = Array.isArray(it.tags) ? it.tags : [];
                                    return `
                                        <tr>
                                            <td class="code-font"><strong>${esc(it.intent_id || `TC-${idx + 1}`)}</strong></td>
                                            <td>
                                                <div style="font-weight:600;">${esc(it.title || 'Untitled Intent')}</div>
                                                ${it.description ? `<div class="description-text" style="margin:0.2rem 0 0;font-size:0.78rem;">${esc(it.description)}</div>` : ''}
                                            </td>
                                            <td><span class="qc-pill ${priorityClass(it.priority)}">${esc(it.priority || 'P1')}</span></td>
                                            <td>
                                                ${pre.length ? `<ul class="qc-step-list">${pre.map(p => `<li>${esc(typeof p === 'string' ? p : (p.description || p.type || 'Precondition'))}</li>`).join('')}</ul>` : '<span class="description-text">None</span>'}
                                            </td>
                                            <td>
                                                ${steps.length ? `<ol class="qc-step-list">${steps.map(s => `<li><span class="code-font">${esc(s.action || 'step')}</span>: ${esc(s.target_intent || s.description || '')}</li>`).join('')}</ol>` : '<span class="description-text">0 steps</span>'}
                                            </td>
                                            <td>
                                                <div style="display:flex;flex-direction:column;gap:0.25rem;">
                                                    ${asserts.length ? asserts.map(a => `<span class="qc-pill ${severityClass(a.severity)}"><span class="code-font">${esc(a.assertion_type || 'assert')}</span>: ${esc(String(a.expected_value ?? ''))}</span>`).join('') : '<span class="description-text">—</span>'}
                                                </div>
                                            </td>
                                            <td>
                                                <div style="display:flex;gap:0.25rem;flex-wrap:wrap;">
                                                    ${platforms.map(p => `<span class="qc-pill qc-pill-info">${esc(p)}</span>`).join('')}
                                                    ${tags.map(t => `<span class="qc-pill">${esc(t)}</span>`).join('')}
                                                </div>
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>
                ` : '<div class="dh-empty-state" style="padding:1.5rem;"><p class="description-text">No CanonicalTestIntents extracted from this input.</p></div>'}
            </div>

            ${errorRules.length ? `
                <div class="card">
                    <h3 style="margin-bottom:0.6rem;">Extracted Error Rules (${errorRules.length})</h3>
                    <div class="qc-table-wrap">
                        <table class="qc-table">
                            <thead><tr><th>Code</th><th>Protocol</th><th>Severity</th><th>Pattern</th><th>Remediation Hint</th></tr></thead>
                            <tbody>
                                ${errorRules.map(r => `
                                    <tr>
                                        <td class="code-font">${esc(r.code || r.rule_id || '')}</td>
                                        <td>${esc(r.protocol || 'uart')}</td>
                                        <td><span class="qc-pill ${severityClass(r.severity)}">${esc(r.severity || 'error')}</span></td>
                                        <td class="code-font">${esc(r.pattern || '')}</td>
                                        <td>${esc(r.remediation_hint || '—')}</td>
                                    </tr>
                                `).join('')}
                            </tbody>
                        </table>
                    </div>
                </div>
            ` : ''}
        ` : ''}
    `;
}

// =========================================================================
// Sub-tab 2: State & Screen Flow Visualizer (vis.Network + DOM-node tooltips)
// =========================================================================

function renderFlowSubTab() {
    const fl = state.flow;
    const stateCount = fl.nodes.filter(n => String(n.file_type || '').toLowerCase() === 'state').length;
    const screenCount = fl.nodes.filter(n => String(n.file_type || '').toLowerCase() === 'screen').length;

    return `
        <div class="card stack-form">
            <div class="qc-header-row">
                <div>
                    <h3><i class="fa-solid fa-diagram-project" aria-hidden="true"></i> State &amp; Screen Flow Visualizer</h3>
                    <p class="description-text">Interactive Vis.js graph of STATE_NODE, SCREEN_NODE, and TRANSITION_EDGE filtered by version tag with XSS-safe DOM tooltips.</p>
                </div>
                <div style="display:flex;gap:0.4rem;flex-wrap:wrap;">
                    <span class="qc-pill qc-pill-info">States: ${stateCount}</span>
                    <span class="qc-pill qc-pill-ok">Screens: ${screenCount}</span>
                    <span class="qc-pill">Transitions: ${fl.edges.length}</span>
                </div>
            </div>

            <div style="display:flex;align-items:flex-end;gap:0.65rem;flex-wrap:wrap;">
                <div class="form-group" style="min-width:190px;">
                    <label for="qcFlowVersionTag">Version Tag Filter</label>
                    <input type="text" id="qcFlowVersionTag" class="code-font" value="${esc(fl.versionTag)}" placeholder="All versions or e.g. v3.1.0">
                </div>
                <div class="form-group" style="min-width:160px;">
                    <label for="qcFlowBackend">Graph Backend</label>
                    <select id="qcFlowBackend">
                        <option value=""${fl.backend === '' ? ' selected' : ''}>Default Active</option>
                        <option value="sqlite"${fl.backend === 'sqlite' ? ' selected' : ''}>SQLite Overlay</option>
                        <option value="neo4j"${fl.backend === 'neo4j' ? ' selected' : ''}>Neo4j</option>
                    </select>
                </div>
                <button type="button" class="btn btn-primary" id="qcFlowLoadBtn" ${fl.loading ? 'disabled' : ''}>
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${fl.loading ? 'Loading...' : 'Load Flow Graph'}
                </button>
                <button type="button" class="btn btn-secondary" id="qcFlowFitBtn">Fit View</button>
                <button type="button" class="btn btn-secondary" id="qcFlowPhysicsBtn">
                    Physics: ${fl.physicsEnabled ? 'ON' : 'OFF'}
                </button>
            </div>

            ${fl.error ? `<div class="qc-banner is-danger"><span>${esc(fl.error)}</span></div>` : ''}

            <div class="qc-flow-split">
                <div id="qcFlowNetwork" class="qc-flow-canvas" aria-label="State and Screen Flow Graph"></div>
                <div class="card" style="padding:0.85rem;background:var(--bg-elevated);display:flex;flex-direction:column;gap:0.6rem;">
                    <h4 style="margin:0;"><i class="fa-solid fa-circle-info" aria-hidden="true"></i> Flow Inspector</h4>
                    ${fl.selectedNode ? `
                        <div style="display:flex;flex-direction:column;gap:0.4rem;font-size:0.82rem;">
                            <div><span class="qc-pill qc-pill-info">${esc(String(fl.selectedNode.file_type || 'node').toUpperCase())}</span></div>
                            <div><strong>Label:</strong> ${esc(fl.selectedNode.label || fl.selectedNode.id)}</div>
                            <div><strong>ID:</strong> <code class="code-font">${esc(fl.selectedNode.id)}</code></div>
                            <div><strong>Source File:</strong> <code class="code-font">${esc(fl.selectedNode.source_file || '—')}</code></div>
                            <div><strong>Version Tag:</strong> <code class="code-font">${esc(fl.selectedNode.metadata?.version_tag || '—')}</code></div>
                        </div>
                    ` : fl.selectedEdge ? `
                        <div style="display:flex;flex-direction:column;gap:0.4rem;font-size:0.82rem;">
                            <div><span class="qc-pill qc-pill-warn">TRANSITION</span></div>
                            <div><strong>From:</strong> <code class="code-font">${esc(fl.selectedEdge.source)}</code></div>
                            <div><strong>To:</strong> <code class="code-font">${esc(fl.selectedEdge.target)}</code></div>
                            <div><strong>Relation:</strong> <code class="code-font">${esc(fl.selectedEdge.relation || 'TRANSITIONS_TO')}</code></div>
                            <div><strong>Trigger / Guard:</strong> ${esc(fl.selectedEdge.metadata?.trigger || fl.selectedEdge.metadata?.guard || '—')}</div>
                        </div>
                    ` : '<p class="description-text" style="margin:0;">Click a state, screen, or transition edge in the graph to inspect metadata.</p>'}
                </div>
            </div>
        </div>
    `;
}

function mountVisFlowNetwork() {
    const container = hostContainer?.querySelector('#qcFlowNetwork');
    if (!container) return;

    if (flowNetwork) {
        try { flowNetwork.destroy(); } catch (_) { /* ignore */ }
        flowNetwork = null;
    }

    if (!state.flow.nodes.length) {
        container.innerHTML = `<div class="dh-empty-state" style="padding:3rem 1rem;"><i class="fa-solid fa-diagram-project dh-empty-icon" aria-hidden="true"></i><p class="description-text">No STATE_NODE or SCREEN_NODE entries found for project "${esc(state.projectId)}"${state.flow.versionTag ? ` (version_tag=${esc(state.flow.versionTag)})` : ''}.</p></div>`;
        return;
    }

    if (typeof vis === 'undefined' || typeof vis.Network !== 'function') {
        container.innerHTML = `<div class="qc-banner is-warn" style="margin:1rem;"><span>Vis.js library not loaded; showing ${state.flow.nodes.length} nodes and ${state.flow.edges.length} edges in inspector.</span></div>`;
        return;
    }

    const visNodes = state.flow.nodes.map((n) => {
        const ftype = String(n.file_type || 'state').toLowerCase();
        const isScreen = ftype === 'screen';
        const meta = n.metadata && typeof n.metadata === 'object' ? n.metadata : {};
        return {
            id: n.id,
            label: String(n.label || n.id),
            shape: isScreen ? 'box' : 'ellipse',
            color: isScreen
                ? { background: '#0284c7', border: '#0369a1', highlight: { background: '#38bdf8', border: '#0284c7' } }
                : { background: '#0f766e', border: '#115e59', highlight: { background: '#2dd4bf', border: '#0f766e' } },
            font: { color: '#ffffff', size: 13, face: 'Inter, sans-serif' },
            title: buildFlowTooltip(`${ftype.toUpperCase()}: ${n.label || n.id}`, [
                ['ID', n.id],
                ['Source', n.source_file],
                ['Version Tag', meta.version_tag],
                ['Entry Action', meta.entry_action]
            ])
        };
    });

    const visEdges = state.flow.edges.map((e, idx) => {
        const meta = e.metadata && typeof e.metadata === 'object' ? e.metadata : {};
        const edgeLabel = meta.trigger || e.relation || 'TRANSITIONS_TO';
        return {
            id: e.id || `edge_${idx}`,
            from: e.source,
            to: e.target,
            label: String(edgeLabel),
            arrows: 'to',
            smooth: { type: 'curvedCW', roundness: 0.14 },
            font: { size: 10, align: 'middle' },
            title: buildFlowTooltip(`Transition: ${e.source} -> ${e.target}`, [
                ['Relation', e.relation || 'TRANSITIONS_TO'],
                ['Trigger', meta.trigger],
                ['Guard', meta.guard],
                ['Version Tag', meta.version_tag]
            ])
        };
    });

    flowNetwork = new vis.Network(
        container,
        { nodes: new vis.DataSet(visNodes), edges: new vis.DataSet(visEdges) },
        {
            physics: {
                enabled: state.flow.physicsEnabled,
                stabilization: { enabled: true, iterations: 120 }
            },
            interaction: { hover: true, tooltipDelay: 120 }
        }
    );

    flowNetwork.on('click', (params) => {
        if (params.nodes && params.nodes.length > 0) {
            const nid = params.nodes[0];
            state.flow.selectedNode = state.flow.nodes.find(n => n.id === nid) || null;
            state.flow.selectedEdge = null;
            renderTab();
        } else if (params.edges && params.edges.length > 0) {
            const eid = params.edges[0];
            const idx = String(eid).startsWith('edge_') ? Number(String(eid).slice(5)) : -1;
            state.flow.selectedEdge = state.flow.edges.find(e => e.id === eid) || state.flow.edges[idx] || null;
            state.flow.selectedNode = null;
            renderTab();
        }
    });
}

// =========================================================================
// Sub-tab 3: AI Test Oracle Judge
// =========================================================================

function renderOracleSubTab() {
    const o = state.oracle;
    const docsList = state.diff.docs || [];
    const res = o.result;
    const verdict = String(res?.verdict || '').toUpperCase();
    const verdictCls = verdict === 'PASS' ? 'is-ok' : verdict === 'FAIL' ? 'is-danger' : 'is-warn';
    const badgeCls = verdict === 'PASS' ? 'qc-pill-ok' : verdict === 'FAIL' ? 'qc-pill-danger' : 'qc-pill-warn';
    const violations = Array.isArray(res?.violated_rules) ? res.violated_rules : [];
    const matched = Array.isArray(res?.matched_criteria) ? res.matched_criteria : [];
    const unmet = Array.isArray(res?.unmet_criteria) ? res.unmet_criteria : [];
    const transitions = Array.isArray(res?.expected_transitions) ? res.expected_transitions : [];
    const hints = Array.isArray(res?.remediation_hints) ? res.remediation_hints : [];
    const learnedRules = Array.isArray(res?.applied_learned_rules) ? res.applied_learned_rules : [];

    return `
        <div class="card stack-form">
            <div class="qc-header-row">
                <div>
                    <h3><i class="fa-solid fa-gavel" aria-hidden="true"></i> Deterministic AI Test Oracle Judge</h3>
                    <p class="description-text">Evaluates HTTP responses, application logs, and SRS criteria against deterministic rules. M8 learned hints remain strictly post-verdict advisory.</p>
                </div>
                <button type="button" class="btn btn-secondary btn-sm" id="qcOracleSampleBtn">Load Sample Telemetry</button>
            </div>

            <div class="qc-grid-3">
                <div class="form-group">
                    <label for="qcOracleDocKey">SRS Document Key (optional)</label>
                    <input type="text" id="qcOracleDocKey" list="qcOracleDocsDatalist" class="code-font" value="${esc(o.docKey)}" placeholder="Select or type doc_key...">
                    <datalist id="qcOracleDocsDatalist">
                        ${docsList.map(doc => `<option value="${esc(doc.doc_key)}">${esc(doc.title || doc.doc_key)} (${esc(doc.version || '')})</option>`).join('')}
                    </datalist>
                </div>
                <div class="form-group">
                    <label for="qcOracleDocVersion">Doc Version / Tag</label>
                    <div style="display:flex;gap:0.4rem;">
                        <input type="text" id="qcOracleDocVersion" class="code-font" value="${esc(o.docVersion)}" placeholder="e.g. v1.0.0">
                        <button type="button" class="btn btn-secondary btn-sm" id="qcOracleLoadSrsBtn">Pull SRS</button>
                    </div>
                </div>
                <div class="form-group">
                    <label for="qcOracleIntentId">Test Intent ID</label>
                    <input type="text" id="qcOracleIntentId" class="code-font" value="${esc(o.testIntentId)}" placeholder="e.g. TC-AUTH-001">
                </div>
            </div>

            <div class="qc-grid-2">
                <div class="form-group">
                    <label for="qcOracleSrsCriteria">SRS Acceptance Criteria (one per line)</label>
                    <textarea id="qcOracleSrsCriteria" rows="4" placeholder="Enter SRS criteria or click Pull SRS above...">${esc(o.srsCriteriaText)}</textarea>
                </div>
                <div class="form-group">
                    <label for="qcOracleLogs">Telemetry / App Log Window</label>
                    <textarea id="qcOracleLogs" class="code-font" rows="4" placeholder="Paste HTTP status logs, stacktraces, or assertion logs...">${esc(o.logsText)}</textarea>
                </div>
            </div>

            <details class="pb-advanced-disclosure" style="border:1px solid var(--border-subtle);border-radius:var(--radius-sm);padding:0.45rem 0.75rem;background:var(--bg-canvas);">
                <summary style="cursor:pointer;font-size:0.82rem;font-weight:600;color:var(--text-muted);">
                    Advanced State &amp; Hardware / Embedded Telemetry (CFSR, Power mA, Screen State)
                </summary>
                <div class="stack-form" style="margin-top:0.65rem;">
                    <div class="qc-grid-3">
                        <div class="form-group">
                            <label for="qcOracleVersionTag">Flow Version Tag</label>
                            <input type="text" id="qcOracleVersionTag" class="code-font" value="${esc(o.versionTag)}" placeholder="e.g. v1.0.0">
                        </div>
                        <div class="form-group">
                            <label for="qcOracleScreenId">Screen / State ID</label>
                            <input type="text" id="qcOracleScreenId" class="code-font" value="${esc(o.screenId)}" placeholder="e.g. STATE_READY">
                        </div>
                        <div class="form-group">
                            <label for="qcOracleObservedState">Observed State</label>
                            <input type="text" id="qcOracleObservedState" class="code-font" value="${esc(o.observedState)}" placeholder="e.g. STATE_READY">
                        </div>
                    </div>
                    <div class="qc-grid-3">
                        <div class="form-group">
                            <label for="qcOracleCfsr">ARM HardFault CFSR (hex, optional)</label>
                            <input type="text" id="qcOracleCfsr" class="code-font" value="${esc(o.hardfaultCfsr)}" placeholder="0x00000000">
                        </div>
                        <div class="form-group">
                            <label for="qcOraclePowerPeak">Power Peak (mA)</label>
                            <input type="number" step="0.1" id="qcOraclePowerPeak" value="${esc(o.powerMaPeak)}" placeholder="e.g. 142.5">
                        </div>
                        <div class="form-group">
                            <label for="qcOraclePowerBudget">Power Budget (mA)</label>
                            <input type="number" step="0.1" id="qcOraclePowerBudget" value="${esc(o.powerBudgetMa)}" placeholder="e.g. 200">
                        </div>
                    </div>
                </div>
            </details>

            <div class="qc-grid-2">
                <div class="form-group">
                    <label for="qcOracleHttp">HTTP Responses (one per line: e.g. <code>200 /api/pay</code> or <code>503 /api/pay</code>)</label>
                    <textarea id="qcOracleHttp" class="code-font" rows="2">${esc(o.httpResponsesText)}</textarea>
                </div>
                <div class="form-group" style="display:flex;flex-direction:column;justify-content:flex-end;gap:0.5rem;">
                    <label style="display:inline-flex;align-items:center;gap:0.45rem;font-size:0.84rem;">
                        <input type="checkbox" id="qcOracleCrash" ${o.crashDetected ? 'checked' : ''}> Telemetry reported <code>crash_detected=true</code>
                    </label>
                    <div>
                        <button type="button" class="btn btn-primary" id="qcOracleRunBtn" ${o.loading ? 'disabled' : ''}>
                            <i class="fa-solid fa-scale-balanced" aria-hidden="true"></i> ${o.loading ? 'Evaluating...' : 'Evaluate Oracle Verdict'}
                        </button>
                    </div>
                </div>
            </div>

            ${o.error ? `<div class="qc-banner is-danger"><span>${esc(o.error)}</span></div>` : ''}
        </div>

        ${res ? `
            <div class="qc-verdict-box ${verdictCls}">
                <div style="display:flex;align-items:center;gap:0.75rem;flex-wrap:wrap;">
                    <span class="qc-verdict-badge ${badgeCls}">${esc(verdict || 'INCONCLUSIVE')}</span>
                    <div>
                        <div style="font-weight:700;">Deterministic Oracle Evaluation</div>
                        <div style="font-size:0.84rem;">${esc(res.explanation || '')}</div>
                    </div>
                </div>
                <div class="qc-pill">Confidence: ${Math.round(Number(res.confidence || 0) * 100)}%</div>
            </div>

            <div class="qc-grid-2">
                <div class="card">
                    <h4 style="margin-bottom:0.55rem;"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> Violated Rules &amp; Unmet Criteria (${violations.length + unmet.length})</h4>
                    ${(violations.length || unmet.length) ? `
                        <div class="qc-table-wrap">
                            <table class="qc-table">
                                <thead><tr><th>Code / Criterion</th><th>Protocol</th><th>Severity</th><th>Detail</th></tr></thead>
                                <tbody>
                                    ${violations.map(v => `
                                        <tr>
                                            <td class="code-font">${esc(v.code || v.rule_id || 'RULE')}</td>
                                            <td>${esc(v.protocol || 'rule')}</td>
                                            <td><span class="qc-pill ${severityClass(v.severity)}">${esc(v.severity || 'error')}</span></td>
                                            <td>${esc(v.detail || '')}</td>
                                        </tr>
                                    `).join('')}
                                    ${unmet.map(u => `
                                        <tr>
                                            <td class="code-font">${esc(u.criterion_id || 'SRS')}</td>
                                            <td>srs</td>
                                            <td><span class="qc-pill qc-pill-warn">unmet</span></td>
                                            <td>${esc(u.description || '')}</td>
                                        </tr>
                                    `).join('')}
                                </tbody>
                            </table>
                        </div>
                    ` : '<p class="description-text" style="margin:0;">0 rule violations or unmet criteria detected.</p>'}
                </div>

                <div class="card">
                    <h4 style="margin-bottom:0.55rem;"><i class="fa-solid fa-check-double" aria-hidden="true"></i> Matched Criteria &amp; Transitions (${matched.length + transitions.length})</h4>
                    ${(matched.length || transitions.length) ? `
                        <div class="qc-table-wrap">
                            <table class="qc-table">
                                <thead><tr><th>ID / Transition</th><th>Status</th><th>Detail</th></tr></thead>
                                <tbody>
                                    ${matched.map(m => `
                                        <tr>
                                            <td class="code-font">${esc(m.criterion_id || 'CRIT')}</td>
                                            <td><span class="qc-pill qc-pill-ok">matched</span></td>
                                            <td>${esc(m.description || '')}</td>
                                        </tr>
                                    `).join('')}
                                    ${transitions.map(t => `
                                        <tr>
                                            <td class="code-font">${esc(`${t.from || '?'} -> ${t.to || '?'}`)}</td>
                                            <td><span class="qc-pill ${t.status === 'matched' ? 'qc-pill-ok' : t.status === 'failed' ? 'qc-pill-danger' : 'qc-pill-warn'}">${esc(t.status || 'unverified')}</span></td>
                                            <td>${esc(t.trigger || t.detail || '')}</td>
                                        </tr>
                                    `).join('')}
                                </tbody>
                            </table>
                        </div>
                    ` : '<p class="description-text" style="margin:0;">No criteria or state transitions matched.</p>'}
                </div>
            </div>

            <div class="card">
                <div class="qc-header-row" style="margin-bottom:0.5rem;">
                    <h4><i class="fa-solid fa-lightbulb" aria-hidden="true"></i> Post-Verdict M8 Remediation Hints (${hints.length})</h4>
                    <span class="qc-pill qc-pill-info">Advisory Only — Deterministic Rules Take Precedence</span>
                </div>
                ${hints.length ? `<ul class="qc-step-list">${hints.map(h => `<li>${esc(h)}</li>`).join('')}</ul>` : '<p class="description-text" style="margin:0;">No additional remediation hints for this verdict.</p>'}
                ${learnedRules.length ? `
                    <div style="margin-top:0.65rem;display:flex;gap:0.4rem;flex-wrap:wrap;">
                        ${learnedRules.map(lr => `<span class="qc-pill qc-pill-info">${esc(lr.rule_code || lr.rule_id || 'LR')} · Owner: @${esc(lr.responsible_owner || lr.contributed_by || 'team')}</span>`).join('')}
                    </div>
                ` : ''}
            </div>

            <div id="qcOracleFeedbackMount"></div>
        ` : ''}
    `;
}

// =========================================================================
// Sub-tab 4: Diff-to-Testcase Generator
// =========================================================================

function classifyDraftCategory(tc) {
    const tags = (Array.isArray(tc.tags) ? tc.tags : []).map(t => String(t).toLowerCase());
    const title = String(tc.title || '').toLowerCase();
    if (tags.includes('negative') || tags.includes('boundary') || title.includes('negative') || title.includes('boundary')) {
        return { label: 'Boundary / Negative', cls: 'qc-pill-warn' };
    }
    return { label: 'Happy Path', cls: 'qc-pill-ok' };
}

function renderDiffToTestsSubTab() {
    const d = state.diff;
    const res = d.result;
    const drafts = Array.isArray(res?.testcases) ? res.testcases : [];
    const providerUsed = res?.provider_used || '';
    const fallbackReason = res?.fallback_reason || '';
    const vers = Array.isArray(d.docVersions) ? d.docVersions : [];
    const singleVersionOnly = Boolean(d.docKey && vers.length === 1 && !d.diffText.trim());

    return `
        <div class="card stack-form">
            <div class="qc-header-row">
                <div>
                    <h3><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Spec-Diff-to-Testcase Generator</h3>
                    <p class="description-text">Generate Happy Path, Boundary, and Negative CanonicalTestIntents from versioned document diffs or pasted spec snippets.</p>
                </div>
            </div>

            <div class="qc-grid-3">
                <div class="form-group">
                    <label for="qcDiffDocKey">Document Key</label>
                    <input type="text" id="qcDiffDocKey" list="qcDiffDocsDatalist" class="code-font" value="${esc(d.docKey)}" placeholder="Select or type doc_key...">
                    <datalist id="qcDiffDocsDatalist">
                        ${d.docs.map(doc => `<option value="${esc(doc.doc_key)}">${esc(doc.title || doc.doc_key)} (${esc(doc.version || '')})</option>`).join('')}
                    </datalist>
                </div>
                <div class="form-group">
                    <label for="qcDiffFromVer">From Version</label>
                    <input type="text" id="qcDiffFromVer" list="qcDiffVersionsDatalist" class="code-font" value="${esc(d.fromVersion)}" placeholder="Select or type version">
                </div>
                <div class="form-group">
                    <label for="qcDiffToVer">To Version</label>
                    <input type="text" id="qcDiffToVer" list="qcDiffVersionsDatalist" class="code-font" value="${esc(d.toVersion)}" placeholder="Select or type version">
                    <datalist id="qcDiffVersionsDatalist">
                        ${vers.map(v => `<option value="${esc(v.version)}">${esc(v.version)} (${esc(v.status || '')})</option>`).join('')}
                    </datalist>
                </div>
            </div>

            ${singleVersionOnly ? `
                <div class="qc-banner is-info">
                    <span>Document <code class="code-font">${esc(d.docKey)}</code> currently has only 1 stored version (<code class="code-font">${esc(vers[0]?.version || '')}</code>). Upload a second version in Document Hub to compare stored versions, or paste spec/diff text below to suggest testcases immediately.</span>
                </div>
            ` : ''}

            <div class="qc-grid-3">
                <div class="form-group">
                    <label for="qcDiffSourceId">Source ID (optional)</label>
                    <input type="text" id="qcDiffSourceId" class="code-font" value="${esc(d.sourceId)}" placeholder="Leave blank for project default">
                </div>
                <div class="form-group">
                    <label for="qcDiffMaxCases">Max Testcases</label>
                    <input type="number" id="qcDiffMaxCases" min="1" max="50" value="${esc(String(d.maxCases))}">
                </div>
                <div class="form-group">
                    <label for="qcDiffTemplateSel">QC Template (optional)</label>
                    <select id="qcDiffTemplateSel">
                        <option value="">— Default Schema —</option>
                        ${(d.qcTemplates || []).map(tpl => `<option value="${esc(tpl.id)}"${d.templateId === tpl.id ? ' selected' : ''}>${esc(tpl.title || tpl.template_key)} [${esc(String(tpl.format_type || 'md').toUpperCase())}]${tpl.is_default ? ' (Default)' : ''}</option>`).join('')}
                    </select>
                </div>
            </div>

            <div style="display:flex;align-items:center;gap:1rem;flex-wrap:wrap;">
                <label style="display:inline-flex;align-items:center;gap:0.45rem;font-size:0.84rem;">
                    <input type="checkbox" id="qcDiffUseLlm" ${d.useLlm ? 'checked' : ''}> Prefer LLM (falls back cleanly when offline)
                </label>
            </div>

            <div class="form-group">
                <label for="qcDiffRawText">Optional Raw Spec / Diff Text (leave empty to diff stored <code>doc_key</code> versions)</label>
                <textarea id="qcDiffRawText" rows="3" placeholder="## Checkout Limit&#10;Given an authenticated user&#10;When amount > 10000&#10;Then return HTTP 400 ERR_LIMIT_EXCEEDED">${esc(d.diffText)}</textarea>
            </div>

            <div style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;flex-wrap:wrap;">
                <span class="description-text" style="margin:0;">Supports EN (Given/When/Then), VI (Cho/Khi/Thì), and JA (前提/もし/ならば) specs.</span>
                <button type="button" class="btn btn-primary" id="qcDiffGenerateBtn" ${d.loading ? 'disabled' : ''}>
                    <i class="fa-solid fa-flask" aria-hidden="true"></i> ${d.loading ? 'Generating...' : 'Suggest Testcases from Diff'}
                </button>
            </div>

            ${d.error ? `<div class="qc-banner is-danger"><span>${esc(d.error)}</span></div>` : ''}
        </div>

        ${res ? `
            <div class="qc-banner ${providerUsed === 'heuristic_local' ? 'is-warn' : 'is-info'}">
                <div style="display:flex;align-items:center;gap:0.6rem;flex-wrap:wrap;">
                    <span class="qc-pill ${providerUsed === 'heuristic_local' ? 'qc-pill-warn' : 'qc-pill-info'}">
                        <i class="fa-solid fa-microchip" aria-hidden="true"></i> provider_used: ${esc(providerUsed || 'unknown')}
                    </span>
                    ${fallbackReason ? `<span class="qc-pill">fallback_reason: <code class="code-font">${esc(fallbackReason)}</code></span>` : ''}
                    ${res.template_applied ? `<span class="qc-pill qc-pill-ok"><i class="fa-solid fa-file-contract" aria-hidden="true"></i> Template: ${esc(res.template_applied.title || res.template_applied.template_key || '')}</span>` : ''}
                    <span><strong>${drafts.length}</strong> draft testcase(s) generated</span>
                </div>
                ${drafts.length ? `
                    <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                        <button type="button" class="btn btn-secondary btn-sm" id="qcDiffSaveSetBtn">
                            <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> Save as Member Set
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="qcDiffExportXlsxBtn" ${d.exportLoading ? 'disabled' : ''}>
                            <i class="fa-solid fa-file-excel" aria-hidden="true"></i> ${d.exportLoading ? 'Exporting...' : 'Export via Template (.xlsx)'}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="qcDiffAddAllBtn">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> Add All (${drafts.length}) to UAT Cycle
                        </button>
                    </div>
                ` : ''}
            </div>

            <div style="display:flex;flex-direction:column;gap:0.75rem;">
                ${drafts.length ? drafts.map((tc, idx) => {
                    const cat = classifyDraftCategory(tc);
                    const steps = Array.isArray(tc.steps) ? tc.steps : [];
                    const asserts = Array.isArray(tc.expected_oracle_assertions) ? tc.expected_oracle_assertions : [];
                    const reqs = Array.isArray(tc.linked_requirements) ? tc.linked_requirements : [];
                    return `
                        <div class="qc-draft-card">
                            <div class="qc-draft-head">
                                <div>
                                    <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;margin-bottom:0.25rem;">
                                        <span class="code-font" style="font-weight:700;">${esc(tc.intent_id || `TC-DIFF-${idx + 1}`)}</span>
                                        <span class="qc-pill ${cat.cls}">${esc(cat.label)}</span>
                                        <span class="qc-pill ${priorityClass(tc.priority)}">${esc(tc.priority || 'P1')}</span>
                                        ${reqs.map(r => `<span class="qc-pill qc-pill-info">${esc(r)}</span>`).join('')}
                                    </div>
                                    <div style="font-weight:600;font-size:0.95rem;">${esc(tc.title || '')}</div>
                                    ${tc.description ? `<div class="description-text" style="margin:0.2rem 0 0;font-size:0.8rem;">${esc(tc.description)}</div>` : ''}
                                </div>
                                <button type="button" class="btn btn-primary btn-sm" data-qc-add-uat="${idx}">
                                    <i class="fa-solid fa-clipboard-check" aria-hidden="true"></i> Add to UAT Cycle
                                </button>
                            </div>
                            <div class="qc-grid-2">
                                <div>
                                    <div class="qc-kpi-label" style="margin-bottom:0.25rem;">Steps</div>
                                    <ol class="qc-step-list">
                                        ${steps.map(s => typeof s === 'string'
                                            ? `<li>${esc(s)}</li>`
                                            : `<li><span class="code-font">${esc(s.action || 'step')}</span>: ${esc(s.target_intent || '')}</li>`).join('')}
                                    </ol>
                                </div>
                                <div>
                                    <div class="qc-kpi-label" style="margin-bottom:0.25rem;">Oracle Assertions</div>
                                    <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                                        ${asserts.length
                                            ? asserts.map(a => `<span class="qc-pill ${severityClass(a.severity)}"><span class="code-font">${esc(a.assertion_type)}</span>: ${esc(String(a.expected_value ?? ''))}</span>`).join('')
                                            : `<span class="description-text" style="margin:0;font-size:0.8rem;">${esc(tc.expected_result || '—')}</span>`}
                                    </div>
                                </div>
                            </div>
                        </div>
                    `;
                }).join('') : '<div class="card"><p class="description-text" style="margin:0;">No changed or added units produced testcase drafts.</p></div>'}
            </div>

            <div id="qcDiffFeedbackMount"></div>
        ` : ''}
    `;
}

// =========================================================================
// Sub-tab 5: Test DAG & UDCP Script Cache Inspector (AC-QC-01)
// =========================================================================

function renderDagCacheSubTab() {
    const dag = state.dag;
    const dagRes = dag.dagResult;
    const dagNodes = Array.isArray(dagRes?.test_dag) ? dagRes.test_dag : (Array.isArray(dagRes?.nodes) ? dagRes.nodes : []);
    const cacheRes = dag.cacheResult;
    const entry = cacheRes?.entry || null;

    return `
        <div class="qc-grid-2">
            <div class="card stack-form">
                <h3><i class="fa-solid fa-sitemap" aria-hidden="true"></i> Impact Test DAG Planner</h3>
                <div class="form-group">
                    <label for="qcDagFiles">Changed File Paths (one per line)</label>
                    <textarea id="qcDagFiles" class="code-font" rows="3" placeholder="e.g. Controllers/BillingController.cs&#10;Services/DischargeSummaryBLService.cs">${esc(dag.changedFilesText)}</textarea>
                </div>
                <div style="display:flex;gap:0.65rem;align-items:flex-end;flex-wrap:wrap;">
                    <div class="form-group" style="flex:1;">
                        <label for="qcDagVersionTag">Version Tag</label>
                        <input type="text" id="qcDagVersionTag" class="code-font" value="${esc(dag.versionTag)}" placeholder="v1.0.0">
                    </div>
                    <button type="button" class="btn btn-primary" id="qcDagRunBtn" ${dag.dagLoading ? 'disabled' : ''}>
                        ${dag.dagLoading ? 'Planning...' : 'Compute Test DAG'}
                    </button>
                </div>
                ${dag.dagError ? `<div class="qc-banner is-danger"><span>${esc(dag.dagError)}</span></div>` : ''}
                ${dagRes ? `
                    <div class="qc-table-wrap">
                        <table class="qc-table">
                            <thead><tr><th>Intent / Node</th><th>Priority</th><th>Preconditions / Deps</th></tr></thead>
                            <tbody>
                                ${dagNodes.length ? dagNodes.map(n => `
                                    <tr>
                                        <td class="code-font">${esc(n.intent_id || n.id || n.title || 'node')}</td>
                                        <td><span class="qc-pill ${priorityClass(n.priority)}">${esc(n.priority || 'P1')}</span></td>
                                        <td>${esc(Array.isArray(n.depends_on) ? n.depends_on.join(', ') : (n.precondition_group || 'root'))}</td>
                                    </tr>
                                `).join('') : `<tr><td colspan="3">Blast radius computed (${esc(String((dagRes.impacted_files || []).length))} impacted files).</td></tr>`}
                            </tbody>
                        </table>
                    </div>
                ` : ''}
            </div>

            <div class="card stack-form">
                <h3><i class="fa-solid fa-bolt-lightning" aria-hidden="true"></i> UDCP Script Cache Inspector</h3>
                <div class="form-group">
                    <label for="qcCacheIntentId">Test Intent ID</label>
                    <input type="text" id="qcCacheIntentId" class="code-font" value="${esc(dag.cacheIntentId)}" placeholder="e.g. TC-AUTH-001">
                </div>
                <div class="qc-grid-2">
                    <div class="form-group">
                        <label for="qcCachePlatform">Platform</label>
                        <select id="qcCachePlatform">
                            <option value="web"${dag.cachePlatform === 'web' ? ' selected' : ''}>Web</option>
                            <option value="api"${dag.cachePlatform === 'api' ? ' selected' : ''}>REST / MCP API</option>
                            <option value="mobile"${dag.cachePlatform === 'mobile' ? ' selected' : ''}>Mobile</option>
                            <option value="desktop"${dag.cachePlatform === 'desktop' ? ' selected' : ''}>Desktop</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label for="qcCacheBuildVer">Build Version</label>
                        <input type="text" id="qcCacheBuildVer" class="code-font" value="${esc(dag.cacheBuildVersion)}">
                    </div>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                    <label style="display:inline-flex;align-items:center;gap:0.4rem;font-size:0.82rem;">
                        <input type="checkbox" id="qcCacheIncludeInv" ${dag.cacheIncludeInvalidated ? 'checked' : ''}> Include Invalidated
                    </label>
                    <button type="button" class="btn btn-primary" id="qcCacheLookupBtn" ${dag.cacheLoading ? 'disabled' : ''}>
                        ${dag.cacheLoading ? 'Looking up...' : 'Lookup Script Cache'}
                    </button>
                </div>
                ${dag.cacheError ? `<div class="qc-banner is-danger"><span>${esc(dag.cacheError)}</span></div>` : ''}
                ${cacheRes ? `
                    <div class="qc-banner ${cacheRes.cache_hit ? 'is-ok' : 'is-warn'}">
                        <span><strong>${cacheRes.cache_hit ? 'CACHE HIT' : 'CACHE MISS'}</strong> · Plugin: <code class="code-font">${esc(cacheRes.plugin_id || '')}</code></span>
                    </div>
                    ${entry ? `
                        <div class="qc-table-wrap">
                            <table class="qc-table">
                                <tbody>
                                    <tr><th>Cache ID</th><td class="code-font">${esc(entry.cache_id || '')}</td></tr>
                                    <tr><th>Hits / Fallbacks</th><td>${esc(String(entry.hit_count ?? 0))} hits / ${esc(String(entry.fallback_count ?? 0))} fallbacks</td></tr>
                                    <tr><th>Commands</th><td>${esc(String((entry.udcp_commands || []).length))} UDCP steps</td></tr>
                                    <tr><th>Invalidated</th><td>${entry.invalidated ? 'Yes' : 'No'}</td></tr>
                                </tbody>
                            </table>
                        </div>
                    ` : ''}
                ` : ''}
            </div>
        </div>
    `;
}

// =========================================================================
// Actions & Modals
// =========================================================================

async function runEtlIngest() {
    const e = state.etl;
    if (!e.content.trim() && !e.filePath.trim()) {
        e.error = 'Provide either a file/inline content or a workspace file path.';
        renderTab();
        return;
    }
    e.loading = true;
    e.error = '';
    renderTab();
    try {
        const payload = {
            project_id: state.projectId,
            branch: state.branch || 'main',
            version_tag: e.versionTag.trim() || undefined,
            file_path: e.filePath.trim() || undefined,
            content: e.filePath.trim() ? undefined : e.content,
            source_name: e.fileName || undefined,
            format_hint: e.formatHint === 'auto' ? undefined : e.formatHint,
            extract_flow: Boolean(e.extractFlow),
            sync_to_store: Boolean(e.syncToStore)
        };
        e.result = await PBWorkbench.apiJson('/v3/etl/ingest', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        PBWorkbench.showToast(`ETL ingested ${(e.result?.canonical_intents || []).length} test intent(s).`, 'success');
    } catch (err) {
        e.error = err?.message || 'ETL ingestion failed.';
        PBWorkbench.showToast(e.error, 'error');
    } finally {
        e.loading = false;
        renderTab();
    }
}

async function handleEtlFileSelected(file) {
    if (!file) return;
    state.etl.fileName = file.name;
    const ext = file.name.split('.').pop()?.toLowerCase() || '';
    if (ext === 'csv') state.etl.formatHint = 'csv';
    else if (ext === 'json') state.etl.formatHint = 'testrail_json';
    else if (ext === 'xml') state.etl.formatHint = 'testrail_xml';
    else if (ext === 'xlsx') state.etl.formatHint = 'xlsx';
    else if (ext === 'yaml' || ext === 'yml') state.etl.formatHint = 'openapi';

    if (ext === 'xlsx') {
        const buf = await file.arrayBuffer();
        const bytes = new Uint8Array(buf);
        let bin = '';
        for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
        state.etl.content = `base64:${btoa(bin)}`;
        PBWorkbench.showToast('Loaded .xlsx file; click Run ETL Importer or set workspace path if stored on server.', 'info');
    } else {
        state.etl.content = await file.text();
    }
    renderTab();
}

async function loadFlowGraph() {
    const fl = state.flow;
    if (fl.loading) return;
    fl.loading = true;
    fl.error = '';
    renderTab();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId,
            branch: state.branch || 'main'
        });
        if (fl.versionTag.trim()) params.set('version_tag', fl.versionTag.trim());
        if (fl.backend) params.set('backend', fl.backend);
        const data = await PBWorkbench.apiJson(`/v3/flow-graph?${params.toString()}`);
        fl.nodes = Array.isArray(data?.nodes) ? data.nodes : [];
        fl.edges = Array.isArray(data?.edges) ? data.edges : [];
        fl.selectedNode = null;
        fl.selectedEdge = null;
    } catch (err) {
        fl.error = err?.message || 'Failed to load flow graph.';
        fl.nodes = [];
        fl.edges = [];
    } finally {
        fl.loading = false;
        renderTab();
    }
}

async function pullOracleSrsCriteria() {
    const o = state.oracle;
    if (!o.docKey.trim()) {
        PBWorkbench.showToast('Enter a Document Key first.', 'warning');
        return;
    }
    const ver = o.docVersion.trim() || 'v1';
    try {
        const params = new URLSearchParams({
            project_id: state.projectId,
            branch: state.branch || 'main',
            format: 'units',
            unit_limit: '25'
        });
        if (state.sourceId) params.set('source_id', state.sourceId);
        const data = await PBWorkbench.apiJson(
            `/sources/documents/${encodeURIComponent(o.docKey.trim())}/versions/${encodeURIComponent(ver)}/content?${params.toString()}`
        );
        const lines = (data?.units || [])
            .map(u => String(u.unit_title || u.markdown_text || '').trim())
            .filter(Boolean);
        o.srsCriteriaText = lines.join('\n');
        PBWorkbench.showToast(`Loaded ${lines.length} unit criteria from ${o.docKey}@${ver}.`, 'success');
        renderTab();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to pull SRS criteria.', 'error');
    }
}

async function runOracleEvaluation() {
    const o = state.oracle;
    o.loading = true;
    o.error = '';
    renderTab();
    try {
        const httpResponses = o.httpResponsesText
            .split('\n')
            .map(l => l.trim())
            .filter(Boolean)
            .map((line) => {
                const m = line.match(/^(\d{3})\s*(.*)$/);
                return m ? { status: Number(m[1]), path: m[2] || '/endpoint' } : null;
            })
            .filter(Boolean);

        const srsCriteria = o.srsCriteriaText
            .split('\n')
            .map(l => l.trim())
            .filter(Boolean)
            .map((text, idx) => ({ criterion_id: `SRS-${idx + 1}`, text }));

        const payload = {
            project_id: state.projectId,
            branch: state.branch || 'main',
            version_tag: o.versionTag.trim() || undefined,
            test_intent_id: o.testIntentId.trim() || undefined,
            screen_id: o.screenId.trim() || undefined,
            symbols: o.symbols.split(',').map(s => s.trim()).filter(Boolean),
            power_budget_ma: o.powerBudgetMa !== '' ? Number(o.powerBudgetMa) : undefined,
            srs_criteria: srsCriteria.length ? srsCriteria : undefined,
            telemetry_summary: {
                logs: o.logsText.split('\n').filter(Boolean),
                observed_state: o.observedState.trim() || undefined,
                hardfault_cfsr: o.hardfaultCfsr.trim() || undefined,
                power_ma_peak: o.powerMaPeak !== '' ? Number(o.powerMaPeak) : undefined,
                crash_detected: Boolean(o.crashDetected),
                http_responses: httpResponses
            }
        };

        o.result = await PBWorkbench.apiJson('/v3/oracle/context', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
    } catch (err) {
        o.error = err?.message || 'Oracle evaluation failed.';
    } finally {
        o.loading = false;
        renderTab();
    }
}

async function loadDiffDocVersions(docKey) {
    const dk = String(docKey || '').trim();
    if (!dk) {
        state.diff.docVersions = [];
        return;
    }
    try {
        const params = new URLSearchParams({
            project_id: state.projectId,
            branch: state.branch || 'main'
        });
        if (state.sourceId) params.set('source_id', state.sourceId);
        const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(dk)}/versions?${params.toString()}`);
        const versions = Array.isArray(data?.versions) ? data.versions : [];
        state.diff.docVersions = versions;
        if (versions.length >= 2) {
            state.diff.toVersion = versions[0]?.version || '';
            state.diff.fromVersion = versions[1]?.version || '';
        } else if (versions.length === 1) {
            const v = versions[0]?.version || '';
            state.diff.fromVersion = v;
            state.diff.toVersion = v;
        }
    } catch (_) {
        state.diff.docVersions = [];
    }
}

async function loadQcTemplates() {
    try {
        const res = await PBWorkbench.apiJson(
            `/templates?project_id=${encodeURIComponent(state.projectId)}&category=qc`
        );
        state.diff.qcTemplates = Array.isArray(res?.templates) ? res.templates : [];
        if (state.diff.templateId && !state.diff.qcTemplates.some(t => t.id === state.diff.templateId)) {
            state.diff.templateId = '';
        }
    } catch (_) {
        state.diff.qcTemplates = [];
    }
}

async function loadDiffDocsAndCycles() {
    try {
        const params = new URLSearchParams({ project_id: state.projectId, status: 'all' });
        const [docsRes, cyclesRes] = await Promise.all([
            PBWorkbench.apiJson(`/sources/documents?${params.toString()}`).catch(() => ({ documents: [] })),
            PBWorkbench.apiJson(`/qa/uat/cycles?project_id=${encodeURIComponent(state.projectId)}`).catch(() => ({ cycles: [] })),
            loadQcTemplates()
        ]);
        state.diff.docs = Array.isArray(docsRes?.documents) ? docsRes.documents : [];
        state.diff.uatCycles = Array.isArray(cyclesRes) ? cyclesRes : (cyclesRes?.cycles || []);
        if (!state.diff.docKey && state.diff.docs.length > 0) {
            state.diff.docKey = state.diff.docs[0].doc_key || '';
        }
        if (state.diff.docKey) {
            await loadDiffDocVersions(state.diff.docKey);
        }
    } catch (_) {
        // Ignore non-fatal metadata load errors
    }
}

async function runSuggestTestcasesFromDiff() {
    const d = state.diff;
    if (d.loading) return;
    if (!d.docKey.trim() && !d.diffText.trim()) {
        d.error = 'Provide a Document Key (with From/To versions) or paste raw diff/spec text.';
        renderTab();
        return;
    }
    if (!d.diffText.trim() && d.docKey.trim() && d.fromVersion.trim() && d.toVersion.trim() && d.fromVersion.trim() === d.toVersion.trim()) {
        d.error = `Select two different versions (or paste raw diff/spec text below) — "${d.fromVersion}" and "${d.toVersion}" are the same version.`;
        renderTab();
        return;
    }
    d.loading = true;
    d.error = '';
    renderTab();
    try {
        if (d.templateId && d.docKey.trim() && !d.diffText.trim()) {
            const genPayload = {
                project_id: state.projectId,
                branch: state.branch || 'main',
                doc_key: d.docKey.trim(),
                from_version: d.fromVersion.trim() || 'v1',
                to_version: d.toVersion.trim() || 'v2',
                source_id: d.sourceId.trim() || state.sourceId || undefined,
                use_llm: Boolean(d.useLlm),
                max_cases: Number(d.maxCases) || 20,
                template_id: d.templateId
            };
            d.result = await PBWorkbench.apiJson('/qa/generate-testcases', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(genPayload)
            });
        } else {
            const payload = {
                project_id: state.projectId,
                branch: state.branch || 'main',
                doc_key: d.docKey.trim() || undefined,
                from_version: d.docKey.trim() ? (d.fromVersion.trim() || 'v1') : undefined,
                to_version: d.docKey.trim() ? (d.toVersion.trim() || 'v2') : undefined,
                source_id: d.sourceId.trim() || state.sourceId || undefined,
                diff_text: d.diffText.trim() || undefined,
                use_llm: Boolean(d.useLlm),
                max_cases: Number(d.maxCases) || 20
            };
            d.result = await PBWorkbench.apiJson('/qa/suggest-testcases-from-diff', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
        }
    } catch (err) {
        d.error = err?.message || 'Failed to suggest testcases from diff.';
    } finally {
        d.loading = false;
        renderTab();
    }
}

async function openSaveAsMemberSetModal(draftsToSave) {
    if (!draftsToSave || draftsToSave.length === 0) return;
    const account = PBWorkbench.getAccount();
    const defaultAuthor = account?.username || 'qc_member';
    const defaultTitle = state.diff.docKey
        ? `Diff Cases — ${state.diff.docKey} (${state.diff.fromVersion || 'v1'} -> ${state.diff.toVersion || 'v2'})`
        : 'Diff Generated Testcases';
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> Save ${draftsToSave.length} Testcase(s) as Member Set</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="qcSaveSetClose">Close</button>
        </div>
        <form id="qcSaveSetForm" class="stack-form">
            <div class="form-group">
                <label for="qcSaveSetTitle">Set Title</label>
                <input type="text" id="qcSaveSetTitle" required value="${esc(defaultTitle)}">
            </div>
            <div class="form-group">
                <label for="qcSaveSetAuthor">Author Member</label>
                <input type="text" id="qcSaveSetAuthor" required value="${esc(defaultAuthor)}" placeholder="e.g. alice">
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="qcSaveSetCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="qcSaveSetSubmit">Save Member Set</button>
            </div>
        </form>
    `;
    dlg.querySelector('#qcSaveSetClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#qcSaveSetCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#qcSaveSetForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#qcSaveSetSubmit');
        btn.disabled = true;
        try {
            const title = dlg.querySelector('#qcSaveSetTitle')?.value?.trim() || defaultTitle;
            const authorMember = dlg.querySelector('#qcSaveSetAuthor')?.value?.trim() || defaultAuthor;
            const normalized = draftsToSave.map((tc, idx) => ({
                case_id: String(tc.case_id || tc.intent_id || `TC-DIFF-${idx + 1}`),
                title: String(tc.title || tc.intent_id || 'Untitled Testcase'),
                priority: String(tc.priority || 'P1'),
                severity: String(tc.severity || 'medium'),
                category: String(tc.category || 'functional'),
                preconditions: Array.isArray(tc.preconditions) ? tc.preconditions.map(String) : [],
                steps: normalizeDraftStepList(tc.steps),
                expected_result: normalizeDraftExpected(tc),
                requirement_id: Array.isArray(tc.linked_requirements) && tc.linked_requirements.length ? String(tc.linked_requirements[0]) : '',
                doc_ref: state.diff.docKey ? `${state.diff.docKey}@${state.diff.toVersion || 'latest'}` : ''
            }));
            const saved = await PBWorkbench.apiJson('/qa/testcase-sets', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    branch: state.branch || 'main',
                    source_id: state.sourceId || '__default__',
                    title,
                    author_member: authorMember,
                    source_type: 'ai_generated',
                    source_ref: state.diff.docKey ? `${state.diff.docKey}@${state.diff.toVersion || 'latest'}` : '',
                    template_id: state.diff.templateId || undefined,
                    testcases: normalized
                })
            });
            dlg.close();
            PBWorkbench.showToast(`Saved member set "${saved?.title || title}" (${normalized.length} cases).`, 'success');
            if (typeof window !== 'undefined' && window.PBQcCompare && typeof window.PBQcCompare.refreshSets === 'function') {
                window.PBQcCompare.refreshSets();
            }
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to save member set.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

async function exportDiffTestcasesXlsx() {
    const drafts = Array.isArray(state.diff.result?.testcases) ? state.diff.result.testcases : [];
    if (!drafts.length || state.diff.exportLoading) return;
    state.diff.exportLoading = true;
    renderTab();
    try {
        const exportTitle = state.diff.docKey ? `QC Testcases ${state.diff.docKey}` : 'QC Diff Testcases';
        const res = await PBWorkbench.apiFetch('/qa/export-testcases-xlsx', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                title: exportTitle,
                testcases: drafts.map((tc, idx) => ({
                    ...tc,
                    case_id: tc.case_id || tc.intent_id || `TC-${idx + 1}`,
                    steps: normalizeDraftStepList(tc.steps),
                    expected_result: normalizeDraftExpected(tc)
                })),
                template_id: state.diff.templateId || undefined,
                include_extra_fields: true
            })
        });
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
            throw new Error(msg);
        }
        const blob = await res.blob();
        const filename = parseDownloadFilename(res.headers.get('content-disposition'), 'qc_testcases.xlsx');
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        a.rel = 'noopener';
        document.body.appendChild(a);
        a.click();
        setTimeout(() => {
            a.remove();
            URL.revokeObjectURL(url);
        }, 1000);
        PBWorkbench.showToast(`Exported ${filename}`, 'success');
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to export testcases XLSX.', 'error');
    } finally {
        state.diff.exportLoading = false;
        renderTab();
    }
}

async function openAddToUatCycleModal(draftsToAdd) {
    if (!draftsToAdd || draftsToAdd.length === 0) return;
    let cycles = state.diff.uatCycles;
    try {
        const res = await PBWorkbench.apiJson(`/qa/uat/cycles?project_id=${encodeURIComponent(state.projectId)}`);
        cycles = Array.isArray(res) ? res : (res?.cycles || []);
        state.diff.uatCycles = cycles;
    } catch (_) { /* keep cached */ }

    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-clipboard-check" aria-hidden="true"></i> Add ${draftsToAdd.length} Testcase(s) to UAT Cycle</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="qcAddUatClose">Close</button>
        </div>
        <form id="qcAddUatForm" class="stack-form">
            ${cycles.length ? `
                <div class="form-group">
                    <label for="qcAddUatCycleSel">Target UAT / Regression Cycle</label>
                    <select id="qcAddUatCycleSel">
                        ${cycles.map(c => `<option value="${esc(c.id)}">${esc(c.cycle_code || c.id)} — ${esc(c.title || c.name || '')} (${esc(c.status || 'planned')})</option>`).join('')}
                        <option value="__new__">+ Create New UAT Cycle...</option>
                    </select>
                </div>
            ` : `<input type="hidden" id="qcAddUatCycleSel" value="__new__">`}
            <div class="form-group" id="qcNewCycleNameWrap" ${cycles.length ? 'hidden' : ''}>
                <label for="qcNewCycleName">New Cycle Name</label>
                <input type="text" id="qcNewCycleName" placeholder="e.g. Sprint UAT Cycle" value="Diff Regression Cycle">
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="qcAddUatCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="qcAddUatSubmit">Add to Cycle</button>
            </div>
        </form>
    `;
    dlg.querySelector('#qcAddUatClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#qcAddUatCancel').addEventListener('click', () => dlg.close());
    const selEl = dlg.querySelector('#qcAddUatCycleSel');
    const newWrap = dlg.querySelector('#qcNewCycleNameWrap');
    if (selEl && newWrap && selEl.tagName === 'SELECT') {
        selEl.addEventListener('change', () => {
            newWrap.hidden = selEl.value !== '__new__';
        });
    }
    dlg.querySelector('#qcAddUatForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#qcAddUatSubmit');
        btn.disabled = true;
        try {
            let cycleId = selEl ? selEl.value : '__new__';
            if (cycleId === '__new__') {
                const name = dlg.querySelector('#qcNewCycleName')?.value?.trim() || 'Diff Regression Cycle';
                const created = await PBWorkbench.apiJson('/qa/uat/cycles', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: state.projectId,
                        name,
                        title: name,
                        branch: state.branch || 'main',
                        cycle_type: 'uat',
                        doc_key: state.diff.docKey || undefined,
                        doc_version: state.diff.toVersion || undefined
                    })
                });
                cycleId = created?.id || created?.cycle?.id;
            }
            for (const tc of draftsToAdd) {
                const expectedText = normalizeDraftExpected(tc);
                await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycleId)}/executions`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: state.projectId,
                        title: tc.title || tc.intent_id || 'Suggested Testcase',
                        priority: tc.priority || 'P1',
                        test_intent_id: tc.intent_id || undefined,
                        requirement_id: Array.isArray(tc.linked_requirements) && tc.linked_requirements.length ? tc.linked_requirements[0] : undefined,
                        steps: tc.steps || [],
                        expected_result: expectedText || tc.description || ''
                    })
                });
            }
            dlg.close();
            PBWorkbench.showToast(`Added ${draftsToAdd.length} testcase(s) to UAT cycle.`, 'success');
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to add to UAT cycle.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

async function runDagPlanner() {
    const dag = state.dag;
    dag.dagLoading = true;
    dag.dagError = '';
    renderTab();
    try {
        const files = dag.changedFilesText.split(/[\n,]+/).map(s => s.trim()).filter(Boolean);
        dag.dagResult = await PBWorkbench.apiJson('/v3/planner/test-dag', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                branch: state.branch || 'main',
                version_tag: dag.versionTag.trim() || undefined,
                code_diff_files: files
            })
        });
    } catch (err) {
        dag.dagError = err?.message || 'Test DAG planner failed.';
    } finally {
        dag.dagLoading = false;
        renderTab();
    }
}

async function runScriptCacheLookup() {
    const dag = state.dag;
    if (!dag.cacheIntentId.trim()) {
        dag.cacheError = 'Enter a Test Intent ID.';
        renderTab();
        return;
    }
    dag.cacheLoading = true;
    dag.cacheError = '';
    renderTab();
    try {
        dag.cacheResult = await PBWorkbench.apiJson('/v3/script-cache/lookup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                intent_id: dag.cacheIntentId.trim(),
                platform: dag.cachePlatform || 'web',
                build_version: dag.cacheBuildVersion.trim() || '3.1.0',
                include_invalidated: Boolean(dag.cacheIncludeInvalidated)
            })
        });
    } catch (err) {
        dag.cacheError = err?.message || 'Script cache lookup failed.';
    } finally {
        dag.cacheLoading = false;
        renderTab();
    }
}

// =========================================================================
// Main Render & Event Wiring
// =========================================================================

function bindDynamicEvents() {
    if (!hostContainer) return;

    hostContainer.querySelectorAll('[data-qc-subtab]').forEach((btn) => {
        btn.addEventListener('click', () => {
            state.activeSubTab = btn.getAttribute('data-qc-subtab');
            renderTab();
            if (state.activeSubTab === 'flow' && !state.flow.nodes.length && !state.flow.loading) {
                loadFlowGraph();
            } else if (state.activeSubTab === 'diff' && !state.diff.docs.length) {
                loadDiffDocsAndCycles().then(() => renderTab());
            }
        });
    });

    if (state.activeSubTab === 'etl') {
        const dropzone = hostContainer.querySelector('#qcEtlDropzone');
        const fileInput = hostContainer.querySelector('#qcEtlFileInput');
        dropzone?.addEventListener('click', () => fileInput?.click());
        dropzone?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput?.click(); }
        });
        dropzone?.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('is-dragover'); });
        dropzone?.addEventListener('dragleave', () => dropzone.classList.remove('is-dragover'));
        dropzone?.addEventListener('drop', (e) => {
            e.preventDefault();
            dropzone.classList.remove('is-dragover');
            if (e.dataTransfer?.files?.[0]) handleEtlFileSelected(e.dataTransfer.files[0]);
        });
        fileInput?.addEventListener('change', (e) => {
            if (e.target.files?.[0]) handleEtlFileSelected(e.target.files[0]);
        });
        hostContainer.querySelector('#qcEtlFormatHint')?.addEventListener('change', (e) => { state.etl.formatHint = e.target.value; });
        hostContainer.querySelector('#qcEtlVersionTag')?.addEventListener('input', (e) => { state.etl.versionTag = e.target.value; });
        hostContainer.querySelector('#qcEtlFilePath')?.addEventListener('input', (e) => { state.etl.filePath = e.target.value; });
        hostContainer.querySelector('#qcEtlInlineContent')?.addEventListener('input', (e) => { state.etl.content = e.target.value; });
        hostContainer.querySelector('#qcEtlExtractFlow')?.addEventListener('change', (e) => { state.etl.extractFlow = e.target.checked; });
        hostContainer.querySelector('#qcEtlSyncStore')?.addEventListener('change', (e) => { state.etl.syncToStore = e.target.checked; });
        hostContainer.querySelector('#qcEtlSampleBtn')?.addEventListener('click', () => {
            state.etl.fileName = 'sample_checkout_cases.csv';
            state.etl.formatHint = 'csv';
            state.etl.filePath = '';
            state.etl.content = 'id,title,priority,preconditions,steps,expected\nTC-CHK-01,Checkout with valid card,P0,User logged in; Cart has 1 item,Submit payment,HTTP 200 Order confirmed\nTC-CHK-02,Checkout exceeding daily limit,P1,User logged in,Submit amount > 10000,HTTP 400 ERR_LIMIT_EXCEEDED';
            renderTab();
        });
        hostContainer.querySelector('#qcEtlDownloadXlsxBtn')?.addEventListener('click', () => downloadEtlSample('xlsx'));
        hostContainer.querySelector('#qcEtlDownloadCsvBtn')?.addEventListener('click', () => downloadEtlSample('csv'));
        hostContainer.querySelector('#qcEtlRunBtn')?.addEventListener('click', runEtlIngest);
    } else if (state.activeSubTab === 'flow') {
        hostContainer.querySelector('#qcFlowVersionTag')?.addEventListener('input', (e) => { state.flow.versionTag = e.target.value; });
        hostContainer.querySelector('#qcFlowBackend')?.addEventListener('change', (e) => { state.flow.backend = e.target.value; });
        hostContainer.querySelector('#qcFlowLoadBtn')?.addEventListener('click', loadFlowGraph);
        hostContainer.querySelector('#qcFlowFitBtn')?.addEventListener('click', () => flowNetwork?.fit({ animation: true }));
        hostContainer.querySelector('#qcFlowPhysicsBtn')?.addEventListener('click', () => {
            state.flow.physicsEnabled = !state.flow.physicsEnabled;
            flowNetwork?.setOptions({ physics: { enabled: state.flow.physicsEnabled } });
            renderTab();
        });
        mountVisFlowNetwork();
    } else if (state.activeSubTab === 'oracle') {
        hostContainer.querySelector('#qcOracleDocKey')?.addEventListener('input', (e) => { state.oracle.docKey = e.target.value; });
        hostContainer.querySelector('#qcOracleDocVersion')?.addEventListener('input', (e) => { state.oracle.docVersion = e.target.value; });
        hostContainer.querySelector('#qcOracleVersionTag')?.addEventListener('input', (e) => { state.oracle.versionTag = e.target.value; });
        hostContainer.querySelector('#qcOracleIntentId')?.addEventListener('input', (e) => { state.oracle.testIntentId = e.target.value; });
        hostContainer.querySelector('#qcOracleScreenId')?.addEventListener('input', (e) => { state.oracle.screenId = e.target.value; });
        hostContainer.querySelector('#qcOracleObservedState')?.addEventListener('input', (e) => { state.oracle.observedState = e.target.value; });
        hostContainer.querySelector('#qcOracleCfsr')?.addEventListener('input', (e) => { state.oracle.hardfaultCfsr = e.target.value; });
        hostContainer.querySelector('#qcOraclePowerPeak')?.addEventListener('input', (e) => { state.oracle.powerMaPeak = e.target.value; });
        hostContainer.querySelector('#qcOraclePowerBudget')?.addEventListener('input', (e) => { state.oracle.powerBudgetMa = e.target.value; });
        hostContainer.querySelector('#qcOracleSrsCriteria')?.addEventListener('input', (e) => { state.oracle.srsCriteriaText = e.target.value; });
        hostContainer.querySelector('#qcOracleLogs')?.addEventListener('input', (e) => { state.oracle.logsText = e.target.value; });
        hostContainer.querySelector('#qcOracleHttp')?.addEventListener('input', (e) => { state.oracle.httpResponsesText = e.target.value; });
        hostContainer.querySelector('#qcOracleCrash')?.addEventListener('change', (e) => { state.oracle.crashDetected = e.target.checked; });
        hostContainer.querySelector('#qcOracleLoadSrsBtn')?.addEventListener('click', pullOracleSrsCriteria);
        hostContainer.querySelector('#qcOracleSampleBtn')?.addEventListener('click', () => {
            state.oracle.testIntentId = 'TC-PAY-500';
            state.oracle.observedState = 'STATE_ERROR';
            state.oracle.logsText = 'BOOT_OK\nAT+ERR=TIMEOUT\nCFSR=0x00000082';
            state.oracle.httpResponsesText = '503 /api/v1/checkout';
            state.oracle.powerBudgetMa = '200';
            state.oracle.powerMaPeak = '185';
            renderTab();
        });
        hostContainer.querySelector('#qcOracleRunBtn')?.addEventListener('click', runOracleEvaluation);
        const fbMount = hostContainer.querySelector('#qcOracleFeedbackMount');
        if (fbMount && state.oracle.result) {
            mountFeedbackWidget(fbMount, {
                projectId: state.projectId,
                sourceSurface: 'ai_oracle',
                docKey: state.oracle.docKey || undefined,
                docVersion: state.oracle.docVersion || undefined,
                queryText: state.oracle.logsText.slice(0, 500),
                aiOriginalAnswer: state.oracle.result.explanation || '',
                appliedLearnedRules: state.oracle.result.applied_learned_rules || []
            });
        }
    } else if (state.activeSubTab === 'diff') {
        hostContainer.querySelector('#qcDiffDocKey')?.addEventListener('change', async (e) => {
            state.diff.docKey = e.target.value;
            await loadDiffDocVersions(state.diff.docKey);
            renderTab();
        });
        hostContainer.querySelector('#qcDiffDocKey')?.addEventListener('input', (e) => { state.diff.docKey = e.target.value; });
        hostContainer.querySelector('#qcDiffFromVer')?.addEventListener('input', (e) => { state.diff.fromVersion = e.target.value; });
        hostContainer.querySelector('#qcDiffToVer')?.addEventListener('input', (e) => { state.diff.toVersion = e.target.value; });
        hostContainer.querySelector('#qcDiffSourceId')?.addEventListener('input', (e) => { state.diff.sourceId = e.target.value; });
        hostContainer.querySelector('#qcDiffMaxCases')?.addEventListener('input', (e) => { state.diff.maxCases = Number(e.target.value) || 20; });
        hostContainer.querySelector('#qcDiffTemplateSel')?.addEventListener('change', (e) => { state.diff.templateId = e.target.value; });
        hostContainer.querySelector('#qcDiffUseLlm')?.addEventListener('change', (e) => { state.diff.useLlm = e.target.checked; });
        hostContainer.querySelector('#qcDiffRawText')?.addEventListener('input', (e) => { state.diff.diffText = e.target.value; });
        hostContainer.querySelector('#qcDiffGenerateBtn')?.addEventListener('click', runSuggestTestcasesFromDiff);
        hostContainer.querySelector('#qcDiffSaveSetBtn')?.addEventListener('click', () => {
            openSaveAsMemberSetModal(state.diff.result?.testcases || []);
        });
        hostContainer.querySelector('#qcDiffExportXlsxBtn')?.addEventListener('click', exportDiffTestcasesXlsx);
        hostContainer.querySelector('#qcDiffAddAllBtn')?.addEventListener('click', () => {
            openAddToUatCycleModal(state.diff.result?.testcases || []);
        });
        hostContainer.querySelectorAll('[data-qc-add-uat]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const idx = Number(btn.getAttribute('data-qc-add-uat'));
                const tc = (state.diff.result?.testcases || [])[idx];
                if (tc) openAddToUatCycleModal([tc]);
            });
        });
        const fbMount = hostContainer.querySelector('#qcDiffFeedbackMount');
        if (fbMount && state.diff.result) {
            mountFeedbackWidget(fbMount, {
                projectId: state.projectId,
                sourceSurface: 'diff_to_tests',
                docKey: state.diff.docKey || undefined,
                docVersion: state.diff.toVersion || undefined,
                queryText: `${state.diff.docKey} ${state.diff.fromVersion} -> ${state.diff.toVersion}`,
                aiOriginalAnswer: `${(state.diff.result.testcases || []).length} drafts (${state.diff.result.provider_used})`,
                appliedLearnedRules: state.diff.result.applied_learned_rules || []
            });
        }
    } else if (state.activeSubTab === 'dag') {
        hostContainer.querySelector('#qcDagFiles')?.addEventListener('input', (e) => { state.dag.changedFilesText = e.target.value; });
        hostContainer.querySelector('#qcDagVersionTag')?.addEventListener('input', (e) => { state.dag.versionTag = e.target.value; });
        hostContainer.querySelector('#qcDagRunBtn')?.addEventListener('click', runDagPlanner);
        hostContainer.querySelector('#qcCacheIntentId')?.addEventListener('input', (e) => { state.dag.cacheIntentId = e.target.value; });
        hostContainer.querySelector('#qcCachePlatform')?.addEventListener('change', (e) => { state.dag.cachePlatform = e.target.value; });
        hostContainer.querySelector('#qcCacheBuildVer')?.addEventListener('input', (e) => { state.dag.cacheBuildVersion = e.target.value; });
        hostContainer.querySelector('#qcCacheIncludeInv')?.addEventListener('change', (e) => { state.dag.cacheIncludeInvalidated = e.target.checked; });
        hostContainer.querySelector('#qcCacheLookupBtn')?.addEventListener('click', runScriptCacheLookup);
    } else if (state.activeSubTab === 'compare') {
        mountCompareSubTab();
    }
}

function renderTab() {
    if (!hostContainer) return;
    injectStyles();

    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `<div class="card"><div class="qc-banner is-warn"><span>QC Workbench is restricted for Client Portal accounts.</span></div></div>`;
        return;
    }

    const bodyHtml = state.activeSubTab === 'etl'
        ? renderEtlSubTab()
        : state.activeSubTab === 'flow'
            ? renderFlowSubTab()
            : state.activeSubTab === 'oracle'
                ? renderOracleSubTab()
                : state.activeSubTab === 'diff'
                    ? renderDiffToTestsSubTab()
                    : state.activeSubTab === 'compare'
                        ? '<div id="qcCompareEmbeddedMount"></div>'
                        : renderDagCacheSubTab();

    hostContainer.innerHTML = `
        <div class="qc-shell">
            <div class="view-header qc-header-row">
                <div>
                    <h2>QC / QA Workbench</h2>
                    <p class="description-text">Visual v3.2 testing suite, Vis.js flow explorer, deterministic AI Test Oracle, and Spec-Diff testcase generator.</p>
                </div>
                <div style="display:flex;gap:0.45rem;align-items:center;flex-wrap:wrap;">
                    <span class="qc-pill"><i class="fa-solid fa-folder-open" aria-hidden="true"></i> ${esc(state.projectId)}</span>
                    <span class="qc-pill"><i class="fa-solid fa-code-branch" aria-hidden="true"></i> ${esc(state.branch)}</span>
                </div>
            </div>

            <div class="qc-subnav" role="tablist" aria-label="QC Workbench Sub-Tabs">
                <button type="button" role="tab" class="qc-subnav-btn ${state.activeSubTab === 'etl' ? 'active' : ''}" aria-selected="${state.activeSubTab === 'etl'}" data-qc-subtab="etl">
                    <i class="fa-solid fa-file-import" aria-hidden="true"></i> ETL Importer
                </button>
                <button type="button" role="tab" class="qc-subnav-btn ${state.activeSubTab === 'flow' ? 'active' : ''}" aria-selected="${state.activeSubTab === 'flow'}" data-qc-subtab="flow">
                    <i class="fa-solid fa-diagram-project" aria-hidden="true"></i> State &amp; Screen Flow
                </button>
                <button type="button" role="tab" class="qc-subnav-btn ${state.activeSubTab === 'oracle' ? 'active' : ''}" aria-selected="${state.activeSubTab === 'oracle'}" data-qc-subtab="oracle">
                    <i class="fa-solid fa-gavel" aria-hidden="true"></i> AI Test Oracle
                </button>
                <button type="button" role="tab" class="qc-subnav-btn ${state.activeSubTab === 'diff' ? 'active' : ''}" aria-selected="${state.activeSubTab === 'diff'}" data-qc-subtab="diff">
                    <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Diff-to-Testcase
                </button>
                <button type="button" role="tab" class="qc-subnav-btn ${state.activeSubTab === 'dag' ? 'active' : ''}" aria-selected="${state.activeSubTab === 'dag'}" data-qc-subtab="dag">
                    <i class="fa-solid fa-sitemap" aria-hidden="true"></i> DAG &amp; Script Cache
                </button>
                <button type="button" role="tab" class="qc-subnav-btn ${state.activeSubTab === 'compare' ? 'active' : ''}" aria-selected="${state.activeSubTab === 'compare'}" data-qc-subtab="compare">
                    <i class="fa-solid fa-code-compare" aria-hidden="true"></i> Compare Members
                </button>
            </div>

            ${bodyHtml}
        </div>
    `;

    bindDynamicEvents();
}

/**
 * Activate `/app/qa/workbench` tab hook.
 */
export async function onActivate(payload = {}) {
    if (payload.container) {
        hostContainer = payload.container;
    } else if (!hostContainer) {
        hostContainer = document.getElementById('qcWorkbenchTab');
    }

    const ctx = payload.context || PBWorkbench.getContext();
    state.projectId = ctx.projectId || 'default';
    state.sourceId = ctx.sourceId || '';
    state.branch = ctx.branch === '%' ? 'main' : (ctx.branch || 'main');

    const sp = payload.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null);
    const tabParam = sp?.get('tab');
    if (tabParam && ['etl', 'flow', 'oracle', 'diff', 'dag', 'compare'].includes(tabParam)) {
        state.activeSubTab = tabParam;
    } else if (typeof window !== 'undefined' && window.location.pathname.includes('diff-to-tests')) {
        state.activeSubTab = 'diff';
    }

    contextDirty = false;
    renderTab();

    if (state.activeSubTab === 'flow' && !state.flow.nodes.length) {
        await loadFlowGraph();
    } else if (state.activeSubTab === 'diff' && !state.diff.docs.length) {
        await loadDiffDocsAndCycles();
        renderTab();
    }
}

/**
 * Initialize module container on first dynamic import.
 */
export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('qcWorkbenchTab');
    }
}

PBWorkbench.registerTabHooks('qcWorkbenchTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch === '%' ? 'main' : (nextCtx?.branch || 'main');
    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) return;

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.flow.nodes = [];
    state.flow.edges = [];
    state.diff.docs = [];
    state.diff.qcTemplates = [];

    const tabEl = hostContainer || document.getElementById('qcWorkbenchTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderTab();
        if (state.activeSubTab === 'flow') loadFlowGraph();
        if (state.activeSubTab === 'diff') loadDiffDocsAndCycles().then(() => renderTab());
    } else {
        contextDirty = true;
    }
});

export default { init, onActivate };
