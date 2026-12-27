/**
 * ProjectBrain v3.1 — UAT & Regression Cycles Manager (`qc_uat.js`)
 *
 * Implements `/app/qa/uat`:
 * - Cycle CRUD & Regression Cloning (`GET/POST /qa/uat/cycles`, `POST /qa/uat/cycles/{id}/clone`
 *   with `retest_failed_and_impacted | carry_passed | full` mode selector).
 * - Execution tracking (`GET/POST /qa/uat/cycles/{id}/executions`, `PATCH /qa/uat/executions/{id}`).
 * - Segmented `P0 / P1 / P2 / P3` pass-rate bars & `blocked_pct` indicator.
 * - Highlights `retest_ready` items (synced via tracker webhook) with `fix_commit_sha` badge.
 * - Displays BOTH QC Sign-off (`POST /qa/uat/cycles/{id}/signoff`) and Client UAT Sign-off badges.
 */

import { PBWorkbench } from './workbench_bridge.js';

const STYLE_ID = 'pbQcUatStyles';
const DIALOG_ID = 'qcUatActionDialog';
const PRIORITIES = ['P0', 'P1', 'P2', 'P3'];
const esc = (v) => PBWorkbench.escapeHTML(v);

let hostContainer = null;
let initialized = false;
let contextDirty = false;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    cycles: [],
    selectedCycleId: '',
    executions: [],
    filters: {
        status: '',
        priority: '',
        q: ''
    },
    loadingCycles: false,
    loadingExecs: false,
    syncingRtmLinks: false,
    error: ''
};

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .uat-shell { display: flex; flex-direction: column; gap: 1rem; }
        .uat-header-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .uat-layout { display: grid; grid-template-columns: minmax(270px, 330px) minmax(0, 1fr); gap: 1rem; align-items: start; }
        .uat-cycle-list { display: flex; flex-direction: column; gap: 0.45rem; max-height: 620px; overflow-y: auto; }
        .uat-cycle-card { text-align: left; width: 100%; padding: 0.65rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-primary); cursor: pointer; display: flex; flex-direction: column; gap: 0.3rem; }
        .uat-cycle-card:hover { border-color: var(--border-strong); background: var(--bg-elevated); }
        .uat-cycle-card.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .uat-pill { display: inline-flex; align-items: center; gap: 0.3rem; padding: 0.14rem 0.5rem; border-radius: 999px; font-size: 0.72rem; font-weight: 600; border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); }
        .uat-pill-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 35%, transparent); }
        .uat-pill-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 35%, transparent); }
        .uat-pill-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 35%, transparent); }
        .uat-pill-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 35%, transparent); }
        .uat-signoff-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.75rem; }
        .uat-signoff-box { padding: 0.75rem 0.9rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-elevated); display: flex; flex-direction: column; gap: 0.35rem; }
        .uat-prio-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 0.65rem; }
        .uat-prio-card { padding: 0.65rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.35rem; }
        .uat-seg-bar { height: 10px; border-radius: 999px; overflow: hidden; display: flex; background: var(--bg-elevated); border: 1px solid var(--border-subtle); }
        .uat-seg-pass { background: var(--success); }
        .uat-seg-retest { background: var(--info); }
        .uat-seg-blocked { background: var(--amber); }
        .uat-seg-fail { background: var(--danger); }
        .uat-seg-pending { background: var(--border-strong); }
        .uat-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .uat-table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
        .uat-table th, .uat-table td { padding: 0.55rem 0.65rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
        .uat-table th { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); background: var(--bg-elevated); }
        .uat-row-retest { background: color-mix(in oklab, var(--info) 9%, transparent); border-left: 3px solid var(--info); }
        .uat-commit-badge { display: inline-flex; align-items: center; gap: 0.28rem; font-family: var(--font-mono); font-size: 0.72rem; font-weight: 700; padding: 0.14rem 0.45rem; border-radius: 4px; background: var(--code-bg); color: var(--code-text); border: 1px solid var(--code-border); }
        @media (max-width: 980px) { .uat-layout, .uat-signoff-grid { grid-template-columns: 1fr; } }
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

function formatTs(epoch) {
    if (!epoch) return '—';
    const num = Number(epoch);
    const dt = Number.isFinite(num) && num > 0 ? new Date(num > 1e11 ? num : num * 1000) : new Date(epoch);
    return Number.isNaN(dt.getTime()) ? '—' : dt.toLocaleString();
}

function statusPillClass(status) {
    const s = String(status || '').toLowerCase();
    if (s === 'pass' || s === 'signed_off' || s === 'approved') return 'uat-pill-ok';
    if (s === 'fail' || s === 'rejected') return 'uat-pill-danger';
    if (s === 'blocked' || s === 'conditional' || s === 'signoff_ready') return 'uat-pill-warn';
    if (s === 'retest_ready' || s === 'in_progress') return 'uat-pill-info';
    return '';
}

function priorityPillClass(prio) {
    const p = String(prio || 'P1').toUpperCase();
    if (p === 'P0') return 'uat-pill-danger';
    if (p === 'P1') return 'uat-pill-warn';
    if (p === 'P2') return 'uat-pill-info';
    return 'uat-pill-ok';
}

