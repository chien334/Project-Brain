/**
 * ProjectBrain v3.1.0 — Unified Workspace Copilot (`pm_copilot.js`)
 *
 * Mounted in `#copilotTab` (`/app/copilot`).
 * Combines:
 * - Top Unified Context & Quick Search Strip (AI Engine pill, M9 Working Set pill,
 *   Unified Docs + Source Code/Symbol Search with inline version picker & Pinning)
 * - Tab 1: Hỏi đáp & Phân tích (Tài liệu + Source) -> `POST /pm/search` + M8 Feedback Widget
 * - Tab 2: Tạo Tài liệu PM / BA -> `POST /pm/generate-doc` (+ Save to Document Hub + M8 Feedback)
 * - Tab 3: Tạo Testcase cho QC -> `POST /qa/generate-testcases`, UAT Cycle push, `.xlsx` export,
 *   Markdown/Gherkin copy, and M8 Feedback Widget.
 *
 * Strict XSS safety: every dynamic value is escaped via `PBWorkbench.escapeHTML`,
 * and Markdown is rendered via `PBWorkbench.renderSafeMarkdown`. Zero raw `<pre>` JSON dumps.
 */

import { PBWorkbench } from './workbench_bridge.js';

const esc = (val) => PBWorkbench.escapeHTML(val);
const PCOP_STYLE_ID = 'pmCopilotUxStyles';

function injectCopilotStyles() {
    if (typeof document === 'undefined' || document.getElementById(PCOP_STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = PCOP_STYLE_ID;
    style.textContent = `
        .pcop-header-card { padding: 0.75rem 1rem; gap: 0.55rem; }
        .pcop-search-bar {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            align-items: center;
        }
        .pcop-search-input-main {
            flex: 1 1 260px;
            min-width: 0;
        }
        .pcop-search-filters-row {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            align-items: center;
            width: 100%;
            padding-top: 0.25rem;
        }
        .pcop-search-filters-row select {
            flex: 1 1 180px;
            max-width: 280px;
        }
        .pcop-filter-toggle-btn.has-active-filter {
            border-color: var(--brand);
            color: var(--brand);
            background: var(--brand-tint);
        }
        .pcop-pinned-bar.is-empty {
            padding: 0.3rem 0.65rem;
            font-size: 0.76rem;
        }
        .pcop-silent-rag-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
            font-weight: 600;
        }
    `;
    document.head.appendChild(style);
}

const QUICK_PROMPTS = [
    'Phân tích độ lệch (gap) giữa tài liệu và source hiện tại',
    'Tóm tắt rủi ro release và các điểm cần lưu ý',
    'Giải thích luồng nghiệp vụ và API liên quan',
    'So sánh thay đổi quan trọng ở phiên bản tài liệu mới nhất'
];

const PM_DOC_TEMPLATES = [
    { value: 'status_report', label: 'Báo cáo tiến độ (Status Report)' },
    { value: 'prd', label: 'Product Requirement Document (PRD)' },
    { value: 'srs', label: 'Software Requirements Specification (SRS)' },
    { value: 'brd', label: 'Business Requirements Document (BRD)' },
    { value: 'user_story', label: 'User Stories & Acceptance Criteria' },
    { value: 'gherkin_ac', label: 'Gherkin Acceptance Criteria (BDD)' },
    { value: 'gap_analysis', label: 'Phân tích độ lệch (Gap Analysis)' },
    { value: 'api_contract', label: 'Đặc tả API & Event Contract' },
    { value: 'change_request', label: 'Yêu cầu thay đổi (Change Request / CR)' },
    { value: 'adr', label: 'Architecture Decision Record (ADR)' },
    { value: 'release_notes', label: 'Ghi chú phát hành (Release Notes)' },
    { value: 'roadmap', label: 'Lộ trình sản phẩm (Roadmap)' }
];

let hostTabEl = null;
let rootEl = null;
let mounted = false;
let subscribersBound = false;
let lazyFeedbackPromise = null;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeTab: 'qa', // 'qa' | 'doc' | 'qc'

    // Top bar metadata
    aiSettings: null,
    aiSettingsLoading: false,
    sourcesList: [],
    branchOptions: ['main'],

    // Unified quick search & pinning
    search: {
        sourceFilter: '',
        branchFilter: 'main',
        filtersOpen: false,
        query: '',
        loading: false,
        error: '',
        hasSearched: false,
        trayOpen: false,
        docs: [], // [{ doc_key, title, folder_path, doc_role, available_versions, selected_version, snippet }]
        symbols: [] // [{ name, kind, file_path, source_id, branch, signature }]
    },
    pinnedDocs: [], // [{ docKey, version, title, folderPath }]

    // Project docs cache (for QC dropdowns & version lookups)
    projectDocs: [],
    docVersionsCache: new Map(), // docKey -> string[]

    // Tab 1: Hỏi đáp & Phân tích
    qa: {
        prompt: '',
        includeSourceCode: true,
        useWorkingSet: true,
        useStreaming: true,
        streamingOverridden: false,
        loading: false,
        streaming: false,
        abortController: null,
        error: '',
        result: null,
        lastQuery: ''
    },

    // Tab 2: Tạo Tài liệu PM / BA
    doc: {
        templateKey: 'prd',
        prompt: '',
        includeSourceCode: true,
        useWorkingSet: true,
        useStreaming: true,
        streamingOverridden: false,
        saveAsDoc: false,
        docKey: '',
        title: '',
        folderPath: '/',
        changeSummary: '',
        loading: false,
        streaming: false,
        abortController: null,
        error: '',
        result: null,
        lastPrompt: ''
    },

    // Tab 3: Tạo Testcase cho QC
    qc: {
        mode: 'doc_and_source', // 'doc_and_source' | 'doc_diff'
        docKey: '',
        docVersion: '',
        fromVersion: '',
        toVersion: '',
        prompt: '',
        includeSourceCode: true,
        useWorkingSet: true,
        maxCases: 15,
        loading: false,
        error: '',
        result: null,
        testcases: [],
        selectedIndices: new Set(),
        uatCycles: [],
        selectedCycleId: '',
        quickCycleOpen: false,
        quickCycleName: '',
        quickCycleTag: '',
        quickCycleSaving: false,
        pushingUat: false,
        pushProgressText: '',
        exportingXlsx: false
    }
};

// =========================================================================
// Helper Utilities
// =========================================================================

function getSafeBranch(rawBranch) {
    const b = String(rawBranch || '').trim();
    if (!b || b === '%' || b === '*') return 'main';
    return b;
}

function getShortProviderLabel(provider) {
    const key = String(provider || '').toLowerCase();
    if (key === 'local_rag') return 'Local RAG';
    if (key === 'gemini') return 'Gemini';
    if (key === 'openai') return 'OpenAI';
    if (key === 'ollama') return 'Ollama';
    if (key === 'minimax') return 'MiniMax';
    if (key === 'local_ai') return 'Local AI';
    return provider ? String(provider) : 'Auto';
}

function normalizeVersionsList(rawVersions, fallbackVer = '') {
    const list = [];
    const seen = new Set();
    const pushVer = (v) => {
        if (v === null || v === undefined) return;
        const s = typeof v === 'object'
            ? String(v.version || v.version_label || v.label || v.tag || '').trim()
            : String(v).trim();
        if (s && !seen.has(s)) {
            seen.add(s);
            list.push(s);
        }
    };
    if (Array.isArray(rawVersions)) {
        rawVersions.forEach(pushVer);
    }
    if (fallbackVer) pushVer(fallbackVer);
    if (list.length === 0) list.push('latest');
    return list;
}

function normalizeDocItem(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const docKey = String(raw.doc_key || raw.key || raw.id || '').trim();
    if (!docKey) return null;
    const latestVer = String(raw.latest_version || raw.current_version || raw.version || '').trim();
    const versions = normalizeVersionsList(
        raw.available_versions || raw.versions || raw.version_list,
        latestVer
    );
    return {
        doc_key: docKey,
        title: String(raw.title || raw.name || docKey),
        folder_path: String(raw.folder_path || raw.folder || '/'),
        doc_role: String(raw.doc_role || raw.role || ''),
        snippet: String(raw.matched_snippet || raw.snippet || raw.summary || ''),
        available_versions: versions,
        selected_version: latestVer && versions.includes(latestVer) ? latestVer : versions[0]
    };
}

function normalizeSymbolItem(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const name = String(raw.name || raw.symbol || raw.label || raw.qualified_name || raw.id || '').trim();
    if (!name) return null;
    return {
        name,
        kind: String(raw.kind || raw.node_type || raw.type || 'symbol'),
        file_path: String(raw.file_path || raw.source_file || raw.path || ''),
        source_id: String(raw.source_id || raw.source || ''),
        branch: String(raw.branch || ''),
        signature: String(raw.signature || raw.snippet || raw.docstring || '')
    };
}

function normalizeTestcase(raw, idx) {
    if (!raw || typeof raw !== 'object') return null;
    const rawSteps = Array.isArray(raw.steps)
        ? raw.steps
        : (typeof raw.steps === 'string' && raw.steps.trim()
            ? raw.steps.split(/\n+/).map(s => s.trim()).filter(Boolean)
            : []);
    const steps = rawSteps.map((st) => {
        if (typeof st === 'string') return st;
        if (st && typeof st === 'object') {
            const parts = [st.action, st.target_intent || st.target || st.description || st.step].filter(Boolean);
            return parts.join(': ') || 'Thực hiện bước kiểm thử';
        }
        return String(st);
    });

    let expected = String(raw.expected_result || raw.expected || '').trim();
    if (!expected && Array.isArray(raw.expected_oracle_assertions) && raw.expected_oracle_assertions.length) {
        expected = raw.expected_oracle_assertions
            .map(a => `${a.assertion_type || 'assert'}: ${a.expected_value ?? ''}`)
            .join('; ');
    }

    const refs = [];
    if (raw.doc_ref) refs.push(String(raw.doc_ref));
    else if (raw.doc_key) refs.push(`${raw.doc_key}${raw.doc_version ? `@${raw.doc_version}` : ''}`);
    if (raw.source_ref) refs.push(String(raw.source_ref));
    if (raw.file_path) refs.push(String(raw.file_path));
    if (Array.isArray(raw.linked_requirements) && raw.linked_requirements.length) {
        refs.push(...raw.linked_requirements.map(r => String(r)));
    }

    return {
        id: String(raw.id || raw.case_id || raw.intent_id || `TC-${String(idx + 1).padStart(3, '0')}`),
        title: String(raw.title || raw.name || `Testcase #${idx + 1}`),
        priority: String(raw.priority || 'P1').toUpperCase(),
        severity: String(raw.severity || 'medium').toLowerCase(),
        category: String(raw.category || raw.test_type || raw.type || 'Functional'),
        preconditions: Array.isArray(raw.preconditions)
            ? raw.preconditions.map(p => (typeof p === 'string' ? p : (p?.description || p?.type || ''))).filter(Boolean)
            : (raw.preconditions ? [String(raw.preconditions)] : []),
        steps,
        expected_result: expected || String(raw.description || 'Hệ thống xử lý đúng theo đặc tả.'),
        doc_source_ref: refs.filter(Boolean).join(' · ') || '—',
        requirement_id: raw.requirement_id || (Array.isArray(raw.linked_requirements) ? raw.linked_requirements[0] : undefined),
        raw
    };
}

function getPinnedMap() {
    const docKeys = [];
    const docVersions = {};
    state.pinnedDocs.forEach((item) => {
        if (!item?.docKey) return;
        docKeys.push(item.docKey);
        if (item.version && item.version !== 'latest') {
            docVersions[item.docKey] = item.version;
        }
    });
    return { docKeys, docVersions };
}

function pinDocument(docKey, version, title = '', folderPath = '/') {
    const key = String(docKey || '').trim();
    if (!key) return;
    const ver = String(version || 'latest').trim() || 'latest';
    const existingIdx = state.pinnedDocs.findIndex(p => p.docKey === key);
    const entry = {
        docKey: key,
        version: ver,
        title: title || key,
        folderPath: folderPath || '/'
    };
    if (existingIdx >= 0) {
        state.pinnedDocs[existingIdx] = entry;
    } else {
        state.pinnedDocs.push(entry);
    }
    PBWorkbench.showToast(`Đã ghim ${key} @ ${ver} vào Copilot.`, 'success', 2400);
    render();
}

function unpinDocument(docKey) {
    state.pinnedDocs = state.pinnedDocs.filter(p => p.docKey !== docKey);
    render();
}

function clearPinnedDocuments() {
    state.pinnedDocs = [];
    render();
}

function priorityPillClass(prio) {
    const p = String(prio || 'P1').toUpperCase();
    if (p === 'P0') return 'danger';
    if (p === 'P1') return 'warning';
    if (p === 'P2') return 'info';
    return 'success';
}

function severityPillClass(sev) {
    const s = String(sev || 'medium').toLowerCase();
    if (s === 'critical' || s === 'blocker') return 'danger';
    if (s === 'high') return 'warning';
    if (s === 'medium') return 'info';
    return 'muted';
}

function openWorkingSetModal() {
    if (typeof window !== 'undefined' && window.PBDocScopePicker && typeof window.PBDocScopePicker.openModal === 'function') {
        window.PBDocScopePicker.openModal();
        return;
    }
    const headerBtn = document.querySelector('#docScopePickerSlot #btnOpenDocScopePicker');
    if (headerBtn) {
        headerBtn.click();
        return;
    }
    PBWorkbench.showToast('Mở bộ chọn Working Set từ thanh điều hướng trên cùng.', 'info', 2500);
}

function syncBranchOptionsFromHeader() {
    const branchSel = document.getElementById('currentBranch');
    const opts = new Set([getSafeBranch(state.branch)]);
    if (branchSel && branchSel.options) {
        Array.from(branchSel.options).forEach((o) => {
            const val = String(o.value || '').trim();
            if (val && val !== '%' && val !== '*') opts.add(val);
        });
    }
    state.branchOptions = Array.from(opts);
}

async function mountM8Feedback(mountEl, opts = {}) {
    if (!mountEl) return;
    if (!lazyFeedbackPromise) {
        lazyFeedbackPromise = import('./feedback_widget.js').catch(() => null);
    }
    const mod = await lazyFeedbackPromise;
    if (mod && typeof mod.mountFeedbackWidget === 'function') {
        mod.mountFeedbackWidget(mountEl, opts);
    }
}

function resolveMountTarget(container) {
    if (container && container.id === 'pmCopilotRoot') return container;
    if (container) {
        const inner = container.querySelector('#pmCopilotRoot');
        if (inner) return inner;
        return container;
    }
    const byId = document.getElementById('pmCopilotRoot');
    if (byId) return byId;
    return document.getElementById('copilotTab');
}

// =========================================================================
// Data Loaders
// =========================================================================

function getDefaultStreamingEnabled() {
    const s = state.aiSettings;
    if (!s) return true;
    return Boolean(s.ollama_streaming_default || s.streaming_enabled !== false);
}

function abortStream(tabKey) {
    const slice = state[tabKey];
    if (!slice || !slice.abortController) return;
    slice.abortController.abort();
}

function createRenderThrottle(fn, intervalMs = 120) {
    let timerId = null;
    let lastRun = 0;
    let pending = false;

    const run = () => {
        lastRun = Date.now();
        pending = false;
        if (timerId !== null) {
            clearTimeout(timerId);
            timerId = null;
        }
        fn();
    };

    return {
        trigger() {
            const elapsed = Date.now() - lastRun;
            if (elapsed >= intervalMs) {
                run();
            } else if (!pending) {
                pending = true;
                timerId = setTimeout(run, intervalMs - elapsed);
            }
        },
        flush() {
            if (timerId !== null) {
                clearTimeout(timerId);
                timerId = null;
            }
            pending = false;
            fn();
        },
        cancel() {
            if (timerId !== null) {
                clearTimeout(timerId);
                timerId = null;
            }
            pending = false;
        }
    };
}

/**
 * Consume an SSE POST endpoint (`event:` / `data:` frames across arbitrary chunks).
 * Returns `{ fallback: true }` when endpoint is 404/405 or ReadableStream is unavailable.
 */
async function consumeSsePost(url, payload, { signal, onMeta, onDelta, onDone, onError } = {}) {
    const extraAuth = typeof PBWorkbench.getAuthHeaders === 'function'
        ? (PBWorkbench.getAuthHeaders() || {})
        : {};
    const headers = {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream',
        ...extraAuth
    };

    const res = await PBWorkbench.apiFetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers,
        body: JSON.stringify(payload),
        signal
    });

    if (res.status === 404 || res.status === 405) {
        return { fallback: true, status: res.status };
    }

    if (!res.ok) {
        const message = await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
        const err = new Error(message);
        err.status = res.status;
        throw err;
    }

    const contentType = String(res.headers?.get('content-type') || '').toLowerCase();
    if (contentType.includes('application/json')) {
        const jsonData = await res.json();
        if (typeof onDone === 'function') onDone(jsonData);
        return { fallback: false, done: true, data: jsonData };
    }

    if (!res.body || typeof res.body.getReader !== 'function') {
        return { fallback: true, status: res.status };
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let currentEvent = 'message';
    let dataLines = [];
    let sawDone = false;
    let sawError = false;

    const dispatchEvent = (evtName, rawData) => {
        let parsed = null;
        try {
            parsed = JSON.parse(rawData);
        } catch (_) {
            parsed = { text: rawData };
        }
        if (evtName === 'meta') {
            if (typeof onMeta === 'function') onMeta(parsed);
        } else if (evtName === 'delta') {
            if (typeof onDelta === 'function') onDelta(parsed);
        } else if (evtName === 'done') {
            sawDone = true;
            if (typeof onDone === 'function') onDone(parsed);
        } else if (evtName === 'error') {
            sawError = true;
            if (typeof onError === 'function') onError(parsed);
            const detail = parsed?.detail || parsed?.error || parsed?.message || 'Streaming error';
            const sseErr = new Error(detail);
            sseErr.ssePayload = parsed;
            throw sseErr;
        }
    };

    const processLine = (rawLine) => {
        const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
        if (line === '') {
            if (dataLines.length > 0) {
                const rawData = dataLines.join('\n');
                const evtName = currentEvent || 'message';
                dataLines = [];
                currentEvent = 'message';
                dispatchEvent(evtName, rawData);
            } else {
                currentEvent = 'message';
            }
            return;
        }
        if (line.startsWith(':')) return;
        const colonIdx = line.indexOf(':');
        const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
        let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
        if (value.startsWith(' ')) value = value.slice(1);
        if (field === 'event') {
            currentEvent = value.trim() || 'message';
        } else if (field === 'data') {
            dataLines.push(value);
        }
    };

    try {
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let nlIdx;
            while ((nlIdx = buffer.indexOf('\n')) !== -1) {
                const line = buffer.slice(0, nlIdx);
                buffer = buffer.slice(nlIdx + 1);
                processLine(line);
            }
        }
        buffer += decoder.decode();
        if (buffer.length > 0) {
            const remLines = buffer.split('\n');
            for (const remLine of remLines) {
                processLine(remLine);
            }
        }
        if (dataLines.length > 0) {
            processLine('');
        }
        return { fallback: false, done: sawDone };
    } finally {
        if (!sawDone && !sawError) {
            try { await reader.cancel(); } catch (_) {}
        }
        try { reader.releaseLock(); } catch (_) {}
    }
}

