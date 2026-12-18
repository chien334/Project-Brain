/**
 * ProjectBrain v3.1 — Unified RCA Defect Triage Board (`qc_rca.js`)
 *
 * Implements `/app/qa/rca`:
 * - 4-column Kanban & filterable Triage Board (`new`, `triaging`, `linked_to_ticket`, `resolved`)
 *   backed by `GET /qa/rca/incidents` and `PATCH /qa/rca/incidents/{id}`.
 * - Displays severity pill, fault domain, suspected commit, linked `uat_execution_id`, and
 *   external ticket refs.
 * - 1-click "Push to Tracker" modal calling `POST /v3/trackers/{tracker_id}/push` for
 *   OpenProject, Jira, Linear, GitHub Issues, and GitLab Issues.
 */

import { PBWorkbench } from './workbench_bridge.js';

const STYLE_ID = 'pbQcRcaStyles';
const DIALOG_ID = 'qcRcaActionDialog';
const esc = (v) => PBWorkbench.escapeHTML(v);

const KANBAN_COLUMNS = [
    { key: 'new', label: 'New', backendStatus: 'open', icon: 'fa-circle-exclamation', pillCls: 'rca-pill-danger' },
    { key: 'triaging', label: 'Triaging', backendStatus: 'investigating', icon: 'fa-magnifying-glass-chart', pillCls: 'rca-pill-warn' },
    { key: 'linked_to_ticket', label: 'Linked to Ticket', backendStatus: 'triaged', icon: 'fa-link', pillCls: 'rca-pill-info' },
    { key: 'resolved', label: 'Resolved', backendStatus: 'resolved', icon: 'fa-circle-check', pillCls: 'rca-pill-ok' }
];