function computePriorityMetrics(execs) {
    const byPrio = {};
    PRIORITIES.forEach((p) => {
        const items = execs.filter(e => String(e.priority || 'P1').toUpperCase() === p);
        const total = items.length;
        const pass = items.filter(e => String(e.status || '').toLowerCase() === 'pass').length;
        const fail = items.filter(e => String(e.status || '').toLowerCase() === 'fail').length;
        const blocked = items.filter(e => String(e.status || '').toLowerCase() === 'blocked').length;
        const retest = items.filter(e => String(e.status || '').toLowerCase() === 'retest_ready').length;
        const skipped = items.filter(e => String(e.status || '').toLowerCase() === 'skipped').length;
        const pending = total - pass - fail - blocked - retest - skipped;
        const denom = total - skipped;
        const passRate = denom > 0 ? Math.round((pass / denom) * 1000) / 10 : null;
        byPrio[p] = { total, pass, fail, blocked, retest, skipped, pending, passRate };
    });

    const totalAll = execs.length;
    const blockedAll = execs.filter(e => String(e.status || '').toLowerCase() === 'blocked').length;
    const retestAll = execs.filter(e => String(e.status || '').toLowerCase() === 'retest_ready').length;
    const p0Fail = byPrio.P0.fail;
    const blockedPct = totalAll > 0 ? Math.round((blockedAll / totalAll) * 1000) / 10 : 0;
    return { byPrio, totalAll, blockedAll, blockedPct, retestAll, p0Fail };
}

async function loadCycles({ preserveSelection = true } = {}) {
    state.loadingCycles = true;
    state.error = '';
    renderTab();
    try {
        const params = new URLSearchParams({ project_id: state.projectId });
        const data = await PBWorkbench.apiJson(`/qa/uat/cycles?${params.toString()}`);
        state.cycles = Array.isArray(data) ? data : (Array.isArray(data?.cycles) ? data.cycles : []);
        if (preserveSelection && state.selectedCycleId && state.cycles.some(c => c.id === state.selectedCycleId)) {
            // keep selection
        } else {
            state.selectedCycleId = state.cycles[0]?.id || '';
        }
        if (state.selectedCycleId) {
            await loadExecutions(state.selectedCycleId);
        } else {
            state.executions = [];
        }
    } catch (err) {
        state.error = err?.message || 'Failed to load UAT cycles.';
        state.cycles = [];
        state.executions = [];
    } finally {
        state.loadingCycles = false;
        renderTab();
    }
}

async function loadExecutions(cycleId) {
    if (!cycleId) {
        state.executions = [];
        return;
    }
    state.loadingExecs = true;
    try {
        const params = new URLSearchParams({ project_id: state.projectId });
        const data = await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycleId)}/executions?${params.toString()}`);
        state.executions = Array.isArray(data) ? data : (Array.isArray(data?.executions) ? data.executions : []);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to load executions.', 'error');
        state.executions = [];
    } finally {
        state.loadingExecs = false;
    }
}

async function quickUpdateExecutionStatus(execId, nextStatus) {
    try {
        await PBWorkbench.apiJson(`/qa/uat/executions/${encodeURIComponent(execId)}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                status: nextStatus
            })
        });
        PBWorkbench.showToast(`Execution marked ${nextStatus}.`, 'success');
        await loadExecutions(state.selectedCycleId);
        renderTab();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to update execution.', 'error');
    }
}

