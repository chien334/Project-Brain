/**
 * ProjectBrain v3.1 — Side-by-Side & Unified Document Diff Viewer (`doc_diff_viewer.js`)
 *
 * Features:
 * - Side-by-Side and Unified Diff views backed by `GET /sources/documents/{doc_key}/diff`
 * - Cross-branch (`from_branch`/`to_branch`) and cross-source (`from_source_id`/`to_source_id`) selectors
 * - Unit change filter (`all` | `modified` | `added` | `removed`) and unit summary badges
 * - AI Semantic Summary banner displaying `provider_used` & `fallback_reason`
 * - Optional Pre-Approval Impact Preview (`GET /sources/documents/{doc_key}/impact`)
 * - Strict XSS safety: every dynamic string goes through `PBWorkbench.escapeHTML` or `renderSafeMarkdown`
 */

import { PBWorkbench } from './workbench_bridge.js';

const DIALOG_ID = 'docDiffViewerDialog';
const MAX_LCS_LINES = 1800;

let activeState = {
    projectId: 'default',
    docKey: '',
    fromVersion: '',
    toVersion: '',
    branch: 'main',
    fromBranch: 'main',
    toBranch: 'main',
    sourceId: '',
    fromSourceId: '',
    toSourceId: '',
    viewMode: 'side-by-side',
    unitFilter: 'all',
    aiSummary: false,
    versions: [],
    branches: [],
    sources: [],
    diffData: null,
    impactData: null,
    loading: false,
    impactLoading: false,
    error: ''
};

const esc = (v) => PBWorkbench.escapeHTML(v);

function buildOptionList(items, selectedVal, fallbackLabel = '') {
    const seen = new Set();
    const list = [];
    (Array.isArray(items) ? items : []).forEach((item) => {
        const val = typeof item === 'string' ? item : String(item?.value ?? '');
        const label = typeof item === 'string' ? item : String(item?.label ?? val);
        if (!val && val !== '') return;
        if (seen.has(val)) return;
        seen.add(val);
        list.push({ value: val, label: label || val });
    });
    if (selectedVal && !seen.has(selectedVal)) {
        list.unshift({ value: selectedVal, label: fallbackLabel || selectedVal });
    }
    return list.map(({ value, label }) => {
        const sel = value === selectedVal ? ' selected' : '';
        return `<option value="${esc(value)}"${sel}>${esc(label)}</option>`;
    }).join('');
}

/**
 * Compute bounded line-level diff operations (`ctx`, `del`, `add`) between two texts.
 */