async function loadAiSettings() {
    state.aiSettingsLoading = true;
    try {
        const data = await PBWorkbench.apiJson('/pm/ai-settings?probe_ollama=true', { silentAuth: true });
        state.aiSettings = data || null;
        const defaultStream = getDefaultStreamingEnabled();
        if (!state.qa.streamingOverridden) {
            state.qa.useStreaming = defaultStream;
            const qaStreamCb = rootEl?.querySelector('#pcopQaStream');
            if (qaStreamCb) qaStreamCb.checked = defaultStream;
        }
        if (!state.doc.streamingOverridden) {
            state.doc.useStreaming = defaultStream;
            const docStreamCb = rootEl?.querySelector('#pcopDocStream');
            if (docStreamCb) docStreamCb.checked = defaultStream;
        }
    } catch (_) {
        // Keep previous or default pill
    } finally {
        state.aiSettingsLoading = false;
        renderTopMetaOnly();
    }
}

async function loadSourcesAndDocs() {
    const projectId = state.projectId || 'default';
    const params = new URLSearchParams({ project_id: projectId });

    const [srcRes, docRes, cycleRes] = await Promise.allSettled([
        PBWorkbench.apiJson(`/master/sources?${params.toString()}`, { silentAuth: true }),
        PBWorkbench.apiJson(`/sources/documents?${params.toString()}`, { silentAuth: true }),
        PBWorkbench.apiJson(`/qa/uat/cycles?${params.toString()}`, { silentAuth: true })
    ]);

    if (srcRes.status === 'fulfilled') {
        const rawSources = Array.isArray(srcRes.value?.sources)
            ? srcRes.value.sources
            : (Array.isArray(srcRes.value?.items) ? srcRes.value.items : (Array.isArray(srcRes.value) ? srcRes.value : []));
        state.sourcesList = rawSources
            .map((s) => ({
                source_id: String(s.source_id || s.id || ''),
                name: String(s.name || s.display_name || s.source_id || '')
            }))
            .filter(s => Boolean(s.source_id));
    }

    if (docRes.status === 'fulfilled') {
        const rawDocs = Array.isArray(docRes.value?.documents)
            ? docRes.value.documents
            : (Array.isArray(docRes.value?.items) ? docRes.value.items : (Array.isArray(docRes.value) ? docRes.value : []));
        state.projectDocs = rawDocs.map(normalizeDocItem).filter(Boolean);
        state.projectDocs.forEach((d) => {
            if (d.available_versions.length && d.available_versions[0] !== 'latest') {
                state.docVersionsCache.set(d.doc_key, d.available_versions);
            }
        });
        if (!state.qc.docKey && state.projectDocs.length > 0) {
            state.qc.docKey = state.projectDocs[0].doc_key;
            state.qc.docVersion = state.projectDocs[0].selected_version || '';
        }
    }

    if (cycleRes.status === 'fulfilled') {
        const rawCycles = Array.isArray(cycleRes.value?.cycles)
            ? cycleRes.value.cycles
            : (Array.isArray(cycleRes.value?.items) ? cycleRes.value.items : (Array.isArray(cycleRes.value) ? cycleRes.value : []));
        state.qc.uatCycles = rawCycles;
        if (!state.qc.selectedCycleId && rawCycles.length > 0) {
            state.qc.selectedCycleId = String(rawCycles[0].id || '');
        }
    }

    syncBranchOptionsFromHeader();
    render();
}

