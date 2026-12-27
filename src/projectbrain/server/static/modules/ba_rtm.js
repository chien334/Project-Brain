/**
 * ProjectBrain v3.1 — Interactive Requirements Traceability Matrix (`ba_rtm.js`)
 *
 * Implements `/app/ba/rtm`:
 * - Interactive filterable RTM table (`Requirement -> Spec Version -> Source/Code -> Test/UAT -> Coverage Status`)
 * - Quick filter pills (`All`, `Covered`, `Orphan`, `Untested`, `Drifted`) + Priority/Search filters
 * - Summary KPI cards (Total, Covered %, Orphan, Untested, Drifted)
 * - Inline "Link Symbol/Test" modal (`POST /ba/requirements/{id}/links`)
 * - 1-click "Export RTM (.xlsx)" button (`GET /ba/rtm/export.xlsx?project_id=...`)
 * - Strict XSS safety via `PBWorkbench.escapeHTML`
 */

import { PBWorkbench } from './workbench_bridge.js';

const MODAL_ID = 'baRtmLinkDialog';
const FILTER_PILLS = [
    { key: 'all', label: 'All' },
    { key: 'covered', label: 'Covered' },
    { key: 'orphan', label: 'Orphan' },
    { key: 'untested', label: 'Untested' },
    { key: 'drifted', label: 'Drifted' },
    { key: 'unapproved', label: 'Unapproved' }
];
const TARGET_TYPES = [
    { value: 'code_symbol', label: 'Code Symbol (code_symbol)' },
    { value: 'api_route', label: 'API Route (api_route)' },
    { value: 'test_intent', label: 'Test Intent (test_intent)' },
    { value: 'uat_execution', label: 'UAT Execution (uat_execution)' },
    { value: 'cross_source_relation', label: 'Cross-Source Relation (cross_source_relation)' },
    { value: 'external_ticket', label: 'External Ticket (external_ticket)' }
];
const VERIFICATION_STATUSES = ['unverified', 'passed', 'failed', 'drifted', 'blocked'];

const esc = (v) => PBWorkbench.escapeHTML(v);

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let activeFetchSeq = 0;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    filter: 'all', // all | covered | orphan | untested | drifted | unapproved
    priorityFilter: '',
    searchQuery: '',
    rows: [],
    summary: null,
    sources: [],
    xlsxTemplates: [],
    selectedTemplateId: '',
    loading: false,
    exporting: false,
    syncingAutoLinks: false,
    error: ''
};

function effectiveBranch() {
    return state.branch === '%' ? 'main' : (state.branch || 'main');
}

function canEditLinks() {
    const account = PBWorkbench.getAccount();
    if (!account || PBWorkbench.isPortalOnly()) return false;
    if (PBWorkbench.hasCapability('req:write') || PBWorkbench.hasCapability('doc:write')) return true;
    return account.role === 'collaborator' || account.role === 'admin';
}

function canAutoLinkRtm() {
    if (PBWorkbench.isPortalOnly()) return false;
    if (canEditLinks()) return true;
    return (
        PBWorkbench.hasCapability('uat:write') ||
        PBWorkbench.hasCapability('release:gate') ||
        PBWorkbench.hasCapability('uat:signoff')
    );
}

function normalizeCoverageStatus(row) {
    const raw = String(row?.classification || row?.status_label || row?.coverage_status || row?.rtm_status || row?.status_bucket || '').trim();
    if (raw) return raw;
    if (row?.is_drifted || row?.drifted || row?.flags?.drifted) return 'Drifted';
    const links = getRowLinks(row);
    const codeLinks = [
        ...(Array.isArray(row?.code_links) ? row.code_links : []),
        ...(Array.isArray(row?.api_links) ? row.api_links : [])
    ];
    const effectiveCodeLinks = codeLinks.length > 0
        ? codeLinks
        : links.filter(l => ['code_symbol', 'api_route', 'cross_source_relation'].includes(l.target_type));
    const testLinks = Array.isArray(row?.test_links) ? row.test_links : links.filter(l => ['test_intent', 'uat_execution'].includes(l.target_type));
    const uatList = Array.isArray(row?.uat_executions) ? row.uat_executions : [];
    if (effectiveCodeLinks.length === 0 && testLinks.length === 0 && uatList.length === 0) return 'Orphan';
    if (testLinks.length === 0 && uatList.length === 0) return 'Untested';
    return 'Covered';
}