function computeLineOps(fromText, toText) {
    const a = String(fromText || '').replace(/\r\n?/g, '\n').split('\n');
    const b = String(toText || '').replace(/\r\n?/g, '\n').split('\n');

    if (a.length === 1 && a[0] === '' && b.length === 1 && b[0] === '') {
        return [];
    }

    // Trim common prefix & suffix to reduce DP matrix size
    let prefix = 0;
    while (prefix < a.length && prefix < b.length && a[prefix] === b[prefix]) {
        prefix += 1;
    }
    let suffix = 0;
    while (
        suffix < (a.length - prefix) &&
        suffix < (b.length - prefix) &&
        a[a.length - 1 - suffix] === b[b.length - 1 - suffix]
    ) {
        suffix += 1;
    }

    const ops = [];
    for (let i = 0; i < prefix; i += 1) {
        ops.push({ type: 'ctx', leftNo: i + 1, rightNo: i + 1, text: a[i] });
    }

    const midA = a.slice(prefix, a.length - suffix);
    const midB = b.slice(prefix, b.length - suffix);

    if (midA.length * midB.length > MAX_LCS_LINES * MAX_LCS_LINES || (midA.length + midB.length) > MAX_LCS_LINES * 2) {
        // Fallback linear emit when diff block exceeds safe browser memory bounds
        midA.forEach((line, idx) => {
            ops.push({ type: 'del', leftNo: prefix + idx + 1, rightNo: null, text: line });
        });
        midB.forEach((line, idx) => {
            ops.push({ type: 'add', leftNo: null, rightNo: prefix + idx + 1, text: line });
        });
    } else if (midA.length > 0 || midB.length > 0) {
        const m = midA.length;
        const n = midB.length;
        const dp = Array.from({ length: m + 1 }, () => new Uint32Array(n + 1));

        for (let i = m - 1; i >= 0; i -= 1) {
            for (let j = n - 1; j >= 0; j -= 1) {
                if (midA[i] === midB[j]) {
                    dp[i][j] = dp[i + 1][j + 1] + 1;
                } else {
                    dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
                }
            }
        }

        let i = 0;
        let j = 0;
        while (i < m && j < n) {
            if (midA[i] === midB[j]) {
                ops.push({ type: 'ctx', leftNo: prefix + i + 1, rightNo: prefix + j + 1, text: midA[i] });
                i += 1;
                j += 1;
            } else if (dp[i + 1][j] >= dp[i][j + 1]) {
                ops.push({ type: 'del', leftNo: prefix + i + 1, rightNo: null, text: midA[i] });
                i += 1;
            } else {
                ops.push({ type: 'add', leftNo: null, rightNo: prefix + j + 1, text: midB[j] });
                j += 1;
            }
        }
        while (i < m) {
            ops.push({ type: 'del', leftNo: prefix + i + 1, rightNo: null, text: midA[i] });
            i += 1;
        }
        while (j < n) {
            ops.push({ type: 'add', leftNo: null, rightNo: prefix + j + 1, text: midB[j] });
            j += 1;
        }
    }

    for (let k = 0; k < suffix; k += 1) {
        const aIdx = a.length - suffix + k;
        const bIdx = b.length - suffix + k;
        ops.push({ type: 'ctx', leftNo: aIdx + 1, rightNo: bIdx + 1, text: a[aIdx] });
    }

    return ops;
}

/**
 * Align `del` + `add` runs into paired Side-by-Side rows.
 */
function buildSideBySideRows(ops) {
    const rows = [];
    let idx = 0;
    while (idx < ops.length) {
        const op = ops[idx];
        if (op.type === 'ctx') {
            rows.push({
                left: { no: op.leftNo, text: op.text, cls: 'diff-ctx' },
                right: { no: op.rightNo, text: op.text, cls: 'diff-ctx' }
            });
            idx += 1;
            continue;
        }
        const dels = [];
        const adds = [];
        while (idx < ops.length && ops[idx].type !== 'ctx') {
            if (ops[idx].type === 'del') dels.push(ops[idx]);
            else adds.push(ops[idx]);
            idx += 1;
        }
        const count = Math.max(dels.length, adds.length);
        for (let k = 0; k < count; k += 1) {
            const d = dels[k] || null;
            const a = adds[k] || null;
            rows.push({
                left: d ? { no: d.leftNo, text: d.text, cls: 'diff-del' } : { no: '', text: '', cls: 'diff-empty' },
                right: a ? { no: a.rightNo, text: a.text, cls: 'diff-add' } : { no: '', text: '', cls: 'diff-empty' }
            });
        }
    }
    return rows;
}

function parseUnifiedDiffToOps(unifiedText) {
    const lines = String(unifiedText || '').replace(/\r\n?/g, '\n').split('\n');
    const ops = [];
    let leftNo = 1;
    let rightNo = 1;

    for (const line of lines) {
        if (line.startsWith('---') || line.startsWith('+++')) {
            ops.push({ type: 'meta', leftNo: '', rightNo: '', text: line });
        } else if (line.startsWith('@@')) {
            const m = line.match(/@@\s*-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s*@@/);
            if (m) {
                leftNo = Number(m[1]) || 1;
                rightNo = Number(m[2]) || 1;
            }
            ops.push({ type: 'hunk', leftNo: '...', rightNo: '...', text: line });
        } else if (line.startsWith('-')) {
            ops.push({ type: 'del', leftNo, rightNo: null, text: line.slice(1) });
            leftNo += 1;
        } else if (line.startsWith('+')) {
            ops.push({ type: 'add', leftNo: null, rightNo, text: line.slice(1) });
            rightNo += 1;
        } else {
            const content = line.startsWith(' ') ? line.slice(1) : line;
            ops.push({ type: 'ctx', leftNo, rightNo, text: content });
            leftNo += 1;
            rightNo += 1;
        }
    }
    return ops;
}