const TRACKER_OPTIONS = [
    { id: 'openproject', label: 'OpenProject' },
    { id: 'jira', label: 'Jira' },
    { id: 'linear', label: 'Linear' },
    { id: 'github_issues', label: 'GitHub Issues' },
    { id: 'gitlab_issues', label: 'GitLab Issues' }
];

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let draggedIncidentId = '';

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    incidents: [],
    filters: {
        column: 'all',
        severity: '',
        faultDomain: '',
        q: ''
    },
    loading: false,
    error: ''
};

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .rca-shell { display: flex; flex-direction: column; gap: 1rem; }
        .rca-header-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .rca-filter-bar { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .rca-col-pills { display: flex; gap: 0.4rem; flex-wrap: wrap; }
        .rca-col-pill-btn { display: inline-flex; align-items: center; gap: 0.35rem; padding: 0.35rem 0.7rem; border-radius: 999px; border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-muted); font-size: 0.78rem; font-weight: 600; cursor: pointer; }
        .rca-col-pill-btn.active { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 40%, transparent); }
        .rca-board { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0.75rem; align-items: start; }
        .rca-board.is-single-col { grid-template-columns: 1fr; }
        .rca-column { background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 0.75rem; display: flex; flex-direction: column; gap: 0.65rem; min-height: 360px; }
        .rca-column.is-drop-target { border-color: var(--brand); background: var(--brand-tint); }
        .rca-column-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; padding-bottom: 0.45rem; border-bottom: 1px solid var(--border-subtle); }
        .rca-card { background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: 0.75rem; display: flex; flex-direction: column; gap: 0.45rem; box-shadow: var(--shadow-card); }
        .rca-card:hover { border-color: var(--border-strong); }
        .rca-pill { display: inline-flex; align-items: center; gap: 0.28rem; padding: 0.12rem 0.45rem; border-radius: 999px; font-size: 0.7rem; font-weight: 600; border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); }
        .rca-pill-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 35%, transparent); }
        .rca-pill-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 35%, transparent); }
        .rca-pill-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 35%, transparent); }
        .rca-pill-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 35%, transparent); }
        .rca-sig { font-family: var(--font-mono); font-size: 0.75rem; color: var(--text-primary); word-break: break-word; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
        .rca-meta-row { display: flex; gap: 0.35rem; flex-wrap: wrap; font-size: 0.72rem; color: var(--text-muted); }
        .rca-card-actions { display: flex; align-items: center; justify-content: space-between; gap: 0.4rem; flex-wrap: wrap; padding-top: 0.35rem; border-top: 1px solid var(--border-subtle); }
        @media (max-width: 1120px) { .rca-board { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
        @media (max-width: 680px) { .rca-board { grid-template-columns: 1fr; } }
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

function resolveKanbanColumn(inc) {
    const rawStatus = String(inc?.status || 'open').toLowerCase().trim();
    if (rawStatus === 'resolved' || rawStatus === 'closed' || rawStatus === 'wont_fix') {
        return 'resolved';
    }
    const tickets = Array.isArray(inc?.ticket_refs) ? inc.ticket_refs : [];
    if (
        rawStatus === 'linked_to_ticket' ||
        rawStatus === 'triaged' ||
        rawStatus === 'in_progress' ||
        (tickets.length > 0 && rawStatus === 'open')
    ) {
        return 'linked_to_ticket';
    }
    if (rawStatus === 'triaging' || rawStatus === 'investigating') {
        return 'triaging';
    }
    return 'new';
}

function severityPillClass(sev) {
    const s = String(sev || 'medium').toLowerCase();
    if (s === 'critical') return 'rca-pill-danger';
    if (s === 'high') return 'rca-pill-warn';
    if (s === 'medium') return 'rca-pill-info';
    return 'rca-pill-ok';
}

function extractSuspectedCommit(inc) {
    const meta = inc?.metadata && typeof inc.metadata === 'object' ? inc.metadata : {};
    return (
        inc?.suspected_commit ||
        inc?.fix_commit_sha ||
        meta.suspected_commit ||
        meta.commit_sha ||
        meta.fix_commit_sha ||
        ''
    );
}

async function loadIncidents() {
    state.loading = true;
    state.error = '';
    renderTab();
    try {
        const params = new URLSearchParams({ project_id: state.projectId, limit: '200' });
        const data = await PBWorkbench.apiJson(`/qa/rca/incidents?${params.toString()}`);
        state.incidents = Array.isArray(data) ? data : (Array.isArray(data?.incidents) ? data.incidents : []);
    } catch (err) {
        state.error = err?.message || 'Failed to load RCA incidents.';
        state.incidents = [];
    } finally {
        state.loading = false;
        renderTab();
    }
}

async function patchIncident(incidentId, updates) {
    try {
        await PBWorkbench.apiJson(`/qa/rca/incidents/${encodeURIComponent(incidentId)}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                ...updates
            })
        });
        PBWorkbench.showToast('RCA incident updated.', 'success');
        await loadIncidents();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to update RCA incident.', 'error');
    }
}

function openPushToTrackerModal(inc) {
    const iid = inc.incident_id || inc.id;
    const commit = extractSuspectedCommit(inc);
    const defaultTitle = `[RCA ${inc.fault_domain || 'Defect'}] ${(inc.normalized_signature || iid).slice(0, 72)}`;
    const defaultDesc = [
        `Incident ID: ${iid}`,
        `Fault Domain: ${inc.fault_domain || 'unknown'}`,
        `Severity: ${inc.severity || 'medium'}`,
        `Occurrences: ${inc.occurrence_count || 1}`,
        inc.uat_execution_id ? `Linked UAT Execution: ${inc.uat_execution_id}` : '',
        commit ? `Suspected Commit: ${commit}` : '',
        inc.self_heal_hint ? `Self-Heal Hint: ${inc.self_heal_hint}` : '',
        '',
        'Normalized Signature:',
        inc.normalized_signature || ''
    ].filter(Boolean).join('\n');

    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-paper-plane" aria-hidden="true"></i> Push Incident to External Tracker</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="rcaPushClose">Close</button>
        </div>
        <form id="rcaPushForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rcaPushTracker">External Tracker</label>
                    <select id="rcaPushTracker">
                        ${TRACKER_OPTIONS.map(t => `<option value="${esc(t.id)}">${esc(t.label)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="rcaPushProjRef">Remote Project / Repo Ref (optional)</label>
                    <input type="text" id="rcaPushProjRef" class="code-font" placeholder="e.g. PROJ or org/repo">
                </div>
            </div>
            <div class="form-group">
                <label for="rcaPushTitle">Issue Title</label>
                <input type="text" id="rcaPushTitle" required value="${esc(defaultTitle)}">
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rcaPushLabels">Labels (comma-separated)</label>
                    <input type="text" id="rcaPushLabels" class="code-font" value="${esc(`rca,${inc.severity || 'medium'},${inc.fault_domain || 'defect'}`)}" >
                </div>
                <div class="form-group">
                    <label for="rcaPushUatExec">Linked UAT Execution ID (optional)</label>
                    <input type="text" id="rcaPushUatExec" class="code-font" value="${esc(inc.uat_execution_id || '')}" placeholder="uate_...">
                </div>
            </div>
            <div class="form-group">
                <label for="rcaPushDesc">Description</label>
                <textarea id="rcaPushDesc" rows="6" class="code-font">${esc(defaultDesc)}</textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="rcaPushCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="rcaPushSubmit">Push to Tracker</button>
            </div>
        </form>
    `;

    dlg.querySelector('#rcaPushClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#rcaPushCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#rcaPushForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#rcaPushSubmit');
        btn.disabled = true;

        const trackerId = dlg.querySelector('#rcaPushTracker').value;
        const projRef = dlg.querySelector('#rcaPushProjRef').value.trim();
        const uatExecId = dlg.querySelector('#rcaPushUatExec').value.trim() || undefined;
        const labels = dlg.querySelector('#rcaPushLabels').value.split(',').map(s => s.trim()).filter(Boolean);
        const payload = {
            title: dlg.querySelector('#rcaPushTitle').value.trim(),
            description: dlg.querySelector('#rcaPushDesc').value,
            severity: inc.severity || 'medium',
            priority: inc.severity || 'medium',
            issue_type: 'Bug',
            labels,
            incident_id: iid
        };
        if (projRef) payload.project_ref = projRef;

        try {
            const pushRes = await PBWorkbench.apiJson(`/v3/trackers/${encodeURIComponent(trackerId)}/push`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    action: 'create',
                    uat_execution_id: uatExecId,
                    payload
                })
            });
            const extRef = pushRes?.external_ref || pushRes?.issue?.external_ref || pushRes?.key || '';
            await PBWorkbench.apiJson(`/qa/rca/incidents/${encodeURIComponent(iid)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    status: 'triaged',
                    external_ticket_ref: extRef || `${trackerId}:pushed`,
                    uat_execution_id: uatExecId
                })
            });
            dlg.close();
            PBWorkbench.showToast(`Pushed to ${trackerId}${extRef ? ` (${extRef})` : ''}.`, 'success');
            await loadIncidents();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to push ticket to tracker.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function openEditIncidentModal(inc) {
    const iid = inc.incident_id || inc.id;
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-sliders" aria-hidden="true"></i> Triage Incident <span class="code-font">${esc(iid)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="rcaEdClose">Close</button>
        </div>
        <form id="rcaEdForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rcaEdStatus">Triage Status</label>
                    <select id="rcaEdStatus">
                        <option value="open"${inc.status === 'open' ? ' selected' : ''}>open (New)</option>
                        <option value="investigating"${inc.status === 'investigating' ? ' selected' : ''}>investigating (Triaging)</option>
                        <option value="triaged"${inc.status === 'triaged' ? ' selected' : ''}>triaged (Linked to Ticket)</option>
                        <option value="in_progress"${inc.status === 'in_progress' ? ' selected' : ''}>in_progress</option>
                        <option value="resolved"${inc.status === 'resolved' ? ' selected' : ''}>resolved</option>
                        <option value="closed"${inc.status === 'closed' ? ' selected' : ''}>closed</option>
                        <option value="wont_fix"${inc.status === 'wont_fix' ? ' selected' : ''}>wont_fix</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="rcaEdSeverity">Severity</label>
                    <select id="rcaEdSeverity">
                        ${['critical', 'high', 'medium', 'low'].map(s => `<option value="${s}"${inc.severity === s ? ' selected' : ''}>${s}</option>`).join('')}
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rcaEdUat">Linked UAT Execution ID</label>
                    <input type="text" id="rcaEdUat" class="code-font" value="${esc(inc.uat_execution_id || '')}" placeholder="uate_...">
                </div>
                <div class="form-group">
                    <label for="rcaEdTicket">External Ticket Ref</label>
                    <input type="text" id="rcaEdTicket" class="code-font" value="" placeholder="Add ref e.g. JIRA-42">
                </div>
            </div>
            <div class="form-group">
                <label>Self-Heal Remediation Hint</label>
                <div class="card" style="padding:0.6rem;background:var(--bg-elevated);font-size:0.82rem;">${esc(inc.self_heal_hint || '—')}</div>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="rcaEdCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="rcaEdSubmit">Save Changes</button>
            </div>
        </form>
    `;
    dlg.querySelector('#rcaEdClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#rcaEdCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#rcaEdForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#rcaEdSubmit');
        btn.disabled = true;
        try {
            await patchIncident(iid, {
                status: dlg.querySelector('#rcaEdStatus').value,
                severity: dlg.querySelector('#rcaEdSeverity').value,
                uat_execution_id: dlg.querySelector('#rcaEdUat').value.trim() || undefined,
                external_ticket_ref: dlg.querySelector('#rcaEdTicket').value.trim() || undefined
            });
            dlg.close();
        } catch (_) {
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function openNewRcaTriageModal() {
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-bug-slash" aria-hidden="true"></i> Run RCA Log Triage</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="rcaNewClose">Close</button>
        </div>
        <form id="rcaNewForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="rcaNewRunId">Execution Run ID</label>
                    <input type="text" id="rcaNewRunId" class="code-font" placeholder="run_2026_001">
                </div>
                <div class="form-group">
                    <label for="rcaNewUat">Linked UAT Execution ID (optional)</label>
                    <input type="text" id="rcaNewUat" class="code-font" placeholder="uate_...">
                </div>
            </div>
            <div class="form-group">
                <label for="rcaNewLog">Failure Stacktrace / Log</label>
                <textarea id="rcaNewLog" rows="5" required class="code-font" placeholder="Paste traceback, HardFault CFSR, or HTTP 500 error..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="rcaNewCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="rcaNewSubmit">Triage &amp; Save Incident</button>
            </div>
        </form>
    `;
    dlg.querySelector('#rcaNewClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#rcaNewCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#rcaNewForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#rcaNewSubmit');
        btn.disabled = true;
        try {
            await PBWorkbench.apiJson('/v3/rca/triage', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    run_id: dlg.querySelector('#rcaNewRunId').value.trim(),
                    uat_execution_id: dlg.querySelector('#rcaNewUat').value.trim() || undefined,
                    stacktrace_or_log: dlg.querySelector('#rcaNewLog').value
                })
            });
            dlg.close();
            PBWorkbench.showToast('RCA incident triaged and recorded.', 'success');
            await loadIncidents();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to run RCA triage.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function renderIncidentCard(inc) {
    const iid = inc.incident_id || inc.id || '';
    const commit = extractSuspectedCommit(inc);
    const tickets = Array.isArray(inc.ticket_refs) ? inc.ticket_refs : [];
    const colKey = resolveKanbanColumn(inc);

    return `
        <article class="rca-card" draggable="true" data-rca-card="${esc(iid)}">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;flex-wrap:wrap;">
                <span class="rca-pill ${severityPillClass(inc.severity)}">${esc((inc.severity || 'medium').toUpperCase())}</span>
                <span class="rca-pill">${esc(inc.fault_domain || 'Unknown')}</span>
                <span class="rca-pill code-font">×${esc(String(inc.occurrence_count || 1))}</span>
            </div>

            <div class="rca-sig" title="${esc(inc.normalized_signature || '')}">
                ${esc(inc.normalized_signature || iid)}
            </div>

            <div class="rca-meta-row">
                <span class="code-font">ID: ${esc(String(iid).slice(0, 14))}</span>
                ${commit ? `<span class="rca-pill code-font" title="Suspected Commit"><i class="fa-solid fa-code-commit" aria-hidden="true"></i> ${esc(String(commit).slice(0, 10))}</span>` : ''}
                ${inc.uat_execution_id ? `<span class="rca-pill rca-pill-info code-font" title="Linked UAT Execution"><i class="fa-solid fa-link" aria-hidden="true"></i> ${esc(inc.uat_execution_id)}</span>` : ''}
            </div>

            ${tickets.length ? `
                <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                    ${tickets.map(t => `<span class="rca-pill rca-pill-info code-font">${esc(t)}</span>`).join('')}
                </div>
            ` : ''}

            ${inc.self_heal_hint ? `<div class="description-text" style="margin:0;font-size:0.74rem;">${esc(inc.self_heal_hint)}</div>` : ''}

            <div class="rca-card-actions">
                <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                    <button type="button" class="btn btn-primary btn-sm" data-rca-push="${esc(iid)}">
                        <i class="fa-solid fa-paper-plane" aria-hidden="true"></i> Push to Tracker
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-rca-edit="${esc(iid)}">Edit</button>
                </div>
                <select class="dh-select-sm" aria-label="Move incident column" data-rca-move="${esc(iid)}">
                    ${KANBAN_COLUMNS.map(c => `<option value="${c.backendStatus}"${c.key === colKey ? ' selected' : ''}>Move: ${c.label}</option>`).join('')}
                </select>
            </div>
        </article>
    `;
}

function bindEvents() {
    if (!hostContainer) return;
    hostContainer.querySelector('#rcaRefreshBtn')?.addEventListener('click', loadIncidents);
    hostContainer.querySelector('#rcaNewBtn')?.addEventListener('click', openNewRcaTriageModal);

    hostContainer.querySelectorAll('[data-rca-col-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
            state.filters.column = btn.getAttribute('data-rca-col-filter');
            renderTab();
        });
    });

    hostContainer.querySelector('#rcaSearchInput')?.addEventListener('input', (e) => {
        state.filters.q = e.target.value;
        renderTab();
    });
    hostContainer.querySelector('#rcaSeverityFilter')?.addEventListener('change', (e) => {
        state.filters.severity = e.target.value;
        renderTab();
    });

    hostContainer.querySelectorAll('[data-rca-push]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const iid = btn.getAttribute('data-rca-push');
            const inc = state.incidents.find(i => (i.incident_id || i.id) === iid);
            if (inc) openPushToTrackerModal(inc);
        });
    });
    hostContainer.querySelectorAll('[data-rca-edit]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const iid = btn.getAttribute('data-rca-edit');
            const inc = state.incidents.find(i => (i.incident_id || i.id) === iid);
            if (inc) openEditIncidentModal(inc);
        });
    });
    hostContainer.querySelectorAll('[data-rca-move]').forEach((sel) => {
        sel.addEventListener('change', () => {
            const iid = sel.getAttribute('data-rca-move');
            if (iid && sel.value) patchIncident(iid, { status: sel.value });
        });
    });

    // Drag-and-drop between Kanban columns
    hostContainer.querySelectorAll('[data-rca-card]').forEach((card) => {
        card.addEventListener('dragstart', () => {
            draggedIncidentId = card.getAttribute('data-rca-card') || '';
        });
        card.addEventListener('dragend', () => {
            draggedIncidentId = '';
        });
    });
    hostContainer.querySelectorAll('[data-rca-dropcol]').forEach((colEl) => {
        colEl.addEventListener('dragover', (e) => {
            e.preventDefault();
            colEl.classList.add('is-drop-target');
        });
        colEl.addEventListener('dragleave', () => colEl.classList.remove('is-drop-target'));
        colEl.addEventListener('drop', (e) => {
            e.preventDefault();
            colEl.classList.remove('is-drop-target');
            const targetStatus = colEl.getAttribute('data-rca-backend-status');
            if (draggedIncidentId && targetStatus) {
                patchIncident(draggedIncidentId, { status: targetStatus });
            }
        });
    });
}