function getCoverageBadgeTone(statusLabel) {
    const s = String(statusLabel || '').toLowerCase();
    if (s === 'covered') return 'success';
    if (s === 'drifted') return 'danger';
    if (s === 'orphan' || s === 'untested' || s === 'unapproved') return 'warning';
    return 'info';
}

function getPriorityTone(priority) {
    const p = String(priority || 'P1').toUpperCase();
    if (p === 'P0') return 'danger';
    if (p === 'P1') return 'warning';
    if (p === 'P2') return 'info';
    return 'muted';
}

function getRowLinks(row) {
    if (Array.isArray(row?.all_links)) return row.all_links;
    if (Array.isArray(row?.links)) return row.links;
    if (Array.isArray(row?.requirement_links)) return row.requirement_links;
    const merged = [];
    if (Array.isArray(row?.code_links)) merged.push(...row.code_links);
    if (Array.isArray(row?.api_links)) merged.push(...row.api_links);
    if (Array.isArray(row?.test_links)) merged.push(...row.test_links);
    if (Array.isArray(row?.external_links)) merged.push(...row.external_links);
    return merged;
}

function computeSummaryFromRows(rows) {
    const s = state.summary;
    const list = Array.isArray(rows) ? rows : [];
    const counts = {
        total: list.length,
        covered: 0,
        orphan: 0,
        untested: 0,
        drifted: 0,
        unapproved: 0
    };
    list.forEach((row) => {
        const cov = normalizeCoverageStatus(row).toLowerCase();
        if (cov === 'covered') counts.covered += 1;
        else if (cov === 'orphan') counts.orphan += 1;
        else if (cov === 'untested') counts.untested += 1;
        else if (cov === 'drifted') counts.drifted += 1;
        else if (cov === 'unapproved') counts.unapproved += 1;
    });
    if (s && typeof s === 'object') {
        const total = Number(s.total ?? s.total_requirements ?? counts.total);
        const covered = Number(s.covered ?? s.covered_count ?? counts.covered);
        const coveragePct = s.coverage_pct ?? s.coverage_rate ?? (total > 0 ? Math.round((covered / total) * 100) : 0);
        return {
            total,
            covered,
            orphan: Number(s.orphan ?? s.orphan_count ?? counts.orphan),
            untested: Number(s.untested ?? s.untested_count ?? counts.untested),
            drifted: Number(s.drifted ?? s.drifted_count ?? counts.drifted),
            unapproved: Number(s.unapproved ?? s.unapproved_count ?? counts.unapproved),
            coveragePct: Number(coveragePct)
        };
    }
    return {
        ...counts,
        coveragePct: counts.total > 0 ? Math.round((counts.covered / counts.total) * 100) : 0
    };
}

function getFilteredRows() {
    const list = Array.isArray(state.rows) ? state.rows : [];
    const activeFilter = state.filter.toLowerCase();
    const prio = state.priorityFilter.trim().toUpperCase();
    const q = state.searchQuery.trim().toLowerCase();

    return list.filter((row) => {
        const cov = normalizeCoverageStatus(row).toLowerCase();
        if (activeFilter !== 'all' && cov !== activeFilter) {
            // Also match unapproved flag when filter === 'unapproved'
            if (!(activeFilter === 'unapproved' && (row?.doc_unapproved || row?.flags?.unapproved))) {
                return false;
            }
        }
        if (prio && String(row?.priority || '').toUpperCase() !== prio) {
            return false;
        }
        if (q) {
            const linksText = getRowLinks(row).map(l => `${l.target_ref || ''} ${l.target_label || ''}`).join(' ');
            const hay = [
                row.req_code,
                row.title,
                row.doc_key,
                row.doc_version,
                cov,
                linksText
            ].map(v => String(v || '').toLowerCase()).join(' ');
            if (!hay.includes(q)) return false;
        }
        return true;
    });
}

function renderSourceCodeCellHtml(row) {
    const allLinks = getRowLinks(row);
    const hasSplit = Array.isArray(row?.code_links) || Array.isArray(row?.api_links);
    const codeLinks = hasSplit
        ? [...(Array.isArray(row?.code_links) ? row.code_links : []), ...(Array.isArray(row?.api_links) ? row.api_links : [])]
        : allLinks.filter(l => ['code_symbol', 'api_route', 'cross_source_relation'].includes(String(l.target_type || '').toLowerCase()));

    if (codeLinks.length === 0) {
        return '<span class="field-hint">No code/API links</span>';
    }
    return `
        <div style="display:flex;flex-direction:column;gap:0.25rem;">
            ${codeLinks.map(l => `
                <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;font-size:0.78rem;">
                    <span class="dh-role-pill">${esc(l.target_type || 'symbol')}</span>
                    ${l.target_source_id ? `<span class="dh-source-pill">${esc(l.target_source_id)}</span>` : ''}
                    <code class="code-font">${esc(l.target_label || l.target_ref || '')}</code>
                </div>
            `).join('')}
        </div>
    `;
}