function renderUnifiedLinesHtml(ops) {
    if (!ops || ops.length === 0) {
        return '<div class="placeholder-item">No line-level differences detected between these versions.</div>';
    }
    const rowsHtml = ops.map((op) => {
        if (op.type === 'meta' || op.type === 'hunk') {
            return `<div class="doc-diff-line diff-hunk"><span class="doc-diff-ln"></span><span class="doc-diff-ln"></span><span class="doc-diff-sig">@@</span><span class="doc-diff-code">${esc(op.text)}</span></div>`;
        }
        const cls = op.type === 'add' ? 'diff-add' : (op.type === 'del' ? 'diff-del' : 'diff-ctx');
        const sig = op.type === 'add' ? '+' : (op.type === 'del' ? '-' : ' ');
        const lNo = op.leftNo != null ? String(op.leftNo) : '';
        const rNo = op.rightNo != null ? String(op.rightNo) : '';
        return `<div class="doc-diff-line ${cls}"><span class="doc-diff-ln mono-num">${esc(lNo)}</span><span class="doc-diff-ln mono-num">${esc(rNo)}</span><span class="doc-diff-sig">${esc(sig)}</span><span class="doc-diff-code">${esc(op.text)}</span></div>`;
    }).join('');
    return `<div class="doc-diff-unified-box">${rowsHtml}</div>`;
}

function renderSideBySideHtml(ops, fromLabel, toLabel) {
    const cleanOps = (ops || []).filter(op => op.type !== 'meta' && op.type !== 'hunk');
    if (cleanOps.length === 0) {
        return '<div class="placeholder-item">No line-level differences detected between these versions.</div>';
    }
    const rows = buildSideBySideRows(cleanOps);
    const bodyHtml = rows.map((r) => `
        <tr class="doc-diff-sbs-row">
            <td class="doc-diff-ln mono-num ${r.left.cls}">${esc(r.left.no)}</td>
            <td class="doc-diff-code ${r.left.cls}">${esc(r.left.text)}</td>
            <td class="doc-diff-ln mono-num ${r.right.cls}">${esc(r.right.no)}</td>
            <td class="doc-diff-code ${r.right.cls}">${esc(r.right.text)}</td>
        </tr>
    `).join('');

    return `
        <div class="doc-diff-sbs-wrap">
            <table class="doc-diff-sbs-table">
                <thead>
                    <tr>
                        <th class="doc-diff-ln-col">#</th>
                        <th>Base: ${esc(fromLabel)}</th>
                        <th class="doc-diff-ln-col">#</th>
                        <th>Target: ${esc(toLabel)}</th>
                    </tr>
                </thead>
                <tbody>${bodyHtml}</tbody>
            </table>
        </div>
    `;
}