function renderTab() {
    if (!hostContainer) return;
    injectStyles();

    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `<div class="card"><p class="description-text">RCA Defect Triage Board is restricted for Client Portal accounts.</p></div>`;
        return;
    }

    const filtered = state.incidents.filter((inc) => {
        if (state.filters.severity && String(inc.severity || '').toLowerCase() !== state.filters.severity) return false;
        if (state.filters.q) {
            const q = state.filters.q.toLowerCase();
            const hay = `${inc.incident_id || ''} ${inc.normalized_signature || ''} ${inc.fault_domain || ''} ${inc.uat_execution_id || ''} ${(inc.ticket_refs || []).join(' ')} ${extractSuspectedCommit(inc)}`.toLowerCase();
            if (!hay.includes(q)) return false;
        }
        return true;
    });

    const grouped = { new: [], triaging: [], linked_to_ticket: [], resolved: [] };
    filtered.forEach((inc) => {
        grouped[resolveKanbanColumn(inc)].push(inc);
    });

    const visibleCols = state.filters.column === 'all'
        ? KANBAN_COLUMNS
        : KANBAN_COLUMNS.filter(c => c.key === state.filters.column);

    hostContainer.innerHTML = `
        <div class="rca-shell">
            <div class="view-header rca-header-row">
                <div>
                    <h2>RCA Defect Triage Board</h2>
                    <p class="description-text">Unified project-root RCA triage across 4 workflow stages with UAT execution links and 1-click tracker push.</p>
                </div>
                <div style="display:flex;gap:0.5rem;flex-wrap:wrap;">
                    <button type="button" class="btn btn-secondary" id="rcaRefreshBtn" ${state.loading ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> Refresh
                    </button>
                    <button type="button" class="btn btn-primary" id="rcaNewBtn">
                        <i class="fa-solid fa-bug-slash" aria-hidden="true"></i> Triage Log
                    </button>
                </div>
            </div>

            <div class="card rca-filter-bar" style="padding:0.75rem 0.9rem;">
                <div class="rca-col-pills">
                    <button type="button" class="rca-col-pill-btn ${state.filters.column === 'all' ? 'active' : ''}" data-rca-col-filter="all">
                        All (${filtered.length})
                    </button>
                    ${KANBAN_COLUMNS.map(col => `
                        <button type="button" class="rca-col-pill-btn ${state.filters.column === col.key ? 'active' : ''}" data-rca-col-filter="${col.key}">
                            <i class="fa-solid ${col.icon}" aria-hidden="true"></i> ${col.label} (${grouped[col.key].length})
                        </button>
                    `).join('')}
                </div>
                <div style="display:flex;gap:0.45rem;align-items:center;flex-wrap:nowrap;">
                    <input type="text" id="rcaSearchInput" value="${esc(state.filters.q)}" placeholder="Filter signature, UAT ID..." style="width:210px;flex:0 1 auto;">
                    <select id="rcaSeverityFilter" style="width:auto;min-width:130px;flex:0 0 auto;">
                        <option value="">All Severities</option>
                        ${['critical', 'high', 'medium', 'low'].map(s => `<option value="${s}"${state.filters.severity === s ? ' selected' : ''}>${s}</option>`).join('')}
                    </select>
                </div>
            </div>

            ${state.error ? `<div class="card"><span class="rca-pill rca-pill-danger">${esc(state.error)}</span></div>` : ''}

            <div class="rca-board ${visibleCols.length === 1 ? 'is-single-col' : ''}">
                ${visibleCols.map((col) => {
                    const items = grouped[col.key] || [];
                    return `
                        <section class="rca-column" data-rca-dropcol="${col.key}" data-rca-backend-status="${col.backendStatus}" aria-label="${col.label} column">
                            <div class="rca-column-head">
                                <span style="font-weight:700;font-size:0.86rem;">
                                    <i class="fa-solid ${col.icon}" aria-hidden="true"></i> ${col.label}
                                </span>
                                <span class="rca-pill ${col.pillCls}">${items.length}</span>
                            </div>
                            ${items.length ? items.map(renderIncidentCard).join('') : '<p class="description-text" style="margin:0.5rem 0;font-size:0.78rem;">No incidents in this column.</p>'}
                        </section>
                    `;
                }).join('')}
            </div>
        </div>
    `;

    bindEvents();
}