function openCreateCycleModal() {
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-plus" aria-hidden="true"></i> New UAT / Regression Cycle</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="uatNewClose">Close</button>
        </div>
        <form id="uatNewForm" class="stack-form">
            <div class="form-group">
                <label for="uatNewName">Cycle Title</label>
                <input type="text" id="uatNewName" required placeholder="e.g. Release v3.1.0 UAT Cycle">
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="uatNewType">Cycle Type</label>
                    <select id="uatNewType">
                        <option value="uat">UAT</option>
                        <option value="regression">Regression</option>
                        <option value="smoke">Smoke</option>
                        <option value="release_gate">Release Gate</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="uatNewTag">Release Tag (optional)</label>
                    <input type="text" id="uatNewTag" class="code-font" placeholder="release-v3.1.0">
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="uatNewDocKey">Linked Doc Key (optional)</label>
                    <input type="text" id="uatNewDocKey" list="uatNewDocsDatalist" class="code-font" placeholder="Select or type doc_key...">
                    <datalist id="uatNewDocsDatalist"></datalist>
                </div>
                <div class="form-group">
                    <label for="uatNewDocVer">Doc Version (optional)</label>
                    <input type="text" id="uatNewDocVer" class="code-font" placeholder="e.g. v1.0.0">
                </div>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="uatNewCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="uatNewSubmit">Create Cycle</button>
            </div>
        </form>
    `;
    dlg.querySelector('#uatNewClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatNewCancel').addEventListener('click', () => dlg.close());
    PBWorkbench.apiJson(`/sources/documents?project_id=${encodeURIComponent(state.projectId)}&status=all`)
        .then((res) => {
            const dl = dlg.querySelector('#uatNewDocsDatalist');
            const docs = Array.isArray(res?.documents) ? res.documents : [];
            if (dl && docs.length) {
                dl.innerHTML = docs.map(d => `<option value="${esc(d.doc_key)}">${esc(d.title || d.doc_key)} (${esc(d.version || '')})</option>`).join('');
            }
        })
        .catch(() => {});
    dlg.querySelector('#uatNewForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#uatNewSubmit');
        btn.disabled = true;
        const name = dlg.querySelector('#uatNewName').value.trim();
        try {
            const created = await PBWorkbench.apiJson('/qa/uat/cycles', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    name,
                    title: name,
                    cycle_type: dlg.querySelector('#uatNewType').value,
                    release_tag: dlg.querySelector('#uatNewTag').value.trim() || undefined,
                    branch: state.branch || 'main',
                    source_id: state.sourceId || '__default__',
                    doc_key: dlg.querySelector('#uatNewDocKey').value.trim() || undefined,
                    doc_version: dlg.querySelector('#uatNewDocVer').value.trim() || undefined
                })
            });
            dlg.close();
            state.selectedCycleId = created?.id || created?.cycle?.id || '';
            PBWorkbench.showToast('UAT cycle created.', 'success');
            await loadCycles({ preserveSelection: true });
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to create cycle.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function openCloneCycleModal(cycle) {
    if (!cycle) return;
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-clone" aria-hidden="true"></i> Clone Regression Loop: <span class="code-font">${esc(cycle.cycle_code)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="uatCloneClose">Close</button>
        </div>
        <form id="uatCloneForm" class="stack-form">
            <div class="form-group">
                <label for="uatCloneName">Cloned Cycle Name</label>
                <input type="text" id="uatCloneName" required value="${esc(`${cycle.title || cycle.name || cycle.cycle_code} (Retest)`)}">
            </div>
            <div class="form-group">
                <label for="uatCloneMode">Regression Clone Mode</label>
                <select id="uatCloneMode">
                    <option value="retest_failed_and_impacted">retest_failed_and_impacted (Keep unimpacted PASS, reset FAIL/impacted + retest_count+1)</option>
                    <option value="carry_passed">carry_passed (Carry PASS, reset non-PASS + retest_count+1)</option>
                    <option value="full">full (Reset all executions to pending + retest_count+1)</option>
                </select>
            </div>
            <div class="form-group">
                <label for="uatCloneTag">Release Tag (optional override)</label>
                <input type="text" id="uatCloneTag" class="code-font" value="${esc(cycle.release_tag || '')}">
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="uatCloneCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="uatCloneSubmit">Clone Cycle</button>
            </div>
        </form>
    `;
    dlg.querySelector('#uatCloneClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatCloneCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatCloneForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#uatCloneSubmit');
        btn.disabled = true;
        try {
            const res = await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycle.id)}/clone`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    name: dlg.querySelector('#uatCloneName').value.trim(),
                    mode: dlg.querySelector('#uatCloneMode').value,
                    new_release_tag: dlg.querySelector('#uatCloneTag').value.trim() || undefined
                })
            });
            dlg.close();
            state.selectedCycleId = res?.id || res?.cycle?.id || state.selectedCycleId;
            PBWorkbench.showToast(`Cloned ${cycle.cycle_code} (${res?.reset_for_retest_count ?? 0} reset for retest).`, 'success');
            await loadCycles({ preserveSelection: true });
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to clone cycle.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function openAddExecutionModal(cycle) {
    if (!cycle) return;
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-list-check" aria-hidden="true"></i> Add Execution to <span class="code-font">${esc(cycle.cycle_code)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="uatAddExClose">Close</button>
        </div>
        <form id="uatAddExForm" class="stack-form">
            <div class="form-group">
                <label for="uatExTitle">Test Case Title</label>
                <input type="text" id="uatExTitle" required placeholder="e.g. Verify webhook HMAC signature replay rejection">
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="uatExPrio">Priority</label>
                    <select id="uatExPrio">
                        <option value="P0">P0 (Blocker)</option>
                        <option value="P1" selected>P1 (Critical Path)</option>
                        <option value="P2">P2 (Standard)</option>
                        <option value="P3">P3 (Low)</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="uatExSev">Severity</label>
                    <select id="uatExSev">
                        <option value="critical">critical</option>
                        <option value="high">high</option>
                        <option value="medium" selected>medium</option>
                        <option value="low">low</option>
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="uatExReq">Requirement ID (optional)</label>
                    <input type="text" id="uatExReq" class="code-font" placeholder="REQ-001">
                </div>
                <div class="form-group">
                    <label for="uatExIntent">Test Intent ID (optional)</label>
                    <input type="text" id="uatExIntent" class="code-font" placeholder="TC-001">
                </div>
            </div>
            <div class="form-group">
                <label for="uatExExpected">Expected Result</label>
                <textarea id="uatExExpected" rows="2" placeholder="HTTP 401 returned for replayed nonce..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="uatAddExCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="uatAddExSubmit">Add Execution</button>
            </div>
        </form>
    `;
    dlg.querySelector('#uatAddExClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatAddExCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatAddExForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#uatAddExSubmit');
        btn.disabled = true;
        try {
            await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycle.id)}/executions`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    title: dlg.querySelector('#uatExTitle').value.trim(),
                    priority: dlg.querySelector('#uatExPrio').value,
                    severity: dlg.querySelector('#uatExSev').value,
                    requirement_id: dlg.querySelector('#uatExReq').value.trim() || undefined,
                    test_intent_id: dlg.querySelector('#uatExIntent').value.trim() || undefined,
                    expected_result: dlg.querySelector('#uatExExpected').value.trim()
                })
            });
            dlg.close();
            PBWorkbench.showToast('Execution case added.', 'success');
            await loadExecutions(cycle.id);
            renderTab();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to add execution.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function openEditExecutionModal(exec) {
    if (!exec) return;
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> Update Execution</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="uatEditExClose">Close</button>
        </div>
        <form id="uatEditExForm" class="stack-form">
            <div style="font-weight:600;">${esc(exec.title || '')}</div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="uatEdStatus">Status</label>
                    <select id="uatEdStatus">
                        ${['pending', 'pass', 'fail', 'blocked', 'retest_ready', 'skipped'].map(s => `<option value="${s}"${exec.status === s ? ' selected' : ''}>${s}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="uatEdPrio">Priority</label>
                    <select id="uatEdPrio">
                        ${PRIORITIES.map(p => `<option value="${p}"${exec.priority === p ? ' selected' : ''}>${p}</option>`).join('')}
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="uatEdCommit">Fix Commit SHA</label>
                    <input type="text" id="uatEdCommit" class="code-font" value="${esc(exec.fix_commit_sha || '')}" placeholder="e.g. a1b2c3d">
                </div>
                <div class="form-group">
                    <label for="uatEdTicket">External Ticket Ref</label>
                    <input type="text" id="uatEdTicket" class="code-font" value="${esc(exec.external_ticket_ref || '')}" placeholder="e.g. PROJ-104">
                </div>
            </div>
            <div class="form-group">
                <label for="uatEdActual">Actual Result / Notes</label>
                <textarea id="uatEdActual" rows="3">${esc(exec.actual_result || '')}</textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="uatEditExCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="uatEditExSubmit">Save Update</button>
            </div>
        </form>
    `;
    dlg.querySelector('#uatEditExClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatEditExCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatEditExForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#uatEditExSubmit');
        btn.disabled = true;
        try {
            await PBWorkbench.apiJson(`/qa/uat/executions/${encodeURIComponent(exec.id)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    status: dlg.querySelector('#uatEdStatus').value,
                    priority: dlg.querySelector('#uatEdPrio').value,
                    fix_commit_sha: dlg.querySelector('#uatEdCommit').value.trim() || undefined,
                    external_ticket_ref: dlg.querySelector('#uatEdTicket').value.trim() || undefined,
                    actual_result: dlg.querySelector('#uatEdActual').value
                })
            });
            dlg.close();
            PBWorkbench.showToast('Execution updated.', 'success');
            await loadExecutions(state.selectedCycleId);
            renderTab();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to update execution.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function openQcSignoffModal(cycle, p0Failures) {
    if (!cycle) return;
    const dlg = getActionDialog();
    dlg.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-stamp" aria-hidden="true"></i> QC Sign-off: <span class="code-font">${esc(cycle.cycle_code)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="uatSignClose">Close</button>
        </div>
        <form id="uatSignForm" class="stack-form">
            ${p0Failures > 0 ? `<div class="qc-banner is-danger"><span><strong>Warning:</strong> ${p0Failures} P0 failure(s) remain open. Signing off as <code>signed_off</code> requires Force Override or switching to <code>signoff_ready</code>/<code>rejected</code>.</span></div>` : ''}
            <div class="form-group">
                <label for="uatSignDec">QC Sign-off Decision</label>
                <select id="uatSignDec">
                    <option value="signoff_ready">signoff_ready (Ready for Client UAT Sign-off)</option>
                    <option value="signed_off">signed_off (Internal QC Approved)</option>
                    <option value="rejected">rejected (QC Rejected)</option>
                </select>
            </div>
            ${p0Failures > 0 ? `
                <label style="display:inline-flex;align-items:center;gap:0.45rem;font-size:0.84rem;">
                    <input type="checkbox" id="uatSignForce"> Force override open P0 failures (audited)
                </label>
            ` : ''}
            <div class="form-group">
                <label for="uatSignNotes">Sign-off Notes</label>
                <textarea id="uatSignNotes" rows="3" placeholder="Summary of test results, known blockers, or conditions..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="uatSignCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="uatSignSubmit">Submit QC Sign-off</button>
            </div>
        </form>
    `;
    dlg.querySelector('#uatSignClose').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatSignCancel').addEventListener('click', () => dlg.close());
    dlg.querySelector('#uatSignForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dlg.querySelector('#uatSignSubmit');
        btn.disabled = true;
        try {
            await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycle.id)}/signoff`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    decision: dlg.querySelector('#uatSignDec').value,
                    force_override: Boolean(dlg.querySelector('#uatSignForce')?.checked),
                    notes: dlg.querySelector('#uatSignNotes').value.trim()
                })
            });
            dlg.close();
            PBWorkbench.showToast('QC Sign-off recorded.', 'success');
            await loadCycles({ preserveSelection: true });
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'QC Sign-off failed.', 'error');
            btn.disabled = false;
        }
    });
    dlg.showModal();
}