function renderTestUatCellHtml(row) {
    const allLinks = getRowLinks(row);
    const testLinks = Array.isArray(row?.test_links)
        ? row.test_links
        : allLinks.filter(l => ['test_intent', 'uat_execution', 'external_ticket'].includes(String(l.target_type || '').toLowerCase()));
    const uatExecs = Array.isArray(row?.uat_executions) ? row.uat_executions : [];
    const uatStatus = String(row?.uat_status || '');
    const showUatStatus = uatStatus && uatStatus.toLowerCase() !== 'not_executed';

    if (testLinks.length === 0 && uatExecs.length === 0 && !showUatStatus) {
        return '<span class="field-hint">No tests / UAT linked</span>';
    }

    return `
        <div style="display:flex;flex-direction:column;gap:0.25rem;">
            ${showUatStatus ? `
                <div>
                    <span class="status-tag ${String(uatStatus).toLowerCase() === 'pass' || String(uatStatus).toLowerCase() === 'passed' ? 'success' : (String(uatStatus).toLowerCase() === 'fail' ? 'danger' : 'info')} dh-tag-xs">
                        UAT: ${esc(uatStatus)}
                    </span>
                </div>
            ` : ''}
            ${testLinks.map(l => {
                const v = String(l.verification_status || 'unverified').toLowerCase();
                const tone = v === 'passed' ? 'success' : (v === 'failed' || v === 'drifted' ? 'danger' : (v === 'blocked' ? 'warning' : 'muted'));
                return `
                    <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;font-size:0.78rem;">
                        <span class="dh-role-pill">${esc(l.target_type || 'test')}</span>
                        <code class="code-font">${esc(l.target_label || l.target_ref || '')}</code>
                        <span class="status-tag ${tone} dh-tag-xs">${esc(v)}</span>
                    </div>
                `;
            }).join('')}
            ${uatExecs.map(u => {
                const st = String(u.status || 'pending').toLowerCase();
                const tone = st === 'pass' ? 'success' : (st === 'fail' ? 'danger' : (st === 'retest_ready' ? 'info' : 'warning'));
                return `
                    <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;font-size:0.78rem;">
                        <span class="status-tag ${tone} dh-tag-xs">${esc(st)}</span>
                        <span>${esc(u.title || u.id || '')}</span>
                    </div>
                `;
            }).join('')}
        </div>
    `;
}