async function ensureDocVersionsLoaded(docKey) {
    const key = String(docKey || '').trim();
    if (!key) return [];
    const cached = state.docVersionsCache.get(key);
    if (cached && cached.length > 0 && !(cached.length === 1 && cached[0] === 'latest')) {
        return cached;
    }
    try {
        const params = new URLSearchParams({ project_id: state.projectId || 'default' });
        const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(key)}/versions?${params.toString()}`, { silentAuth: true });
        const raw = Array.isArray(data?.versions) ? data.versions : (Array.isArray(data) ? data : []);
        const versions = normalizeVersionsList(raw);
        state.docVersionsCache.set(key, versions);
        return versions;
    } catch (_) {
        return cached || ['latest'];
    }
}

// =========================================================================
// Actions: Unified Search, Tab 1 Q&A, Tab 2 Doc Gen, Tab 3 QC Testcases
// =========================================================================

async function runUnifiedSearch() {
    const q = state.search.query.trim();
    state.search.loading = true;
    state.search.error = '';
    state.search.hasSearched = true;
    state.search.trayOpen = true;
    render();

    const projectId = state.projectId || 'default';
    const branch = getSafeBranch(state.search.branchFilter || state.branch);
    const sourceId = state.search.sourceFilter || null;

    try {
        let data = null;
        let usedFallback = false;

        try {
            const res = await PBWorkbench.apiFetch('/pm/copilot/unified-search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: projectId,
                    source_id: sourceId,
                    branch,
                    query: q,
                    limit: 15
                })
            });
            if (res.ok) {
                data = await res.json();
            } else if (res.status === 404 || res.status === 405 || res.status === 501) {
                usedFallback = true;
            } else {
                throw new Error(await PBWorkbench.extractApiError(res, `Unified search failed (${res.status})`));
            }
        } catch (err) {
            if (!usedFallback && err?.status && ![404, 405, 501].includes(err.status)) {
                throw err;
            }
            usedFallback = true;
        }

        if (usedFallback) {
            // Graceful fallback to GET /dms/discover -> POST /dms/discover -> GET /sources/documents
            const qs = new URLSearchParams({ project_id: projectId, query: q, limit: '15' });
            let fallbackRes = await PBWorkbench.apiFetch(`/dms/discover?${qs.toString()}`, { silentAuth: true });
            if (!fallbackRes.ok && (fallbackRes.status === 405 || fallbackRes.status === 404)) {
                fallbackRes = await PBWorkbench.apiFetch('/dms/discover', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ project_id: projectId, query: q, limit: 15 })
                });
            }
            if (fallbackRes.ok) {
                data = await fallbackRes.json();
            } else {
                const docListRes = await PBWorkbench.apiJson(`/sources/documents?project_id=${encodeURIComponent(projectId)}`);
                const allDocs = Array.isArray(docListRes?.documents) ? docListRes.documents : [];
                const filtered = q
                    ? allDocs.filter(d => `${d.title || ''} ${d.doc_key || ''} ${d.folder_path || ''}`.toLowerCase().includes(q.toLowerCase()))
                    : allDocs;
                data = { documents: filtered.slice(0, 15), symbols: [] };
            }
        }

        const rawDocs = Array.isArray(data?.documents)
            ? data.documents
            : (Array.isArray(data?.docs)
                ? data.docs
                : (Array.isArray(data?.matches) ? data.matches : (Array.isArray(data?.results) ? data.results : [])));
        const rawSymbols = Array.isArray(data?.symbols)
            ? data.symbols
            : (Array.isArray(data?.code_symbols)
                ? data.code_symbols
                : (Array.isArray(data?.graph_matches) ? data.graph_matches : (Array.isArray(data?.code_matches) ? data.code_matches : [])));

        state.search.docs = rawDocs.map(normalizeDocItem).filter(Boolean);
        state.search.symbols = rawSymbols.map(normalizeSymbolItem).filter(Boolean);

        // Cache known versions from search hits
        state.search.docs.forEach((d) => {
            if (d.available_versions.length && !(d.available_versions.length === 1 && d.available_versions[0] === 'latest')) {
                state.docVersionsCache.set(d.doc_key, d.available_versions);
            }
        });
    } catch (err) {
        state.search.error = err?.message || 'Không thể tìm kiếm tài liệu và source.';
        state.search.docs = [];
        state.search.symbols = [];
    } finally {
        state.search.loading = false;
        render();
    }
}

async function runQaAnalysis() {
    if (state.qa.loading) return;
    const query = state.qa.prompt.trim();
    if (!query) {
        PBWorkbench.showToast('Vui lòng nhập câu hỏi hoặc yêu cầu phân tích.', 'warning');
        return;
    }

    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const wsDocKeys = state.qa.useWorkingSet && Array.isArray(wbCtx.selectedDocKeys) ? wbCtx.selectedDocKeys : [];
    const effectiveDocKeys = pinnedKeys.length > 0 ? pinnedKeys : (wsDocKeys.length > 0 ? wsDocKeys : null);

    const payload = {
        project_id: state.projectId || 'default',
        branch: getSafeBranch(state.search.branchFilter || state.branch),
        source_id: (state.search.sourceFilter || state.sourceId) || null,
        query,
        doc_keys: effectiveDocKeys,
        doc_versions: Object.keys(docVersions).length ? docVersions : undefined,
        include_source_code: Boolean(state.qa.includeSourceCode),
        include_shared_docs: true,
        use_active_working_set: Boolean(state.qa.useWorkingSet),
        working_set_id: state.qa.useWorkingSet ? (wbCtx.workingSetId || null) : null
    };

    const shouldStream = Boolean(state.qa.useStreaming);
    let controller = null;
    let throttle = null;
    let accumulatedText = '';
    let streamDone = false;

    state.qa.loading = true;
    state.qa.streaming = shouldStream;
    state.qa.error = '';
    state.qa.lastQuery = query;

    if (shouldStream) {
        controller = new AbortController();
        state.qa.abortController = controller;
        state.qa.result = {
            results: '',
            provider_used: 'streaming',
            provider_label: 'Đang kết nối AI...',
            active_scope: null,
            silent_rag: Boolean(state.aiSettings?.silent_rag)
        };
    }
    render();

    try {
        if (shouldStream) {
            throttle = createRenderThrottle(() => {
                updateStreamingMarkdownDom('#pcopQaMarkdownBody', accumulatedText);
            }, 120);

            const sseRes = await consumeSsePost('/pm/search/stream', payload, {
                signal: controller.signal,
                onMeta: (meta) => {
                    if (!meta || typeof meta !== 'object') return;
                    state.qa.result = {
                        ...(state.qa.result || {}),
                        ...meta,
                        results: accumulatedText
                    };
                    updateStreamingMetaDom('qa');
                },
                onDelta: (delta) => {
                    const chunk = typeof delta?.text === 'string'
                        ? delta.text
                        : (typeof delta === 'string' ? delta : '');
                    if (!chunk) return;
                    accumulatedText += chunk;
                    if (state.qa.result) state.qa.result.results = accumulatedText;
                    throttle.trigger();
                },
                onDone: (done) => {
                    streamDone = true;
                    throttle?.cancel();
                    const finalText = (done?.results !== undefined && done?.results !== null && done?.results !== '')
                        ? String(done.results)
                        : accumulatedText;
                    state.qa.result = {
                        ...(state.qa.result || {}),
                        ...(done || {}),
                        results: finalText
                    };
                }
            });

            if (sseRes.fallback) {
                throttle.cancel();
                state.qa.streaming = false;
                state.qa.abortController = null;
                state.qa.result = null;
                render();
                const data = await PBWorkbench.apiJson('/pm/search', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                state.qa.result = data || {};
            } else if (!streamDone) {
                throttle.flush();
                state.qa.result = {
                    ...(state.qa.result || {}),
                    results: accumulatedText
                };
            }
        } else {
            const data = await PBWorkbench.apiJson('/pm/search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            state.qa.result = data || {};
        }
    } catch (err) {
        throttle?.cancel();
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
            if (state.qa.result) {
                state.qa.result = {
                    ...state.qa.result,
                    results: accumulatedText || state.qa.result.results || '',
                    stopped_by_user: true
                };
            }
            PBWorkbench.showToast('Đã dừng tạo phản hồi.', 'info', 2400);
        } else {
            if (shouldStream && !accumulatedText) {
                state.qa.result = null;
            }
            state.qa.error = err?.message || 'Không thể thực hiện phân tích Copilot.';
        }
    } finally {
        throttle?.cancel();
        state.qa.loading = false;
        state.qa.streaming = false;
        state.qa.abortController = null;
        render();
    }
}

async function runGeneratePmDoc(options = {}) {
    if (state.doc.loading) return;
    const prompt = state.doc.prompt.trim();
    if (!prompt) {
        PBWorkbench.showToast('Vui lòng nhập yêu cầu tạo tài liệu.', 'warning');
        return;
    }
    const continueText = (options && typeof options.continueFromText === 'string')
        ? options.continueFromText
        : '';
    const isContinuation = Boolean(continueText.trim());

    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const wsDocKeys = state.doc.useWorkingSet && Array.isArray(wbCtx.selectedDocKeys) ? wbCtx.selectedDocKeys : [];
    const effectiveDocKeys = pinnedKeys.length > 0 ? pinnedKeys : (wsDocKeys.length > 0 ? wsDocKeys : null);

    const payload = {
        project_id: state.projectId || 'default',
        branch: getSafeBranch(state.search.branchFilter || state.branch),
        source_id: (state.search.sourceFilter || state.sourceId) || null,
        prompt,
        doc_type: state.doc.templateKey || 'prd',
        template_key: state.doc.templateKey || 'prd',
        doc_keys: effectiveDocKeys,
        doc_versions: Object.keys(docVersions).length ? docVersions : undefined,
        include_source_code: Boolean(state.doc.includeSourceCode),
        include_shared_docs: true,
        use_active_working_set: Boolean(state.doc.useWorkingSet),
        working_set_id: state.doc.useWorkingSet ? (wbCtx.workingSetId || null) : null,
        save_as_doc: Boolean(state.doc.saveAsDoc)
    };
    if (isContinuation) {
        payload.continue_from_text = continueText;
    }

    if (state.doc.saveAsDoc) {
        if (state.doc.docKey.trim()) payload.doc_key = state.doc.docKey.trim();
        if (state.doc.title.trim()) payload.title = state.doc.title.trim();
        payload.folder_path = state.doc.folderPath.trim() || '/';
        payload.change_summary = state.doc.changeSummary.trim() || '';
    }

    const shouldStream = Boolean(state.doc.useStreaming);
    let controller = null;
    let throttle = null;
    let accumulatedText = isContinuation ? continueText : '';
    let streamDone = false;

    state.doc.loading = true;
    state.doc.streaming = shouldStream;
    state.doc.error = '';
    state.doc.lastPrompt = prompt;

    if (shouldStream) {
        controller = new AbortController();
        state.doc.abortController = controller;
        state.doc.result = {
            ...(isContinuation && state.doc.result ? state.doc.result : {}),
            document: accumulatedText,
            doc_type: state.doc.templateKey || 'prd',
            provider_used: 'streaming',
            provider_label: 'Đang kết nối AI...',
            active_scope: isContinuation ? (state.doc.result?.active_scope || null) : null,
            stopped_by_user: false,
            truncated: false,
            silent_rag: Boolean(state.aiSettings?.silent_rag)
        };
    }
    render();

    try {
        if (shouldStream) {
            throttle = createRenderThrottle(() => {
                updateStreamingMarkdownDom('#pcopDocMarkdownBody', accumulatedText);
            }, 120);

            const sseRes = await consumeSsePost('/pm/generate-doc/stream', payload, {
                signal: controller.signal,
                onMeta: (meta) => {
                    if (!meta || typeof meta !== 'object') return;
                    state.doc.result = {
                        ...(state.doc.result || {}),
                        ...meta,
                        document: accumulatedText
                    };
                    updateStreamingMetaDom('doc');
                },
                onDelta: (delta) => {
                    const chunk = typeof delta?.text === 'string'
                        ? delta.text
                        : (typeof delta === 'string' ? delta : '');
                    if (!chunk) return;
                    accumulatedText += chunk;
                    if (state.doc.result) state.doc.result.document = accumulatedText;
                    throttle.trigger();
                },
                onDone: (done) => {
                    streamDone = true;
                    throttle?.cancel();
                    const finalDoc = (done?.document !== undefined && done?.document !== null && done?.document !== '')
                        ? String(done.document)
                        : ((done?.results !== undefined && done?.results !== null && done?.results !== '')
                            ? String(done.results)
                            : accumulatedText);
                    state.doc.result = {
                        ...(state.doc.result || {}),
                        ...(done || {}),
                        document: finalDoc
                    };
                }
            });

            if (sseRes.fallback) {
                throttle.cancel();
                state.doc.streaming = false;
                state.doc.abortController = null;
                state.doc.result = null;
                render();
                const data = await PBWorkbench.apiJson('/pm/generate-doc', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                state.doc.result = data || {};
            } else if (!streamDone) {
                throttle.flush();
                state.doc.result = {
                    ...(state.doc.result || {}),
                    document: accumulatedText
                };
            }
        } else {
            const data = await PBWorkbench.apiJson('/pm/generate-doc', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            state.doc.result = data || {};
        }

        if (state.doc.result?.saved_doc) {
            PBWorkbench.showToast('Đã tạo và lưu tài liệu mới vào Document Hub.', 'success', 3500);
            loadSourcesAndDocs();
        }
    } catch (err) {
        throttle?.cancel();
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
            if (state.doc.result) {
                state.doc.result = {
                    ...state.doc.result,
                    document: accumulatedText || state.doc.result.document || '',
                    stopped_by_user: true
                };
            }
            PBWorkbench.showToast('Đã dừng soạn tài liệu.', 'info', 2400);
        } else {
            if (shouldStream && !accumulatedText) {
                state.doc.result = null;
            } else if (accumulatedText && state.doc.result) {
                state.doc.result = {
                    ...state.doc.result,
                    document: accumulatedText,
                    truncated: true
                };
            }
            state.doc.error = err?.message || 'Không thể tạo tài liệu PM/BA.';
        }
    } finally {
        throttle?.cancel();
        state.doc.loading = false;
        state.doc.streaming = false;
        state.doc.abortController = null;
        render();
    }
}

async function runGenerateQcTestcases() {
    const qc = state.qc;
    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const isDiffMode = qc.mode === 'doc_diff';

    if (isDiffMode) {
        if (!qc.docKey.trim() || !qc.fromVersion.trim() || !qc.toVersion.trim()) {
            PBWorkbench.showToast('Vui lòng chọn Tài liệu, phiên bản gốc (From) và phiên bản mới (To).', 'warning');
            return;
        }
    } else if (!qc.docKey.trim() && pinnedKeys.length === 0 && !qc.prompt.trim()) {
        PBWorkbench.showToast('Vui lòng chọn tài liệu, ghim tài liệu ở thanh tìm kiếm, hoặc nhập mô tả yêu cầu.', 'warning');
        return;
    }

    qc.loading = true;
    qc.error = '';
    render();

    try {
        const effectiveDocKey = qc.docKey.trim() || pinnedKeys[0] || undefined;
        const effectiveDocVer = qc.docVersion.trim() || (effectiveDocKey ? docVersions[effectiveDocKey] : undefined) || undefined;
        const effectiveDocKeys = isDiffMode
            ? (effectiveDocKey ? [effectiveDocKey] : undefined)
            : (pinnedKeys.length > 0 ? pinnedKeys : (effectiveDocKey ? [effectiveDocKey] : undefined));
        const effectiveDocVersions = { ...docVersions };
        if (effectiveDocKey && effectiveDocVer && effectiveDocVer !== 'latest') {
            effectiveDocVersions[effectiveDocKey] = effectiveDocVer;
        }

        const payload = {
            project_id: state.projectId || 'default',
            branch: getSafeBranch(state.search.branchFilter || state.branch),
            source_id: (state.search.sourceFilter || state.sourceId) || null,
            mode: isDiffMode ? 'doc_diff' : 'doc_and_source',
            doc_key: effectiveDocKey,
            doc_version: isDiffMode ? undefined : effectiveDocVer,
            doc_keys: effectiveDocKeys,
            doc_versions: Object.keys(effectiveDocVersions).length ? effectiveDocVersions : undefined,
            from_version: isDiffMode ? qc.fromVersion.trim() : undefined,
            to_version: isDiffMode ? qc.toVersion.trim() : undefined,
            prompt: qc.prompt.trim() || undefined,
            include_source_code: Boolean(qc.includeSourceCode),
            use_active_working_set: Boolean(qc.useWorkingSet),
            working_set_id: qc.useWorkingSet ? (wbCtx.workingSetId || null) : null,
            max_cases: Math.max(1, Math.min(100, Number(qc.maxCases) || 15)),
            max_testcases: Math.max(1, Math.min(100, Number(qc.maxCases) || 15))
        };

        let data = null;
        const res = await PBWorkbench.apiFetch('/qa/generate-testcases', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        if (res.ok) {
            data = await res.json();
        } else if (isDiffMode && (res.status === 404 || res.status === 405)) {
            // Graceful fallback to existing diff-to-testcases route
            data = await PBWorkbench.apiJson('/qa/suggest-testcases-from-diff', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: payload.project_id,
                    branch: payload.branch,
                    source_id: payload.source_id,
                    doc_key: payload.doc_key,
                    from_version: payload.from_version,
                    to_version: payload.to_version,
                    max_cases: payload.max_cases,
                    use_llm: true
                })
            });
        } else {
            throw new Error(await PBWorkbench.extractApiError(res, `Sinh testcase thất bại (${res.status})`));
        }

        const rawList = Array.isArray(data?.testcases)
            ? data.testcases
            : (Array.isArray(data?.cases) ? data.cases : (Array.isArray(data?.items) ? data.items : []));
        qc.result = data || {};
        qc.testcases = rawList.map(normalizeTestcase).filter(Boolean);
        qc.selectedIndices = new Set(qc.testcases.map((_, idx) => idx));
        PBWorkbench.showToast(`Đã sinh ${qc.testcases.length} testcase cho QC.`, 'success', 3000);
    } catch (err) {
        qc.error = err?.message || 'Không thể sinh testcase.';
    } finally {
        qc.loading = false;
        render();
    }
}

async function createQuickUatCycle() {
    const name = state.qc.quickCycleName.trim();
    if (!name) {
        PBWorkbench.showToast('Vui lòng nhập tên UAT Cycle.', 'warning');
        return;
    }
    state.qc.quickCycleSaving = true;
    render();
    try {
        const created = await PBWorkbench.apiJson('/qa/uat/cycles', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                name,
                title: name,
                release_tag: state.qc.quickCycleTag.trim() || undefined,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                cycle_type: 'uat',
                doc_key: state.qc.docKey.trim() || undefined,
                doc_version: (state.qc.mode === 'doc_diff' ? state.qc.toVersion : state.qc.docVersion).trim() || undefined
            })
        });
        const newCycle = created?.cycle || created;
        const newId = String(newCycle?.id || '');
        if (newId) {
            state.qc.uatCycles = [newCycle, ...state.qc.uatCycles.filter(c => String(c.id) !== newId)];
            state.qc.selectedCycleId = newId;
        }
        state.qc.quickCycleOpen = false;
        state.qc.quickCycleName = '';
        state.qc.quickCycleTag = '';
        PBWorkbench.showToast(`Đã tạo UAT Cycle "${name}".`, 'success', 2800);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tạo UAT Cycle.', 'error');
    } finally {
        state.qc.quickCycleSaving = false;
        render();
    }
}

function getSelectedTestcases() {
    const qc = state.qc;
    return qc.testcases.filter((_, idx) => qc.selectedIndices.has(idx));
}

async function pushSelectedToUatCycle() {
    const qc = state.qc;
    const chosen = getSelectedTestcases();
    if (chosen.length === 0) {
        PBWorkbench.showToast('Vui lòng chọn ít nhất 1 testcase để đẩy vào UAT Cycle.', 'warning');
        return;
    }
    const cycleId = qc.selectedCycleId;
    if (!cycleId) {
        PBWorkbench.showToast('Vui lòng chọn hoặc tạo mới một UAT Cycle trước.', 'warning');
        return;
    }

    qc.pushingUat = true;
    qc.pushProgressText = `0 / ${chosen.length}`;
    render();

    let pushed = 0;
    try {
        for (const tc of chosen) {
            await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycleId)}/executions`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    title: tc.title,
                    priority: tc.priority || 'P1',
                    severity: tc.severity || 'medium',
                    test_intent_id: tc.id || undefined,
                    requirement_id: tc.requirement_id || undefined,
                    steps: tc.steps || [],
                    expected_result: tc.expected_result || '',
                    notes: tc.category ? `[${tc.category}] ${tc.doc_source_ref !== '—' ? tc.doc_source_ref : ''}`.trim() : ''
                })
            });
            pushed += 1;
            qc.pushProgressText = `${pushed} / ${chosen.length}`;
            const progEl = rootEl?.querySelector('#pcopPushProgressLabel');
            if (progEl) progEl.textContent = `Đang đẩy ${qc.pushProgressText}...`;
        }
        PBWorkbench.showToast(`Đã đẩy thành công ${pushed} testcase vào UAT Cycle!`, 'success', 4000);
    } catch (err) {
        PBWorkbench.showToast(
            `Đã đẩy ${pushed}/${chosen.length} testcase. Lỗi: ${err?.message || 'Không rõ'}`,
            'error',
            5000
        );
    } finally {
        qc.pushingUat = false;
        qc.pushProgressText = '';
        render();
    }
}