function renderUnitChangesHtml(data, filterMode) {
    const modified = Array.isArray(data?.modified) ? data.modified : [];
    const added = Array.isArray(data?.added) ? data.added : [];
    const removed = Array.isArray(data?.removed) ? data.removed : [];

    const items = [];
    if (filterMode === 'all' || filterMode === 'modified') {
        modified.forEach((m) => items.push({ kind: 'modified', item: m }));
    }
    if (filterMode === 'all' || filterMode === 'added') {
        added.forEach((a) => items.push({ kind: 'added', item: a }));
    }
    if (filterMode === 'all' || filterMode === 'removed') {
        removed.forEach((r) => items.push({ kind: 'removed', item: r }));
    }

    if (items.length === 0) {
        return `<div class="placeholder-item">No unit changes matching filter "${esc(filterMode)}".</div>`;
    }

    return items.map(({ kind, item }) => {
        const badgeCls = kind === 'added' ? 'added' : (kind === 'removed' ? 'deleted' : 'modified');
        const title = kind === 'modified'
            ? `${item.from_title || `Unit #${item.from_unit_index}`} → ${item.to_title || `Unit #${item.to_unit_index}`}`
            : (item.unit_title || `Unit #${item.unit_index ?? 0}`);
        const sub = kind === 'modified'
            ? `unit #${item.from_unit_index} → #${item.to_unit_index} · ${(item.from_sha256 || '').slice(0, 8)} → ${(item.to_sha256 || '').slice(0, 8)}`
            : `unit #${item.unit_index ?? 0} · ${(item.unit_sha256 || '').slice(0, 12)}`;

        const snippet = item.from_markdown || item.to_markdown || item.markdown_text
            ? `<div class="doc-diff-unit-snippet">
                ${item.from_markdown ? `<div class="diff-del doc-diff-snippet-block"><strong>-</strong> ${esc(item.from_markdown.slice(0, 400))}</div>` : ''}
                ${item.to_markdown ? `<div class="diff-add doc-diff-snippet-block"><strong>+</strong> ${esc(item.to_markdown.slice(0, 400))}</div>` : ''}
                ${!item.from_markdown && !item.to_markdown && item.markdown_text ? `<div class="diff-ctx doc-diff-snippet-block">${esc(item.markdown_text.slice(0, 400))}</div>` : ''}
            </div>`
            : '';

        return `
            <div class="diff-item">
                <div class="diff-item-header">
                    <span class="diff-item-title">${esc(title)}</span>
                    <span class="diff-change-badge ${badgeCls}">${esc(kind)}</span>
                </div>
                <div class="diff-item-sub">${esc(item.unit_type || 'section')} · ${esc(sub)}</div>
                ${snippet}
            </div>
        `;
    }).join('');
}

function renderImpactPanelHtml(impactData) {
    if (!impactData) return '';
    const risk = String(impactData.risk_level || 'low').toLowerCase();
    const riskCls = risk === 'critical' || risk === 'high' ? 'danger' : (risk === 'medium' ? 'warning' : 'success');
    const breaking = Array.isArray(impactData.openapi_breaking_changes) ? impactData.openapi_breaking_changes : [];
    const reqs = Array.isArray(impactData.impacted_requirements) ? impactData.impacted_requirements : [];
    const symbols = Array.isArray(impactData.impacted_code_symbols) ? impactData.impacted_code_symbols : [];
    const contracts = Array.isArray(impactData.impacted_cross_source_contracts) ? impactData.impacted_cross_source_contracts : [];
    const tests = Array.isArray(impactData.impacted_test_intents) ? impactData.impacted_test_intents : [];

    return `
        <div class="dh-impact-panel card">
            <div class="card-title-row">
                <h4><i class="fa-solid fa-burst" aria-hidden="true"></i> Change Impact Blast Radius</h4>
                <span class="status-tag ${riskCls}">Risk: ${esc(risk.toUpperCase())}</span>
            </div>
            <div class="dh-impact-grid">
                <div class="dh-impact-stat">
                    <span class="telemetry-k">OpenAPI Breaking</span>
                    <span class="telemetry-v mono-num">${esc(breaking.length)}</span>
                </div>
                <div class="dh-impact-stat">
                    <span class="telemetry-k">Drifted Requirements</span>
                    <span class="telemetry-v mono-num">${esc(reqs.length)}</span>
                </div>
                <div class="dh-impact-stat">
                    <span class="telemetry-k">Impacted Code Symbols</span>
                    <span class="telemetry-v mono-num">${esc(symbols.length)}</span>
                </div>
                <div class="dh-impact-stat">
                    <span class="telemetry-k">Cross-Source Contracts</span>
                    <span class="telemetry-v mono-num">${esc(contracts.length)}</span>
                </div>
                <div class="dh-impact-stat">
                    <span class="telemetry-k">Tests to Re-Run</span>
                    <span class="telemetry-v mono-num">${esc(tests.length)}</span>
                </div>
            </div>
            ${breaking.length > 0 ? `
                <div class="dh-impact-list">
                    <strong>OpenAPI Breaking Changes:</strong>
                    <ul>${breaking.map(b => `<li><code>${esc(typeof b === 'string' ? b : (b.summary || b.path || JSON.stringify(b)))}</code></li>`).join('')}</ul>
                </div>
            ` : ''}
            ${reqs.length > 0 ? `
                <div class="dh-impact-list">
                    <strong>Impacted Requirements:</strong>
                    <ul>${reqs.slice(0, 12).map(r => `<li><span class="code-font">${esc(r.req_code || r.id || '')}</span> — ${esc(r.title || '')}</li>`).join('')}</ul>
                </div>
            ` : ''}
        </div>
    `;
}