function renderRtmTableInnerHtml() {
    if (state.loading) {
        return '<div class="card"><div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Building Requirements Traceability Matrix...</div></div>';
    }
    if (state.error) {
        return `<div class="card"><div class="alert-banner alert-warning"><div class="alert-banner-body"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i><div>${esc(state.error)}</div></div></div></div>`;
    }

    const filteredRows = getFilteredRows();
    if (filteredRows.length === 0) {
        return `
            <div class="card dh-empty-state">
                <div class="dh-empty-icon"><i class="fa-solid fa-table-cells" aria-hidden="true"></i></div>
                <h4>No RTM entries match the current filter</h4>
                <p class="field-hint">Switch filter pills or add requirements &amp; links in BA Workspace.</p>
                <div class="dh-empty-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-rtm-action="set-filter" data-filter="all">Show All</button>
                    <button type="button" class="btn btn-primary btn-sm" data-rtm-action="goto-workspace">Open BA Workspace</button>
                </div>
            </div>
        `;
    }

    const canLink = canEditLinks();

    return `
        <div class="card" style="padding:0.5rem;">
            <div class="dh-table-wrap" style="overflow-x:auto;">
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Requirement</th>
                            <th>Spec Version</th>
                            <th>Source / Code</th>
                            <th>Test / UAT</th>
                            <th>Coverage Status</th>
                            <th>Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${filteredRows.map((row) => {
                            const reqId = row.requirement_id || row.id || '';
                            const covStatus = normalizeCoverageStatus(row);
                            const covTone = getCoverageBadgeTone(covStatus);
                            const approval = String(row.doc_approval_status || row.approval_status || '').toLowerCase();
                            return `
                                <tr>
                                    <td style="min-width:170px;max-width:250px;">
                                        <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                                            <strong class="code-font">${esc(row.req_code || reqId)}</strong>
                                            <span class="status-tag ${getPriorityTone(row.priority)} dh-tag-xs">${esc(row.priority || 'P1')}</span>
                                            ${row.req_status || row.status ? `<span class="dh-role-pill">${esc(row.req_status || row.status)}</span>` : ''}
                                        </div>
                                        <div style="margin-top:0.25rem;font-size:0.82rem;">${esc(row.title || '')}</div>
                                    </td>
                                    <td style="min-width:130px;max-width:185px;">
                                        ${row.doc_key ? `
                                            <div class="code-font" style="font-size:0.78rem;word-break:break-word;">${esc(row.doc_key)}</div>
                                            <div style="display:flex;gap:0.25rem;flex-wrap:wrap;margin-top:0.2rem;">
                                                ${row.doc_version ? `<span class="dh-ver-chip mono-num">${esc(row.doc_version)}</span>` : ''}
                                                ${row.unit_index !== null && row.unit_index !== undefined ? `<span class="dh-source-pill mono-num">Unit #${esc(row.unit_index)}</span>` : ''}
                                                ${approval ? `<span class="status-tag ${approval === 'approved' || approval === 'auto_approved' ? 'success' : 'warning'} dh-tag-xs">${esc(approval)}</span>` : ''}
                                            </div>
                                        ` : '<span class="field-hint">Unanchored</span>'}
                                    </td>
                                    <td style="min-width:140px;max-width:200px;">${renderSourceCodeCellHtml(row)}</td>
                                    <td style="min-width:130px;max-width:190px;">${renderTestUatCellHtml(row)}</td>
                                    <td style="white-space:nowrap;">
                                        <span class="status-tag ${covTone}">${esc(covStatus)}</span>
                                    </td>
                                    <td style="white-space:nowrap;">
                                        <div style="display:flex;gap:0.3rem;flex-wrap:nowrap;">
                                            ${canLink && reqId ? `
                                                <button type="button" class="btn btn-primary btn-sm" data-rtm-action="open-link-modal" data-req-id="${esc(reqId)}" title="Link Code Symbol or Test Intent">
                                                    <i class="fa-solid fa-link" aria-hidden="true"></i> Link
                                                </button>
                                            ` : ''}
                                            <button type="button" class="btn btn-secondary btn-sm" data-rtm-action="goto-workspace" title="Manage in BA Workspace">
                                                <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i>
                                            </button>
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
                <h3>Restricted Matrix</h3>
                <p class="field-hint">Requirements Traceability Matrix is restricted to internal project collaborators.</p>
            </div>
        `;
        return;
    }

    const kpi = computeSummaryFromRows(state.rows);
    const canSyncLinks = canAutoLinkRtm();

    hostContainer.innerHTML = `
        <div class="view-header dh-view-header">
            <div>
                <h2>Requirements Traceability Matrix (RTM)</h2>
                <p class="description-text">
                    End-to-end traceability for <code class="code-font">${esc(state.projectId)}</code>
                    · Branch <code class="code-font">${esc(effectiveBranch())}</code>
                </p>
            </div>
            <div class="dh-header-actions">
                <select id="baRtmTemplateSelect" aria-label="RTM Excel Template" style="width:auto;min-width:190px;max-width:260px;">
                    <option value="">Mẫu mặc định (2-sheet RTM)</option>
                    ${(state.xlsxTemplates || []).map((tpl) => {
                        const tplId = String(tpl?.id || '');
                        const labelParts = [tpl?.title || tpl?.template_key || tplId];
                        if (tpl?.is_default) labelParts.push('[Default]');
                        if (tpl?.version) labelParts.push(`v${tpl.version}`);
                        return `<option value="${esc(tplId)}"${state.selectedTemplateId === tplId ? ' selected' : ''}>${esc(labelParts.join(' '))}</option>`;
                    }).join('')}
                </select>
                ${canSyncLinks ? `
                    <button type="button" class="btn btn-secondary btn-sm" data-rtm-action="auto-link-sync" ${state.syncingAutoLinks ? 'disabled' : ''} title="Đồng bộ Liên kết UAT/QC — Auto-link UAT executions &amp; QC test sets">
                        <i class="fa-solid ${state.syncingAutoLinks ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i> ${state.syncingAutoLinks ? 'Syncing Links...' : 'Auto-Link UAT &amp; QC'}
                    </button>
                ` : ''}
                <button type="button" class="btn btn-primary btn-sm" data-rtm-action="export-xlsx" ${state.exporting ? 'disabled' : ''}>
                    <i class="fa-solid ${state.exporting ? 'fa-spinner fa-spin' : 'fa-file-excel'}" aria-hidden="true"></i> ${state.exporting ? 'Exporting...' : 'Export RTM (.xlsx)'}
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-rtm-action="goto-workspace">
                    <i class="fa-solid fa-list-check" aria-hidden="true"></i> BA Workspace
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-rtm-action="refresh">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> Refresh
                </button>
            </div>
        </div>

        <div class="dh-impact-grid" style="margin-bottom:1rem;">
            <div class="kpi-card">
                <span class="telemetry-k">Total Requirements</span>
                <span class="telemetry-v mono-num">${esc(kpi.total)}</span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">Covered</span>
                <span class="telemetry-v mono-num" style="color:var(--success);">${esc(kpi.covered)} <small style="font-size:0.75rem;color:var(--text-muted);">(${esc(kpi.coveragePct)}%)</small></span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">Orphan</span>
                <span class="telemetry-v mono-num" style="color:${kpi.orphan > 0 ? 'var(--amber)' : 'inherit'};">${esc(kpi.orphan)}</span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">Untested</span>
                <span class="telemetry-v mono-num" style="color:${kpi.untested > 0 ? 'var(--amber)' : 'inherit'};">${esc(kpi.untested)}</span>
            </div>
            <div class="kpi-card">
                <span class="telemetry-k">Drifted</span>
                <span class="telemetry-v mono-num" style="color:${kpi.drifted > 0 ? 'var(--danger)' : 'inherit'};">${esc(kpi.drifted)}</span>
            </div>
        </div>

        ${kpi.total > 0 && kpi.orphan === kpi.total ? `
            <div class="alert-banner alert-info" style="margin-bottom:1rem;">
                <div class="alert-banner-body">
                    <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                    <div>All ${esc(kpi.total)} requirements are currently <strong>Orphan</strong> (unlinked). Click <strong>Auto-Link UAT &amp; QC</strong> or <strong>Link</strong> on any row to bind CodeGraph AST symbols or UAT/Test intents for coverage tracking.</div>
                </div>
                ${canSyncLinks ? `
                    <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                        <button type="button" class="btn btn-primary btn-sm" data-rtm-action="auto-link-sync" ${state.syncingAutoLinks ? 'disabled' : ''}>
                            <i class="fa-solid ${state.syncingAutoLinks ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i> ${state.syncingAutoLinks ? 'Syncing Links...' : 'Đồng bộ Liên kết UAT/QC'}
                        </button>
                    </div>
                ` : ''}
            </div>
        ` : ''}

        <div class="card" style="margin-bottom:1rem;padding:0.75rem 0.85rem;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                <div style="display:flex;gap:0.4rem;flex-wrap:wrap;" role="group" aria-label="RTM coverage filter">
                    ${FILTER_PILLS.map((pill) => {
                        const active = state.filter === pill.key;
                        return `
                            <button type="button" class="btn btn-sm ${active ? 'btn-primary' : 'btn-secondary'}" data-rtm-action="set-filter" data-filter="${esc(pill.key)}">
                                ${esc(pill.label)}
                            </button>
                        `;
                    }).join('')}
                </div>
                <div style="display:flex;gap:0.5rem;align-items:center;flex-wrap:nowrap;">
                    <div class="dh-search-input-wrap" style="width:230px;min-width:190px;flex:0 1 auto;">
                        <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i>
                        <input type="search" id="rtmSearchInput" value="${esc(state.searchQuery)}" placeholder="Search REQ, doc, symbol..." aria-label="Search RTM rows">
                    </div>
                    <select id="rtmPriorityFilter" aria-label="Filter by priority" style="width:auto;min-width:130px;flex:0 0 auto;">
                        <option value="">All Priorities</option>
                        <option value="P0"${state.priorityFilter === 'P0' ? ' selected' : ''}>P0</option>
                        <option value="P1"${state.priorityFilter === 'P1' ? ' selected' : ''}>P1</option>
                        <option value="P2"${state.priorityFilter === 'P2' ? ' selected' : ''}>P2</option>
                        <option value="P3"${state.priorityFilter === 'P3' ? ' selected' : ''}>P3</option>
                    </select>
                </div>
            </div>
        </div>

        <div id="rtmTableContainer">
            ${renderRtmTableInnerHtml()}
        </div>
    `;
}

