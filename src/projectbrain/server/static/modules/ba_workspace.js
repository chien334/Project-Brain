/**
 * ProjectBrain v3.1 — BA Workspace & Requirements Registry (`ba_workspace.js`)
 *
 * Implements `/app/ba/workspace` (alias `/app/ba/requirements`):
 * - Requirements & Gherkin AC Registry (`GET/POST/PATCH/DELETE /ba/requirements`)
 *   with priority/status/doc_key/drifted filters and multi-language Gherkin snippets (EN/VI/JA)
 * - Extract Requirements from Doc (`POST /ba/requirements/extract-from-doc`)
 *   displaying `provider_used` & `fallback_reason` banner
 * - Drifted Requirements Banner & Re-anchor / Migrate Links modal
 *   (`POST /ba/requirements/{id}/reanchor`, preserving 100% of `requirement_links`)
 * - Revision History Viewer (`GET /ba/requirements/{id}/revisions` or `/ba/requirements/{id}`)
 * - Pre-Approval Change Impact Preview (`GET /sources/documents/{doc_key}/impact`)
 *   highlighting OpenAPI breaking changes, affected code/cross-source symbols, requirements, & test DAG
 * - Strict XSS safety: every dynamic API string uses `PBWorkbench.escapeHTML` or `renderSafeMarkdown`
 */

import { PBWorkbench } from './workbench_bridge.js';

const MODAL_ID = 'baWorkspaceActionDialog';
const EXTRACT_JOB_POLL_INTERVAL_MS = 1200;
const MAX_DISPLAY_EXTRACT_JOBS = 5;
const TERMINAL_EXTRACT_JOB_STATUSES = new Set(['completed', 'cancelled', 'failed']);
const PRIORITIES = ['P0', 'P1', 'P2', 'P3'];
const REQ_TYPES = ['functional', 'non_functional', 'security', 'api_contract', 'ui_ux', 'compliance'];
const REQ_STATUSES = ['draft', 'in_review', 'approved', 'implemented', 'verified', 'deprecated'];
const EXTRACTION_MODES = [
    { value: 'auto', label: 'Auto (LLM / Regex)' },
    { value: 'deterministic', label: 'Fast (Regex)' },
    { value: 'llm', label: 'Deep LLM (Legacy Docs)' }
];

const GHERKIN_SNIPPETS = {
    en: 'Scenario: <Feature behavior>\n  Given <initial precondition>\n  When <user or system action>\n  Then <expected verifiable outcome>',
    vi: 'Kịch bản: <Mô tả hành vi>\n  Cho <điều kiện tiên quyết>\n  Khi <hành động của người dùng hoặc hệ thống>\n  Thì <kết quả mong đợi có thể kiểm chứng>',
    ja: 'シナリオ: <機能振る舞い>\n  前提 <初期条件>\n  もし <操作またはイベント>\n  ならば <検証可能な期待結果>'
};

const esc = (v) => PBWorkbench.escapeHTML(v);

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let activeFetchSeq = 0;
let extractPollInFlight = false;
let lifecycleCleanupBound = false;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    requirements: [],
    documents: [],
    sources: [],
    filters: {
        q: '',
        priority: '',
        status: '',
        docKey: '',
        driftedOnly: false
    },
    extractMode: 'auto',
    extractBanner: null, // { provider_used, model_used, extraction_mode_used, units_processed, units_total, fallback_reason, extracted_count, created_count, doc_key }
    extractJobs: [],
    dismissedExtractJobIds: new Set(),
    extractPollTimer: null,
    impactOpen: false,
    impactDocKey: '',
    impactFromVersion: '',
    impactToVersion: '',
    impactVersions: [],
    impactData: null,
    impactLoading: false,
    impactError: '',
    loading: false,
    error: ''
};

function canWriteReqs() {
    const account = PBWorkbench.getAccount();
    if (!account || PBWorkbench.isPortalOnly()) return false;
    if (PBWorkbench.hasCapability('req:write') || PBWorkbench.hasCapability('doc:write')) return true;
    return account.role === 'collaborator' || account.role === 'admin';
}

function effectiveBranch() {
    return state.branch === '%' ? 'main' : (state.branch || 'main');
}

function formatTs(epochOrIso) {
    if (!epochOrIso) return '—';
    const num = Number(epochOrIso);
    const dt = Number.isFinite(num) && num > 0
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(epochOrIso);
    if (Number.isNaN(dt.getTime())) return '—';
    return dt.toLocaleString();
}

function isRequirementDrifted(req) {
    if (!req) return false;
    const status = String(req.status || '').toLowerCase();
    const anchorStatus = String(req.anchor_status || '').toLowerCase();
    return Boolean(
        req.is_drifted ||
        req.drifted ||
        req.needs_reanchor ||
        status === 'drifted' ||
        anchorStatus === 'drifted'
    );
}

function getPriorityTone(priority) {
    const p = String(priority || 'P1').toUpperCase();
    if (p === 'P0') return 'danger';
    if (p === 'P1') return 'warning';
    if (p === 'P2') return 'info';
    return 'muted';
}

function getStatusTone(status, drifted = false) {
    if (drifted) return 'danger';
    const s = String(status || 'draft').toLowerCase();
    if (s === 'verified' || s === 'approved') return 'success';
    if (s === 'implemented' || s === 'in_review') return 'info';
    if (s === 'deprecated') return 'muted';
    return 'warning';
}

function getReqLinksCount(req) {
    if (typeof req?.links_count === 'number') return req.links_count;
    if (typeof req?.link_count === 'number') return req.link_count;
    if (Array.isArray(req?.links)) return req.links.length;
    if (Array.isArray(req?.requirement_links)) return req.requirement_links.length;
    return 0;
}

function getFilteredRequirements() {
    const list = Array.isArray(state.requirements) ? state.requirements : [];
    const q = state.filters.q.trim().toLowerCase();
    const prio = state.filters.priority.trim().toUpperCase();
    const status = state.filters.status.trim().toLowerCase();
    const docKey = state.filters.docKey.trim();

    return list.filter((req) => {
        const drifted = isRequirementDrifted(req);
        if (state.filters.driftedOnly && !drifted) return false;
        if (prio && String(req.priority || '').toUpperCase() !== prio) return false;
        if (status) {
            if (status === 'drifted') {
                if (!drifted) return false;
            } else if (String(req.status || '').toLowerCase() !== status) {
                return false;
            }
        }
        if (docKey && String(req.doc_key || '') !== docKey) return false;
        if (q) {
            const hay = [
                req.req_code,
                req.title,
                req.description,
                req.gherkin_ac,
                req.doc_key,
                req.owner
            ].map(v => String(v || '').toLowerCase()).join(' ');
            if (!hay.includes(q)) return false;
        }
        return true;
    });
}

function collectDocKeyOptions() {
    const keys = new Set();
    (state.documents || []).forEach((d) => {
        if (d?.doc_key) keys.add(String(d.doc_key));
    });
    (state.requirements || []).forEach((r) => {
        if (r?.doc_key) keys.add(String(r.doc_key));
    });
    return Array.from(keys).sort();
}

function renderKpiStripHtml(allReqs) {
    const total = allReqs.length;
    const driftedCount = allReqs.filter(isRequirementDrifted).length;
    const verifiedCount = allReqs.filter(r => ['verified', 'approved'].includes(String(r.status || '').toLowerCase())).length;
    const p0Count = allReqs.filter(r => String(r.priority || '').toUpperCase() === 'P0').length;

    return `
        <div class="dh-impact-grid" style="margin-bottom:1rem;">
            <div class="kpi-card">
                <span class="telemetry-k">Total Requirements</span>
                <span class="telemetry-v mono-num">${esc(total)}</span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">Approved / Verified</span>
                <span class="telemetry-v mono-num" style="color:var(--success);">${esc(verifiedCount)}</span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">Drifted (Needs Re-anchor)</span>
                <span class="telemetry-v mono-num" style="color:${driftedCount > 0 ? 'var(--amber)' : 'var(--text-primary)'};">${esc(driftedCount)}</span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">P0 Critical</span>
                <span class="telemetry-v mono-num" style="color:${p0Count > 0 ? 'var(--danger)' : 'var(--text-primary)'};">${esc(p0Count)}</span>
            </div>
        </div>
    `;
}

function renderExtractBannerHtml() {
    const b = state.extractBanner;
    if (!b) return '';
    return `
        <div class="card" style="margin-bottom:1rem;border-left:3px solid var(--brand);">
            <div class="card-title-row">
                <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                    <strong><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Extracted Requirements from <code class="code-font">${esc(b.doc_key || '')}</code></strong>
                    <span class="status-tag info">Provider: ${esc(b.provider_used || 'heuristic_local')}</span>
                    ${b.extraction_mode_used ? `<span class="status-tag muted">Mode: ${esc(b.extraction_mode_used)}</span>` : ''}
                    ${b.model_used ? `<span class="status-tag muted">Model: ${esc(b.model_used)}</span>` : ''}
                    ${typeof b.units_processed === 'number' && typeof b.units_total === 'number' ? `<span class="status-tag muted">Units: ${esc(b.units_processed)}/${esc(b.units_total)}</span>` : ''}
                    <span class="status-tag success">Extracted: ${esc(b.extracted_count ?? 0)}</span>
                    ${typeof b.created_count === 'number' ? `<span class="status-tag info">Created: ${esc(b.created_count)}</span>` : ''}
                </div>
                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="dismiss-extract-banner">Dismiss</button>
            </div>
            ${b.fallback_reason ? `
                <div class="ai-fallback-banner" role="status" style="margin-top:0.5rem;">
                    <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                    <span>Fallback reason: ${esc(b.fallback_reason)}</span>
                </div>
            ` : ''}
        </div>
    `;
}

function isHostVisible() {
    if (!hostContainer || !hostContainer.isConnected) return false;
    if (hostContainer.classList.contains('tab-content')) {
        return hostContainer.classList.contains('active');
    }
    return !hostContainer.hidden;
}