async function exportTestcasesXlsx() {
    const qc = state.qc;
    const chosen = getSelectedTestcases();
    const list = chosen.length > 0 ? chosen : qc.testcases;
    if (list.length === 0) {
        PBWorkbench.showToast('Chưa có testcase để xuất Excel.', 'warning');
        return;
    }

    qc.exportingXlsx = true;
    render();
    try {
        const res = await PBWorkbench.apiFetch('/qa/export-testcases-xlsx', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                title: qc.docKey ? `Testcases - ${qc.docKey}` : `Testcases - ${state.projectId}`,
                doc_key: qc.docKey || undefined,
                doc_version: (qc.mode === 'doc_diff' ? qc.toVersion : qc.docVersion) || undefined,
                testcases: list.map((tc) => ({
                    id: tc.id,
                    title: tc.title,
                    priority: tc.priority,
                    severity: tc.severity,
                    category: tc.category,
                    preconditions: tc.preconditions,
                    steps: tc.steps,
                    expected_result: tc.expected_result,
                    doc_ref: tc.doc_source_ref
                }))
            })
        });
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `Xuất Excel thất bại (${res.status})`));
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        const safeName = (qc.docKey || state.projectId || 'testcases').replace(/[^a-zA-Z0-9_-]+/g, '_');
        a.download = `${safeName}_testcases.xlsx`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        PBWorkbench.showToast(`Đã tải xuống ${list.length} testcase (.xlsx).`, 'success', 3000);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tải tệp Excel (.xlsx).', 'error');
    } finally {
        qc.exportingXlsx = false;
        render();
    }
}

async function copyTestcasesMarkdownGherkin() {
    const chosen = getSelectedTestcases();
    const list = chosen.length > 0 ? chosen : state.qc.testcases;
    if (list.length === 0) {
        PBWorkbench.showToast('Chưa có testcase để sao chép.', 'warning');
        return;
    }

    const lines = [
        `# QC Testcases (${state.projectId}${state.qc.docKey ? ` · ${state.qc.docKey}` : ''})`,
        '',
        '| ID | Priority | Severity | Category | Title | Steps | Expected Result | Ref |',
        '|---|---|---|---|---|---|---|---|'
    ];
    list.forEach((tc) => {
        const clean = (s) => String(s || '').replace(/\|/g, '\\|').replace(/\n+/g, '<br>');
        const stepsStr = tc.steps.map((s, i) => `${i + 1}. ${s}`).join('<br>');
        lines.push(`| ${clean(tc.id)} | ${clean(tc.priority)} | ${clean(tc.severity)} | ${clean(tc.category)} | ${clean(tc.title)} | ${clean(stepsStr)} | ${clean(tc.expected_result)} | ${clean(tc.doc_source_ref)} |`);
    });
    lines.push('', '## Gherkin Scenarios', '', '```gherkin');
    lines.push(`Feature: ${state.qc.docKey || state.projectId} Verification`);
    list.forEach((tc) => {
        lines.push(`  @${tc.priority} @${tc.category.replace(/\s+/g, '_')}`);
        lines.push(`  Scenario: [${tc.id}] ${tc.title}`);
        if (tc.preconditions.length) {
            lines.push(`    Given ${tc.preconditions.join(' and ')}`);
        } else {
            lines.push('    Given the system is in a valid initial state');
        }
        if (tc.steps.length) {
            lines.push(`    When ${tc.steps[0]}`);
            tc.steps.slice(1).forEach((s) => lines.push(`    And ${s}`));
        } else {
            lines.push('    When the user executes the target action');
        }
        lines.push(`    Then ${tc.expected_result}`);
        lines.push('');
    });
    lines.push('```');

    try {
        await navigator.clipboard.writeText(lines.join('\n'));
        PBWorkbench.showToast(`Đã sao chép ${list.length} testcase (Markdown + Gherkin).`, 'success', 2800);
    } catch (err) {
        PBWorkbench.showToast(`Sao chép thất bại: ${err?.message || 'Clipboard không khả dụng'}`, 'error');
    }
}

// =========================================================================
// Rendering Sections
// =========================================================================

function renderAiPillHtml() {
    const s = state.aiSettings;
    if (!s) {
        return `<span class="status-tag info" id="pcopActiveAiPill" title="Đang kiểm tra trạng thái mô hình AI"><i class="fa-solid fa-microchip" aria-hidden="true"></i> Engine: Đang kiểm tra</span>`;
    }
    const resolved = s.resolved_provider || 'local_rag';
    const mode = s.provider || 'auto';
    if ((resolved === 'ollama' || mode === 'ollama') && s.ollama_reachable === false) {
        const offlineText = s.fallback_to_local_rag !== false
            ? 'Ollama Offline (Dự phòng Local RAG)'
            : 'Ollama Offline';
        const tip = `Không thể kết nối tới máy chủ Ollama (${s.ollama_url || 'localhost:11434'}). Hệ thống tự động dự phòng bằng Local RAG trên tài liệu dự án.`;
        return `<span class="status-tag warning" id="pcopActiveAiPill" title="${esc(tip)}"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(offlineText)}</span>`;
    }
    const shortResolved = getShortProviderLabel(resolved);
    const text = mode === 'auto' ? `Engine: Auto (${shortResolved})` : `Engine: ${shortResolved}`;
    const cls = resolved === 'local_rag' ? 'info' : 'success';
    const title = s.resolved_label || shortResolved;
    return `<span class="status-tag ${cls}" id="pcopActiveAiPill" title="${esc(title)}"><i class="fa-solid fa-microchip" aria-hidden="true"></i> ${esc(text)}</span>`;
}

function renderSilentRagPillHtml() {
    if (!state.aiSettings?.silent_rag) return '';
    const tip = 'Chế độ bảo mật & tinh gọn: hệ thống tự động đối chiếu tài liệu và mã nguồn trong nền để trả lời chính xác, không hiển thị đoạn trích thô hay điểm số kỹ thuật.';
    return `
        <span class="status-tag info pcop-silent-rag-pill" id="pcopSilentRagPill" title="${esc(tip)}">
            <i class="fa-solid fa-shield-halved" aria-hidden="true"></i> Phân tích tài liệu ngầm (Silent RAG)
        </span>
    `;
}

function renderWorkingSetPillHtml() {
    const ctx = PBWorkbench.getContext();
    const selectedCount = Array.isArray(ctx.selectedDocKeys) ? ctx.selectedDocKeys.length : 0;
    const authCount = Number(ctx.authorizedDocsCount || 0);
    const isScoped = Boolean(ctx.workingSetId) || selectedCount > 0;
    const label = isScoped
        ? `Working Set: ${ctx.workingSetName || 'Tập trung tạm thời'} (${selectedCount}/${authCount || selectedCount})`
        : `Working Set: Tất cả (${authCount} tài liệu)`;

    return `
        <button type="button" id="pcopWorkingSetPill" class="pcop-ws-pill ${isScoped ? 'is-scoped' : ''}" title="Nhấn để chọn phạm vi tài liệu (Working Set)">
            <i class="fa-solid ${isScoped ? 'fa-bullseye' : 'fa-layer-group'}" aria-hidden="true"></i>
            <span>${esc(label)}</span>
        </button>
    `;
}

function renderTopMetaOnly() {
    if (!rootEl) return;
    const pillWrap = rootEl.querySelector('#pcopTopPillsSlot');
    if (!pillWrap) return;
    pillWrap.innerHTML = `
        ${renderAiPillHtml()}
        ${renderSilentRagPillHtml()}
        ${renderWorkingSetPillHtml()}
        <a href="/app/settings/ai" class="btn btn-secondary btn-sm" data-route="/app/settings/ai" data-route-link>
            <i class="fa-solid fa-sliders" aria-hidden="true"></i> Cài đặt AI
        </a>
    `;
    pillWrap.querySelector('#pcopWorkingSetPill')?.addEventListener('click', openWorkingSetModal);
}

function renderSearchTrayHtml() {
    const s = state.search;
    if (!s.trayOpen) return '';

    if (s.loading) {
        return `
            <div class="pcop-search-tray">
                <div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang tìm tài liệu, phiên bản và symbol trong source...</div>
            </div>
        `;
    }

    if (s.error) {
        return `
            <div class="pcop-search-tray">
                <div class="status-tag danger">${esc(s.error)}</div>
            </div>
        `;
    }

    const docsHtml = s.docs.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không tìm thấy tài liệu phù hợp.</div>`
        : s.docs.map((doc, idx) => {
            const verOpts = doc.available_versions.map((v) => {
                const sel = v === doc.selected_version ? ' selected' : '';
                return `<option value="${esc(v)}"${sel}>${esc(v)}</option>`;
            }).join('');
            const isPinned = state.pinnedDocs.some(p => p.docKey === doc.doc_key);
            return `
                <div class="pcop-result-card ${isPinned ? 'is-pinned' : ''}">
                    <div class="pcop-result-main">
                        <div class="pcop-result-title">
                            <span>${esc(doc.title)}</span>
                            ${doc.doc_role ? `<span class="status-tag muted">${esc(doc.doc_role)}</span>` : ''}
                        </div>
                        <div class="pcop-result-meta">
                            <span class="code-font">${esc(doc.doc_key)}</span>
                            <span><i class="fa-regular fa-folder-open" aria-hidden="true"></i> ${esc(doc.folder_path)}</span>
                        </div>
                        ${doc.snippet ? `<div class="pcop-result-snippet">${esc(doc.snippet.slice(0, 160))}</div>` : ''}
                    </div>
                    <div class="pcop-result-actions">
                        <select class="pcop-ver-select code-font" data-doc-ver-idx="${idx}" aria-label="Phiên bản của ${esc(doc.doc_key)}">
                            ${verOpts}
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" data-pin-doc-idx="${idx}">
                            <i class="fa-solid fa-thumbtack" aria-hidden="true"></i> ${isPinned ? 'Cập nhật ghim' : '+ Ghim vào Copilot'}
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" data-jump-qc-idx="${idx}">
                            <i class="fa-solid fa-flask-vial" aria-hidden="true"></i> Sinh Testcase
                        </button>
                    </div>
                </div>
            `;
        }).join('');

    const symbolsHtml = s.symbols.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không tìm thấy symbol source code tương ứng.</div>`
        : s.symbols.map((sym, idx) => `
            <div class="pcop-result-card">
                <div class="pcop-result-main">
                    <div class="pcop-result-title">
                        <span class="code-font">${esc(sym.name)}</span>
                        <span class="status-tag info">${esc(sym.kind)}</span>
                    </div>
                    <div class="pcop-result-meta">
                        ${sym.file_path ? `<span class="code-font"><i class="fa-regular fa-file-code" aria-hidden="true"></i> ${esc(sym.file_path)}</span>` : ''}
                        ${sym.source_id ? `<span class="status-tag muted">${esc(sym.source_id)}${sym.branch ? `:${esc(sym.branch)}` : ''}</span>` : ''}
                    </div>
                </div>
                <div class="pcop-result-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-insert-sym-idx="${idx}">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> + Đưa vào câu hỏi
                    </button>
                </div>
            </div>
        `).join('');

    return `
        <div class="pcop-search-tray">
            <div class="pcop-tray-header">
                <span class="pcop-tray-summary">
                    Kết quả tìm kiếm: <strong>${s.docs.length}</strong> tài liệu · <strong>${s.symbols.length}</strong> symbol source
                </span>
                <button type="button" class="btn btn-secondary btn-sm" id="pcopCloseTrayBtn">
                    <i class="fa-solid fa-chevron-up" aria-hidden="true"></i> Thu gọn
                </button>
            </div>
            <div class="pcop-tray-grid">
                <div class="pcop-tray-col">
                    <div class="pcop-tray-col-title"><i class="fa-solid fa-file-lines" aria-hidden="true"></i> Tài liệu &amp; Phiên bản</div>
                    <div class="pcop-tray-list">${docsHtml}</div>
                </div>
                <div class="pcop-tray-col">
                    <div class="pcop-tray-col-title"><i class="fa-solid fa-code" aria-hidden="true"></i> Source Code / Graph Symbols</div>
                    <div class="pcop-tray-list">${symbolsHtml}</div>
                </div>
            </div>
        </div>
    `;
}