function updateRtmTableOnly() {
    const slot = hostContainer?.querySelector('#rtmTableContainer');
    if (slot) {
        slot.innerHTML = renderRtmTableInnerHtml();
    } else {
        renderMainView();
    }
}

// =========================================================================
// Data Fetching & Export
// =========================================================================

async function loadRtmData() {
    if (PBWorkbench.isPortalOnly()) return;
    const seq = ++activeFetchSeq;
    state.loading = true;
    state.error = '';
    renderMainView();

    // Backend filter accepts all|orphan|untested|drifted|unapproved; fetch 'all' when 'covered' is selected so KPIs stay accurate
    const apiFilter = state.filter === 'covered' ? 'all' : state.filter;
    const params = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: effectiveBranch(),
        filter: apiFilter
    });

    const tplParams = new URLSearchParams({
        project_id: state.projectId || 'default',
        format_type: 'xlsx',
        active_only: 'true'
    });

    const [rtmRes, srcRes, tplRes] = await Promise.allSettled([
        PBWorkbench.apiJson(`/ba/rtm?${params.toString()}`),
        PBWorkbench.apiJson(`/master/sources?project_id=${encodeURIComponent(state.projectId || 'default')}&branch=${encodeURIComponent(effectiveBranch())}`),
        PBWorkbench.apiJson(`/templates?${tplParams.toString()}`)
    ]);

    if (seq !== activeFetchSeq) return;

    if (rtmRes.status === 'fulfilled') {
        const data = rtmRes.value || {};
        state.rows = Array.isArray(data.rows)
            ? data.rows
            : (Array.isArray(data.items) ? data.items : (Array.isArray(data.rtm) ? data.rtm : (Array.isArray(data.requirements) ? data.requirements : [])));
        state.summary = data.summary || null;
    } else {
        state.rows = [];
        state.summary = null;
        state.error = rtmRes.reason?.message || 'Failed to load RTM matrix.';
    }

    if (srcRes.status === 'fulfilled') {
        state.sources = Array.isArray(srcRes.value?.sources) ? srcRes.value.sources : [];
    }

    if (tplRes.status === 'fulfilled') {
        const rawTpls = Array.isArray(tplRes.value?.templates)
            ? tplRes.value.templates
            : (Array.isArray(tplRes.value) ? tplRes.value : []);
        state.xlsxTemplates = rawTpls.filter((tpl) => {
            const fmt = String(tpl?.format_type || '').trim().toLowerCase();
            return !fmt || fmt === 'xlsx';
        });
        if (
            state.selectedTemplateId &&
            !state.xlsxTemplates.some((tpl) => String(tpl?.id || '') === state.selectedTemplateId)
        ) {
            state.selectedTemplateId = '';
        }
    } else {
        state.xlsxTemplates = [];
    }

    state.loading = false;
    renderMainView();
}