function renderSegmentedBar(m) {
    if (!m.total) {
        return `<div class="uat-seg-bar"><div class="uat-seg-pending" style="width:100%;"></div></div>`;
    }
    const pct = (n) => ((n / m.total) * 100).toFixed(2);
    return `
        <div class="uat-seg-bar" title="Pass ${m.pass} | Retest Ready ${m.retest} | Blocked ${m.blocked} | Fail ${m.fail} | Pending ${m.pending}">
            ${m.pass ? `<div class="uat-seg-pass" style="width:${pct(m.pass)}%;"></div>` : ''}
            ${m.retest ? `<div class="uat-seg-retest" style="width:${pct(m.retest)}%;"></div>` : ''}
            ${m.blocked ? `<div class="uat-seg-blocked" style="width:${pct(m.blocked)}%;"></div>` : ''}
            ${m.fail ? `<div class="uat-seg-fail" style="width:${pct(m.fail)}%;"></div>` : ''}
            ${m.pending ? `<div class="uat-seg-pending" style="width:${pct(m.pending)}%;"></div>` : ''}
        </div>
    `;
}

function renderCycleDetail(cycle) {
    if (!cycle) {
        return `<div class="card dh-empty-state"><i class="fa-solid fa-clipboard-check dh-empty-icon" aria-hidden="true"></i><p class="description-text">Select or create a UAT / Regression cycle to track executions and sign-offs.</p></div>`;
    }

    const metrics = computePriorityMetrics(state.executions);
    const filteredExecs = state.executions.filter((ex) => {
        if (state.filters.status && String(ex.status || '').toLowerCase() !== state.filters.status) return false;
        if (state.filters.priority && String(ex.priority || '').toUpperCase() !== state.filters.priority) return false;
        if (state.filters.q) {
            const q = state.filters.q.toLowerCase();
            const hay = `${ex.title || ''} ${ex.requirement_id || ''} ${ex.test_intent_id || ''} ${ex.fix_commit_sha || ''} ${ex.external_ticket_ref || ''}`.toLowerCase();
            if (!hay.includes(q)) return false;
        }
        return true;
    });

    const qcStatus = String(cycle.status || 'planned');
    const clientStatus = cycle.client_signoff_status || 'pending';
    const totalExecCount = state.executions.length;
    const linkedReqCount = state.executions.filter((ex) => String(ex?.requirement_id || '').trim() !== '').length;

    return `
        <div style="display:flex;flex-direction:column;gap:1rem;">
            <div class="card stack-form">
                <div class="uat-header-row">
                    <div>
                        <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;margin-bottom:0.3rem;">
                            <span class="uat-pill uat-pill-info code-font">${esc(cycle.cycle_code || cycle.id)}</span>
                            <span class="uat-pill">${esc(cycle.cycle_type || 'uat')}</span>
                            ${cycle.release_tag ? `<span class="uat-pill code-font">${esc(cycle.release_tag)}</span>` : ''}
                            ${cycle.parent_cycle_id ? `<span class="uat-pill uat-pill-warn">Cloned from ${esc(cycle.parent_cycle_id)}</span>` : ''}
                            <span class="uat-pill ${linkedReqCount > 0 ? 'uat-pill-ok' : 'uat-pill-warn'}">Linked REQ: ${esc(linkedReqCount)}/${esc(totalExecCount)}</span>
                            ${metrics.retestAll > 0 ? `<span class="uat-pill uat-pill-info">${metrics.retestAll} Retest Ready</span>` : ''}
                        </div>
                        <h3 style="margin:0;">${esc(cycle.title || cycle.name || '')}</h3>
                    </div>
                    <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                        <button type="button" class="btn btn-secondary btn-sm" id="uatAddExecBtn">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> Add Execution
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="uatSyncRtmBtn" ${state.syncingRtmLinks ? 'disabled' : ''}>
                            <i class="fa-solid ${state.syncingRtmLinks ? 'fa-spinner fa-spin' : 'fa-link'}" aria-hidden="true"></i> ${state.syncingRtmLinks ? 'Syncing RTM...' : 'Sync RTM Links'}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="uatCloneBtn">
                            <i class="fa-solid fa-clone" aria-hidden="true"></i> Clone Regression Loop
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" id="uatQcSignoffBtn">
                            <i class="fa-solid fa-stamp" aria-hidden="true"></i> QC Sign-off
                        </button>
                    </div>
                </div>

                <!-- Dual QC & Client UAT Sign-off Badges -->
                <div class="uat-signoff-grid">
                    <div class="uat-signoff-box">
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;">
                            <strong><i class="fa-solid fa-shield-check" aria-hidden="true"></i> Internal QC Sign-off</strong>
                            <span class="uat-pill ${statusPillClass(qcStatus)}">${esc(qcStatus)}</span>
                        </div>
                        <div class="description-text" style="margin:0;font-size:0.78rem;">
                            ${cycle.signoff_by ? `By @${esc(cycle.signoff_by)} · ${esc(formatTs(cycle.signoff_at))}` : 'Awaiting internal QC sign-off'}
                        </div>
                        ${cycle.signoff_notes ? `<div style="font-size:0.78rem;">${esc(cycle.signoff_notes)}</div>` : ''}
                    </div>
                    <div class="uat-signoff-box">
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;">
                            <strong><i class="fa-solid fa-user-check" aria-hidden="true"></i> Client UAT Sign-off</strong>
                            <span class="uat-pill ${statusPillClass(clientStatus)}">${esc(clientStatus === 'pending' ? 'Pending Client Sign-off' : clientStatus)}</span>
                        </div>
                        <div class="description-text" style="margin:0;font-size:0.78rem;">
                            ${cycle.client_signoff_by ? `By @${esc(cycle.client_signoff_by)} · ${esc(formatTs(cycle.client_signoff_at))}` : 'Client signs off independently on /app/portal'}
                        </div>
                        ${cycle.client_signoff_notes ? `<div style="font-size:0.78rem;">${esc(cycle.client_signoff_notes)}</div>` : ''}
                    </div>
                </div>

                <!-- Segmented P0..P3 Pass-Rate Bars & blocked_pct -->
                <div>
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;margin-bottom:0.5rem;">
                        <strong>Priority Pass-Rate Breakdown (P0–P3)</strong>
                        <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                            <span class="uat-pill ${metrics.blockedPct > 0 ? 'uat-pill-warn' : 'uat-pill-ok'}">
                                blocked_pct: ${metrics.blockedPct}% (${metrics.blockedAll}/${metrics.totalAll})
                            </span>
                            <span class="uat-pill ${metrics.p0Fail > 0 ? 'uat-pill-danger' : 'uat-pill-ok'}">
                                P0 Failures: ${metrics.p0Fail}
                            </span>
                        </div>
                    </div>
                    <div class="uat-prio-grid">
                        ${PRIORITIES.map((p) => {
                            const m = metrics.byPrio[p];
                            return `
                                <div class="uat-prio-card">
                                    <div style="display:flex;align-items:center;justify-content:space-between;">
                                        <span class="uat-pill ${priorityPillClass(p)}">${p}</span>
                                        <span style="font-weight:700;font-size:0.86rem;">${m.passRate === null ? '—' : `${m.passRate}%`}</span>
                                    </div>
                                    ${renderSegmentedBar(m)}
                                    <div class="description-text" style="margin:0;font-size:0.72rem;">
                                        ${m.pass} pass · ${m.fail} fail · ${m.blocked} blk · ${m.retest} retest
                                    </div>
                                </div>
                            `;
                        }).join('')}
                    </div>
                </div>
            </div>

            <!-- Executions Table -->
            <div class="card stack-form">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.6rem;flex-wrap:wrap;">
                    <h3 style="margin:0;">Executions (${filteredExecs.length}/${state.executions.length})</h3>
                    <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                        <input type="text" id="uatExecSearch" value="${esc(state.filters.q)}" placeholder="Filter title, req, SHA..." style="width:180px;">
                        <select id="uatExecStatusFilter">
                            <option value="">All Statuses</option>
                            ${['pending', 'pass', 'fail', 'blocked', 'retest_ready', 'skipped'].map(s => `<option value="${s}"${state.filters.status === s ? ' selected' : ''}>${s}</option>`).join('')}
                        </select>
                        <select id="uatExecPrioFilter">
                            <option value="">All Priorities</option>
                            ${PRIORITIES.map(p => `<option value="${p}"${state.filters.priority === p ? ' selected' : ''}>${p}</option>`).join('')}
                        </select>
                    </div>
                </div>

                ${filteredExecs.length ? `
                    <div class="uat-table-wrap">
                        <table class="uat-table">
                            <thead>
                                <tr>
                                    <th>Case &amp; Links</th>
                                    <th>Priority</th>
                                    <th>Status &amp; Retest</th>
                                    <th>Fix Commit / Ticket</th>
                                    <th>Quick Actions</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${filteredExecs.map((ex) => {
                                    const isRetestReady = String(ex.status || '').toLowerCase() === 'retest_ready';
                                    const shortSha = ex.fix_commit_sha ? String(ex.fix_commit_sha).slice(0, 10) : '';
                                    return `
                                        <tr class="${isRetestReady ? 'uat-row-retest' : ''}">
                                            <td>
                                                <div style="font-weight:600;">${esc(ex.title || 'Untitled')}</div>
                                                <div style="display:flex;gap:0.3rem;flex-wrap:wrap;margin-top:0.25rem;">
                                                    ${ex.requirement_id ? `<span class="uat-pill uat-pill-info code-font">${esc(ex.requirement_id)}</span>` : ''}
                                                    ${ex.test_intent_id ? `<span class="uat-pill code-font">${esc(ex.test_intent_id)}</span>` : ''}
                                                    ${ex.rca_incident_id ? `<span class="uat-pill uat-pill-danger code-font">RCA: ${esc(ex.rca_incident_id)}</span>` : ''}
                                                </div>
                                                ${ex.expected_result ? `<div class="description-text" style="margin:0.25rem 0 0;font-size:0.75rem;">Expected: ${esc(ex.expected_result)}</div>` : ''}
                                            </td>
                                            <td><span class="uat-pill ${priorityPillClass(ex.priority)}">${esc(ex.priority || 'P1')}</span></td>
                                            <td>
                                                <div style="display:flex;flex-direction:column;gap:0.25rem;align-items:flex-start;">
                                                    <span class="uat-pill ${statusPillClass(ex.status)}">
                                                        ${isRetestReady ? '<i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> ' : ''}
                                                        ${esc(ex.status || 'pending')}
                                                    </span>
                                                    ${Number(ex.retest_count || 0) > 0 ? `<span class="uat-pill">Retest #${esc(String(ex.retest_count))}</span>` : ''}
                                                </div>
                                            </td>
                                            <td>
                                                <div style="display:flex;flex-direction:column;gap:0.25rem;align-items:flex-start;">
                                                    ${shortSha ? `<span class="uat-commit-badge" title="${esc(ex.fix_commit_sha)}"><i class="fa-solid fa-code-commit" aria-hidden="true"></i> ${esc(shortSha)}</span>` : '<span class="description-text" style="font-size:0.75rem;">—</span>'}
                                                    ${ex.external_ticket_ref ? `<span class="uat-pill code-font">${esc(ex.external_ticket_ref)}</span>` : ''}
                                                </div>
                                            </td>
                                            <td>
                                                <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                                                    <button type="button" class="btn btn-secondary btn-sm" data-uat-quick="${esc(ex.id)}" data-uat-next="pass">Pass</button>
                                                    <button type="button" class="btn btn-danger btn-sm" data-uat-quick="${esc(ex.id)}" data-uat-next="fail">Fail</button>
                                                    <button type="button" class="btn btn-amber btn-sm" data-uat-quick="${esc(ex.id)}" data-uat-next="blocked">Block</button>
                                                    <button type="button" class="btn btn-secondary btn-sm" data-uat-edit="${esc(ex.id)}">Edit</button>
                                                </div>
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>
                ` : '<p class="description-text" style="margin:0;">No UAT executions match the current filter.</p>'}
            </div>
        </div>
    `;
}

async function syncCycleRtmLinks(cycle) {
    if (!cycle || state.syncingRtmLinks || PBWorkbench.isPortalOnly()) return;
    state.syncingRtmLinks = true;
    renderTab();
    try {
        const rawBranch = cycle.branch || state.branch || 'main';
        const branch = rawBranch === '%' ? 'main' : rawBranch;
        const res = await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycle.id)}/sync-rtm-links`, {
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
            `Synced ${totalSynced} RTM link(s) — Coverage: ${covBefore} -> ${covAfter} requirement(s).`,
            totalSynced > 0 || covAfter > covBefore ? 'success' : 'info'
        );
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to sync RTM links.', 'error');
    } finally {
        state.syncingRtmLinks = false;
        renderTab();
    }
}

function bindEvents() {
    if (!hostContainer) return;
    hostContainer.querySelector('#uatNewCycleBtn')?.addEventListener('click', openCreateCycleModal);
    hostContainer.querySelector('#uatRefreshBtn')?.addEventListener('click', () => loadCycles({ preserveSelection: true }));

    hostContainer.querySelectorAll('[data-uat-cycle]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            state.selectedCycleId = btn.getAttribute('data-uat-cycle');
            await loadExecutions(state.selectedCycleId);
            renderTab();
        });
    });

    const activeCycle = state.cycles.find(c => c.id === state.selectedCycleId) || null;
    hostContainer.querySelector('#uatAddExecBtn')?.addEventListener('click', () => openAddExecutionModal(activeCycle));
    hostContainer.querySelector('#uatSyncRtmBtn')?.addEventListener('click', () => syncCycleRtmLinks(activeCycle));
    hostContainer.querySelector('#uatCloneBtn')?.addEventListener('click', () => openCloneCycleModal(activeCycle));
    hostContainer.querySelector('#uatQcSignoffBtn')?.addEventListener('click', () => {
        const m = computePriorityMetrics(state.executions);
        openQcSignoffModal(activeCycle, m.p0Fail);
    });

    hostContainer.querySelector('#uatExecSearch')?.addEventListener('input', (e) => {
        state.filters.q = e.target.value;
        renderTab();
    });
    hostContainer.querySelector('#uatExecStatusFilter')?.addEventListener('change', (e) => {
        state.filters.status = e.target.value;
        renderTab();
    });
    hostContainer.querySelector('#uatExecPrioFilter')?.addEventListener('change', (e) => {
        state.filters.priority = e.target.value;
        renderTab();
    });

    hostContainer.querySelectorAll('[data-uat-quick]').forEach((btn) => {
        btn.addEventListener('click', () => {
            quickUpdateExecutionStatus(btn.getAttribute('data-uat-quick'), btn.getAttribute('data-uat-next'));
        });
    });
    hostContainer.querySelectorAll('[data-uat-edit]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const eid = btn.getAttribute('data-uat-edit');
            const ex = state.executions.find(x => x.id === eid);
            if (ex) openEditExecutionModal(ex);
        });
    });
}

function renderTab() {
    if (!hostContainer) return;
    injectStyles();

    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `<div class="card"><p class="description-text">Use the Client Portal (/app/portal) to view UAT progress and submit Client UAT Sign-off.</p></div>`;
        return;
    }

    const activeCycle = state.cycles.find(c => c.id === state.selectedCycleId) || null;

    hostContainer.innerHTML = `
        <div class="uat-shell">
            <div class="view-header uat-header-row">
                <div>
                    <h2>UAT &amp; Regression Cycles</h2>
                    <p class="description-text">Manage UAT/Regression cycles, segmented P0–P3 pass rates, webhook-synced retest readiness, and dual QC/Client sign-offs.</p>
                </div>
                <div style="display:flex;gap:0.5rem;flex-wrap:wrap;">
                    <button type="button" class="btn btn-secondary" id="uatRefreshBtn" ${state.loadingCycles ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> Refresh
                    </button>
                    <button type="button" class="btn btn-primary" id="uatNewCycleBtn">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> New Cycle
                    </button>
                </div>
            </div>

            ${state.error ? `<div class="card"><div class="uat-pill uat-pill-danger">${esc(state.error)}</div></div>` : ''}

            <div class="uat-layout">
                <div class="card" style="padding:0.85rem;">
                    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:0.6rem;">
                        <strong>Cycles (${state.cycles.length})</strong>
                        <span class="uat-pill code-font">${esc(state.projectId)}</span>
                    </div>
                    <div class="uat-cycle-list">
                        ${state.cycles.length ? state.cycles.map((c) => `
                            <button type="button" class="uat-cycle-card ${c.id === state.selectedCycleId ? 'is-selected' : ''}" data-uat-cycle="${esc(c.id)}">
                                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;">
                                    <span class="code-font" style="font-weight:700;">${esc(c.cycle_code || c.id)}</span>
                                    <span class="uat-pill ${statusPillClass(c.status)}">${esc(c.status || 'planned')}</span>
                                </div>
                                <div style="font-weight:600;font-size:0.84rem;">${esc(c.title || c.name || '')}</div>
                                <div style="display:flex;gap:0.35rem;flex-wrap:wrap;font-size:0.72rem;color:var(--text-muted);">
                                    <span>${esc(c.cycle_type || 'uat')}</span>
                                    ${c.release_tag ? `<span>· ${esc(c.release_tag)}</span>` : ''}
                                    ${c.client_signoff_status ? `<span>· Client: ${esc(c.client_signoff_status)}</span>` : ''}
                                </div>
                            </button>
                        `).join('') : '<p class="description-text" style="margin:0;">No UAT cycles yet. Click New Cycle to create one.</p>'}
                    </div>
                </div>

                <div>
                    ${renderCycleDetail(activeCycle)}
                </div>
            </div>
        </div>
    `;

    bindEvents();
}

/**
 * Activate `/app/qa/uat` tab hook.
 */
export async function onActivate(payload = {}) {
    if (payload.container) {
        hostContainer = payload.container;
    } else if (!hostContainer) {
        hostContainer = document.getElementById('qcUatTab');
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx.projectId || 'default';
    const nextBr = ctx.branch === '%' ? 'main' : (ctx.branch || 'main');
    const changed = nextProj !== state.projectId || nextBr !== state.branch;

    state.projectId = nextProj;
    state.sourceId = ctx.sourceId || '';
    state.branch = nextBr;

    if (changed || contextDirty || state.cycles.length === 0) {
        contextDirty = false;
        await loadCycles({ preserveSelection: !changed });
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
        hostContainer = container || document.getElementById('qcUatTab');
    }
}

PBWorkbench.registerTabHooks('qcUatTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const nextProj = nextCtx?.projectId || 'default';
    const nextBr = nextCtx?.branch === '%' ? 'main' : (nextCtx?.branch || 'main');
    if (nextProj === state.projectId && nextBr === state.branch) return;

    state.projectId = nextProj;
    state.sourceId = nextCtx?.sourceId || '';
    state.branch = nextBr;
    state.selectedCycleId = '';

    const tabEl = hostContainer || document.getElementById('qcUatTab');
    if (tabEl && tabEl.classList.contains('active')) {
        loadCycles({ preserveSelection: false });
    } else {
        contextDirty = true;
    }
});

export default { init, onActivate };
