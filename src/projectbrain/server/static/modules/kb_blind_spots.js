/**
 * ProjectBrain v3.2 — Cold-Start Blind-Spots & Code-to-Doc Synthesis UI (`kb_blind_spots.js`)
 *
 * Self-initializing ES module (requires no edits to `app.js`).
 * Responsibilities:
 * - Mounts inside `#kbBlindSpotMount` at the top of `#kbTab`.
 * - Fetches `GET /kb/blind-spots` when `#kbTab` activates or project/branch/scope context changes.
 * - Renders AST vs. Doc coverage summary, static stack risk alerts, clickable God Nodes, and
 *   searchable Blind-Spot Modules table with 1-click "Tạo đặc tả nháp" (`POST /kb/synthesize-module-doc`).
 * - Renders synthesized Markdown safely via `PBWorkbench.renderSafeMarkdown` with a direct jump to
 *   Document Hub (`/app/docs?doc_key=...`).
 * - Adds delegated click listener on `#kbCoveragePanel` symbol chips to fill `#kbTraceTarget` and
 *   trigger `#btnRunKbTrace`.
 */

import { PBWorkbench } from './workbench_bridge.js';

const MOUNT_ID = 'kbBlindSpotMount';
const esc = (val) => PBWorkbench.escapeHTML(val);

async function safeCopyText(text, containerEl = null) {
    if (typeof window.PBWorkbench?.copyText === 'function') {
        return window.PBWorkbench.copyText(text, containerEl);
    }
    const str = String(text ?? '');
    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        try {
            await navigator.clipboard.writeText(str);
            return true;
        } catch (_) { /* fall through */ }
    }
    const host = (containerEl && containerEl.isConnected ? containerEl : null)
        || document.querySelector('dialog[open]')
        || document.body;
    if (!host) return false;
    const ta = document.createElement('textarea');
    ta.value = str;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0;';
    host.appendChild(ta);
    const prevFocus = document.activeElement;
    try {
        ta.focus({ preventScroll: true });
        ta.select();
        ta.setSelectionRange(0, str.length);
        return document.execCommand('copy');
    } catch (_) {
        return false;
    } finally {
        ta.remove();
        if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
            try { prevFocus.focus({ preventScroll: true }); } catch (_) {}
        }
    }
}

let initialized = false;
let contextDirty = false;
let activeFetchSeq = 0;

const state = {
    loading: false,
    error: '',
    data: null,
    filterMode: 'blind_spots', // 'blind_spots' | 'documented'
    searchQuery: '',
    synthesizingModule: '',
    synthesisError: '',
    lastSynthesis: null,
    synthesizedByModule: new Map()
};

function isKbTabActive() {
    const tab = document.getElementById('kbTab');
    return Boolean(tab && tab.classList.contains('active'));
}

function getEffectiveBranch(ctx) {
    const kbBranchInput = document.getElementById('kbBranchInput');
    const rawInput = (kbBranchInput?.value || '').trim();
    if (rawInput) return rawInput;
    const ctxBranch = String(ctx?.branch || 'main').trim();
    return (!ctxBranch || ctxBranch === '%') ? 'main' : ctxBranch;
}

function canSynthesizeDocs() {
    const account = PBWorkbench.getAccount();
    if (!account || PBWorkbench.isPortalOnly()) return false;
    return account.role !== 'reader';
}

function getSeverityBadgeClass(severity) {
    const s = String(severity || '').trim().toLowerCase();
    if (s === 'critical' || s === 'high' || s === 'error') return 'danger';
    if (s === 'medium' || s === 'warn' || s === 'warning') return 'warning';
    return 'info';
}

function getCoverageClass(pct) {
    if (pct >= 70) return 'is-ok';
    if (pct >= 35) return 'is-brand';
    return 'is-warn';
}