async function exportRtmXlsx() {
    if (PBWorkbench.isPortalOnly() || state.exporting) return;
    state.exporting = true;
    renderMainView();

    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: effectiveBranch()
        });
        if (state.filter && state.filter !== 'all' && state.filter !== 'covered') {
            params.set('filter', state.filter);
        }
        const selectedTemplateId = String(state.selectedTemplateId || '').trim();
        if (selectedTemplateId) {
            params.set('template_id', selectedTemplateId);
        }
        const url = `/ba/rtm/export.xlsx?${params.toString()}`;
        const res = await PBWorkbench.apiFetch(url);
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `Export failed (${res.status})`);
            throw new Error(msg);
        }

        const blob = await res.blob();
        let filename = `rtm-${state.projectId || 'default'}-${effectiveBranch()}.xlsx`;
        const cd = res.headers.get('content-disposition') || '';
        const m = cd.match(/filename\*?=(?:UTF-8''|")?([^";\n]+)/i);
        if (m && m[1]) {
            filename = m[1].replace(/"/g, '').trim();
        }

        const blobUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = blobUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(blobUrl), 1500);
        PBWorkbench.showToast(`Exported ${filename}`, 'success');
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to export RTM workbook.', 'error');
    } finally {
        state.exporting = false;
        renderMainView();
    }
}