function renderPinnedChipsBarHtml() {
    if (state.pinnedDocs.length === 0) {
        return `
            <div class="pcop-pinned-bar is-empty">
                <span class="pcop-pinned-label"><i class="fa-solid fa-thumbtack" aria-hidden="true"></i> Ngữ cảnh đã ghim:</span>
                <span class="pcop-pinned-empty-hint">Chưa ghim tài liệu cụ thể — Copilot sẽ tự dùng Working Set đang bật hoặc toàn bộ ngữ cảnh dự án.</span>
            </div>
        `;
    }

    const chips = state.pinnedDocs.map((p) => `
        <span class="pcop-pin-chip" title="${esc(p.title)} (${esc(p.folderPath)})">
            <i class="fa-regular fa-file-lines" aria-hidden="true"></i>
            <span class="code-font">${esc(p.docKey)} @ ${esc(p.version)}</span>
            <button type="button" class="pcop-pin-remove" data-unpin-key="${esc(p.docKey)}" aria-label="Bỏ ghim ${esc(p.docKey)}">×</button>
        </span>
    `).join('');

    return `
        <div class="pcop-pinned-bar">
            <span class="pcop-pinned-label"><i class="fa-solid fa-thumbtack" aria-hidden="true"></i> Đang ghim (${state.pinnedDocs.length}):</span>
            <div class="pcop-pinned-chips">${chips}</div>
            <button type="button" class="btn btn-secondary btn-sm" id="pcopClearPinsBtn">Xóa tất cả</button>
        </div>
    `;
}

function renderScopeSummaryHtml(activeScope) {
    const parts = [];
    if (state.pinnedDocs.length > 0) {
        parts.push(`Pinned Docs: ${state.pinnedDocs.map(p => `${p.docKey}@${p.version}`).join(', ')}`);
    }
    if (activeScope && typeof activeScope === 'object') {
        if (activeScope.working_set_name) {
            parts.push(`Working Set: ${activeScope.working_set_name}`);
        } else if (activeScope.mode) {
            parts.push(`Scope: ${activeScope.mode}`);
        }
        if (Array.isArray(activeScope.allowed_doc_keys) && activeScope.allowed_doc_keys.length > 0 && state.pinnedDocs.length === 0) {
            parts.push(`${activeScope.allowed_doc_keys.length} tài liệu được lọc`);
        }
    }
    if (parts.length === 0) parts.push('Toàn bộ tài liệu được cấp quyền');
    return `<span class="status-tag muted"><i class="fa-solid fa-filter" aria-hidden="true"></i> ${esc(parts.join(' · '))}</span>`;
}