function getFilteredModules() {
    const data = state.data;
    if (!data) return [];
    const sourceList = state.filterMode === 'documented'
        ? (Array.isArray(data.documented_modules) ? data.documented_modules : [])
        : (Array.isArray(data.blind_spot_modules) ? data.blind_spot_modules : []);

    const sorted = [...sourceList].sort((a, b) => {
        const diff = Number(b?.ast_symbols || 0) - Number(a?.ast_symbols || 0);
        if (diff !== 0) return diff;
        return String(a?.module_name || '').localeCompare(String(b?.module_name || ''));
    });

    const q = state.searchQuery.trim().toLowerCase();
    if (!q) return sorted;

    return sorted.filter((mod) => {
        const name = String(mod?.module_name || '').toLowerCase();
        const files = Array.isArray(mod?.sample_files) ? mod.sample_files.join(' ').toLowerCase() : '';
        const docs = Array.isArray(mod?.matched_doc_keys) ? mod.matched_doc_keys.join(' ').toLowerCase() : '';
        return name.includes(q) || files.includes(q) || docs.includes(q);
    });
}

function renderModulesTableHtml() {
    const rows = getFilteredModules();
    const canWrite = canSynthesizeDocs();
    const isDocTab = state.filterMode === 'documented';

    if (!state.data) {
        return '';
    }

    if ((state.data.total_code_nodes || 0) === 0) {
        return `
            <div class="placeholder-item">
                Chưa có node AST nào trong dự án/nhánh này. Hãy chạy <code>graphify-sync</code> hoặc dùng <strong>Build Complete KB</strong> bên dưới để nạp mã nguồn trước khi quét điểm mù.
            </div>
        `;
    }

    if (rows.length === 0) {
        const emptyMsg = state.searchQuery.trim()
            ? 'Không có module nào khớp với từ khóa tìm kiếm.'
            : (isDocTab
                ? 'Chưa có module nào đạt ngưỡng tài liệu.'
                : 'Tuyệt vời — không còn module Điểm mù nào chưa có tài liệu!');
        return `<div class="placeholder-item">${esc(emptyMsg)}</div>`;
    }

    return `
        <div class="table-wrapper">
            <table class="data-table">
                <thead>
                    <tr>
                        <th>Module</th>
                        <th>Files</th>
                        <th>AST Symbols</th>
                        <th>Doc Mentions</th>
                        <th>Hành động</th>
                    </tr>
                </thead>
                <tbody>
                    ${rows.map((mod) => {
                        const modName = String(mod?.module_name || 'unknown');
                        const filesCount = Number(mod?.files_count || 0);
                        const astSymbols = Number(mod?.ast_symbols || 0);
                        const mentions = Number(mod?.doc_mentions || 0);
                        const sampleFiles = Array.isArray(mod?.sample_files) ? mod.sample_files : [];
                        const matchedDocs = Array.isArray(mod?.matched_doc_keys) ? mod.matched_doc_keys : [];
                        const isBusy = state.synthesizingModule === modName;
                        const synthRec = state.synthesizedByModule.get(modName);

                        return `
                            <tr>
                                <td>
                                    <div class="font-bold code-font">${esc(modName)}</div>
                                    ${sampleFiles.length > 0 ? `
                                        <div class="kb-bs-sample-files">
                                            ${sampleFiles.slice(0, 3).map(f => `<span class="kb-bs-file-chip">${esc(f)}</span>`).join('')}
                                        </div>
                                    ` : ''}
                                </td>
                                <td class="mono-num">${esc(filesCount)}</td>
                                <td class="mono-num font-bold">${esc(astSymbols)}</td>
                                <td>
                                    <span class="status-tag ${mentions > 0 ? 'info' : 'warning'} mono-num">${esc(mentions)} mentions</span>
                                    ${matchedDocs.length > 0 ? `
                                        <div class="kb-bs-sample-files">
                                            ${matchedDocs.slice(0, 2).map(dk => `<span class="kb-bs-file-chip">${esc(dk)}</span>`).join('')}
                                        </div>
                                    ` : ''}
                                </td>
                                <td>
                                    <div class="pb-step-actions">
                                        <button
                                            type="button"
                                            class="btn ${synthRec ? 'btn-secondary' : 'btn-primary'} btn-sm"
                                            data-kb-synthesize="true"
                                            data-module-name="${esc(modName)}"
                                            ${(!canWrite || Boolean(state.synthesizingModule)) ? 'disabled' : ''}
                                            title="${canWrite ? 'Tổng hợp đặc tả kiến trúc & luồng nghiệp vụ từ AST + Silent RAG (lưu bản nháp vào Document Hub)' : 'Cần quyền Collaborator hoặc Admin để tạo đặc tả nháp'}"
                                        >
                                            ${isBusy
                                                ? '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang tạo...'
                                                : '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Tạo đặc tả nháp'}
                                        </button>
                                        ${synthRec?.doc_key ? `
                                            <button
                                                type="button"
                                                class="btn btn-secondary btn-xs"
                                                data-kb-open-doc="${esc(synthRec.doc_key)}"
                                                title="Mở bản nháp trong Document Hub"
                                            >
                                                <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i> ${esc(synthRec.doc_key)}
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
    `;
}

function renderSynthesisPreviewHtml() {
    if (state.synthesizingModule) {
        return `
            <div id="kbSynthPreviewPanel" class="kb-bs-preview-card" role="status" aria-live="polite">
                <div class="loader" style="padding: 1rem 0;">
                    <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                    <span>Đang tổng hợp đặc tả nháp từ AST + Silent RAG cho module <strong>${esc(state.synthesizingModule)}</strong>...</span>
                </div>
            </div>
        `;
    }

    if (state.synthesisError) {
        return `
            <div id="kbSynthPreviewPanel" class="kb-bs-preview-card" role="alert">
                <div class="kb-bs-preview-header">
                    <span class="status-tag danger">Lỗi tạo đặc tả nháp</span>
                    <button type="button" class="btn btn-secondary btn-xs" data-kb-close-preview="true">Đóng</button>
                </div>
                <div class="error-msg" style="display:block;">${esc(state.synthesisError)}</div>
            </div>
        `;
    }

    const res = state.lastSynthesis;
    if (!res) return '';

    const docKey = String(res.doc_key || '');
    const moduleName = String(res.module_name || '');
    const version = String(res.saved_version || 'draft');
    const approvalStatus = String(res.approval_status || 'draft');
    const providerUsed = String(res.provider_used || 'offline_fallback');
    const fallbackReason = res.fallback_reason ? String(res.fallback_reason) : '';
    const safeHtml = PBWorkbench.renderSafeMarkdown(res.markdown || '');

    return `
        <section id="kbSynthPreviewPanel" class="kb-bs-preview-card" aria-label="Xem trước đặc tả nháp đã tổng hợp">
            <div class="kb-bs-preview-header">
                <div>
                    <h3><i class="fa-solid fa-file-circle-check" aria-hidden="true"></i> Đặc tả nháp: <span class="code-font">${esc(moduleName)}</span></h3>
                    <div class="kb-bs-preview-meta" style="margin-top:0.35rem;">
                        <span class="status-tag info code-font">${esc(docKey)}</span>
                        <span class="status-tag warning mono-num">status: ${esc(approvalStatus)} · ${esc(version)}</span>
                        <span class="status-tag success mono-num">${esc(res.symbols_used ?? 0)} symbols · ${esc(res.edges_used ?? 0)} edges</span>
                        <span class="status-tag info mono-num">provider: ${esc(providerUsed)}</span>
                    </div>
                    ${fallbackReason ? `<div class="kb-bs-risk-rec" style="margin-top:0.3rem;">Chú ý fallback: ${esc(fallbackReason)}</div>` : ''}
                </div>
                <div class="pb-step-actions">
                    ${docKey ? `
                        <button type="button" class="btn btn-primary btn-sm" data-kb-open-doc="${esc(docKey)}">
                            <i class="fa-solid fa-file-lines" aria-hidden="true"></i> Mở trong Document Hub (/app/docs)
                        </button>
                    ` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" data-kb-copy-markdown="true">
                        <i class="fa-regular fa-copy" aria-hidden="true"></i> Sao chép Markdown
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-kb-close-preview="true">
                        <i class="fa-solid fa-xmark" aria-hidden="true"></i> Đóng
                    </button>
                </div>
            </div>
            <div class="kb-bs-preview-body dh-markdown-body">
                ${safeHtml || '<div class="placeholder-item">Không có nội dung Markdown.</div>'}
            </div>
        </section>
    `;
}

function renderMount() {
    const mount = document.getElementById(MOUNT_ID);
    if (!mount) return;

    const ctx = PBWorkbench.getContext();
    const targetBranch = getEffectiveBranch(ctx);

    if (state.loading && !state.data) {
        mount.innerHTML = `
            <div class="card kb-bs-shell">
                <div class="kb-bs-header">
                    <div>
                        <h3><i class="fa-solid fa-eye-slash" aria-hidden="true"></i> Cold-Start Blind-Spots &amp; Code-to-Doc Synthesis</h3>
                        <p class="kb-bs-stat-meta">Phát hiện các module có mã nguồn AST nhưng chưa có tài liệu thiết kế và tạo đặc tả nháp tự động.</p>
                    </div>
                </div>
                <div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang quét điểm mù tài liệu...</div>
            </div>
        `;
        return;
    }

    if (state.error && !state.data) {
        mount.innerHTML = `
            <div class="card kb-bs-shell">
                <div class="kb-bs-header">
                    <div>
                        <h3><i class="fa-solid fa-eye-slash" aria-hidden="true"></i> Cold-Start Blind-Spots &amp; Code-to-Doc Synthesis</h3>
                        <p class="kb-bs-stat-meta">Project: <code class="code-font">${esc(ctx.projectId)}</code> &middot; Branch: <code class="code-font">${esc(targetBranch)}</code></p>
                    </div>
                    <button type="button" id="btnRefreshBlindSpots" class="btn btn-secondary btn-sm">
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> Thử lại
                    </button>
                </div>
                <div class="error-msg" style="display:block;">${esc(state.error)}</div>
            </div>
        `;
        return;
    }

    const data = state.data || {};
    const totalAst = Number(data.total_code_nodes || 0);
    const totalEdges = Number(data.total_code_edges || 0);
    const totalDocUnits = Number(data.total_doc_units || 0);
    const docMods = Array.isArray(data.documented_modules) ? data.documented_modules : [];
    const blindMods = Array.isArray(data.blind_spot_modules) ? data.blind_spot_modules : [];
    const stackRisks = Array.isArray(data.stack_risks) ? data.stack_risks : [];
    const godNodes = Array.isArray(data.god_nodes) ? data.god_nodes : [];
    const rawRatio = Number(data.coverage_ratio ?? 0);
    const pct = Number.isFinite(rawRatio)
        ? Math.min(100, Math.max(0, Math.round(rawRatio * 1000) / 10))
        : 0;

    mount.innerHTML = `
        <div class="card kb-bs-shell">
            <div class="kb-bs-header">
                <div>
                    <h3><i class="fa-solid fa-eye-slash" aria-hidden="true"></i> Cold-Start Blind-Spots &amp; Code-to-Doc Synthesis</h3>
                    <p class="kb-bs-stat-meta">
                        Project: <code class="code-font">${esc(data.project_id || ctx.projectId)}</code>
                        &middot; Branch: <code class="code-font">${esc(data.branch || targetBranch)}</code>
                        ${ctx.workingSetName ? ` &middot; Scope: <span class="status-tag info">${esc(ctx.workingSetName)}</span>` : ''}
                    </p>
                </div>
                <div class="kb-bs-header-actions">
                    ${state.loading ? '<span class="status-tag info"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang cập nhật</span>' : ''}
                    <button type="button" id="btnRefreshBlindSpots" class="btn btn-secondary btn-sm" ${state.loading ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> Làm mới Điểm mù
                    </button>
                </div>
            </div>

            ${state.error ? `<div class="error-msg" style="display:block;">${esc(state.error)}</div>` : ''}

            <div class="kb-bs-summary-grid">
                <div class="kb-bs-stat">
                    <span class="kb-bs-stat-label">Tổng AST Symbols</span>
                    <span class="kb-bs-stat-value mono-num is-brand">${esc(totalAst)}</span>
                    <span class="kb-bs-stat-meta">${esc(totalEdges)} AST edges &middot; ${esc(totalDocUnits)} doc units</span>
                </div>
                <div class="kb-bs-stat">
                    <span class="kb-bs-stat-label">Module đã có tài liệu</span>
                    <span class="kb-bs-stat-value mono-num is-ok">${esc(docMods.length)}</span>
                    <span class="kb-bs-stat-meta">Đạt ngưỡng tham chiếu từ doc</span>
                </div>
                <div class="kb-bs-stat">
                    <span class="kb-bs-stat-label">Module Điểm mù (chưa có doc)</span>
                    <span class="kb-bs-stat-value mono-num ${blindMods.length > 0 ? 'is-warn' : 'is-ok'}">${esc(blindMods.length)}</span>
                    <span class="kb-bs-stat-meta">Cần tạo đặc tả nháp từ AST</span>
                </div>
                <div class="kb-bs-stat">
                    <span class="kb-bs-stat-label">Tỷ lệ phủ tài liệu (%)</span>
                    <span class="kb-bs-stat-value mono-num ${getCoverageClass(pct)}">${esc(pct)}%</span>
                    <div class="kb-bs-progress-track" aria-hidden="true">
                        <div class="kb-bs-progress-fill" style="width: ${pct}%;"></div>
                    </div>
                </div>
            </div>

            ${stackRisks.length > 0 ? `
                <div class="kb-bs-risks-panel" role="region" aria-label="Cảnh báo rủi ro stack tĩnh">
                    <div class="kb-bs-risks-title">
                        <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                        <span>Cảnh báo rủi ro stack tĩnh (${esc(stackRisks.length)})</span>
                    </div>
                    <div class="kb-bs-risks-list">
                        ${stackRisks.map((risk) => `
                            <div class="kb-bs-risk-row">
                                <div class="kb-bs-risk-main">
                                    <div>
                                        <span class="status-tag ${getSeverityBadgeClass(risk.severity)} mono-num">${esc(risk.severity || 'warn')}</span>
                                        <strong>${esc(risk.category || 'stack')}</strong>:
                                        <span>${esc(risk.signal || '')}</span>
                                        ${risk.matched ? `<code class="code-font">${esc(risk.matched)}</code>` : ''}
                                    </div>
                                    ${risk.recommendation ? `<div class="kb-bs-risk-rec">${esc(risk.recommendation)}</div>` : ''}
                                </div>
                                ${risk.source ? `<span class="kb-bs-file-chip">${esc(risk.source)}</span>` : ''}
                            </div>
                        `).join('')}
                    </div>
                </div>
            ` : ''}

            ${godNodes.length > 0 ? `
                <div class="kb-bs-godnodes-bar">
                    <div class="field-group-label">Top God Nodes / Hub Symbols (bấm để Trace bên dưới)</div>
                    <div class="tags-cloud">
                        ${godNodes.slice(0, 10).map((gn) => {
                            const label = String(gn.label || gn.id || '');
                            const hint = `${gn.module_name || ''} · deg=${gn.degree ?? 0} (${gn.source_file || ''})`;
                            return `<button type="button" class="tag" data-kb-trace-chip="${esc(label)}" title="${esc(hint)}">${esc(label)} <span class="mono-num">(${esc(gn.degree ?? 0)})</span></button>`;
                        }).join('')}
                    </div>
                </div>
            ` : ''}

            <div class="kb-bs-toolbar">
                <div class="kb-bs-filter-tabs" role="group" aria-label="Lọc danh sách module">
                    <button type="button" class="kb-bs-filter-btn ${state.filterMode === 'blind_spots' ? 'active' : ''}" data-kb-filter-mode="blind_spots">
                        Module Điểm mù (${esc(blindMods.length)})
                    </button>
                    <button type="button" class="kb-bs-filter-btn ${state.filterMode === 'documented' ? 'active' : ''}" data-kb-filter-mode="documented">
                        Đã có tài liệu (${esc(docMods.length)})
                    </button>
                </div>
                <div class="search-input-group kb-bs-search-wrap">
                    <i class="fa-solid fa-magnifying-glass search-icon" aria-hidden="true"></i>
                    <input
                        type="search"
                        id="kbBlindSpotSearch"
                        value="${esc(state.searchQuery)}"
                        placeholder="Lọc theo tên module hoặc file..."
                        aria-label="Lọc module điểm mù"
                    >
                </div>
            </div>

            <div id="kbBlindSpotTableWrap">
                ${renderModulesTableHtml()}
            </div>

            <div id="kbSynthPreviewSlot">
                ${renderSynthesisPreviewHtml()}
            </div>
        </div>
    `;
}

function updateTableOnly() {
    const wrap = document.getElementById('kbBlindSpotTableWrap');
    if (wrap) {
        wrap.innerHTML = renderModulesTableHtml();
    } else {
        renderMount();
    }
}

function updatePreviewOnly() {
    const slot = document.getElementById('kbSynthPreviewSlot');
    if (slot) {
        slot.innerHTML = renderSynthesisPreviewHtml();
    } else {
        renderMount();
    }
}

function triggerTraceForSymbol(symbolName) {
    const clean = String(symbolName || '').trim();
    if (!clean) return;
    const traceInput = document.getElementById('kbTraceTarget');
    const traceBtn = document.getElementById('btnRunKbTrace');
    if (traceInput) {
        traceInput.value = clean;
        traceInput.focus();
        traceInput.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    if (traceBtn) {
        traceBtn.click();
    }
}

export async function loadBlindSpots() {
    const account = PBWorkbench.getAccount();
    if (!account) return;

    const mount = document.getElementById(MOUNT_ID);
    if (!mount) return;

    const ctx = PBWorkbench.getContext();
    const targetBranch = getEffectiveBranch(ctx);
    const seq = ++activeFetchSeq;

    state.loading = true;
    state.error = '';
    renderMount();

    try {
        const params = new URLSearchParams({
            project_id: ctx.projectId || 'default',
            branch: targetBranch
        });
        if (ctx.sourceId) {
            params.set('source_id', ctx.sourceId);
        }
        if (ctx.workingSetId) {
            params.set('working_set_id', ctx.workingSetId);
        }
        if (Array.isArray(ctx.selectedDocKeys) && ctx.selectedDocKeys.length > 0) {
            params.set('doc_keys', ctx.selectedDocKeys.join(','));
        }

        const res = await PBWorkbench.apiFetch(`/kb/blind-spots?${params.toString()}`);
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `Không tải được báo cáo điểm mù (${res.status})`));
        }
        const data = await res.json();
        if (seq !== activeFetchSeq) return;

        state.data = data;
        state.error = '';
        contextDirty = false;
    } catch (err) {
        if (seq !== activeFetchSeq) return;
        state.error = err?.message || 'Không thể tải báo cáo điểm mù KB.';
    } finally {
        if (seq === activeFetchSeq) {
            state.loading = false;
            renderMount();
        }
    }
}