function hasInFlightExtractJobs() {
    return (state.extractJobs || []).some(
        (j) => j && !TERMINAL_EXTRACT_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
}

function getVisibleExtractJobs() {
    return (state.extractJobs || [])
        .filter((j) => j && j.job_id && !state.dismissedExtractJobIds.has(j.job_id))
        .slice(0, MAX_DISPLAY_EXTRACT_JOBS);
}

function stopExtractJobPolling() {
    if (state.extractPollTimer !== null) {
        clearTimeout(state.extractPollTimer);
        state.extractPollTimer = null;
    }
}

function ensureExtractJobPolling() {
    if (state.extractPollTimer !== null) return;
    if (!hasInFlightExtractJobs() || !isHostVisible() || PBWorkbench.isPortalOnly()) return;
    state.extractPollTimer = setTimeout(pollExtractJobs, EXTRACT_JOB_POLL_INTERVAL_MS);
}

function bindLifecycleCleanup() {
    if (lifecycleCleanupBound || typeof window === 'undefined') return;
    lifecycleCleanupBound = true;
    window.addEventListener('pagehide', stopExtractJobPolling);
    window.addEventListener('beforeunload', stopExtractJobPolling);
}

function upsertExtractJob(jobObj) {
    if (!jobObj || !jobObj.job_id) return;
    state.dismissedExtractJobIds.delete(jobObj.job_id);
    const idx = state.extractJobs.findIndex((j) => j && j.job_id === jobObj.job_id);
    if (idx >= 0) {
        state.extractJobs[idx] = { ...state.extractJobs[idx], ...jobObj };
    } else {
        state.extractJobs.unshift({ ...jobObj });
    }
}

function getExtractJobStatusTone(status) {
    const s = String(status || 'running').toLowerCase();
    if (s === 'completed') return 'success';
    if (s === 'failed') return 'danger';
    if (s === 'cancelling') return 'warning';
    if (s === 'cancelled') return 'muted';
    return 'info';
}

function renderExtractJobsBarInnerHtml(canWrite) {
    const jobs = getVisibleExtractJobs();
    if (!jobs.length) return '';
    return `
        <div class="card" style="margin-bottom:1rem;border-left:3px solid var(--info);">
            <div class="card-title-row" role="status" aria-live="polite" style="margin-bottom:0.55rem;">
                <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                    <strong><i class="fa-solid fa-bars-progress" aria-hidden="true"></i> Background Extraction Jobs</strong>
                    <span class="status-tag muted mono-num">${esc(jobs.length)}</span>
                </div>
            </div>
            <div style="display:flex;flex-direction:column;gap:0.55rem;">
                ${jobs.map((job) => {
                    const status = String(job.status || 'running').toLowerCase();
                    const isTerminal = TERMINAL_EXTRACT_JOB_STATUSES.has(status);
                    const pct = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? (status === 'completed' ? 100 : 0)))));
                    const jobLabel = `${job.doc_key || job.job_id}${job.doc_version ? `@${job.doc_version}` : ''}`;
                    const statusTone = getExtractJobStatusTone(status);
                    const barColor = status === 'completed'
                        ? 'var(--success)'
                        : (status === 'failed' ? 'var(--danger)' : (status === 'cancelled' ? 'var(--text-muted)' : (status === 'cancelling' ? 'var(--amber)' : 'var(--brand)')));
                    return `
                        <div data-ba-extract-job-id="${esc(job.job_id)}" style="padding:0.55rem 0.7rem;border:1px solid var(--border-subtle);border-radius:var(--radius-sm);background:var(--bg-canvas);display:flex;flex-direction:column;gap:0.35rem;">
                            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
                                <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;min-width:0;">
                                    <strong class="code-font" style="font-size:0.82rem;">${esc(jobLabel)}</strong>
                                    <span class="status-tag ${statusTone}">${esc(status)}</span>
                                    ${job.phase ? `<span class="status-tag muted code-font">${esc(job.phase)}</span>` : ''}
                                    ${job.extraction_mode ? `<span class="status-tag muted">${esc(job.extraction_mode)}</span>` : ''}
                                    <span class="field-hint mono-num"><strong>${esc(pct)}%</strong></span>
                                </div>
                                <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                                    ${!isTerminal && canWrite ? `
                                        <button type="button" class="btn btn-danger btn-sm" data-ba-action="cancel-extract-job" data-job-id="${esc(job.job_id)}" ${status === 'cancelling' ? 'disabled' : ''}>
                                            <i class="fa-solid fa-stop" aria-hidden="true"></i>
                                            ${esc(status === 'cancelling' ? 'Cancelling...' : 'Cancel')}
                                        </button>
                                    ` : ''}
                                    ${isTerminal ? `
                                        <button type="button" class="btn btn-secondary btn-sm" data-ba-action="dismiss-extract-job" data-job-id="${esc(job.job_id)}" aria-label="Dismiss job">
                                            <i class="fa-solid fa-xmark" aria-hidden="true"></i> Dismiss
                                        </button>
                                    ` : ''}
                                </div>
                            </div>
                            <div role="progressbar" aria-valuenow="${esc(pct)}" aria-valuemin="0" aria-valuemax="100" aria-label="${esc(jobLabel)}" style="height:6px;border-radius:999px;background:var(--bg-elevated);overflow:hidden;border:1px solid var(--border-subtle);">
                                <div style="height:100%;width:${esc(pct)}%;background:${barColor};"></div>
                            </div>
                            ${job.message && status !== 'failed' ? `<div class="field-hint" style="font-size:0.76rem;">${esc(job.message)}</div>` : ''}
                            ${status === 'failed' && job.error ? `<div style="font-size:0.76rem;color:var(--danger);font-weight:600;">${esc(job.error)}</div>` : ''}
                        </div>
                    `;
                }).join('')}
            </div>
        </div>
    `;
}

function renderExtractJobsBarHtml() {
    const visibleJobs = getVisibleExtractJobs();
    return `
        <div id="baExtractJobsBar" role="region" aria-label="Background requirement extraction jobs"${visibleJobs.length ? '' : ' hidden'}>
            ${visibleJobs.length ? renderExtractJobsBarInnerHtml(canWriteReqs()) : ''}
        </div>
    `;
}

function patchExtractJobsBarDom() {
    const barEl = hostContainer?.querySelector('#baExtractJobsBar');
    if (!barEl) return;
    const jobs = getVisibleExtractJobs();
    if (!jobs.length) {
        barEl.hidden = true;
        barEl.innerHTML = '';
        return;
    }
    barEl.hidden = false;
    barEl.innerHTML = renderExtractJobsBarInnerHtml(canWriteReqs());
}

function renderImpactDrawerHtml() {
    if (!state.impactOpen) return '';
    const docKeys = collectDocKeyOptions();
    const data = state.impactData;
    const risk = String(data?.risk_level || 'low').toLowerCase();
    const riskCls = risk === 'critical' || risk === 'high' ? 'danger' : (risk === 'medium' ? 'warning' : 'success');
    const breaking = Array.isArray(data?.openapi_breaking_changes)
        ? data.openapi_breaking_changes
        : (Array.isArray(data?.openapi_diff?.breaking_changes) ? data.openapi_diff.breaking_changes : []);
    const reqs = Array.isArray(data?.impacted_requirements) ? data.impacted_requirements : [];
    const symbols = Array.isArray(data?.impacted_code_symbols) ? data.impacted_code_symbols : [];
    const crossContracts = Array.isArray(data?.impacted_cross_source_contracts)
        ? data.impacted_cross_source_contracts
        : [
            ...(Array.isArray(data?.cross_source_impact?.drifted_relations) ? data.cross_source_impact.drifted_relations : []),
            ...(Array.isArray(data?.cross_source_impact?.affected_sources) ? data.cross_source_impact.affected_sources : [])
        ];
    const tests = Array.isArray(data?.impacted_test_intents)
        ? data.impacted_test_intents
        : (Array.isArray(data?.impacted_test_targets) ? data.impacted_test_targets : []);
    const changedUnits = Array.isArray(data?.changed_units) ? data.changed_units : [];

    return `
        <div class="card dh-drawer-card" style="margin-bottom:1rem;">
            <div class="card-title-row">
                <div style="display:flex;align-items:center;gap:0.6rem;flex-wrap:wrap;">
                    <h4><i class="fa-solid fa-burst" aria-hidden="true"></i> Pre-Approval Requirement &amp; Contract Impact Preview</h4>
                    ${data ? `<span class="status-tag ${riskCls}">Risk: ${esc(risk.toUpperCase())}</span>` : ''}
                </div>
                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="close-impact">Close</button>
            </div>

            <div class="form-row" style="align-items:flex-end;gap:0.65rem;flex-wrap:wrap;">
                <div class="form-group" style="min-width:210px;flex:1;">
                    <label for="baImpactDocSelect">Document Key</label>
                    <select id="baImpactDocSelect">
                        <option value="">Select document...</option>
                        ${docKeys.map(dk => `<option value="${esc(dk)}"${dk === state.impactDocKey ? ' selected' : ''}>${esc(dk)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group" style="min-width:130px;">
                    <label for="baImpactFromVer">From Version</label>
                    <select id="baImpactFromVer">
                        ${(state.impactVersions || []).length === 0
                            ? `<option value="${esc(state.impactFromVersion)}">${esc(state.impactFromVersion || 'v1')}</option>`
                            : state.impactVersions.map(v => `<option value="${esc(v.version)}"${v.version === state.impactFromVersion ? ' selected' : ''}>${esc(v.version)} (${esc(v.status || '')})</option>`).join('')
                        }
                    </select>
                </div>
                <div class="form-group" style="min-width:130px;">
                    <label for="baImpactToVer">To Version</label>
                    <select id="baImpactToVer">
                        ${(state.impactVersions || []).length === 0
                            ? `<option value="${esc(state.impactToVersion)}">${esc(state.impactToVersion || 'v2')}</option>`
                            : state.impactVersions.map(v => `<option value="${esc(v.version)}"${v.version === state.impactToVersion ? ' selected' : ''}>${esc(v.version)} (${esc(v.status || '')})</option>`).join('')
                        }
                    </select>
                </div>
                <button type="button" class="btn btn-primary btn-sm" data-ba-action="run-impact" ${state.impactLoading ? 'disabled' : ''}>
                    <i class="fa-solid fa-magnifying-glass-chart" aria-hidden="true"></i> ${state.impactLoading ? 'Analyzing...' : 'Analyze Impact'}
                </button>
            </div>

            ${state.impactLoading ? '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Analyzing OpenAPI diffs, cross-source contracts, requirements, and test DAG...</div>' : ''}
            ${!state.impactLoading && state.impactVersions.length === 1 ? `
                <div class="alert-banner alert-info" style="margin-bottom:0.5rem;">
                    <div class="alert-banner-body">
                        <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                        <div>Document <code class="code-font">${esc(state.impactDocKey)}</code> currently has only <strong>1 version</strong> (<code class="code-font">${esc(state.impactVersions[0]?.version || 'v1')}</code>). Upload or publish a second version to diff content changes.</div>
                    </div>
                </div>
            ` : ''}
            ${state.impactError ? `<div class="alert-banner alert-warning"><div class="alert-banner-body"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i><div>${esc(state.impactError)}</div></div></div>` : ''}

            ${!state.impactLoading && data ? `
                <div class="dh-impact-grid">
                    <div class="dh-impact-stat"><span class="telemetry-k">Changed Units</span><span class="telemetry-v mono-num">${esc(changedUnits.length)}</span></div>
                    <div class="dh-impact-stat"><span class="telemetry-k">OpenAPI Breaking</span><span class="telemetry-v mono-num" style="color:${breaking.length > 0 ? 'var(--danger)' : 'inherit'};">${esc(breaking.length)}</span></div>
                    <div class="dh-impact-stat"><span class="telemetry-k">Impacted Reqs</span><span class="telemetry-v mono-num">${esc(reqs.length)}</span></div>
                    <div class="dh-impact-stat"><span class="telemetry-k">Code Symbols</span><span class="telemetry-v mono-num">${esc(symbols.length)}</span></div>
                    <div class="dh-impact-stat"><span class="telemetry-k">Cross-Source</span><span class="telemetry-v mono-num">${esc(crossContracts.length)}</span></div>
                    <div class="dh-impact-stat"><span class="telemetry-k">Test Intents</span><span class="telemetry-v mono-num">${esc(tests.length)}</span></div>
                </div>

                ${breaking.length > 0 ? `
                    <div class="alert-banner" style="border-left:3px solid var(--danger);background:var(--danger-tint);">
                        <div class="alert-banner-body" style="align-items:flex-start;">
                            <i class="fa-solid fa-triangle-exclamation" style="color:var(--danger);" aria-hidden="true"></i>
                            <div style="width:100%;">
                                <strong>OpenAPI Breaking Changes (${esc(breaking.length)})</strong>
                                <ul style="margin:0.35rem 0 0;padding-left:1.2rem;font-size:0.82rem;">
                                    ${breaking.map((c) => {
                                        const label = typeof c === 'string'
                                            ? c
                                            : `${c.method ? `${c.method.toUpperCase()} ` : ''}${c.path || c.endpoint || ''} — ${c.summary || c.reason || c.type || JSON.stringify(c)}`;
                                        return `<li><code class="code-font">${esc(label)}</code></li>`;
                                    }).join('')}
                                </ul>
                            </div>
                        </div>
                    </div>
                ` : ''}

                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:0.75rem;">
                    <div class="dh-impact-list">
                        <strong>Affected Requirements (${esc(reqs.length)})</strong>
                        ${reqs.length === 0 ? '<p class="field-hint">No anchored requirements affected.</p>' : `
                            <ul>
                                ${reqs.slice(0, 12).map((r) => {
                                    const rid = r.id || r.requirement_id || '';
                                    return `
                                        <li style="margin-bottom:0.25rem;">
                                            <code class="code-font">${esc(r.req_code || rid)}</code> — ${esc(r.title || '')}
                                            ${r.drifted || r.is_drifted ? '<span class="status-tag warning dh-tag-xs">Drifted</span>' : ''}
                                            ${rid ? `<button type="button" class="btn btn-secondary btn-sm" style="padding:0.1rem 0.4rem;font-size:0.72rem;margin-left:0.35rem;" data-ba-action="open-reanchor" data-req-id="${esc(rid)}">Re-anchor</button>` : ''}
                                        </li>
                                    `;
                                }).join('')}
                            </ul>
                        `}
                    </div>

                    <div class="dh-impact-list">
                        <strong>Affected Code Symbols &amp; Sources (${esc(symbols.length + crossContracts.length)})</strong>
                        ${symbols.length === 0 && crossContracts.length === 0 ? '<p class="field-hint">No impacted code symbols or cross-source contracts detected.</p>' : `
                            <ul>
                                ${symbols.slice(0, 10).map(s => `<li><code class="code-font">${esc(typeof s === 'string' ? s : (s.symbol || s.label || s.name || s.id || ''))}</code>${s?.source_id ? ` <span class="dh-source-pill">${esc(s.source_id)}</span>` : ''}${(s?.source_file || s?.file_path) ? ` <span class="field-hint">${esc(s.source_file || s.file_path)}</span>` : ''}</li>`).join('')}
                                ${crossContracts.slice(0, 8).map(c => `<li><span class="status-tag info dh-tag-xs">${esc(typeof c === 'string' ? 'affected_source' : (c.relation_type || 'cross-source'))}</span> <code class="code-font">${esc(typeof c === 'string' ? c : (c.target_source_id || c.source_id || c.summary || c.target_ref || JSON.stringify(c)))}</code></li>`).join('')}
                            </ul>
                        `}
                    </div>

                    <div class="dh-impact-list">
                        <strong>Impacted Test Intents (${esc(tests.length)})</strong>
                        ${tests.length === 0 ? '<p class="field-hint">No impacted test intents matched.</p>' : `
                            <ul>
                                ${tests.slice(0, 10).map(t => `<li><code class="code-font">${esc(typeof t === 'string' ? t : (t.intent_id || t.target_ref || t.id || t.label || t.title || t.name || ''))}</code>${t?.title || t?.source_file ? ` — ${esc(t.title || t.source_file)}` : ''}</li>`).join('')}
                            </ul>
                        `}
                    </div>
                </div>
            ` : ''}
        </div>
    `;
}

function renderRequirementsTableHtml(reqs) {
    if (state.loading) {
        return '<div class="card"><div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading requirements registry...</div></div>';
    }
    if (state.error) {
        return `<div class="card"><div class="alert-banner alert-warning"><div class="alert-banner-body"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i><div>${esc(state.error)}</div></div></div></div>`;
    }
    if (!reqs.length) {
        return `
            <div class="card dh-empty-state">
                <div class="dh-empty-icon"><i class="fa-solid fa-list-check" aria-hidden="true"></i></div>
                <h4>No matching requirements</h4>
                <p class="field-hint">Create a requirement manually or extract requirements &amp; Gherkin AC directly from an uploaded specification.</p>
                <div class="dh-empty-actions">
                    ${canWriteReqs() ? `
                        <button type="button" class="btn btn-primary btn-sm" data-ba-action="open-create">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> New Requirement
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" data-ba-action="open-extract">
                            <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Extract from Doc
                        </button>
                    ` : ''}
                </div>
            </div>
        `;
    }

    const canWrite = canWriteReqs();
    return `
        <div class="card" style="padding:0.5rem;">
            <div class="dh-table-wrap" style="overflow-x:auto;">
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Code</th>
                            <th>Requirement &amp; Gherkin AC</th>
                            <th>Priority</th>
                            <th>Status</th>
                            <th>Document Anchor</th>
                            <th>Links</th>
                            <th>Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${reqs.map((req) => {
                            const drifted = isRequirementDrifted(req);
                            const linksCount = getReqLinksCount(req);
                            const gherkin = String(req.gherkin_ac || '').trim();
                            const shortSha = req.unit_sha256 ? String(req.unit_sha256).slice(0, 8) : '';
                            return `
                                <tr>
                                    <td>
                                        <strong class="code-font">${esc(req.req_code || req.id)}</strong>
                                        <div class="field-hint" style="font-size:0.72rem;">${esc(req.req_type || 'functional')}</div>
                                    </td>
                                    <td style="min-width:260px;max-width:420px;">
                                        <div style="font-weight:600;">${esc(req.title || '')}</div>
                                        ${req.description ? `<div class="field-hint" style="margin-top:0.2rem;">${esc(String(req.description).slice(0, 140))}${String(req.description).length > 140 ? '…' : ''}</div>` : ''}
                                        ${gherkin ? `<pre style="margin:0.35rem 0 0;padding:0.4rem 0.55rem;font-size:0.74rem;max-height:110px;overflow:auto;background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--radius-sm);white-space:pre-wrap;">${esc(gherkin)}</pre>` : ''}
                                        ${req.owner ? `<div class="field-hint" style="margin-top:0.25rem;font-size:0.72rem;">Owner: <code class="code-font">${esc(req.owner)}</code></div>` : ''}
                                    </td>
                                    <td><span class="status-tag ${getPriorityTone(req.priority)}">${esc(req.priority || 'P1')}</span></td>
                                    <td>
                                        <span class="status-tag ${getStatusTone(req.status, false)}">${esc(req.status || 'draft')}</span>
                                        ${drifted ? '<div style="margin-top:0.25rem;"><span class="status-tag danger dh-tag-xs"><i class="fa-solid fa-link-slash" aria-hidden="true"></i> Drifted</span></div>' : ''}
                                    </td>
                                    <td>
                                        ${req.doc_key ? `
                                            <div style="display:flex;flex-direction:column;gap:0.2rem;">
                                                <span class="code-font" style="font-size:0.8rem;">${esc(req.doc_key)}</span>
                                                <div style="display:flex;gap:0.3rem;flex-wrap:wrap;align-items:center;">
                                                    ${req.doc_version ? `<span class="dh-ver-chip mono-num">${esc(req.doc_version)}</span>` : ''}
                                                    ${req.unit_index !== null && req.unit_index !== undefined ? `<span class="dh-source-pill mono-num">Unit #${esc(req.unit_index)}</span>` : ''}
                                                    ${shortSha ? `<span class="field-hint code-font" style="font-size:0.7rem;">${esc(shortSha)}</span>` : ''}
                                                </div>
                                            </div>
                                        ` : '<span class="field-hint">Unanchored</span>'}
                                    </td>
                                    <td class="mono-num">
                                        <span class="status-tag ${linksCount > 0 ? 'info' : 'muted'}">${esc(linksCount)} links</span>
                                    </td>
                                    <td>
                                        <div style="display:flex;gap:0.35rem;flex-wrap:wrap;">
                                            ${canWrite ? `
                                                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="open-edit" data-req-id="${esc(req.id)}" title="Edit requirement">
                                                    <i class="fa-solid fa-pen" aria-hidden="true"></i>
                                                </button>
                                                ${req.doc_key ? `
                                                    <button type="button" class="btn ${drifted ? 'btn-primary' : 'btn-secondary'} btn-sm" data-ba-action="open-reanchor" data-req-id="${esc(req.id)}" title="Re-anchor / Migrate links">
                                                        <i class="fa-solid fa-anchor" aria-hidden="true"></i>${drifted ? ' Re-anchor' : ''}
                                                    </button>
                                                ` : ''}
                                            ` : ''}
                                            <button type="button" class="btn btn-secondary btn-sm" data-ba-action="open-history" data-req-id="${esc(req.id)}" title="Revision history">
                                                <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i>
                                            </button>
                                            ${req.doc_key ? `
                                                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="open-doc-impact" data-doc-key="${esc(req.doc_key)}" title="Preview document impact">
                                                    <i class="fa-solid fa-burst" aria-hidden="true"></i>
                                                </button>
                                            ` : ''}
                                            ${canWrite ? `
                                                <button type="button" class="btn btn-danger btn-sm" data-ba-action="delete-req" data-req-id="${esc(req.id)}" title="Delete requirement">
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
        </div>
    `;
}

function renderMainView() {
    if (!hostContainer) return;
    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `
            <div class="card dh-empty-state">
                <div class="dh-empty-icon"><i class="fa-solid fa-lock" aria-hidden="true"></i></div>
                <h3>Restricted Workspace</h3>
                <p class="field-hint">BA Workspace is restricted to internal project collaborators.</p>
            </div>
        `;
        return;
    }

    const allReqs = Array.isArray(state.requirements) ? state.requirements : [];
    const filteredReqs = getFilteredRequirements();
    const driftedReqs = allReqs.filter(isRequirementDrifted);
    const docKeys = collectDocKeyOptions();
    const canWrite = canWriteReqs();

    hostContainer.innerHTML = `
        <div class="view-header dh-view-header">
            <div>
                <h2>BA Workspace &amp; Requirements Registry</h2>
                <p class="description-text">
                    Requirements &amp; Gherkin AC Registry for <code class="code-font">${esc(state.projectId)}</code>
                    ${state.sourceId ? ` · Source <code class="code-font">${esc(state.sourceId)}</code>` : ''}
                    · Branch <code class="code-font">${esc(effectiveBranch())}</code>
                </p>
            </div>
            <div class="dh-header-actions" style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                ${canWrite ? `
                    <button type="button" class="btn btn-primary btn-sm" data-ba-action="open-create">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> New Requirement
                    </button>
                    <div style="display:inline-flex;align-items:center;gap:0.35rem;flex-wrap:nowrap;">
                        <select id="baExtractionModeSelect" class="btn-sm" aria-label="Extraction Mode" title="Extraction Mode" style="width:auto;min-width:165px;flex:0 0 auto;">
                            ${EXTRACTION_MODES.map(m => `<option value="${esc(m.value)}"${state.extractMode === m.value ? ' selected' : ''}>${esc(m.label)}</option>`).join('')}
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" data-ba-action="open-extract">
                            <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Extract from Doc
                        </button>
                    </div>
                ` : ''}
                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="toggle-impact">
                    <i class="fa-solid fa-burst" aria-hidden="true"></i> Pre-Approval Impact Preview
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="goto-rtm">
                    <i class="fa-solid fa-table-cells" aria-hidden="true"></i> Open RTM
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-ba-action="refresh">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> Refresh
                </button>
            </div>
        </div>

        ${renderKpiStripHtml(allReqs)}

        ${driftedReqs.length > 0 ? `
            <div class="alert-banner alert-warning" style="margin-bottom:1rem;">
                <div class="alert-banner-body">
                    <i class="fa-solid fa-link-slash" aria-hidden="true"></i>
                    <div>
                        <strong>${esc(driftedReqs.length)} Drifted Requirement(s) Detected:</strong>
                        Source specifications were updated to a newer version. Re-anchor requirements to preserve all linked Code, API, Test, and UAT records.
                    </div>
                </div>
                <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                    <button type="button" class="btn btn-secondary btn-sm" data-ba-action="filter-drifted">
                        ${state.filters.driftedOnly ? 'Show All' : 'Show Drifted Only'}
                    </button>
                    ${canWrite ? `
                        <button type="button" class="btn btn-primary btn-sm" data-ba-action="open-reanchor" data-req-id="${esc(driftedReqs[0].id)}">
                            <i class="fa-solid fa-anchor" aria-hidden="true"></i> Re-anchor ${esc(driftedReqs[0].req_code || driftedReqs[0].id)}
                        </button>
                    ` : ''}
                </div>
            </div>
        ` : ''}

        ${renderExtractJobsBarHtml()}
        ${renderExtractBannerHtml()}
        ${renderImpactDrawerHtml()}

        <div class="card" style="margin-bottom:1rem;padding:0.75rem 0.85rem;">
            <div style="display:flex;gap:0.55rem;flex-wrap:wrap;align-items:center;">
                <div class="dh-search-input-wrap" style="flex:1 1 240px;min-width:200px;">
                    <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i>
                    <input type="search" id="baSearchInput" value="${esc(state.filters.q)}" placeholder="Filter by REQ code, title, Gherkin AC, owner..." aria-label="Search requirements">
                </div>
                <select id="baFilterPriority" aria-label="Filter by priority" style="width:auto;min-width:125px;flex:0 0 auto;">
                    <option value="">All Priorities</option>
                    ${PRIORITIES.map(p => `<option value="${esc(p)}"${state.filters.priority === p ? ' selected' : ''}>${esc(p)}</option>`).join('')}
                </select>
                <select id="baFilterStatus" aria-label="Filter by status" style="width:auto;min-width:135px;flex:0 0 auto;">
                    <option value="">All Statuses</option>
                    ${REQ_STATUSES.map(s => `<option value="${esc(s)}"${state.filters.status === s ? ' selected' : ''}>${esc(s)}</option>`).join('')}
                    <option value="drifted"${state.filters.status === 'drifted' ? ' selected' : ''}>drifted</option>
                </select>
                <select id="baFilterDocKey" aria-label="Filter by document key" style="width:auto;max-width:220px;min-width:165px;flex:0 1 auto;">
                    <option value="">All Documents</option>
                    ${docKeys.map(dk => `<option value="${esc(dk)}"${state.filters.docKey === dk ? ' selected' : ''}>${esc(dk)}</option>`).join('')}
                </select>
                <button type="button" class="btn btn-sm ${state.filters.driftedOnly ? 'btn-primary' : 'btn-secondary'}" data-ba-action="filter-drifted" style="flex:0 0 auto;">
                    <i class="fa-solid fa-anchor" aria-hidden="true"></i> Drifted (${esc(driftedReqs.length)})
                </button>
            </div>
        </div>

        <div id="baReqsTableWrap">
            ${renderRequirementsTableHtml(filteredReqs)}
        </div>
    `;
}

function updateRequirementsTableOnly() {
    const slot = hostContainer?.querySelector('#baReqsTableWrap');
    if (slot) {
        slot.innerHTML = renderRequirementsTableHtml(getFilteredRequirements());
    } else {
        renderMainView();
    }
}

// =========================================================================
// Data Loading
// =========================================================================

async function loadData() {
    if (PBWorkbench.isPortalOnly()) return;
    const seq = ++activeFetchSeq;
    state.loading = true;
    state.error = '';
    renderMainView();

    const proj = encodeURIComponent(state.projectId || 'default');
    const br = encodeURIComponent(effectiveBranch());
    const reqParams = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: effectiveBranch(),
        include_links: 'true'
    });
    const docParams = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: effectiveBranch(),
        status: 'all',
        include_shared: 'true'
    });

    const [reqRes, docsRes, srcRes] = await Promise.allSettled([
        PBWorkbench.apiJson(`/ba/requirements?${reqParams.toString()}`),
        PBWorkbench.apiJson(`/sources/documents?${docParams.toString()}`),
        PBWorkbench.apiJson(`/master/sources?project_id=${proj}&branch=${br}`)
    ]);

    if (seq !== activeFetchSeq) return;

    if (reqRes.status === 'fulfilled') {
        const val = reqRes.value;
        state.requirements = Array.isArray(val?.requirements)
            ? val.requirements
            : (Array.isArray(val?.items) ? val.items : (Array.isArray(val) ? val : []));
    } else {
        state.requirements = [];
        state.error = reqRes.reason?.message || 'Failed to load BA requirements.';
    }

    if (docsRes.status === 'fulfilled') {
        state.documents = Array.isArray(docsRes.value?.documents) ? docsRes.value.documents : [];
    }
    if (srcRes.status === 'fulfilled') {
        state.sources = Array.isArray(srcRes.value?.sources) ? srcRes.value.sources : [];
    }

    state.loading = false;
    renderMainView();
}

async function loadRequirements() {
    if (PBWorkbench.isPortalOnly()) return;
    const targetProject = state.projectId || 'default';
    const targetBranch = effectiveBranch();
    const reqParams = new URLSearchParams({
        project_id: targetProject,
        branch: targetBranch,
        include_links: 'true'
    });
    try {
        const val = await PBWorkbench.apiJson(`/ba/requirements?${reqParams.toString()}`);
        if (state.projectId !== targetProject || effectiveBranch() !== targetBranch) return;
        state.requirements = Array.isArray(val?.requirements)
            ? val.requirements
            : (Array.isArray(val?.items) ? val.items : (Array.isArray(val) ? val : []));
        state.error = '';
    } catch (err) {
        if (state.projectId !== targetProject) return;
        state.error = err?.message || 'Failed to load BA requirements.';
    }
    renderMainView();
}

async function loadExtractJobs() {
    if (!state.projectId || PBWorkbench.isPortalOnly()) return [];
    const targetProject = state.projectId || 'default';
    try {
        const res = await PBWorkbench.apiJson(`/ba/extract/jobs?project_id=${encodeURIComponent(targetProject)}`);
        if (state.projectId !== targetProject) return [];
        const jobs = Array.isArray(res?.jobs) ? res.jobs : [];
        state.extractJobs = jobs;
        patchExtractJobsBarDom();
        if (hasInFlightExtractJobs()) {
            ensureExtractJobPolling();
        } else {
            stopExtractJobPolling();
        }
        return jobs;
    } catch (_) {
        return [];
    }
}

async function pollExtractJobs() {
    state.extractPollTimer = null;
    if (extractPollInFlight) return;
    if (!isHostVisible() || PBWorkbench.isPortalOnly()) {
        stopExtractJobPolling();
        return;
    }
    const inFlight = (state.extractJobs || []).filter(
        (j) => j && !TERMINAL_EXTRACT_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
    if (inFlight.length === 0) return;

    extractPollInFlight = true;
    const targetProject = state.projectId || 'default';
    let shouldReloadReqs = false;

    try {
        const results = await Promise.allSettled(
            inFlight.map((job) => PBWorkbench.apiJson(
                `/ba/extract/jobs/${encodeURIComponent(job.job_id)}?project_id=${encodeURIComponent(targetProject)}`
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
                existing.doc_key = payload.doc_key || existing.doc_key;
                existing.doc_version = payload.doc_version || existing.doc_version;
                existing.extraction_mode = payload.extraction_mode || existing.extraction_mode;
                existing.error = payload.error || null;
                existing.updated_at = payload.updated_at || Date.now();
                if (payload.result) existing.result = payload.result;

                if (!TERMINAL_EXTRACT_JOB_STATUSES.has(prevStatus) && nextStatus === 'completed') {
                    const resObj = payload.result && typeof payload.result === 'object' ? payload.result : {};
                    const extractedList = Array.isArray(resObj.requirements)
                        ? resObj.requirements
                        : (Array.isArray(resObj.extracted) ? resObj.extracted : []);
                    const extractedCount = Number(resObj.extracted_count ?? resObj.count ?? extractedList.length ?? 0);
                    const createdCount = Number(resObj.created_count ?? extractedCount);
                    state.extractBanner = {
                        doc_key: existing.doc_key || '',
                        provider_used: resObj.provider_used || 'heuristic_local',
                        model_used: resObj.model_used || '',
                        extraction_mode_used: resObj.extraction_mode_used || existing.extraction_mode || state.extractMode,
                        units_processed: typeof resObj.units_processed === 'number' ? resObj.units_processed : undefined,
                        units_total: typeof resObj.units_total === 'number' ? resObj.units_total : undefined,
                        fallback_reason: resObj.fallback_reason || '',
                        extracted_count: extractedCount,
                        created_count: createdCount
                    };
                    PBWorkbench.showToast(
                        `Extraction completed for ${existing.doc_key || 'document'}: ${extractedCount} extracted (${createdCount} created).`,
                        'success'
                    );
                    shouldReloadReqs = true;
                } else if (!TERMINAL_EXTRACT_JOB_STATUSES.has(prevStatus) && nextStatus === 'cancelled') {
                    PBWorkbench.showToast('Background requirement extraction cancelled.', 'info');
                } else if (!TERMINAL_EXTRACT_JOB_STATUSES.has(prevStatus) && nextStatus === 'failed') {
                    PBWorkbench.showToast(
                        existing.error || existing.message || 'Background requirement extraction failed.',
                        'error'
                    );
                }
            } else if (outcome.status === 'rejected') {
                const errStatus = Number(outcome.reason?.status || 0);
                if (errStatus === 404) {
                    existing.status = 'failed';
                    existing.phase = 'failed';
                    existing.error = 'Extraction job no longer exists on server.';
                }
            }
        });
    } finally {
        extractPollInFlight = false;
    }

    if (shouldReloadReqs) {
        await loadRequirements();
    } else {
        patchExtractJobsBarDom();
    }

    if (hasInFlightExtractJobs() && isHostVisible()) {
        ensureExtractJobPolling();
    }
}

async function cancelExtractJob(jobId) {
    const jid = String(jobId || '').trim();
    if (!jid) return;
    const job = (state.extractJobs || []).find((j) => j && j.job_id === jid);
    if (job) {
        job.status = 'cancelling';
        job.phase = 'cancelling';
        job.message = 'Cancellation requested...';
        patchExtractJobsBarDom();
    }
    try {
        const res = await PBWorkbench.apiJson(
            `/ba/extract/jobs/${encodeURIComponent(jid)}/cancel?project_id=${encodeURIComponent(state.projectId || 'default')}`,
            { method: 'POST' }
        );
        const nextStatus = String(res?.status || 'cancelling').toLowerCase();
        if (job) {
            job.status = nextStatus;
            if (nextStatus === 'cancelled') {
                job.phase = 'cancelled';
                job.message = 'Cancelled by user';
            }
        }
        PBWorkbench.showToast(
            nextStatus === 'cancelled'
                ? 'Requirement extraction job cancelled.'
                : 'Stop requested — cancelling extraction job...',
            'info'
        );
        patchExtractJobsBarDom();
        if (hasInFlightExtractJobs()) ensureExtractJobPolling();
    } catch (err) {
        if (job && job.status === 'cancelling') {
            job.status = 'running';
            job.phase = 'running';
        }
        patchExtractJobsBarDom();
        PBWorkbench.showToast(err?.message || 'Failed to cancel extraction job.', 'error');
    }
}

async function fetchDocVersions(docKey) {
    if (!docKey) return [];
    const params = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: effectiveBranch()
    });
    if (state.sourceId) params.set('source_id', state.sourceId);
    try {
        const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(docKey)}/versions?${params.toString()}`);
        return Array.isArray(data?.versions) ? data.versions : [];
    } catch (_) {
        return [];
    }
}

async function runImpactPreview(docKey) {
    const dk = docKey || state.impactDocKey;
    if (!dk) {
        PBWorkbench.showToast('Select a document key to analyze impact.', 'warning');
        return;
    }

    state.impactOpen = true;
    state.impactDocKey = dk;
    state.impactLoading = true;
    state.impactError = '';
    renderMainView();

    try {
        if (!state.impactVersions.length || state.impactVersions[0]?.doc_key !== dk) {
            state.impactVersions = await fetchDocVersions(dk);
            if (state.impactVersions.length >= 2) {
                state.impactToVersion = state.impactToVersion || state.impactVersions[0]?.version || 'v2';
                state.impactFromVersion = state.impactFromVersion || state.impactVersions[1]?.version || 'v1';
            } else if (state.impactVersions.length === 1) {
                state.impactToVersion = state.impactVersions[0]?.version || 'v1';
                state.impactFromVersion = state.impactVersions[0]?.version || 'v1';
            }
        }

        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: effectiveBranch()
        });
        if (state.impactFromVersion) params.set('from_version', state.impactFromVersion);
        if (state.impactToVersion) params.set('to_version', state.impactToVersion);
        if (state.sourceId) params.set('source_id', state.sourceId);

        state.impactData = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(dk)}/impact?${params.toString()}`);
    } catch (err) {
        state.impactData = null;
        state.impactError = err?.message || 'Impact preview unavailable for this document version.';
    } finally {
        state.impactLoading = false;
        renderMainView();
    }
}

// =========================================================================
// Modals (Create/Edit REQ, Extract from Doc, Re-anchor, Revision History)
// =========================================================================

function getActionDialog() {
    let dialog = document.getElementById(MODAL_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = MODAL_ID;
        dialog.className = 'wb-dialog wb-dialog-lg';
        dialog.setAttribute('aria-label', 'BA Workspace Action');
        document.body.appendChild(dialog);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) dialog.close();
        });
    }
    return dialog;
}

function openRequirementModal(existingReq = null) {
    const dialog = getActionDialog();
    const isEdit = Boolean(existingReq);
    const docKeys = collectDocKeyOptions();
    const srcOptions = [
        '__shared__',
        '__default__',
        ...(state.sources || []).map(s => s.source_id).filter(Boolean)
    ];

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-list-check" aria-hidden="true"></i> ${isEdit ? `Edit ${esc(existingReq.req_code || existingReq.id)}` : 'Create Requirement & Gherkin AC'}</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="baModalCloseBtn">Close</button>
        </div>
        <form id="baReqForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReqCode">Requirement Code (e.g. REQ-001)</label>
                    <input type="text" id="baReqCode" value="${esc(existingReq?.req_code || '')}" placeholder="Auto-generated if blank">
                </div>
                <div class="form-group">
                    <label for="baReqType">Type</label>
                    <select id="baReqType">
                        ${REQ_TYPES.map(t => `<option value="${esc(t)}"${(existingReq?.req_type || 'functional') === t ? ' selected' : ''}>${esc(t)}</option>`).join('')}
                    </select>
                </div>
            </div>

            <div class="form-group">
                <label for="baReqTitle">Title</label>
                <input type="text" id="baReqTitle" required value="${esc(existingReq?.title || '')}" placeholder="e.g. Enforce idempotency key on payment checkout">
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReqPriority">Priority</label>
                    <select id="baReqPriority">
                        ${PRIORITIES.map(p => `<option value="${esc(p)}"${(existingReq?.priority || 'P1') === p ? ' selected' : ''}>${esc(p)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="baReqStatus">Status</label>
                    <select id="baReqStatus">
                        ${REQ_STATUSES.map(s => `<option value="${esc(s)}"${(existingReq?.status || 'draft') === s ? ' selected' : ''}>${esc(s)}</option>`).join('')}
                    </select>
                </div>
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReqDocKey">Anchored Document Key</label>
                    <input type="text" id="baReqDocKey" list="baDocKeysDatalist" value="${esc(existingReq?.doc_key || state.filters.docKey || '')}" placeholder="e.g. payment-srs">
                    <datalist id="baDocKeysDatalist">
                        ${docKeys.map(dk => `<option value="${esc(dk)}"></option>`).join('')}
                    </datalist>
                </div>
                <div class="form-group">
                    <label for="baReqDocVersion">Doc Version</label>
                    <input type="text" id="baReqDocVersion" value="${esc(existingReq?.doc_version || '')}" placeholder="e.g. v1">
                </div>
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReqUnitIndex">Unit Index</label>
                    <input type="number" id="baReqUnitIndex" min="0" value="${existingReq?.unit_index !== null && existingReq?.unit_index !== undefined ? esc(existingReq.unit_index) : ''}" placeholder="e.g. 2">
                </div>
                <div class="form-group">
                    <label for="baReqSourceId">Source ID</label>
                    <input type="text" id="baReqSourceId" list="baSourcesDatalist" value="${esc(existingReq?.source_id || state.sourceId || '__shared__')}">
                    <datalist id="baSourcesDatalist">
                        ${Array.from(new Set(srcOptions)).map(s => `<option value="${esc(s)}"></option>`).join('')}
                    </datalist>
                </div>
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReqOwner">Owner</label>
                    <input type="text" id="baReqOwner" value="${esc(existingReq?.owner || '')}" placeholder="e.g. ba_linh">
                </div>
                <div class="form-group">
                    <label for="baReqParentId">Parent Requirement ID (Optional)</label>
                    <input type="text" id="baReqParentId" value="${esc(existingReq?.parent_req_id || '')}" placeholder="Parent REQ ID if split">
                </div>
            </div>

            <div class="form-group">
                <label for="baReqDesc">Description</label>
                <textarea id="baReqDesc" rows="2" placeholder="Business rationale, constraints, or scope notes...">${esc(existingReq?.description || '')}</textarea>
            </div>

            <div class="form-group">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;margin-bottom:0.3rem;">
                    <label for="baReqGherkin" style="margin:0;">Gherkin Acceptance Criteria (EN / VI / JA)</label>
                    <div style="display:flex;gap:0.35rem;">
                        <button type="button" class="btn btn-secondary btn-sm" data-gherkin-lang="en">EN Given/When/Then</button>
                        <button type="button" class="btn btn-secondary btn-sm" data-gherkin-lang="vi">VI Cho/Khi/Thì</button>
                        <button type="button" class="btn btn-secondary btn-sm" data-gherkin-lang="ja">JA 前提/もし/ならば</button>
                    </div>
                </div>
                <textarea id="baReqGherkin" rows="5" class="code-font" placeholder="Given ...\nWhen ...\nThen ...">${esc(existingReq?.gherkin_ac || '')}</textarea>
            </div>

            ${isEdit ? `
                <div class="form-group">
                    <label for="baReqChangeReason">Change Reason (Revision Log)</label>
                    <input type="text" id="baReqChangeReason" value="" placeholder="Describe why this requirement changed">
                </div>
            ` : ''}

            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="baModalCancelBtn">Cancel</button>
                <button type="submit" class="btn btn-primary" id="baReqSubmitBtn">
                    <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${isEdit ? 'Save Changes' : 'Create Requirement'}
                </button>
            </div>
        </form>
    `;

    dialog.querySelector('#baModalCloseBtn').addEventListener('click', () => dialog.close());
    dialog.querySelector('#baModalCancelBtn').addEventListener('click', () => dialog.close());
    dialog.querySelectorAll('[data-gherkin-lang]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const lang = btn.getAttribute('data-gherkin-lang');
            const ta = dialog.querySelector('#baReqGherkin');
            if (!ta || !GHERKIN_SNIPPETS[lang]) return;
            ta.value = ta.value.trim() ? `${ta.value.trim()}\n\n${GHERKIN_SNIPPETS[lang]}` : GHERKIN_SNIPPETS[lang];
        });
    });

    dialog.querySelector('#baReqForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#baReqSubmitBtn');
        btn.disabled = true;

        const val = (id) => dialog.querySelector(`#${id}`)?.value?.trim() || '';
        const unitRaw = val('baReqUnitIndex');
        const payload = {
            project_id: state.projectId || 'default',
            branch: effectiveBranch(),
            title: val('baReqTitle'),
            req_type: val('baReqType') || 'functional',
            priority: val('baReqPriority') || 'P1',
            status: val('baReqStatus') || 'draft',
            source_id: val('baReqSourceId') || '__shared__',
            description: val('baReqDesc'),
            gherkin_ac: dialog.querySelector('#baReqGherkin')?.value || ''
        };
        if (val('baReqCode')) payload.req_code = val('baReqCode');
        if (val('baReqDocKey')) payload.doc_key = val('baReqDocKey');
        if (val('baReqDocVersion')) payload.doc_version = val('baReqDocVersion');
        if (unitRaw !== '') payload.unit_index = Number(unitRaw);
        if (val('baReqOwner')) payload.owner = val('baReqOwner');
        if (val('baReqParentId')) payload.parent_req_id = val('baReqParentId');
        if (isEdit && val('baReqChangeReason')) payload.change_reason = val('baReqChangeReason');

        try {
            if (isEdit) {
                await PBWorkbench.apiJson(`/ba/requirements/${encodeURIComponent(existingReq.id)}`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                PBWorkbench.showToast(`Updated ${existingReq.req_code || existingReq.id}.`, 'success');
            } else {
                await PBWorkbench.apiJson('/ba/requirements', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                PBWorkbench.showToast('Requirement created.', 'success');
            }
            dialog.close();
            await loadData();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to save requirement.', 'error');
        } finally {
            btn.disabled = false;
        }
    });

    if (!dialog.open && typeof dialog.showModal === 'function') {
        dialog.showModal();
    }
}

async function openExtractModal() {
    const dialog = getActionDialog();
    const docKeys = collectDocKeyOptions();
    const initialDoc = state.filters.docKey || docKeys[0] || '';

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Extract Requirements from Specification</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="baModalCloseBtn">Close</button>
        </div>
        <p class="field-hint">Parses Gherkin scenarios (EN/VI/JA), REQ-* statements, or legacy narrative user manuals (LLM mode) into anchored REQ-* records.</p>
        <form id="baExtractForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baExtDocKey">Document Key</label>
                    <select id="baExtDocKey" required>
                        <option value="">Select a document...</option>
                        ${docKeys.map(dk => `<option value="${esc(dk)}"${dk === initialDoc ? ' selected' : ''}>${esc(dk)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="baExtVersion">Document Version</label>
                    <select id="baExtVersion">
                        <option value="">Latest active/draft</option>
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baExtMode">Extraction Mode</label>
                    <select id="baExtMode">
                        ${EXTRACTION_MODES.map(m => `<option value="${esc(m.value)}"${state.extractMode === m.value ? ' selected' : ''}>${esc(m.label)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="baExtMaxUnits">Max Units (1–100)</label>
                    <input type="number" id="baExtMaxUnits" min="1" max="100" value="25">
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baExtLang">Language Hint</label>
                    <select id="baExtLang">
                        <option value="auto">Auto-detect (EN / VI / JA)</option>
                        <option value="en">English (Given / When / Then)</option>
                        <option value="vi">Vietnamese (Cho / Khi / Thì)</option>
                        <option value="ja">Japanese (前提 / もし / ならば)</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="baExtPriority">Default Priority</label>
                    <select id="baExtPriority">
                        ${PRIORITIES.map(p => `<option value="${esc(p)}"${p === 'P1' ? ' selected' : ''}>${esc(p)}</option>`).join('')}
                    </select>
                </div>
            </div>
            <div class="form-group" style="margin-top:0.25rem;">
                <label style="display:inline-flex;align-items:center;gap:0.45rem;cursor:pointer;font-weight:500;">
                    <input type="checkbox" id="baExtBackground" checked>
                    <span>Run in background (non-blocking, cancellable)</span>
                </label>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="baModalCancelBtn">Cancel</button>
                <button type="submit" class="btn btn-primary" id="baExtSubmitBtn">
                    <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Extract Requirements
                </button>
            </div>
        </form>
    `;

    dialog.querySelector('#baModalCloseBtn').addEventListener('click', () => dialog.close());
    dialog.querySelector('#baModalCancelBtn').addEventListener('click', () => dialog.close());

    const docSelect = dialog.querySelector('#baExtDocKey');
    const verSelect = dialog.querySelector('#baExtVersion');

    const populateVersions = async (dk) => {
        if (!dk) {
            verSelect.innerHTML = '<option value="">Latest</option>';
            return;
        }
        const versions = await fetchDocVersions(dk);
        verSelect.innerHTML = versions.length > 0
            ? versions.map((v, idx) => `<option value="${esc(v.version)}"${idx === 0 ? ' selected' : ''}>${esc(v.version)} (${esc(v.status || '')})</option>`).join('')
            : '<option value="v1">v1 (default)</option>';
    };

    docSelect.addEventListener('change', () => populateVersions(docSelect.value));
    if (initialDoc) populateVersions(initialDoc);

    dialog.querySelector('#baExtractForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const dk = docSelect.value.trim();
        if (!dk) {
            PBWorkbench.showToast('Please select a document key.', 'warning');
            return;
        }
        const btn = dialog.querySelector('#baExtSubmitBtn');
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Extracting...';

        const rawMode = String(dialog.querySelector('#baExtMode')?.value || state.extractMode || 'auto').trim().toLowerCase();
        const extractionMode = EXTRACTION_MODES.some(m => m.value === rawMode) ? rawMode : 'auto';
        state.extractMode = extractionMode;
        const quickModeSelect = hostContainer?.querySelector('#baExtractionModeSelect');
        if (quickModeSelect) quickModeSelect.value = extractionMode;
        const parsedMaxUnits = Number.parseInt(dialog.querySelector('#baExtMaxUnits')?.value || '25', 10);
        const maxUnits = Number.isFinite(parsedMaxUnits) ? Math.max(1, Math.min(100, parsedMaxUnits)) : 25;

        const backgroundEl = dialog.querySelector('#baExtBackground');
        const payload = {
            project_id: state.projectId || 'default',
            branch: effectiveBranch(),
            doc_key: dk,
            extraction_mode: extractionMode,
            max_units: maxUnits,
            unit_offset: 0,
            language: dialog.querySelector('#baExtLang')?.value || 'auto',
            default_priority: dialog.querySelector('#baExtPriority')?.value || 'P1',
            background: Boolean(backgroundEl?.checked)
        };
        const ver = verSelect.value.trim();
        if (ver) {
            payload.version = ver;
            payload.doc_version = ver;
        }
        if (state.sourceId) payload.source_id = state.sourceId;

        try {
            const res = await PBWorkbench.apiJson('/ba/requirements/extract-from-doc', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (res?.job_id) {
                dialog.close();
                upsertExtractJob({
                    job_id: res.job_id,
                    project_id: res.project_id || state.projectId || 'default',
                    branch: effectiveBranch(),
                    doc_key: res.doc_key || dk,
                    doc_version: ver || '',
                    extraction_mode: extractionMode,
                    status: res.status || 'queued',
                    progress: Number(res.progress ?? 0),
                    phase: res.phase || 'queued',
                    message: res.message || 'Extraction queued in background.',
                    created_at: Date.now()
                });
                PBWorkbench.showToast('Requirement extraction queued in background.', 'info');
                patchExtractJobsBarDom();
                ensureExtractJobPolling();
                return;
            }
            const extractedList = Array.isArray(res?.requirements)
                ? res.requirements
                : (Array.isArray(res?.extracted) ? res.extracted : []);
            const extractedCount = res?.extracted_count ?? res?.count ?? extractedList.length;
            state.extractBanner = {
                doc_key: dk,
                provider_used: res?.provider_used || 'heuristic_local',
                model_used: res?.model_used || '',
                extraction_mode_used: res?.extraction_mode_used || extractionMode,
                units_processed: typeof res?.units_processed === 'number' ? res.units_processed : undefined,
                units_total: typeof res?.units_total === 'number' ? res.units_total : undefined,
                fallback_reason: res?.fallback_reason || '',
                extracted_count: extractedCount,
                created_count: typeof res?.created_count === 'number' ? res.created_count : undefined
            };
            dialog.close();
            PBWorkbench.showToast(`Extracted ${state.extractBanner.extracted_count} requirement(s) from ${dk}.`, 'success');
            await loadData();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to extract requirements.', 'error');
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Extract Requirements';
        }
    });

    if (!dialog.open && typeof dialog.showModal === 'function') {
        dialog.showModal();
    }
}

async function openReanchorModal(req) {
    if (!req) return;
    const dialog = getActionDialog();
    const docKey = req.doc_key || '';
    const versions = docKey ? await fetchDocVersions(docKey) : [];
    const latestVer = versions[0]?.version || '';
    const linksCount = getReqLinksCount(req);

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-anchor" aria-hidden="true"></i> Re-anchor / Migrate Links: <span class="code-font">${esc(req.req_code || req.id)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="baModalCloseBtn">Close</button>
        </div>
        <div class="alert-banner" style="background:var(--info-tint);border-left:3px solid var(--info);">
            <div class="alert-banner-body">
                <i class="fa-solid fa-link" aria-hidden="true"></i>
                <div>
                    Current anchor: <code class="code-font">${esc(docKey || 'none')}</code> @ <code class="code-font">${esc(req.doc_version || '—')}</code>
                    (Unit #${esc(req.unit_index ?? '—')}). Re-anchoring preserves <strong>100% of ${esc(linksCount)} existing requirement link(s)</strong> (Code, API, Test, UAT).
                </div>
            </div>
        </div>
        <form id="baReanchorForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReanchorVer">Target Document Version</label>
                    <select id="baReanchorVer" required>
                        ${versions.length === 0
                            ? `<option value="${esc(req.doc_version || 'v2')}">${esc(req.doc_version || 'v2')}</option>`
                            : versions.map(v => `<option value="${esc(v.version)}"${v.version === latestVer ? ' selected' : ''}>${esc(v.version)} (${esc(v.status || '')})</option>`).join('')
                        }
                    </select>
                </div>
                <div class="form-group">
                    <label for="baReanchorUnitSelect">Select Target Document Unit</label>
                    <select id="baReanchorUnitSelect">
                        <option value="">Loading units...</option>
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="baReanchorUnitIdx">New Unit Index</label>
                    <input type="number" id="baReanchorUnitIdx" min="0" value="${req.unit_index !== null && req.unit_index !== undefined ? esc(req.unit_index) : '0'}" required>
                </div>
                <div class="form-group">
                    <label for="baReanchorUnitSha">New Unit SHA-256 (Optional)</label>
                    <input type="text" id="baReanchorUnitSha" value="${esc(req.unit_sha256 || '')}" placeholder="Auto-filled when picking a unit">
                </div>
            </div>
            <div class="form-group">
                <label for="baReanchorReason">Migration / Re-anchor Reason</label>
                <input type="text" id="baReanchorReason" value="Re-anchored to updated specification section" required>
            </div>
            <div id="baReanchorUnitPreview" style="max-height:160px;overflow:auto;border:1px solid var(--border-subtle);border-radius:var(--radius-sm);padding:0.55rem;background:var(--bg-canvas);font-size:0.8rem;"></div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="baModalCancelBtn">Cancel</button>
                <button type="submit" class="btn btn-primary" id="baReanchorSubmitBtn">
                    <i class="fa-solid fa-anchor" aria-hidden="true"></i> Re-anchor &amp; Migrate Links
                </button>
            </div>
        </form>
    `;

    dialog.querySelector('#baModalCloseBtn').addEventListener('click', () => dialog.close());
    dialog.querySelector('#baModalCancelBtn').addEventListener('click', () => dialog.close());

    const verSelect = dialog.querySelector('#baReanchorVer');
    const unitSelect = dialog.querySelector('#baReanchorUnitSelect');
    const unitIdxInput = dialog.querySelector('#baReanchorUnitIdx');
    const unitShaInput = dialog.querySelector('#baReanchorUnitSha');
    const unitPreview = dialog.querySelector('#baReanchorUnitPreview');
    let loadedUnits = [];

    const loadTargetUnits = async (ver) => {
        if (!docKey || !ver) {
            unitSelect.innerHTML = '<option value="">Manual unit entry</option>';
            unitPreview.textContent = 'Enter target unit index manually.';
            return;
        }
        try {
            const p = new URLSearchParams({
                project_id: state.projectId || 'default',
                branch: effectiveBranch(),
                format: 'units',
                unit_offset: '0',
                unit_limit: '100'
            });
            if (state.sourceId) p.set('source_id', state.sourceId);
            const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(docKey)}/versions/${encodeURIComponent(ver)}/content?${p.toString()}`);
            loadedUnits = Array.isArray(data?.units) ? data.units : [];
            if (loadedUnits.length === 0) {
                unitSelect.innerHTML = '<option value="">No units returned (enter index manually)</option>';
                unitPreview.textContent = 'No unit breakdown available.';
                return;
            }
            unitSelect.innerHTML = [
                '<option value="">Pick target unit...</option>',
                ...loadedUnits.map(u => `<option value="${esc(u.unit_index)}"${String(u.unit_index) === String(req.unit_index) ? ' selected' : ''}>Unit #${esc(u.unit_index)}: ${esc(u.unit_title || u.title || String(u.markdown_text || '').slice(0, 50))}</option>`)
            ].join('');
            const current = loadedUnits.find(u => String(u.unit_index) === String(unitIdxInput.value)) || loadedUnits[0];
            if (current) {
                unitIdxInput.value = String(current.unit_index ?? 0);
                if (current.unit_sha256) unitShaInput.value = String(current.unit_sha256);
                unitPreview.innerHTML = PBWorkbench.renderSafeMarkdown(current.markdown_text || current.text || '');
            }
        } catch (_) {
            unitSelect.innerHTML = '<option value="">Enter unit index manually</option>';
            unitPreview.textContent = 'Unit preview unavailable.';
        }
    };

    verSelect.addEventListener('change', () => loadTargetUnits(verSelect.value));
    unitSelect.addEventListener('change', () => {
        const picked = loadedUnits.find(u => String(u.unit_index) === unitSelect.value);
        if (picked) {
            unitIdxInput.value = String(picked.unit_index ?? 0);
            unitShaInput.value = String(picked.unit_sha256 || '');
            unitPreview.innerHTML = PBWorkbench.renderSafeMarkdown(picked.markdown_text || picked.text || '');
        }
    });
    if (verSelect.value) loadTargetUnits(verSelect.value);

    dialog.querySelector('#baReanchorForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#baReanchorSubmitBtn');
        btn.disabled = true;
        const targetVer = verSelect.value.trim();
        const targetIdx = Number(unitIdxInput.value);
        const targetSha = unitShaInput.value.trim();
        const reason = dialog.querySelector('#baReanchorReason')?.value?.trim() || 'Re-anchored to updated version';

        const payload = {
            project_id: state.projectId || 'default',
            branch: effectiveBranch(),
            doc_key: docKey,
            doc_version: targetVer,
            new_doc_version: targetVer,
            unit_index: targetIdx,
            new_unit_index: targetIdx,
            change_reason: reason
        };
        if (targetSha) {
            payload.unit_sha256 = targetSha;
            payload.new_unit_sha256 = targetSha;
        }

        try {
            await PBWorkbench.apiJson(`/ba/requirements/${encodeURIComponent(req.id)}/reanchor`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            dialog.close();
            PBWorkbench.showToast(`Re-anchored ${req.req_code || req.id} to ${targetVer} (links preserved).`, 'success');
            await loadData();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to re-anchor requirement.', 'error');
        } finally {
            btn.disabled = false;
        }
    });

    if (!dialog.open && typeof dialog.showModal === 'function') {
        dialog.showModal();
    }
}

async function openRevisionHistoryModal(req) {
    if (!req) return;
    const dialog = getActionDialog();
    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i> Revision History: <span class="code-font">${esc(req.req_code || req.id)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="baModalCloseBtn">Close</button>
        </div>
        <div id="baHistoryBody"><div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading revisions...</div></div>
        <div class="dialog-actions">
            <button type="button" class="btn btn-secondary" id="baModalDoneBtn">Close</button>
        </div>
    `;
    dialog.querySelector('#baModalCloseBtn').addEventListener('click', () => dialog.close());
    dialog.querySelector('#baModalDoneBtn').addEventListener('click', () => dialog.close());

    if (!dialog.open && typeof dialog.showModal === 'function') {
        dialog.showModal();
    }

    const body = dialog.querySelector('#baHistoryBody');
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: effectiveBranch()
        });
        let revisions = [];
        try {
            const res = await PBWorkbench.apiJson(`/ba/requirements/${encodeURIComponent(req.id)}/revisions?${params.toString()}`);
            revisions = Array.isArray(res?.revisions) ? res.revisions : (Array.isArray(res) ? res : []);
        } catch (err) {
            if (err?.status === 404) {
                const detail = await PBWorkbench.apiJson(`/ba/requirements/${encodeURIComponent(req.id)}?${params.toString()}`);
                revisions = Array.isArray(detail?.revisions) ? detail.revisions : [];
            } else {
                throw err;
            }
        }

        if (revisions.length === 0) {
            body.innerHTML = '<div class="placeholder-item">No revision records recorded for this requirement yet.</div>';
            return;
        }

        body.innerHTML = `
            <div style="max-height:420px;overflow:auto;">
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Rev</th>
                            <th>Anchor</th>
                            <th>Title &amp; Gherkin AC</th>
                            <th>Change Reason</th>
                            <th>By / Time</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${revisions.map(rev => `
                            <tr>
                                <td class="mono-num"><strong>#${esc(rev.revision_no ?? '')}</strong></td>
                                <td class="code-font" style="font-size:0.78rem;">
                                    ${esc(rev.doc_key || '—')} ${esc(rev.doc_version || '')}
                                    ${rev.unit_index !== null && rev.unit_index !== undefined ? `· Unit #${esc(rev.unit_index)}` : ''}
                                    ${rev.unit_sha256 ? `<div class="field-hint">${esc(String(rev.unit_sha256).slice(0, 10))}</div>` : ''}
                                </td>
                                <td>
                                    <div style="font-weight:600;">${esc(rev.title || '')}</div>
                                    ${rev.gherkin_ac ? `<pre style="margin:0.25rem 0 0;font-size:0.72rem;white-space:pre-wrap;">${esc(rev.gherkin_ac)}</pre>` : ''}
                                </td>
                                <td>${esc(rev.change_reason || '—')}</td>
                                <td style="font-size:0.76rem;">
                                    <code class="code-font">${esc(rev.changed_by || 'system')}</code>
                                    <div class="field-hint mono-num">${esc(formatTs(rev.created_at))}</div>
                                </td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            </div>
        `;
    } catch (err) {
        body.innerHTML = `<div class="alert-banner alert-warning"><div class="alert-banner-body"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i><div>${esc(err?.message || 'Failed to load revision history.')}</div></div></div>`;
    }
}

// =========================================================================
// Container Event Binding & Lifecycle
// =========================================================================

function bindContainerEvents(container) {
    container.addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-ba-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-ba-action');
        const reqId = btn.getAttribute('data-req-id');
        const req = reqId ? state.requirements.find(r => String(r.id) === String(reqId)) : null;

        if (action === 'refresh') {
            await loadData();
        } else if (action === 'goto-rtm') {
            PBWorkbench.navigateTo('/app/ba/rtm');
        } else if (action === 'open-create') {
            openRequirementModal(null);
        } else if (action === 'open-edit' && req) {
            openRequirementModal(req);
        } else if (action === 'open-extract') {
            await openExtractModal();
        } else if (action === 'open-reanchor' && req) {
            await openReanchorModal(req);
        } else if (action === 'open-history' && req) {
            await openRevisionHistoryModal(req);
        } else if (action === 'dismiss-extract-banner') {
            state.extractBanner = null;
            renderMainView();
        } else if (action === 'cancel-extract-job') {
            const jobId = btn.getAttribute('data-job-id');
            if (jobId) await cancelExtractJob(jobId);
        } else if (action === 'dismiss-extract-job') {
            const jobId = btn.getAttribute('data-job-id');
            if (jobId) state.dismissedExtractJobIds.add(jobId);
            patchExtractJobsBarDom();
        } else if (action === 'filter-drifted') {
            state.filters.driftedOnly = !state.filters.driftedOnly;
            renderMainView();
        } else if (action === 'toggle-impact') {
            state.impactOpen = !state.impactOpen;
            if (state.impactOpen && !state.impactDocKey) {
                const keys = collectDocKeyOptions();
                if (keys.length > 0) {
                    await runImpactPreview(keys[0]);
                    return;
                }
            }
            renderMainView();
        } else if (action === 'close-impact') {
            state.impactOpen = false;
            renderMainView();
        } else if (action === 'open-doc-impact') {
            const dk = btn.getAttribute('data-doc-key');
            state.impactVersions = [];
            state.impactFromVersion = '';
            state.impactToVersion = '';
            await runImpactPreview(dk);
        } else if (action === 'run-impact') {
            const dk = container.querySelector('#baImpactDocSelect')?.value || state.impactDocKey;
            state.impactFromVersion = container.querySelector('#baImpactFromVer')?.value || '';
            state.impactToVersion = container.querySelector('#baImpactToVer')?.value || '';
            await runImpactPreview(dk);
        } else if (action === 'delete-req' && req) {
            const confirmed = await PBWorkbench.confirmAction({
                title: `Delete ${req.req_code || req.id}?`,
                message: 'This will remove the requirement and its links from this branch.',
                confirmLabel: 'Delete Requirement',
                danger: true
            });
            if (!confirmed) return;
            try {
                const p = new URLSearchParams({
                    project_id: state.projectId || 'default',
                    branch: effectiveBranch()
                });
                await PBWorkbench.apiJson(`/ba/requirements/${encodeURIComponent(req.id)}?${p.toString()}`, {
                    method: 'DELETE'
                });
                PBWorkbench.showToast(`Deleted ${req.req_code || req.id}.`, 'success');
                await loadData();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to delete requirement.', 'error');
            }
        }
    });

    container.addEventListener('change', async (e) => {
        if (e.target.id === 'baExtractionModeSelect') {
            const rawMode = String(e.target.value || 'auto').trim().toLowerCase();
            state.extractMode = EXTRACTION_MODES.some(m => m.value === rawMode) ? rawMode : 'auto';
        } else if (e.target.id === 'baFilterPriority') {
            state.filters.priority = e.target.value;
            renderMainView();
        } else if (e.target.id === 'baFilterStatus') {
            state.filters.status = e.target.value;
            renderMainView();
        } else if (e.target.id === 'baFilterDocKey') {
            state.filters.docKey = e.target.value;
            renderMainView();
        } else if (e.target.id === 'baImpactDocSelect') {
            state.impactDocKey = e.target.value;
            state.impactVersions = [];
            state.impactFromVersion = '';
            state.impactToVersion = '';
            if (state.impactDocKey) {
                await runImpactPreview(state.impactDocKey);
            } else {
                state.impactData = null;
                renderMainView();
            }
        }
    });

    container.addEventListener('input', (e) => {
        if (e.target.id === 'baSearchInput') {
            state.filters.q = e.target.value || '';
            updateRequirementsTableOnly();
        }
    });
}

async function onActivate(payload = {}) {
    bindLifecycleCleanup();
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindContainerEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('baWorkspaceTab');
        if (hostContainer) bindContainerEvents(hostContainer);
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx.projectId || 'default';
    const nextSrc = ctx.sourceId || '';
    const nextBr = ctx.branch || 'main';
    const ctxChanged = (
        state.projectId !== nextProj ||
        state.sourceId !== nextSrc ||
        state.branch !== nextBr
    );

    if (ctxChanged) {
        stopExtractJobPolling();
        state.extractJobs = [];
        state.dismissedExtractJobIds.clear();
    }

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;

    if (ctxChanged || contextDirty || state.requirements.length === 0) {
        contextDirty = false;
        await loadData();
    } else {
        renderMainView();
    }
    await loadExtractJobs();
}

export async function init({ container } = {}) {
    bindLifecycleCleanup();
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('baWorkspaceTab');
        if (hostContainer) {
            bindContainerEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('baWorkspaceTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const tabEl = hostContainer || document.getElementById('baWorkspaceTab');
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';

    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) {
        return;
    }

    stopExtractJobPolling();
    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.extractJobs = [];
    state.dismissedExtractJobIds.clear();
    state.impactData = null;
    state.impactVersions = [];

    if (tabEl && tabEl.classList.contains('active')) {
        loadData().then(() => loadExtractJobs());
    } else {
        contextDirty = true;
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || document.getElementById('baWorkspaceTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderMainView();
    }
});

export default {
    init,
    onActivate
};