function renderCitationsHtml(res) {
    const rawMems = Array.isArray(res?.referenced_docs)
        ? res.referenced_docs
        : (Array.isArray(res?.source_memories) ? res.source_memories : []);
    const graphMatches = Array.isArray(res?.graph_matches)
        ? res.graph_matches
        : (Array.isArray(res?.source_symbols) ? res.source_symbols : []);
    const crossRels = Array.isArray(res?.cross_source_relations) ? res.cross_source_relations : [];

    const docsBody = rawMems.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không có trích dẫn tài liệu trực tiếp.</div>`
        : rawMems.map((m) => {
            const title = m.title || m.doc_key || m.primary_sector || 'Document / Memory';
            const ver = m.version || m.doc_version || '';
            const excerpt = String(m.snippet || m.content || m.summary || '').trim();
            const metaParts = [
                m.doc_key ? `${m.doc_key}${ver ? `@${ver}` : ''}` : '',
                m.source_id ? `source:${m.source_id}` : '',
                typeof m.score === 'number' ? `score:${m.score.toFixed(2)}` : ''
            ].filter(Boolean);
            return `
                <div class="pcop-cite-item">
                    <div class="pcop-cite-head">
                        <strong>${esc(title)}</strong>
                        <div class="pcop-cite-tags">
                            ${metaParts.map(t => `<span class="status-tag info code-font">${esc(t)}</span>`).join('')}
                        </div>
                    </div>
                    ${excerpt ? `<div class="pcop-cite-text">${esc(excerpt.slice(0, 260))}${excerpt.length > 260 ? '…' : ''}</div>` : ''}
                </div>
            `;
        }).join('');

    const graphBody = graphMatches.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không có symbol source code nào được tham chiếu.</div>`
        : graphMatches.map((g) => {
            const name = g.qualified_name || g.name || g.label || g.id || 'Symbol';
            const filePath = g.file_path || g.source_file || '';
            const kind = g.kind || g.type || 'symbol';
            return `
                <div class="pcop-cite-item">
                    <div class="pcop-cite-head">
                        <span class="code-font"><strong>${esc(name)}</strong></span>
                        <div class="pcop-cite-tags">
                            <span class="status-tag info">${esc(kind)}</span>
                            ${g.source_id ? `<span class="status-tag muted">${esc(g.source_id)}</span>` : ''}
                        </div>
                    </div>
                    ${filePath ? `<div class="pcop-cite-meta code-font">${esc(filePath)}</div>` : ''}
                    ${g.signature ? `<div class="pcop-cite-text code-font">${esc(String(g.signature).slice(0, 180))}</div>` : ''}
                </div>
            `;
        }).join('');

    const crossBody = crossRels.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không có liên kết cross-source cho truy vấn này.</div>`
        : crossRels.map((r) => {
            const from = r.source_name || r.source_id || r.from_source || r.source || 'source';
            const rel = r.relation_type || r.relation || 'relates_to';
            const to = r.target_name || r.target_id || r.to_source || r.target || 'target';
            const note = r.description || r.summary || '';
            return `
                <div class="pcop-cite-item">
                    <div class="pcop-cite-head">
                        <span class="code-font">${esc(from)}</span>
                        <span class="status-tag warning">${esc(rel)}</span>
                        <span class="code-font">${esc(to)}</span>
                    </div>
                    ${note ? `<div class="pcop-cite-text">${esc(note)}</div>` : ''}
                </div>
            `;
        }).join('');

    const silentRag = Boolean(state.aiSettings?.silent_rag || res?.silent_rag);
    const docsSectionHtml = silentRag
        ? ''
        : `
            <details class="pcop-accordion" ${rawMems.length > 0 ? 'open' : ''}>
                <summary>
                    <span><i class="fa-solid fa-file-lines" aria-hidden="true"></i> Tài liệu &amp; Phiên bản đã tham chiếu</span>
                    <span class="status-tag info mono-num">${rawMems.length}</span>
                </summary>
                <div class="pcop-accordion-body">${docsBody}</div>
            </details>`;

    return `
        <div class="pcop-citations-stack">
            ${docsSectionHtml}
            <details class="pcop-accordion" ${(!silentRag && graphMatches.length > 0) ? 'open' : ''}>
                <summary>
                    <span><i class="fa-solid fa-code" aria-hidden="true"></i> Source Code &amp; Graph Symbols</span>
                    <span class="status-tag info mono-num">${graphMatches.length}</span>
                </summary>
                <div class="pcop-accordion-body">${graphBody}</div>
            </details>
            ${crossRels.length > 0 ? `
            <details class="pcop-accordion">
                <summary>
                    <span><i class="fa-solid fa-diagram-project" aria-hidden="true"></i> Liên kết Cross-Source</span>
                    <span class="status-tag muted mono-num">${crossRels.length}</span>
                </summary>
                <div class="pcop-accordion-body">${crossBody}</div>
            </details>` : ''}
        </div>
    `;
}

function renderAnswerBadgesHtml(res, { streaming = false, docType = '' } = {}) {
    if (!res) return '';
    const providerBadgeText = res.provider_label
        || (res.provider_used === 'streaming'
            ? 'Đang kết nối AI...'
            : `${res.provider_used || 'AI'}${res.model_used ? ` / ${res.model_used}` : ''}`);
    const providerCls = res.provider_used === 'local_rag' || res.provider_used === 'streaming' ? 'info' : 'success';
    return `
        <span class="status-tag ${providerCls}">
            <i class="fa-solid fa-robot" aria-hidden="true"></i>
            ${esc(providerBadgeText)}
        </span>
        ${docType ? `<span class="status-tag muted">${esc(docType)}</span>` : ''}
        ${streaming ? `<span class="pcop-stream-pill"><span class="pcop-stream-dot" aria-hidden="true"></span> Đang hiển thị dần...</span>` : ''}
        ${Number(res.continuations_used || 0) > 0 ? `<span class="status-tag info mono-num">Nối tiếp x${esc(res.continuations_used)}</span>` : ''}
        ${res.stopped_by_user ? `<span class="status-tag warning">Đã dừng</span>` : ''}
        ${!streaming && !res.stopped_by_user && res.truncated ? `<span class="status-tag warning">Còn dang dở</span>` : ''}
        ${typeof res.elapsed_ms === 'number' ? `<span class="status-tag muted mono-num">${esc((res.elapsed_ms / 1000).toFixed(1))}s</span>` : ''}
        ${renderScopeSummaryHtml(res.active_scope)}
    `;
}

function updateStreamingMarkdownDom(selector, text) {
    if (!rootEl) return;
    const el = rootEl.querySelector(selector);
    if (!el) return;
    const display = text ? text : '_Đang chờ phản hồi từ mô hình AI..._';
    el.innerHTML = PBWorkbench.renderSafeMarkdown(display);
}

function updateStreamingMetaDom(tabKey) {
    if (!rootEl) return;
    if (tabKey === 'qa' && state.qa.result) {
        const badgesEl = rootEl.querySelector('#pcopQaAnswerBadges');
        if (badgesEl) {
            badgesEl.innerHTML = renderAnswerBadgesHtml(state.qa.result, { streaming: state.qa.streaming });
        }
        const citesEl = rootEl.querySelector('#pcopQaCitationsSlot');
        if (citesEl) {
            citesEl.innerHTML = renderCitationsHtml(state.qa.result);
        }
    } else if (tabKey === 'doc' && state.doc.result) {
        const badgesEl = rootEl.querySelector('#pcopDocAnswerBadges');
        if (badgesEl) {
            badgesEl.innerHTML = renderAnswerBadgesHtml(state.doc.result, {
                streaming: state.doc.streaming,
                docType: state.doc.result.doc_type || state.doc.templateKey
            });
        }
    }
}

function renderTab1QaHtml() {
    const qa = state.qa;
    const res = qa.result;
    const answerText = res ? String(res.results ?? res.answer ?? '') : '';
    const mdDisplay = answerText || (qa.streaming ? '_Đang chờ phản hồi từ mô hình AI..._' : '_Không có nội dung trả lời._');

    return `
        <div class="card pcop-panel-card">
            <div class="pcop-quick-prompts" role="group" aria-label="Gợi ý câu hỏi nhanh">
                ${QUICK_PROMPTS.map((qText, i) => `
                    <button type="button" class="pcop-prompt-chip" data-quick-prompt-idx="${i}">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(qText)}
                    </button>
                `).join('')}
            </div>

            <div class="form-group" style="margin-top:0.75rem;">
                <label for="pcopQaPrompt">Câu hỏi hoặc yêu cầu phân tích (nhấn <kbd class="kbd-chip">⌘/Ctrl + Enter</kbd> để gửi)</label>
                <textarea id="pcopQaPrompt" rows="3" placeholder="VD: So sánh luồng thanh toán giữa tài liệu payment_spec và source backend hiện tại, liệt kê các rủi ro trước release...">${esc(qa.prompt)}</textarea>
            </div>

            <div class="pcop-controls-row">
                <div class="pcop-checkboxes">
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopQaIncludeSource" ${qa.includeSourceCode ? 'checked' : ''}>
                        <span>Phân tích kèm Source Code / CodeGraph</span>
                    </label>
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopQaUseWs" ${qa.useWorkingSet ? 'checked' : ''}>
                        <span>Áp dụng Working Set đang bật</span>
                    </label>
                    <label class="pcop-check-label" title="Hiển thị câu trả lời từng chữ ngay khi AI đang xử lý, giúp giảm thời gian chờ đợi trên AI nội bộ.">
                        <input type="checkbox" id="pcopQaStream" ${qa.useStreaming ? 'checked' : ''} ${qa.loading ? 'disabled' : ''}>
                        <span>Hiển thị dần từng chữ (Streaming)</span>
                    </label>
                </div>
                <div class="pcop-action-btns">
                    ${qa.streaming ? `
                        <button type="button" id="pcopQaStopBtn" class="btn btn-secondary pcop-stop-btn" title="Dừng tạo phản hồi ngay để giải phóng tài nguyên AI">
                            <i class="fa-solid fa-stop" aria-hidden="true"></i> Dừng tạo
                        </button>
                    ` : ''}
                    <button type="button" id="pcopQaSubmitBtn" class="btn btn-primary" ${qa.loading ? 'disabled' : ''}>
                        <i class="fa-solid ${qa.loading ? 'fa-spinner fa-spin' : 'fa-paper-plane'}" aria-hidden="true"></i>
                        ${qa.streaming ? 'Đang trả lời...' : (qa.loading ? 'Đang phân tích...' : 'Phân tích & Trả lời')}
                    </button>
                </div>
            </div>

            ${qa.error ? `<div class="status-tag danger" style="margin-top:0.65rem;">${esc(qa.error)}</div>` : ''}
        </div>

        ${res ? `
            <div class="card pcop-answer-card">
                <div class="pcop-answer-head">
                    <div class="pcop-answer-badges" id="pcopQaAnswerBadges">
                        ${renderAnswerBadgesHtml(res, { streaming: qa.streaming })}
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" id="pcopCopyQaAnswerBtn">
                        <i class="fa-regular fa-copy" aria-hidden="true"></i> Sao chép Markdown
                    </button>
                </div>
                ${res.fallback_reason ? `
                    <div class="ai-fallback-banner" role="status" style="margin-bottom:0.75rem;">
                        <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                        <span>Chuyển dự phòng sang Local RAG: ${esc(res.fallback_reason)}</span>
                    </div>
                ` : ''}
                <div id="pcopQaMarkdownBody" class="markdown-body pcop-markdown-body${qa.streaming ? ' is-streaming' : ''}">${PBWorkbench.renderSafeMarkdown(mdDisplay)}</div>
                <div id="pcopQaFeedbackMount"></div>
            </div>
            <div id="pcopQaCitationsSlot">${renderCitationsHtml(res)}</div>
        ` : ''}
    `;
}

function renderTab2DocHtml() {
    const d = state.doc;
    const res = d.result;
    const savedDoc = res?.saved_doc || null;
    const savedDocKey = savedDoc?.doc_key || savedDoc?.document?.doc_key || '';
    const savedDocVer = savedDoc?.version || savedDoc?.version_label || '';
    const docText = res ? String(res.document ?? res.results ?? '') : '';
    const mdDisplay = docText || (d.streaming ? '_Đang chờ phản hồi từ mô hình AI..._' : '');

    return `
        <div class="card pcop-panel-card">
            <div class="pcop-grid-2">
                <div class="form-group">
                    <label for="pcopDocTemplate">Mẫu tài liệu PM / BA (v3.1.0 Suite)</label>
                    <select id="pcopDocTemplate">
                        ${PM_DOC_TEMPLATES.map(t => `<option value="${esc(t.value)}"${d.templateKey === t.value ? ' selected' : ''}>${esc(t.label)}</option>`).join('')}
                    </select>
                </div>
                <div class="pcop-checkboxes" style="align-self:end;padding-bottom:0.35rem;">
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopDocIncludeSource" ${d.includeSourceCode ? 'checked' : ''}>
                        <span>Kèm ngữ cảnh Source Code</span>
                    </label>
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopDocUseWs" ${d.useWorkingSet ? 'checked' : ''}>
                        <span>Áp dụng Working Set</span>
                    </label>
                    <label class="pcop-check-label" title="Hiển thị nội dung từng chữ ngay khi AI đang soạn thảo, giúp giảm thời gian chờ đợi trên AI nội bộ.">
                        <input type="checkbox" id="pcopDocStream" ${d.useStreaming ? 'checked' : ''} ${d.loading ? 'disabled' : ''}>
                        <span>Hiển thị dần từng chữ (Streaming)</span>
                    </label>
                </div>
            </div>

            <div class="form-group" style="margin-top:0.65rem;">
                <label for="pcopDocPrompt">Mô tả phạm vi &amp; hướng dẫn soạn thảo (<kbd class="kbd-chip">⌘/Ctrl + Enter</kbd>)</label>
                <textarea id="pcopDocPrompt" rows="3" placeholder="VD: Soạn SRS cho tính năng đối soát thanh toán tự động dựa trên tài liệu đã ghim và API backend hiện tại...">${esc(d.prompt)}</textarea>
            </div>

            <div class="pcop-save-doc-box">
                <label class="pcop-check-label" style="font-weight:600;">
                    <input type="checkbox" id="pcopDocSaveAs" ${d.saveAsDoc ? 'checked' : ''}>
                    <span><i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> Lưu trực tiếp thành phiên bản mới trong Document Hub</span>
                </label>
                ${d.saveAsDoc ? `
                    <div class="pcop-grid-2" style="margin-top:0.65rem;">
                        <div class="form-group">
                            <label for="pcopDocSaveKey">Document Key (doc_key)</label>
                            <input type="text" id="pcopDocSaveKey" class="code-font" value="${esc(d.docKey)}" placeholder="VD: payment_reconciliation_srs (để trống sẽ tự sinh)">
                        </div>
                        <div class="form-group">
                            <label for="pcopDocSaveTitle">Tiêu đề tài liệu (Title)</label>
                            <input type="text" id="pcopDocSaveTitle" value="${esc(d.title)}" placeholder="VD: Đặc tả Đối soát Thanh toán">
                        </div>
                        <div class="form-group">
                            <label for="pcopDocSaveFolder">Thư mục (folder_path)</label>
                            <input type="text" id="pcopDocSaveFolder" class="code-font" value="${esc(d.folderPath)}" placeholder="/specs/payments">
                        </div>
                        <div class="form-group">
                            <label for="pcopDocSaveSummary">Ghi chú phiên bản (change_summary)</label>
                            <input type="text" id="pcopDocSaveSummary" value="${esc(d.changeSummary)}" placeholder="VD: Khởi tạo v1 từ Workspace Copilot">
                        </div>
                    </div>
                ` : ''}
            </div>

            <div class="pcop-controls-row" style="margin-top:0.75rem;">
                <span class="description-text" style="margin:0;font-size:0.8rem;">
                    Tự động kế thừa tài liệu đã ghim, phiên bản cụ thể và quy tắc M8 đã duyệt.
                </span>
                <div class="pcop-action-btns">
                    ${d.streaming ? `
                        <button type="button" id="pcopDocStopBtn" class="btn btn-secondary pcop-stop-btn" title="Dừng soạn thảo ngay để giải phóng tài nguyên AI">
                            <i class="fa-solid fa-stop" aria-hidden="true"></i> Dừng tạo
                        </button>
                    ` : ''}
                    <button type="button" id="pcopDocGenerateBtn" class="btn btn-primary" ${d.loading ? 'disabled' : ''}>
                        <i class="fa-solid ${d.loading ? 'fa-spinner fa-spin' : 'fa-file-pen'}" aria-hidden="true"></i>
                        ${d.streaming ? 'Đang soạn dần...' : (d.loading ? 'Đang soạn tài liệu...' : 'Tạo Tài liệu PM / BA')}
                    </button>
                </div>
            </div>

            ${d.error ? `<div class="status-tag danger" style="margin-top:0.65rem;">${esc(d.error)}</div>` : ''}
        </div>

        ${res ? `
            <div class="card pcop-answer-card">
                <div class="pcop-answer-head">
                    <div class="pcop-answer-badges" id="pcopDocAnswerBadges">
                        ${renderAnswerBadgesHtml(res, { streaming: d.streaming, docType: res.doc_type || d.templateKey })}
                    </div>
                    <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                        ${(!d.streaming && !d.loading && String(res.document || '').trim() && (res.stopped_by_user || res.truncated || d.error)) ? `
                            <button type="button" class="btn btn-primary btn-sm" id="pcopContinueDocBtn" title="Tiếp tục sinh nối tiếp từ phần đã có">
                                <i class="fa-solid fa-forward-step" aria-hidden="true"></i> Tiếp tục nối tiếp
                            </button>
                        ` : ''}
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopCopyDocMdBtn">
                            <i class="fa-regular fa-copy" aria-hidden="true"></i> Sao chép Markdown
                        </button>
                        ${savedDocKey ? `
                            <a href="/app/docs?doc_key=${encodeURIComponent(savedDocKey)}" class="btn btn-primary btn-sm" data-route="/app/docs?doc_key=${encodeURIComponent(savedDocKey)}" data-route-link>
                                <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i> Mở trong Document Hub
                            </a>
                        ` : ''}
                    </div>
                </div>
                ${res.fallback_reason ? `
                    <div class="ai-fallback-banner" role="status" style="margin-bottom:0.75rem;">
                        <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                        <span>Chuyển dự phòng sang Local RAG: ${esc(res.fallback_reason)}</span>
                    </div>
                ` : ''}
                ${savedDoc ? `
                    <div class="pcop-saved-banner">
                        <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                        <span>Đã lưu thành công vào Document Hub: <code class="code-font">${esc(savedDocKey || 'document')}</code>${savedDocVer ? ` · phiên bản <strong>${esc(savedDocVer)}</strong>` : ''}.</span>
                    </div>
                ` : ''}
                <div id="pcopDocMarkdownBody" class="markdown-body pcop-markdown-body${d.streaming ? ' is-streaming' : ''}">${PBWorkbench.renderSafeMarkdown(mdDisplay)}</div>
                <div id="pcopDocFeedbackMount"></div>
            </div>
        ` : ''}
    `;
}

function renderTab3QcHtml() {
    const qc = state.qc;
    const isDiff = qc.mode === 'doc_diff';

    // Combine project docs + pinned docs for dropdown
    const docOptionsMap = new Map();
    state.pinnedDocs.forEach(p => docOptionsMap.set(p.docKey, { doc_key: p.docKey, title: p.title }));
    state.projectDocs.forEach(d => {
        if (!docOptionsMap.has(d.doc_key)) docOptionsMap.set(d.doc_key, d);
    });
    if (qc.docKey && !docOptionsMap.has(qc.docKey)) {
        docOptionsMap.set(qc.docKey, { doc_key: qc.docKey, title: qc.docKey });
    }
    const docOptionsList = Array.from(docOptionsMap.values());
    const versionsForSelected = state.docVersionsCache.get(qc.docKey) || [];

    const selectedCount = qc.selectedIndices.size;
    const totalCount = qc.testcases.length;

    return `
        <div class="card pcop-panel-card">
            <div class="pcop-mode-pills" role="radiogroup" aria-label="Nguồn sinh testcase">
                <button type="button" class="pcop-mode-pill ${!isDiff ? 'active' : ''}" data-qc-mode="doc_and_source" aria-pressed="${!isDiff}">
                    <i class="fa-solid fa-file-code" aria-hidden="true"></i> Từ Tài liệu / Version đang chọn + Source Code
                </button>
                <button type="button" class="pcop-mode-pill ${isDiff ? 'active' : ''}" data-qc-mode="doc_diff" aria-pressed="${isDiff}">
                    <i class="fa-solid fa-code-compare" aria-hidden="true"></i> Từ Diff giữa 2 phiên bản tài liệu
                </button>
            </div>

            ${!isDiff ? `
                <div class="pcop-grid-3" style="margin-top:0.75rem;">
                    <div class="form-group">
                        <label for="pcopQcDocSelect">Tài liệu mục tiêu (doc_key)</label>
                        <select id="pcopQcDocSelect">
                            <option value="">— Dùng tài liệu đã ghim / Working Set —</option>
                            ${docOptionsList.map(d => `<option value="${esc(d.doc_key)}"${qc.docKey === d.doc_key ? ' selected' : ''}>${esc(d.title)} (${esc(d.doc_key)})</option>`).join('')}
                        </select>
                    </div>
                    <div class="form-group">
                        <label for="pcopQcDocVersion">Phiên bản tài liệu (version)</label>
                        <input type="text" id="pcopQcDocVersion" list="pcopQcVersionsDatalist" class="code-font" value="${esc(qc.docVersion)}" placeholder="VD: v1.1.0 hoặc latest">
                        <datalist id="pcopQcVersionsDatalist">
                            ${versionsForSelected.map(v => `<option value="${esc(v)}"></option>`).join('')}
                        </datalist>
                    </div>
                    <div class="form-group">
                        <label for="pcopQcMaxCases">Số lượng testcase tối đa</label>
                        <input type="number" id="pcopQcMaxCases" min="1" max="100" value="${esc(qc.maxCases)}">
                    </div>
                </div>
                <div class="form-group" style="margin-top:0.6rem;">
                    <label for="pcopQcPrompt">Yêu cầu trọng tâm cho QC (tùy chọn)</label>
                    <textarea id="pcopQcPrompt" rows="2" placeholder="VD: Tập trung vào biên giá trị (boundary), lỗi phân quyền RBAC và xử lý timeout thanh toán...">${esc(qc.prompt)}</textarea>
                </div>
            ` : `
                <div class="pcop-grid-4" style="margin-top:0.75rem;">
                    <div class="form-group">
                        <label for="pcopQcDocSelect">Tài liệu cần so sánh (doc_key)</label>
                        <select id="pcopQcDocSelect">
                            <option value="">— Chọn tài liệu —</option>
                            ${docOptionsList.map(d => `<option value="${esc(d.doc_key)}"${qc.docKey === d.doc_key ? ' selected' : ''}>${esc(d.title)} (${esc(d.doc_key)})</option>`).join('')}
                        </select>
                    </div>
                    <div class="form-group">
                        <label for="pcopQcFromVer">Từ phiên bản (from_version)</label>
                        <input type="text" id="pcopQcFromVer" list="pcopQcVersionsDatalist" class="code-font" value="${esc(qc.fromVersion)}" placeholder="VD: v1.0.0">
                    </div>
                    <div class="form-group">
                        <label for="pcopQcToVer">Đến phiên bản (to_version)</label>
                        <input type="text" id="pcopQcToVer" list="pcopQcVersionsDatalist" class="code-font" value="${esc(qc.toVersion)}" placeholder="VD: v1.1.0">
                    </div>
                    <div class="form-group">
                        <label for="pcopQcMaxCases">Số testcase tối đa</label>
                        <input type="number" id="pcopQcMaxCases" min="1" max="100" value="${esc(qc.maxCases)}">
                    </div>
                    <datalist id="pcopQcVersionsDatalist">
                        ${versionsForSelected.map(v => `<option value="${esc(v)}"></option>`).join('')}
                    </datalist>
                </div>
            `}

            <div class="pcop-controls-row" style="margin-top:0.75rem;">
                <div class="pcop-checkboxes">
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopQcIncludeSource" ${qc.includeSourceCode ? 'checked' : ''}>
                        <span>Kèm ngữ cảnh Source Code</span>
                    </label>
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopQcUseWs" ${qc.useWorkingSet ? 'checked' : ''}>
                        <span>Áp dụng Working Set</span>
                    </label>
                </div>
                <button type="button" id="pcopQcGenerateBtn" class="btn btn-primary" ${qc.loading ? 'disabled' : ''}>
                    <i class="fa-solid ${qc.loading ? 'fa-spinner fa-spin' : 'fa-flask-vial'}" aria-hidden="true"></i>
                    ${qc.loading ? 'Đang sinh Testcase...' : 'Sinh Testcase cho QC'}
                </button>
            </div>

            ${qc.error ? `<div class="status-tag danger" style="margin-top:0.65rem;">${esc(qc.error)}</div>` : ''}
        </div>

        ${totalCount > 0 ? `
            <div class="card pcop-qc-results-card">
                <div class="pcop-qc-toolbar">
                    <div class="pcop-qc-select-group">
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcSelectAllBtn">Chọn tất cả</button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcDeselectAllBtn">Bỏ chọn</button>
                        <span class="status-tag info mono-num">Đã chọn: ${selectedCount} / ${totalCount}</span>
                    </div>
                    <div class="pcop-qc-export-group">
                        <select id="pcopQcCycleSelect" aria-label="Chọn UAT Cycle" style="min-width:190px;">
                            <option value="">— Chọn UAT Cycle —</option>
                            ${qc.uatCycles.map(c => `<option value="${esc(c.id)}"${String(qc.selectedCycleId) === String(c.id) ? ' selected' : ''}>${esc(c.name || c.title || c.cycle_code || c.id)} (${esc(c.status || 'planned')})</option>`).join('')}
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcToggleQuickCycleBtn">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> Tạo Cycle nhanh
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" id="pcopQcPushUatBtn" ${qc.pushingUat || selectedCount === 0 ? 'disabled' : ''}>
                            <i class="fa-solid ${qc.pushingUat ? 'fa-spinner fa-spin' : 'fa-upload'}" aria-hidden="true"></i>
                            <span id="pcopPushProgressLabel">${qc.pushingUat ? `Đang đẩy ${esc(qc.pushProgressText)}...` : 'Đẩy vào UAT Cycle'}</span>
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcExportXlsxBtn" ${qc.exportingXlsx ? 'disabled' : ''}>
                            <i class="fa-solid ${qc.exportingXlsx ? 'fa-spinner fa-spin' : 'fa-file-excel'}" aria-hidden="true"></i> Tải Excel (.xlsx)
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcCopyMdBtn">
                            <i class="fa-regular fa-copy" aria-hidden="true"></i> Copy Markdown / Gherkin
                        </button>
                    </div>
                </div>

                ${qc.quickCycleOpen ? `
                    <div class="pcop-quick-cycle-form">
                        <input type="text" id="pcopQuickCycleName" value="${esc(qc.quickCycleName)}" placeholder="Tên UAT Cycle (vd: Sprint 18 Payment Regression)">
                        <input type="text" id="pcopQuickCycleTag" class="code-font" value="${esc(qc.quickCycleTag)}" placeholder="Release tag (vd: v3.1.0-rc1)">
                        <button type="button" class="btn btn-primary btn-sm" id="pcopQuickCycleSubmitBtn" ${qc.quickCycleSaving ? 'disabled' : ''}>
                            ${qc.quickCycleSaving ? 'Đang tạo...' : 'Lưu Cycle'}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQuickCycleCancelBtn">Hủy</button>
                    </div>
                ` : ''}

                <div class="pcop-tc-table-wrap">
                    <table class="pcop-tc-table">
                        <thead>
                            <tr>
                                <th style="width:36px;"><input type="checkbox" id="pcopQcMasterCb" ${selectedCount === totalCount && totalCount > 0 ? 'checked' : ''} aria-label="Chọn tất cả testcase"></th>
                                <th style="width:120px;">Mã / Phân loại</th>
                                <th>Tiêu đề &amp; Các bước thực hiện</th>
                                <th>Kết quả mong đợi</th>
                                <th style="width:160px;">Tham chiếu</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${qc.testcases.map((tc, idx) => {
                                const checked = qc.selectedIndices.has(idx);
                                return `
                                    <tr class="${checked ? 'is-selected' : ''}">
                                        <td>
                                            <input type="checkbox" class="pcop-tc-cb" data-tc-idx="${idx}" ${checked ? 'checked' : ''} aria-label="Chọn ${esc(tc.id)}">
                                        </td>
                                        <td>
                                            <div class="code-font" style="font-weight:700;font-size:0.78rem;">${esc(tc.id)}</div>
                                            <div style="display:flex;gap:0.25rem;flex-wrap:wrap;margin-top:0.3rem;">
                                                <span class="status-tag ${priorityPillClass(tc.priority)}">${esc(tc.priority)}</span>
                                                <span class="status-tag ${severityPillClass(tc.severity)}">${esc(tc.severity)}</span>
                                            </div>
                                            <div style="margin-top:0.25rem;">
                                                <span class="status-tag muted">${esc(tc.category)}</span>
                                            </div>
                                        </td>
                                        <td>
                                            <div style="font-weight:600;color:var(--text-primary);margin-bottom:0.3rem;">${esc(tc.title)}</div>
                                            ${tc.preconditions.length ? `<div class="pcop-tc-pre"><strong>Điều kiện:</strong> ${esc(tc.preconditions.join('; '))}</div>` : ''}
                                            ${tc.steps.length ? `<ol class="pcop-tc-steps">${tc.steps.map(st => `<li>${esc(st)}</li>`).join('')}</ol>` : '<span class="description-text" style="font-size:0.78rem;">—</span>'}
                                        </td>
                                        <td style="font-size:0.82rem;line-height:1.45;">${esc(tc.expected_result)}</td>
                                        <td class="code-font" style="font-size:0.74rem;color:var(--text-muted);word-break:break-word;">${esc(tc.doc_source_ref)}</td>
                                    </tr>
                                `;
                            }).join('')}
                        </tbody>
                    </table>
                </div>

                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;margin-top:0.65rem;">
                    <span class="description-text" style="margin:0;font-size:0.78rem;">
                        Sau khi đẩy, xem tiến độ thực thi tại <a href="/app/qa/uat" data-route="/app/qa/uat" data-route-link>UAT Cycles</a>.
                    </span>
                </div>
                <div id="pcopQcFeedbackMount"></div>
            </div>
        ` : ''}
    `;
}

// =========================================================================
// Main Render & Event Binding
// =========================================================================

function render() {
    if (!rootEl) return;
    injectCopilotStyles();

    if (PBWorkbench.isPortalOnly()) {
        rootEl.innerHTML = `<div class="card"><div class="status-tag warning">Workspace Copilot chỉ dành cho thành viên nội bộ.</div></div>`;
        return;
    }

    const activeBody = state.activeTab === 'qa'
        ? renderTab1QaHtml()
        : state.activeTab === 'doc'
            ? renderTab2DocHtml()
            : renderTab3QcHtml();

    const hasSearchFilter = Boolean(
        state.search.sourceFilter ||
        (state.search.branchFilter && state.search.branchFilter !== getSafeBranch(state.branch))
    );

    rootEl.innerHTML = `
        <div class="pcop-shell">
            <!-- Top Unified Context & Quick Search Strip -->
            <div class="pcop-header-card card">
                <div class="pcop-header-top">
                    <div>
                        <h2 class="pcop-title">
                            <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true" style="color:var(--brand);"></i>
                            Trợ lý Dự án — Workspace Copilot (Tài liệu + Source + QC)
                        </h2>
                        <p class="description-text" style="margin:0.15rem 0 0;">
                            Tìm kiếm hợp nhất, ghim đúng phiên bản tài liệu, phân tích mã nguồn và sinh testcase QC.
                        </p>
                    </div>
                    <div class="pcop-top-pills" id="pcopTopPillsSlot">
                        ${renderAiPillHtml()}
                        ${renderSilentRagPillHtml()}
                        ${renderWorkingSetPillHtml()}
                        <a href="/app/settings/ai" class="btn btn-secondary btn-sm" data-route="/app/settings/ai" data-route-link>
                            <i class="fa-solid fa-sliders" aria-hidden="true"></i> Cài đặt AI
                        </a>
                    </div>
                </div>

                <form id="pcopUnifiedSearchForm" class="pcop-search-bar">
                    <input type="search" id="pcopSearchInput" class="pcop-search-input-main" value="${esc(state.search.query)}" placeholder="Tìm nhanh tài liệu, phiên bản hoặc symbol trong source...">
                    <button type="button" id="pcopToggleSearchFiltersBtn" class="btn btn-secondary btn-sm pcop-filter-toggle-btn${hasSearchFilter ? ' has-active-filter' : ''}" aria-expanded="${state.search.filtersOpen ? 'true' : 'false'}" title="Mở rộng bộ lọc Source / Branch">
                        <i class="fa-solid fa-sliders" aria-hidden="true"></i>
                        <span>Source / Branch${hasSearchFilter ? ' •' : ''}</span>
                    </button>
                    <button type="submit" id="pcopSearchSubmitBtn" class="btn btn-primary btn-sm" ${state.search.loading ? 'disabled' : ''}>
                        <i class="fa-solid ${state.search.loading ? 'fa-spinner fa-spin' : 'fa-magnifying-glass'}" aria-hidden="true"></i> Tìm
                    </button>
                    ${state.search.filtersOpen ? `
                        <div class="pcop-search-filters-row">
                            <select id="pcopSearchSource" aria-label="Lọc theo Source">
                                <option value="">Tất cả Source</option>
                                <option value="__shared__"${state.search.sourceFilter === '__shared__' ? ' selected' : ''}>Tài liệu dùng chung (__shared__)</option>
                                ${state.sourcesList.map(src => `<option value="${esc(src.source_id)}"${state.search.sourceFilter === src.source_id ? ' selected' : ''}>${esc(src.name)} (${esc(src.source_id)})</option>`).join('')}
                            </select>
                            <select id="pcopSearchBranch" class="code-font" aria-label="Chọn Branch">
                                ${state.branchOptions.map(br => `<option value="${esc(br)}"${state.search.branchFilter === br ? ' selected' : ''}>${esc(br)}</option>`).join('')}
                            </select>
                        </div>
                    ` : ''}
                </form>

                ${renderSearchTrayHtml()}
                ${renderPinnedChipsBarHtml()}
            </div>

            <!-- 3 Focused Sub-Tabs -->
            <div class="pcop-subnav" role="tablist" aria-label="Chức năng Workspace Copilot">
                <button type="button" role="tab" class="pcop-subnav-btn ${state.activeTab === 'qa' ? 'active' : ''}" aria-selected="${state.activeTab === 'qa'}" data-pcop-tab="qa">
                    <i class="fa-solid fa-comments" aria-hidden="true"></i> Hỏi đáp &amp; Phân tích (Tài liệu + Source)
                </button>
                <button type="button" role="tab" class="pcop-subnav-btn ${state.activeTab === 'doc' ? 'active' : ''}" aria-selected="${state.activeTab === 'doc'}" data-pcop-tab="doc">
                    <i class="fa-solid fa-file-pen" aria-hidden="true"></i> Tạo Tài liệu PM / BA
                </button>
                <button type="button" role="tab" class="pcop-subnav-btn ${state.activeTab === 'qc' ? 'active' : ''}" aria-selected="${state.activeTab === 'qc'}" data-pcop-tab="qc">
                    <i class="fa-solid fa-flask-vial" aria-hidden="true"></i> Tạo Testcase cho QC
                </button>
            </div>

            <div class="pcop-tab-body">
                ${activeBody}
            </div>
        </div>
    `;

    bindEvents();
}

function bindEvents() {
    if (!rootEl) return;

    // Top pills
    rootEl.querySelector('#pcopWorkingSetPill')?.addEventListener('click', openWorkingSetModal);

    // Unified Search bar
    rootEl.querySelector('#pcopToggleSearchFiltersBtn')?.addEventListener('click', () => {
        state.search.filtersOpen = !state.search.filtersOpen;
        render();
    });
    rootEl.querySelector('#pcopSearchSource')?.addEventListener('change', (e) => {
        state.search.sourceFilter = e.target.value;
    });
    rootEl.querySelector('#pcopSearchBranch')?.addEventListener('change', (e) => {
        state.search.branchFilter = e.target.value;
    });
    rootEl.querySelector('#pcopSearchInput')?.addEventListener('input', (e) => {
        state.search.query = e.target.value;
    });
    rootEl.querySelector('#pcopUnifiedSearchForm')?.addEventListener('submit', (e) => {
        e.preventDefault();
        runUnifiedSearch();
    });
    rootEl.querySelector('#pcopCloseTrayBtn')?.addEventListener('click', () => {
        state.search.trayOpen = false;
        render();
    });

    // Search result doc cards
    rootEl.querySelectorAll('[data-doc-ver-idx]').forEach((sel) => {
        sel.addEventListener('change', (e) => {
            const idx = Number(sel.getAttribute('data-doc-ver-idx'));
            if (state.search.docs[idx]) {
                state.search.docs[idx].selected_version = e.target.value;
            }
        });
    });
    rootEl.querySelectorAll('[data-pin-doc-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const idx = Number(btn.getAttribute('data-pin-doc-idx'));
            const doc = state.search.docs[idx];
            if (doc) {
                pinDocument(doc.doc_key, doc.selected_version, doc.title, doc.folder_path);
            }
        });
    });
    rootEl.querySelectorAll('[data-jump-qc-idx]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const idx = Number(btn.getAttribute('data-jump-qc-idx'));
            const doc = state.search.docs[idx];
            if (!doc) return;
            pinDocument(doc.doc_key, doc.selected_version, doc.title, doc.folder_path);
            state.qc.mode = 'doc_and_source';
            state.qc.docKey = doc.doc_key;
            state.qc.docVersion = doc.selected_version || '';
            state.activeTab = 'qc';
            state.search.trayOpen = false;
            await ensureDocVersionsLoaded(doc.doc_key);
            render();
        });
    });
    rootEl.querySelectorAll('[data-insert-sym-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const idx = Number(btn.getAttribute('data-insert-sym-idx'));
            const sym = state.search.symbols[idx];
            if (!sym) return;
            const snippet = `[Symbol: ${sym.name}${sym.file_path ? ` (${sym.file_path})` : ''}]`;
            if (state.activeTab === 'doc') {
                state.doc.prompt = state.doc.prompt ? `${state.doc.prompt}\n${snippet}` : `Phân tích & tài liệu hóa ${snippet}: `;
            } else if (state.activeTab === 'qc') {
                state.qc.prompt = state.qc.prompt ? `${state.qc.prompt}\n${snippet}` : `Sinh testcase kiểm tra ${snippet}`;
            } else {
                state.qa.prompt = state.qa.prompt ? `${state.qa.prompt}\n${snippet}` : `Phân tích luồng xử lý và ảnh hưởng của ${snippet}`;
            }
            PBWorkbench.showToast(`Đã đưa symbol "${sym.name}" vào câu hỏi.`, 'success', 2200);
            render();
        });
    });

    // Pinned chips bar
    rootEl.querySelectorAll('[data-unpin-key]').forEach((btn) => {
        btn.addEventListener('click', () => {
            unpinDocument(btn.getAttribute('data-unpin-key'));
        });
    });
    rootEl.querySelector('#pcopClearPinsBtn')?.addEventListener('click', clearPinnedDocuments);

    // Sub-tabs
    rootEl.querySelectorAll('[data-pcop-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const next = btn.getAttribute('data-pcop-tab');
            if (!next || next === state.activeTab) return;
            state.activeTab = next;
            render();
        });
    });

    // Tab 1 bindings
    if (state.activeTab === 'qa') {
        rootEl.querySelectorAll('[data-quick-prompt-idx]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const idx = Number(btn.getAttribute('data-quick-prompt-idx'));
                if (QUICK_PROMPTS[idx]) {
                    state.qa.prompt = QUICK_PROMPTS[idx];
                    const ta = rootEl.querySelector('#pcopQaPrompt');
                    if (ta) {
                        ta.value = state.qa.prompt;
                        ta.focus();
                    }
                }
            });
        });
        const qaTa = rootEl.querySelector('#pcopQaPrompt');
        qaTa?.addEventListener('input', (e) => { state.qa.prompt = e.target.value; });
        qaTa?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                runQaAnalysis();
            }
        });
        rootEl.querySelector('#pcopQaIncludeSource')?.addEventListener('change', (e) => { state.qa.includeSourceCode = e.target.checked; });
        rootEl.querySelector('#pcopQaUseWs')?.addEventListener('change', (e) => { state.qa.useWorkingSet = e.target.checked; });
        rootEl.querySelector('#pcopQaStream')?.addEventListener('change', (e) => {
            state.qa.useStreaming = e.target.checked;
            state.qa.streamingOverridden = true;
        });
        rootEl.querySelector('#pcopQaStopBtn')?.addEventListener('click', () => abortStream('qa'));
        rootEl.querySelector('#pcopQaSubmitBtn')?.addEventListener('click', runQaAnalysis);
        rootEl.querySelector('#pcopCopyQaAnswerBtn')?.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(String(state.qa.result?.results || state.qa.result?.answer || ''));
                PBWorkbench.showToast('Đã sao chép câu trả lời Markdown.', 'success', 2200);
            } catch (err) {
                PBWorkbench.showToast(`Sao chép thất bại: ${err?.message || ''}`, 'error');
            }
        });
        const qaFbMount = rootEl.querySelector('#pcopQaFeedbackMount');
        if (qaFbMount && state.qa.result && !state.qa.streaming) {
            const firstPin = state.pinnedDocs[0];
            mountM8Feedback(qaFbMount, {
                sourceSurface: 'pm_search',
                projectId: state.projectId,
                sourceId: state.search.sourceFilter || state.sourceId,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                docKey: firstPin?.docKey || undefined,
                docVersion: firstPin?.version && firstPin.version !== 'latest' ? firstPin.version : undefined,
                queryText: state.qa.lastQuery,
                aiAnswer: String(state.qa.result.results || state.qa.result.answer || ''),
                providerUsed: state.qa.result.provider_used || '',
                modelUsed: state.qa.result.model_used || '',
                appliedLearnedRules: state.qa.result.applied_learned_rules || []
            });
        }
    }

    // Tab 2 bindings
    if (state.activeTab === 'doc') {
        rootEl.querySelector('#pcopDocTemplate')?.addEventListener('change', (e) => { state.doc.templateKey = e.target.value; });
        rootEl.querySelector('#pcopDocIncludeSource')?.addEventListener('change', (e) => { state.doc.includeSourceCode = e.target.checked; });
        rootEl.querySelector('#pcopDocUseWs')?.addEventListener('change', (e) => { state.doc.useWorkingSet = e.target.checked; });
        rootEl.querySelector('#pcopDocStream')?.addEventListener('change', (e) => {
            state.doc.useStreaming = e.target.checked;
            state.doc.streamingOverridden = true;
        });
        const docTa = rootEl.querySelector('#pcopDocPrompt');
        docTa?.addEventListener('input', (e) => { state.doc.prompt = e.target.value; });
        docTa?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                runGeneratePmDoc();
            }
        });
        rootEl.querySelector('#pcopDocSaveAs')?.addEventListener('change', (e) => {
            state.doc.saveAsDoc = e.target.checked;
            render();
        });
        rootEl.querySelector('#pcopDocSaveKey')?.addEventListener('input', (e) => { state.doc.docKey = e.target.value; });
        rootEl.querySelector('#pcopDocSaveTitle')?.addEventListener('input', (e) => { state.doc.title = e.target.value; });
        rootEl.querySelector('#pcopDocSaveFolder')?.addEventListener('input', (e) => { state.doc.folderPath = e.target.value; });
        rootEl.querySelector('#pcopDocSaveSummary')?.addEventListener('input', (e) => { state.doc.changeSummary = e.target.value; });
        rootEl.querySelector('#pcopDocStopBtn')?.addEventListener('click', () => abortStream('doc'));
        rootEl.querySelector('#pcopDocGenerateBtn')?.addEventListener('click', () => runGeneratePmDoc());
        rootEl.querySelector('#pcopContinueDocBtn')?.addEventListener('click', () => {
            const currentDoc = String(state.doc.result?.document || '');
            if (currentDoc.trim()) {
                runGeneratePmDoc({ continueFromText: currentDoc });
            }
        });
        rootEl.querySelector('#pcopCopyDocMdBtn')?.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(String(state.doc.result?.document || ''));
                PBWorkbench.showToast('Đã sao chép Markdown tài liệu.', 'success', 2200);
            } catch (err) {
                PBWorkbench.showToast(`Sao chép thất bại: ${err?.message || ''}`, 'error');
            }
        });
        const docFbMount = rootEl.querySelector('#pcopDocFeedbackMount');
        if (docFbMount && state.doc.result && !state.doc.streaming) {
            const savedKey = state.doc.result?.saved_doc?.doc_key || state.doc.docKey || state.pinnedDocs[0]?.docKey;
            mountM8Feedback(docFbMount, {
                sourceSurface: 'copilot',
                projectId: state.projectId,
                sourceId: state.search.sourceFilter || state.sourceId,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                docKey: savedKey || undefined,
                queryText: state.doc.lastPrompt,
                aiAnswer: String(state.doc.result.document || ''),
                providerUsed: state.doc.result.provider_used || '',
                modelUsed: state.doc.result.model_used || '',
                appliedLearnedRules: state.doc.result.applied_learned_rules || []
            });
        }
    }

    // Tab 3 bindings
    if (state.activeTab === 'qc') {
        rootEl.querySelectorAll('[data-qc-mode]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const mode = btn.getAttribute('data-qc-mode');
                if (mode && mode !== state.qc.mode) {
                    state.qc.mode = mode;
                    render();
                }
            });
        });
        rootEl.querySelector('#pcopQcDocSelect')?.addEventListener('change', async (e) => {
            state.qc.docKey = e.target.value;
            if (state.qc.docKey) {
                const vers = await ensureDocVersionsLoaded(state.qc.docKey);
                if (vers.length >= 2) {
                    state.qc.toVersion = vers[0];
                    state.qc.fromVersion = vers[1];
                    state.qc.docVersion = vers[0];
                } else if (vers.length === 1) {
                    state.qc.docVersion = vers[0];
                    state.qc.toVersion = vers[0];
                }
            }
            render();
        });
        rootEl.querySelector('#pcopQcDocVersion')?.addEventListener('input', (e) => { state.qc.docVersion = e.target.value; });
        rootEl.querySelector('#pcopQcFromVer')?.addEventListener('input', (e) => { state.qc.fromVersion = e.target.value; });
        rootEl.querySelector('#pcopQcToVer')?.addEventListener('input', (e) => { state.qc.toVersion = e.target.value; });
        rootEl.querySelector('#pcopQcMaxCases')?.addEventListener('input', (e) => { state.qc.maxCases = Number(e.target.value) || 15; });
        rootEl.querySelector('#pcopQcPrompt')?.addEventListener('input', (e) => { state.qc.prompt = e.target.value; });
        rootEl.querySelector('#pcopQcIncludeSource')?.addEventListener('change', (e) => { state.qc.includeSourceCode = e.target.checked; });
        rootEl.querySelector('#pcopQcUseWs')?.addEventListener('change', (e) => { state.qc.useWorkingSet = e.target.checked; });
        rootEl.querySelector('#pcopQcGenerateBtn')?.addEventListener('click', runGenerateQcTestcases);

        rootEl.querySelector('#pcopQcSelectAllBtn')?.addEventListener('click', () => {
            state.qc.selectedIndices = new Set(state.qc.testcases.map((_, i) => i));
            render();
        });
        rootEl.querySelector('#pcopQcDeselectAllBtn')?.addEventListener('click', () => {
            state.qc.selectedIndices.clear();
            render();
        });
        rootEl.querySelector('#pcopQcMasterCb')?.addEventListener('change', (e) => {
            if (e.target.checked) {
                state.qc.selectedIndices = new Set(state.qc.testcases.map((_, i) => i));
            } else {
                state.qc.selectedIndices.clear();
            }
            render();
        });
        rootEl.querySelectorAll('.pcop-tc-cb').forEach((cb) => {
            cb.addEventListener('change', (e) => {
                const idx = Number(cb.getAttribute('data-tc-idx'));
                if (e.target.checked) state.qc.selectedIndices.add(idx);
                else state.qc.selectedIndices.delete(idx);
                render();
            });
        });

        rootEl.querySelector('#pcopQcCycleSelect')?.addEventListener('change', (e) => { state.qc.selectedCycleId = e.target.value; });
        rootEl.querySelector('#pcopQcToggleQuickCycleBtn')?.addEventListener('click', () => {
            state.qc.quickCycleOpen = !state.qc.quickCycleOpen;
            render();
        });
        rootEl.querySelector('#pcopQuickCycleName')?.addEventListener('input', (e) => { state.qc.quickCycleName = e.target.value; });
        rootEl.querySelector('#pcopQuickCycleTag')?.addEventListener('input', (e) => { state.qc.quickCycleTag = e.target.value; });
        rootEl.querySelector('#pcopQuickCycleSubmitBtn')?.addEventListener('click', createQuickUatCycle);
        rootEl.querySelector('#pcopQuickCycleCancelBtn')?.addEventListener('click', () => {
            state.qc.quickCycleOpen = false;
            render();
        });
        rootEl.querySelector('#pcopQcPushUatBtn')?.addEventListener('click', pushSelectedToUatCycle);
        rootEl.querySelector('#pcopQcExportXlsxBtn')?.addEventListener('click', exportTestcasesXlsx);
        rootEl.querySelector('#pcopQcCopyMdBtn')?.addEventListener('click', copyTestcasesMarkdownGherkin);

        const qcFbMount = rootEl.querySelector('#pcopQcFeedbackMount');
        if (qcFbMount && state.qc.result) {
            mountM8Feedback(qcFbMount, {
                sourceSurface: 'qa_testcase_gen',
                projectId: state.projectId,
                sourceId: state.search.sourceFilter || state.sourceId,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                docKey: state.qc.docKey || state.pinnedDocs[0]?.docKey || undefined,
                docVersion: (state.qc.mode === 'doc_diff' ? state.qc.toVersion : state.qc.docVersion) || undefined,
                queryText: state.qc.prompt || `${state.qc.mode}:${state.qc.docKey}`,
                aiAnswer: `Generated ${state.qc.testcases.length} QC testcases`,
                providerUsed: state.qc.result.provider_used || '',
                modelUsed: state.qc.result.model_used || '',
                appliedLearnedRules: state.qc.result.applied_learned_rules || []
            });
        }
    }
}

// =========================================================================
// Lifecycle: mount / activate / init / onActivate
// =========================================================================

function ensureSubscribersBound() {
    if (subscribersBound) return;
    subscribersBound = true;

    PBWorkbench.subscribeContext((nextCtx) => {
        const nextProj = nextCtx?.projectId || 'default';
        const nextSrc = nextCtx?.sourceId || '';
        const nextBr = getSafeBranch(nextCtx?.branch);
        const projChanged = nextProj !== state.projectId;

        state.projectId = nextProj;
        state.sourceId = nextSrc;
        state.branch = nextBr;
        syncBranchOptionsFromHeader();

        if (projChanged) {
            abortStream('qa');
            abortStream('doc');
            state.search.sourceFilter = nextSrc;
            state.search.branchFilter = nextBr;
            state.pinnedDocs = [];
            state.projectDocs = [];
            state.docVersionsCache.clear();
            state.qc.uatCycles = [];
            state.qc.selectedCycleId = '';
        }

        const tabEl = hostTabEl || document.getElementById('copilotTab');
        if (tabEl && tabEl.classList.contains('active') && mounted) {
            renderTopMetaOnly();
            if (projChanged) {
                loadSourcesAndDocs();
            }
        }
    });

    if (typeof window !== 'undefined') {
        window.addEventListener('pb:doc-scope-changed', () => {
            if (mounted) renderTopMetaOnly();
        });
    }
}

function applyContextSnapshot(ctxInput = null) {
    const ctx = (ctxInput && ctxInput.projectId) ? ctxInput : (ctxInput?.context || PBWorkbench.getContext());
    const nextProj = ctx?.projectId || 'default';
    const projChanged = nextProj !== state.projectId;
    state.projectId = nextProj;
    state.sourceId = ctx?.sourceId || '';
    state.branch = getSafeBranch(ctx?.branch);
    if (projChanged || !state.search.branchFilter) {
        state.search.sourceFilter = state.sourceId;
        state.search.branchFilter = state.branch;
    }
    syncBranchOptionsFromHeader();
    return projChanged;
}

export async function mount(container, ctx = {}) {
    hostTabEl = container?.id === 'copilotTab' ? container : (document.getElementById('copilotTab') || container);
    rootEl = resolveMountTarget(container);
    if (!rootEl) return;

    ensureSubscribersBound();
    applyContextSnapshot(ctx);
    mounted = true;
    render();
}

export async function activate(container, ctx = {}) {
    if (!mounted || !rootEl) {
        await mount(container, ctx);
    } else {
        applyContextSnapshot(ctx);
    }

    const sp = ctx?.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null);
    const tabParam = sp?.get('tab');
    if (tabParam && ['qa', 'doc', 'qc'].includes(tabParam)) {
        state.activeTab = tabParam;
    }

    render();
    await Promise.allSettled([
        loadAiSettings(),
        loadSourcesAndDocs()
    ]);
}

export async function init({ container, context } = {}) {
    await mount(container, { context });
}

export async function onActivate(payload = {}) {
    await activate(payload.container || document.getElementById('copilotTab'), payload);
}

PBWorkbench.registerTabHooks('copilotTab', onActivate);

export default { mount, activate, init, onActivate };