async function handleSynthesizeModule(moduleName) {
    if (!moduleName || state.synthesizingModule) return;

    const ctx = PBWorkbench.getContext();
    const targetBranch = getEffectiveBranch(ctx);

    state.synthesizingModule = moduleName;
    state.synthesisError = '';
    updateTableOnly();
    updatePreviewOnly();

    const previewSlot = document.getElementById('kbSynthPreviewSlot');
    if (previewSlot) {
        previewSlot.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }

    try {
        const payload = {
            project_id: ctx.projectId || 'default',
            branch: targetBranch,
            source_id: ctx.sourceId || null,
            module_name: moduleName,
            save_to_doc_hub: true,
            initial_status: 'draft',
            working_set_id: ctx.workingSetId || null,
            doc_keys: Array.isArray(ctx.selectedDocKeys) && ctx.selectedDocKeys.length > 0
                ? ctx.selectedDocKeys
                : null
        };

        const res = await PBWorkbench.apiFetch('/kb/synthesize-module-doc', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `Tổng hợp đặc tả thất bại (${res.status})`));
        }

        const data = await res.json();
        state.lastSynthesis = data;
        state.synthesizedByModule.set(moduleName, data);
        PBWorkbench.showToast(
            `Đã lưu đặc tả nháp ${data.doc_key || moduleName} (${data.saved_version || 'v1'}) vào Document Hub.`,
            'success',
            3600
        );
    } catch (err) {
        state.synthesisError = err?.message || 'Tổng hợp đặc tả nháp thất bại.';
        PBWorkbench.showToast(state.synthesisError, 'error');
    } finally {
        state.synthesizingModule = '';
        updateTableOnly();
        updatePreviewOnly();
    }
}