function ensureDialogElement() {
    let dialog = document.getElementById(DIALOG_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = DIALOG_ID;
        dialog.className = 'wb-dialog doc-diff-dialog';
        dialog.setAttribute('aria-label', 'Document Version Diff Viewer');
        document.body.appendChild(dialog);
        bindDialogEvents(dialog);
    }
    return dialog;
}

function renderDialog() {
    const dialog = ensureDialogElement();
    const isPortal = PBWorkbench.isPortalOnly();

    const versionOptions = (activeState.versions || []).map(v => {
        const ver = v.version || v.doc_version || '';
        const br = v.branch ? ` (${v.branch}${v.source_id ? `@${v.source_id}` : ''})` : '';
        return { value: ver, label: `${ver}${br}` };
    });

    const sourceOptions = [
        { value: '', label: 'Auto / Active Context' },
        { value: '__default__', label: '__default__' },
        { value: '__shared__', label: '__shared__ (Shared Hub)' },
        ...(activeState.sources || []).map(s => ({
            value: s.source_id || s.id || '',
            label: s.display_name ? `${s.source_id} (${s.display_name})` : (s.source_id || '')
        })).filter(s => s.value)
    ];

    const branchOptions = [
        ...(activeState.branches || []).map(b => ({
            value: b.branch_name || b,
            label: b.branch_name || b
        })),
        { value: 'main', label: 'main' }
    ];

    const data = activeState.diffData;
    const summary = data?.summary || {};
    const hasAi = Boolean(data?.ai_semantic_summary);
    const providerUsed = data?.provider_used || '';
    const fallbackReason = data?.fallback_reason || '';

    let lineOps = [];
    if (data) {
        if (typeof data.from_markdown === 'string' || typeof data.to_markdown === 'string') {
            lineOps = computeLineOps(data.from_markdown || '', data.to_markdown || '');
        } else if (typeof data.unified_diff === 'string' && data.unified_diff.trim()) {
            lineOps = parseUnifiedDiffToOps(data.unified_diff);
        }
    }

    const fromLabel = `${activeState.fromVersion || '?'} (${activeState.fromBranch || 'main'}${activeState.fromSourceId ? `@${activeState.fromSourceId}` : ''})`;
    const toLabel = `${activeState.toVersion || '?'} (${activeState.toBranch || 'main'}${activeState.toSourceId ? `@${activeState.toSourceId}` : ''})`;

    let diffBodyHtml = '';
    if (activeState.loading) {
        diffBodyHtml = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Computing document diff...</div>';
    } else if (activeState.error) {
        diffBodyHtml = `<div class="alert-banner alert-warning"><div class="alert-banner-body"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i><span>${esc(activeState.error)}</span></div></div>`;
    } else if (data) {
        const lineHtml = activeState.viewMode === 'unified'
            ? renderUnifiedLinesHtml(lineOps.length ? lineOps : parseUnifiedDiffToOps(data.unified_diff || ''))
            : renderSideBySideHtml(lineOps, fromLabel, toLabel);

        diffBodyHtml = `
            <div class="doc-diff-summary-strip">
                <span class="diff-badge"><i class="fa-solid fa-layer-group" aria-hidden="true"></i> Units: ${esc(summary.from_total_units ?? 0)} → ${esc(summary.to_total_units ?? 0)}</span>
                <span class="diff-badge modified">Modified: ${esc(summary.modified ?? 0)}</span>
                <span class="diff-badge added">Added: ${esc(summary.added ?? 0)}</span>
                <span class="diff-badge deleted">Removed: ${esc(summary.removed ?? 0)}</span>
                <span class="diff-badge">Unchanged: ${esc(summary.unchanged ?? 0)}</span>
            </div>

            ${hasAi || providerUsed || fallbackReason ? `
                <div class="doc-diff-ai-banner">
                    <div class="doc-diff-ai-header">
                        <strong><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> AI Semantic Diff Summary</strong>
                        <div class="doc-diff-ai-meta">
                            ${providerUsed ? `<span class="status-tag info">Provider: ${esc(providerUsed)}</span>` : ''}
                            ${fallbackReason ? `<span class="status-tag warning">Fallback: ${esc(fallbackReason)}</span>` : ''}
                        </div>
                    </div>
                    ${hasAi ? `<div class="dh-markdown-body">${PBWorkbench.renderSafeMarkdown(data.ai_semantic_summary)}</div>` : ''}
                </div>
            ` : ''}

            <div class="doc-diff-line-section">
                ${lineHtml}
            </div>

            <details class="doc-diff-units-details" open>
                <summary>Structural Unit Changes (${esc((data.modified?.length || 0) + (data.added?.length || 0) + (data.removed?.length || 0))})</summary>
                <div class="doc-diff-unit-list">
                    ${renderUnitChangesHtml(data, activeState.unitFilter)}
                </div>
            </details>
        `;
    }

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <div>
                <h3><i class="fa-solid fa-code-compare" aria-hidden="true"></i> Document Diff Viewer: <span class="code-font">${esc(activeState.docKey)}</span></h3>
                <p class="field-hint">Compare versions across branches and multi-source tenants with line-level and structural unit diffs.</p>
            </div>
            <button type="button" class="btn btn-secondary btn-sm" data-diff-action="close" aria-label="Close diff viewer">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i> Close
            </button>
        </div>

        <div class="doc-diff-controls">
            <div class="doc-diff-pair-grid">
                <div class="doc-diff-endpoint">
                    <span class="doc-diff-endpoint-label">From (Base)</span>
                    <div class="doc-diff-select-row">
                        <select id="diffFromVersion" aria-label="From version">
                            ${buildOptionList(versionOptions, activeState.fromVersion, activeState.fromVersion)}
                        </select>
                        <select id="diffFromBranch" aria-label="From branch">
                            ${buildOptionList(branchOptions, activeState.fromBranch, activeState.fromBranch)}
                        </select>
                        <select id="diffFromSource" aria-label="From source">
                            ${buildOptionList(sourceOptions, activeState.fromSourceId, activeState.fromSourceId)}
                        </select>
                    </div>
                </div>
                <div class="doc-diff-swap-col">
                    <button type="button" class="btn btn-secondary btn-sm" data-diff-action="swap" title="Swap base and target">
                        <i class="fa-solid fa-arrow-right-arrow-left" aria-hidden="true"></i>
                    </button>
                </div>
                <div class="doc-diff-endpoint">
                    <span class="doc-diff-endpoint-label">To (Target)</span>
                    <div class="doc-diff-select-row">
                        <select id="diffToVersion" aria-label="To version">
                            ${buildOptionList(versionOptions, activeState.toVersion, activeState.toVersion)}
                        </select>
                        <select id="diffToBranch" aria-label="To branch">
                            ${buildOptionList(branchOptions, activeState.toBranch, activeState.toBranch)}
                        </select>
                        <select id="diffToSource" aria-label="To source">
                            ${buildOptionList(sourceOptions, activeState.toSourceId, activeState.toSourceId)}
                        </select>
                    </div>
                </div>
            </div>

            <div class="doc-diff-toolbar">
                <div class="dh-segmented" role="group" aria-label="Diff view mode">
                    <button type="button" class="btn btn-sm ${activeState.viewMode === 'side-by-side' ? 'btn-primary' : 'btn-secondary'}" data-diff-action="mode" data-mode="side-by-side">
                        <i class="fa-solid fa-table-columns" aria-hidden="true"></i> Side-by-Side
                    </button>
                    <button type="button" class="btn btn-sm ${activeState.viewMode === 'unified' ? 'btn-primary' : 'btn-secondary'}" data-diff-action="mode" data-mode="unified">
                        <i class="fa-solid fa-align-left" aria-hidden="true"></i> Unified
                    </button>
                </div>

                <div class="doc-diff-toolbar-right">
                    <label class="dh-inline-label" for="diffUnitFilter">Units:</label>
                    <select id="diffUnitFilter" class="dh-select-sm" aria-label="Unit change filter">
                        <option value="all"${activeState.unitFilter === 'all' ? ' selected' : ''}>All Changes</option>
                        <option value="modified"${activeState.unitFilter === 'modified' ? ' selected' : ''}>Modified</option>
                        <option value="added"${activeState.unitFilter === 'added' ? ' selected' : ''}>Added</option>
                        <option value="removed"${activeState.unitFilter === 'removed' ? ' selected' : ''}>Removed</option>
                    </select>

                    <button type="button" class="btn btn-sm ${activeState.aiSummary ? 'btn-primary' : 'btn-secondary'}" data-diff-action="toggle-ai">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> AI Summary
                    </button>

                    ${!isPortal ? `
                        <button type="button" class="btn btn-sm btn-secondary" data-diff-action="impact" ${activeState.impactLoading ? 'disabled' : ''}>
                            <i class="fa-solid fa-burst" aria-hidden="true"></i> ${activeState.impactLoading ? 'Analyzing...' : 'Preview Impact'}
                        </button>
                    ` : ''}

                    <button type="button" class="btn btn-sm btn-primary" data-diff-action="run">
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> Compare
                    </button>
                </div>
            </div>
        </div>

        <div class="doc-diff-body">
            ${activeState.impactData ? renderImpactPanelHtml(activeState.impactData) : ''}
            ${diffBodyHtml}
        </div>
    `;
}

async function fetchAndRenderDiff() {
    if (!activeState.docKey || !activeState.fromVersion || !activeState.toVersion) {
        activeState.error = 'Select both a base version and a target version to compare.';
        activeState.diffData = null;
        renderDialog();
        return;
    }

    activeState.loading = true;
    activeState.error = '';
    renderDialog();

    try {
        const params = new URLSearchParams({
            project_id: activeState.projectId || 'default',
            from_version: activeState.fromVersion,
            to_version: activeState.toVersion,
            branch: activeState.toBranch || activeState.branch || 'main',
            from_branch: activeState.fromBranch || activeState.branch || 'main',
            to_branch: activeState.toBranch || activeState.branch || 'main',
            include_content: 'true',
            include_line_diff: 'true',
            ai_summary: activeState.aiSummary ? 'true' : 'false'
        });
        if (activeState.sourceId) params.set('source_id', activeState.sourceId);
        if (activeState.fromSourceId) params.set('from_source_id', activeState.fromSourceId);
        if (activeState.toSourceId) params.set('to_source_id', activeState.toSourceId);

        const url = `/sources/documents/${encodeURIComponent(activeState.docKey)}/diff?${params.toString()}`;
        activeState.diffData = await PBWorkbench.apiJson(url);
    } catch (err) {
        activeState.diffData = null;
        activeState.error = err?.message || 'Failed to compute document diff.';
    } finally {
        activeState.loading = false;
        renderDialog();
    }
}

async function fetchImpactPreview() {
    if (PBWorkbench.isPortalOnly()) return;
    if (!activeState.docKey || !activeState.fromVersion || !activeState.toVersion) return;

    activeState.impactLoading = true;
    renderDialog();
    try {
        const params = new URLSearchParams({
            project_id: activeState.projectId || 'default',
            from_version: activeState.fromVersion,
            to_version: activeState.toVersion,
            branch: activeState.toBranch || activeState.branch || 'main'
        });
        const effSrc = activeState.toSourceId || activeState.sourceId;
        if (effSrc) params.set('source_id', effSrc);
        const url = `/sources/documents/${encodeURIComponent(activeState.docKey)}/impact?${params.toString()}`;
        activeState.impactData = await PBWorkbench.apiJson(url);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Impact analysis unavailable for this version pair.', 'warning');
    } finally {
        activeState.impactLoading = false;
        renderDialog();
    }
}

function syncSelectorsFromDom(dialog) {
    const val = (id) => dialog.querySelector(`#${id}`)?.value ?? '';
    activeState.fromVersion = val('diffFromVersion');
    activeState.fromBranch = val('diffFromBranch');
    activeState.fromSourceId = val('diffFromSource');
    activeState.toVersion = val('diffToVersion');
    activeState.toBranch = val('diffToBranch');
    activeState.toSourceId = val('diffToSource');
    activeState.unitFilter = val('diffUnitFilter') || 'all';
}