async function autoLinkRtmSync() {
    if (PBWorkbench.isPortalOnly() || state.syncingAutoLinks) return;
    state.syncingAutoLinks = true;
    renderMainView();

    try {
        const res = await PBWorkbench.apiJson('/ba/rtm/auto-link', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                branch: effectiveBranch()
            })
        });
        const totalSynced = Number(res?.total_links_synced ?? 0);
        const covBefore = Number(res?.requirements_covered_before ?? 0);
        const covAfter = Number(res?.requirements_covered_after ?? 0);
        PBWorkbench.showToast(
            `Auto-linked ${totalSynced} UAT/QC link(s) — Coverage: ${covBefore} -> ${covAfter} requirement(s).`,
            totalSynced > 0 || covAfter > covBefore ? 'success' : 'info'
        );
        state.syncingAutoLinks = false;
        await loadRtmData();
    } catch (err) {
        state.syncingAutoLinks = false;
        PBWorkbench.showToast(err?.message || 'Failed to auto-link UAT & QC records.', 'error');
        renderMainView();
    }
}

// =========================================================================
// Inline "Link Symbol/Test" Modal
// =========================================================================

function getLinkDialog() {
    let dialog = document.getElementById(MODAL_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = MODAL_ID;
        dialog.className = 'wb-dialog wb-dialog-lg';
        dialog.setAttribute('aria-label', 'Link Symbol or Test to Requirement');
        document.body.appendChild(dialog);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) dialog.close();
        });
    }
    return dialog;
}