function bindMountDelegation() {
    const mount = document.getElementById(MOUNT_ID);
    if (!mount || mount.dataset.kbBlindSpotBound === 'true') return;
    mount.dataset.kbBlindSpotBound = 'true';

    mount.addEventListener('click', (e) => {
        const refreshBtn = e.target.closest('#btnRefreshBlindSpots');
        if (refreshBtn) {
            loadBlindSpots();
            return;
        }

        const filterBtn = e.target.closest('[data-kb-filter-mode]');
        if (filterBtn) {
            const nextMode = filterBtn.getAttribute('data-kb-filter-mode');
            if (nextMode === 'blind_spots' || nextMode === 'documented') {
                state.filterMode = nextMode;
                renderMount();
            }
            return;
        }

        const traceChip = e.target.closest('[data-kb-trace-chip]');
        if (traceChip) {
            const sym = traceChip.getAttribute('data-kb-trace-chip');
            triggerTraceForSymbol(sym);
            return;
        }

        const synthBtn = e.target.closest('[data-kb-synthesize]');
        if (synthBtn) {
            const modName = synthBtn.getAttribute('data-module-name');
            if (modName) handleSynthesizeModule(modName);
            return;
        }

        const openDocBtn = e.target.closest('[data-kb-open-doc]');
        if (openDocBtn) {
            const docKey = openDocBtn.getAttribute('data-kb-open-doc');
            if (docKey) {
                PBWorkbench.navigateTo(`/app/docs?doc_key=${encodeURIComponent(docKey)}`);
            } else {
                PBWorkbench.navigateTo('/app/docs');
            }
            return;
        }

        const copyMdBtn = e.target.closest('[data-kb-copy-markdown]');
        if (copyMdBtn && state.lastSynthesis?.markdown) {
            safeCopyText(state.lastSynthesis.markdown, copyMdBtn.closest('dialog') || null)
                .then((ok) => {
                    if (ok) {
                        PBWorkbench.showToast('Đã sao chép nội dung Markdown.', 'success', 2200);
                    } else {
                        PBWorkbench.showToast('Không thể sao chép vào clipboard.', 'warning');
                    }
                });
            return;
        }

        const closePreviewBtn = e.target.closest('[data-kb-close-preview]');
        if (closePreviewBtn) {
            state.lastSynthesis = null;
            state.synthesisError = '';
            updatePreviewOnly();
        }
    });

    mount.addEventListener('input', (e) => {
        if (e.target && e.target.id === 'kbBlindSpotSearch') {
            state.searchQuery = e.target.value || '';
            updateTableOnly();
        }
    });
}