function bindDialogEvents(dialog) {
    dialog.addEventListener('click', (e) => {
        if (e.target === dialog) {
            dialog.close();
            return;
        }
        const btn = e.target.closest('[data-diff-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-diff-action');
        if (action === 'close') {
            dialog.close();
        } else if (action === 'mode') {
            activeState.viewMode = btn.getAttribute('data-mode') || 'side-by-side';
            renderDialog();
        } else if (action === 'swap') {
            syncSelectorsFromDom(dialog);
            [activeState.fromVersion, activeState.toVersion] = [activeState.toVersion, activeState.fromVersion];
            [activeState.fromBranch, activeState.toBranch] = [activeState.toBranch, activeState.fromBranch];
            [activeState.fromSourceId, activeState.toSourceId] = [activeState.toSourceId, activeState.fromSourceId];
            fetchAndRenderDiff();
        } else if (action === 'toggle-ai') {
            syncSelectorsFromDom(dialog);
            activeState.aiSummary = !activeState.aiSummary;
            fetchAndRenderDiff();
        } else if (action === 'impact') {
            syncSelectorsFromDom(dialog);
            fetchImpactPreview();
        } else if (action === 'run') {
            syncSelectorsFromDom(dialog);
            fetchAndRenderDiff();
        }
    });

    dialog.addEventListener('change', (e) => {
        if (e.target.id === 'diffUnitFilter') {
            activeState.unitFilter = e.target.value || 'all';
            renderDialog();
            return;
        }
        if (['diffFromVersion', 'diffFromBranch', 'diffFromSource', 'diffToVersion', 'diffToBranch', 'diffToSource'].includes(e.target.id)) {
            syncSelectorsFromDom(dialog);
            fetchAndRenderDiff();
        }
    });
}