function openLinkModal(row) {
    if (!row) return;
    const reqId = row.requirement_id || row.id;
    if (!reqId) return;
    const dialog = getLinkDialog();
    const existingLinks = getRowLinks(row);
    const srcOptions = [
        '__default__',
        '__shared__',
        ...(state.sources || []).map(s => s.source_id).filter(Boolean)
    ];

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-link" aria-hidden="true"></i> Link Symbol / Test to <span class="code-font">${esc(row.req_code || reqId)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="rtmModalCloseBtn">Close</button>
        </div>
        <p class="field-hint">${esc(row.title || '')}</p>

        ${existingLinks.length > 0 ? `
            <div style="border:1px solid var(--border-subtle);border-radius:var(--radius-sm);padding:0.65rem;background:var(--bg-canvas);max-height:140px;overflow:auto;">
                <div style="font-size:0.78rem;font-weight:600;margin-bottom:0.35rem;">Existing Links (${esc(existingLinks.length)})</div>
                <div style="display:flex;flex-direction:column;gap:0.25rem;">
                    ${existingLinks.map(l => `
                        <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;font-size:0.78rem;">
                            <span class="dh-role-pill">${esc(l.target_type || '')}</span>
                            ${l.target_source_id ? `<span class="dh-source-pill">${esc(l.target_source_id)}</span>` : ''}
                            <code class="code-font">${esc(l.target_ref || '')}</code>
                            ${l.target_label ? `<span>(${esc(l.target_label)})</span>` : ''}
                            <span class="status-tag muted dh-tag-xs">${esc(l.verification_status || 'unverified')}</span>
                        </div>
                    `).join('')}
                </div>
            </div>
        ` : ''}

        <form id="rtmLinkForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rtmTargetType">Target Type</label>
                    <select id="rtmTargetType" required>
                        ${TARGET_TYPES.map(t => `<option value="${esc(t.value)}">${esc(t.label)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="rtmTargetSource">Target Source ID</label>
                    <input type="text" id="rtmTargetSource" list="rtmSourcesDatalist" value="${esc(state.sourceId || '__default__')}" required>
                    <datalist id="rtmSourcesDatalist">
                        ${Array.from(new Set(srcOptions)).map(s => `<option value="${esc(s)}"></option>`).join('')}
                    </datalist>
                </div>
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rtmTargetBranch">Target Branch</label>
                    <input type="text" id="rtmTargetBranch" value="${esc(effectiveBranch())}" required>
                </div>
                <div class="form-group">
                    <label for="rtmVerifStatus">Verification Status</label>
                    <select id="rtmVerifStatus">
                        ${VERIFICATION_STATUSES.map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join('')}
                    </select>
                </div>
            </div>

            <div class="form-group">
                <label for="rtmTargetRef">Target Reference (Symbol ID, Route, Test Intent ID, UAT Execution ID, or Ticket Key)</label>
                <input type="text" id="rtmTargetRef" required placeholder="e.g. POST /payments/checkout or sym:CheckoutService.createOrder or test_intent_42">
            </div>

            <div class="form-group">
                <label for="rtmTargetLabel">Display Label (Optional)</label>
                <input type="text" id="rtmTargetLabel" placeholder="e.g. CheckoutService.createOrder()">
            </div>

            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="rtmModalCancelBtn">Cancel</button>
                <button type="submit" class="btn btn-primary" id="rtmLinkSubmitBtn">
                    <i class="fa-solid fa-link" aria-hidden="true"></i> Add Traceability Link
                </button>
            </div>
        </form>
    `;

    dialog.querySelector('#rtmModalCloseBtn').addEventListener('click', () => dialog.close());
    dialog.querySelector('#rtmModalCancelBtn').addEventListener('click', () => dialog.close());

    dialog.querySelector('#rtmLinkForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#rtmLinkSubmitBtn');
        btn.disabled = true;

        const targetRef = dialog.querySelector('#rtmTargetRef')?.value?.trim() || '';
        const payload = {
            project_id: state.projectId || 'default',
            branch: effectiveBranch(),
            target_type: dialog.querySelector('#rtmTargetType')?.value || 'code_symbol',
            target_source_id: dialog.querySelector('#rtmTargetSource')?.value?.trim() || '__default__',
            target_branch: dialog.querySelector('#rtmTargetBranch')?.value?.trim() || effectiveBranch(),
            target_ref: targetRef,
            target_label: dialog.querySelector('#rtmTargetLabel')?.value?.trim() || targetRef,
            verification_status: dialog.querySelector('#rtmVerifStatus')?.value || 'unverified'
        };

        try {
            await PBWorkbench.apiJson(`/ba/requirements/${encodeURIComponent(reqId)}/links`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            dialog.close();
            PBWorkbench.showToast(`Linked ${payload.target_type} to ${row.req_code || reqId}.`, 'success');
            await loadRtmData();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to create requirement link.', 'error');
        } finally {
            btn.disabled = false;
        }
    });

    if (!dialog.open && typeof dialog.showModal === 'function') {
        dialog.showModal();
    }
}

// =========================================================================
// Event Binding & Lifecycle
// =========================================================================

function bindContainerEvents(container) {
    container.addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-rtm-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-rtm-action');

        if (action === 'refresh') {
            await loadRtmData();
        } else if (action === 'auto-link-sync') {
            await autoLinkRtmSync();
        } else if (action === 'export-xlsx') {
            await exportRtmXlsx();
        } else if (action === 'goto-workspace') {
            PBWorkbench.navigateTo('/app/ba/workspace');
        } else if (action === 'set-filter') {
            const nextFilter = btn.getAttribute('data-filter') || 'all';
            state.filter = nextFilter;
            await loadRtmData();
        } else if (action === 'open-link-modal') {
            const reqId = btn.getAttribute('data-req-id');
            const row = state.rows.find(r => String(r.requirement_id || r.id) === String(reqId));
            if (row) openLinkModal(row);
        }
    });

    container.addEventListener('change', (e) => {
        if (e.target.id === 'rtmPriorityFilter') {
            state.priorityFilter = e.target.value || '';
            updateRtmTableOnly();
        } else if (e.target.id === 'baRtmTemplateSelect') {
            state.selectedTemplateId = e.target.value || '';
        }
    });

    container.addEventListener('input', (e) => {
        if (e.target.id === 'rtmSearchInput') {
            state.searchQuery = e.target.value || '';
            updateRtmTableOnly();
        }
    });
}

async function onActivate(payload = {}) {
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindContainerEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('baRtmTab');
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

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;

    if (ctxChanged || contextDirty || state.rows.length === 0) {
        contextDirty = false;
        await loadRtmData();
    } else {
        renderMainView();
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('baRtmTab');
        if (hostContainer) {
            bindContainerEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('baRtmTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const tabEl = hostContainer || document.getElementById('baRtmTab');
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';

    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) {
        return;
    }

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.xlsxTemplates = [];
    state.selectedTemplateId = '';

    if (tabEl && tabEl.classList.contains('active')) {
        loadRtmData();
    } else {
        contextDirty = true;
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || document.getElementById('baRtmTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderMainView();
    }
});

export default {
    init,
    onActivate
};