/**
 * Activate `/app/qa/rca` tab hook.
 */
export async function onActivate(payload = {}) {
    if (payload.container) {
        hostContainer = payload.container;
    } else if (!hostContainer) {
        hostContainer = document.getElementById('qcRcaTab');
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx.projectId || 'default';
    const nextBr = ctx.branch === '%' ? 'main' : (ctx.branch || 'main');
    const changed = nextProj !== state.projectId || nextBr !== state.branch;

    state.projectId = nextProj;
    state.sourceId = ctx.sourceId || '';
    state.branch = nextBr;

    if (changed || contextDirty || state.incidents.length === 0) {
        contextDirty = false;
        await loadIncidents();
    } else {
        renderTab();
    }
}

/**
 * Initialize module container on first dynamic import.
 */
export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('qcRcaTab');
    }
}

PBWorkbench.registerTabHooks('qcRcaTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const nextProj = nextCtx?.projectId || 'default';
    const nextBr = nextCtx?.branch === '%' ? 'main' : (nextCtx?.branch || 'main');
    if (nextProj === state.projectId && nextBr === state.branch) return;

    state.projectId = nextProj;
    state.sourceId = nextCtx?.sourceId || '';
    state.branch = nextBr;

    const tabEl = hostContainer || document.getElementById('qcRcaTab');
    if (tabEl && tabEl.classList.contains('active')) {
        loadIncidents();
    } else {
        contextDirty = true;
    }
});

export default { init, onActivate };