export async function openDocDiffViewer(options = {}) {
    const ctx = PBWorkbench.getContext();
    const versions = Array.isArray(options.versions) ? options.versions : [];
    const defaultTo = options.toVersion || versions[0]?.version || '';
    const defaultFrom = options.fromVersion || versions[1]?.version || defaultTo;
    const defaultBranch = options.branch || ctx.branch || 'main';
    const defaultSource = options.sourceId ?? ctx.sourceId ?? '';

    activeState = {
        ...activeState,
        projectId: options.projectId || ctx.projectId || 'default',
        docKey: options.docKey || '',
        fromVersion: defaultFrom,
        toVersion: defaultTo,
        branch: defaultBranch,
        fromBranch: options.fromBranch || defaultBranch,
        toBranch: options.toBranch || defaultBranch,
        sourceId: defaultSource,
        fromSourceId: options.fromSourceId ?? defaultSource,
        toSourceId: options.toSourceId ?? defaultSource,
        viewMode: options.viewMode || 'side-by-side',
        unitFilter: 'all',
        aiSummary: Boolean(options.aiSummary),
        versions,
        branches: Array.isArray(options.branches) ? options.branches : [],
        sources: Array.isArray(options.sources) ? options.sources : [],
        diffData: null,
        impactData: null,
        error: ''
    };

    const dialog = ensureDialogElement();
    renderDialog();
    if (!dialog.open && typeof dialog.showModal === 'function') {
        dialog.showModal();
    }
    await fetchAndRenderDiff();
}

export function closeDocDiffViewer() {
    const dialog = document.getElementById(DIALOG_ID);
    if (dialog && dialog.open) {
        dialog.close();
    }
}

export default {
    openDocDiffViewer,
    closeDocDiffViewer
};