function bindCoverageChipDelegation() {
    const covPanel = document.getElementById('kbCoveragePanel');
    if (!covPanel || covPanel.dataset.kbSymbolChipBound === 'true') return;
    covPanel.dataset.kbSymbolChipBound = 'true';

    covPanel.addEventListener('click', (e) => {
        const chip = e.target.closest('.tags-cloud .tag');
        if (!chip) return;
        const symbolName = (chip.textContent || '').trim();
        if (!symbolName) return;
        triggerTraceForSymbol(symbolName);
    });
}

function bindCoverageRefreshSync() {
    const btnRefreshCov = document.getElementById('btnRefreshKbCoverage');
    if (btnRefreshCov && !btnRefreshCov.dataset.kbBlindSpotSyncBound) {
        btnRefreshCov.dataset.kbBlindSpotSyncBound = 'true';
        btnRefreshCov.addEventListener('click', () => {
            if (isKbTabActive()) {
                loadBlindSpots();
            }
        });
    }
}

export function initKbBlindSpots() {
    if (initialized) return;
    initialized = true;

    bindMountDelegation();
    bindCoverageChipDelegation();
    bindCoverageRefreshSync();

    PBWorkbench.registerTabHooks('kbTab', () => {
        bindMountDelegation();
        bindCoverageChipDelegation();
        loadBlindSpots();
    });

    PBWorkbench.subscribeContext(() => {
        state.synthesizedByModule.clear();
        state.lastSynthesis = null;
        state.synthesisError = '';
        if (isKbTabActive()) {
            loadBlindSpots();
        } else {
            contextDirty = true;
        }
    });

    PBWorkbench.subscribeAccount((acct) => {
        if (acct && isKbTabActive()) {
            loadBlindSpots();
        }
    });

    if (isKbTabActive() && PBWorkbench.getAccount()) {
        loadBlindSpots();
    } else if (contextDirty && isKbTabActive()) {
        loadBlindSpots();
    }
}

if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initKbBlindSpots, { once: true });
    } else {
        initKbBlindSpots();
    }
}

export default { initKbBlindSpots, loadBlindSpots };
