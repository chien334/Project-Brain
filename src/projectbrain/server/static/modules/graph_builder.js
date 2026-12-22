/**
 * ProjectBrain — Live Graph Builder & Server Source Picker (Phase 1)
 *
 * Air-gap ES module (zero CDN dependencies, strict Fetch + ReadableStream SSE with Authorization header).
 * Features:
 * - Strict RBAC gating (`canBuildGraph`) for browse/build/cancel while keeping
 *   live progress and build history readable for internal project viewers.
 * - Native `<dialog id="gbSourcePickerModal" class="gb-modal">` Server Source Picker
 *   with root switching, breadcrumb navigation, multi-repo batch selection (up to 20),
 *   and dry-run file/doc preview.
 * - Split-pane Live Build Drawer (`.gb-live-panel`) powered by `fetch()` +
 *   `ReadableStream` SSE with `Last-Event-ID` reconnection (INV-WF-12),
 *   5-step stepper, speed/ETA KPIs, 200-line capped filterable console, and
 *   progressive graph preview overlay (`.gb-preview-badge`).
 * - Compact Build History table (`.gb-history-section`) with live job re-attach.
 */

const MAX_BATCH_REPOS = 20;
const MAX_CONSOLE_LINES = 200;
const MAX_SSE_RECONNECTS = 3;
const RECONNECT_BASE_DELAY_MS = 1000;
const SOURCE_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;

const MODAL_ID = 'gbSourcePickerModal';
const LIVE_HOST_ID = 'gbLiveBuildHost';
const LIVE_PANEL_ID = 'gbLiveBuildPanel';
const HISTORY_HOST_ID = 'gbBuildHistoryHost';
const PREVIEW_BADGE_ID = 'gbPreviewBadge';
const OPEN_PICKER_BTN_ID = 'gbOpenSourcePickerBtn';

const BUILD_STEPS = [
    { key: 'scan', label: 'Quét file', num: '1' },
    { key: 'parse', label: 'Phân tích AST', num: '2' },
    { key: 'split_docs', label: 'Tách Docs', num: '3' },
    { key: 'persist', label: 'Lưu & Liên kết', num: '4' },
    { key: 'done', label: 'Hoàn tất', num: '5' },
];

const PHASE_TO_STEP_INDEX = {
    queued: 0,
    scan: 0,
    scanning: 0,
    parse: 1,
    parsing: 1,
    ast: 1,
    extracting: 1,
    extracting_ast: 1,
    split_docs: 2,
    splitting_docs: 2,
    docs: 2,
    persist: 3,
    persisting: 3,
    auto_linking: 3,
    linking: 3,
    done: 4,
    completed: 4,
};

const PHASE_LABELS_VI = {
    queued: 'Đang chờ trong hàng đợi...',
    scan: 'Đang quét thư mục nguồn...',
    scanning: 'Đang quét thư mục nguồn...',
    parse: 'Đang phân tích cấu trúc AST...',
    parsing: 'Đang phân tích cấu trúc AST...',
    extracting_ast: 'Đang phân tích cấu trúc AST...',
    split_docs: 'Đang tách tài liệu sang Document Hub...',
    splitting_docs: 'Đang tách tài liệu sang Document Hub...',
    persist: 'Đang lưu đồ thị vào cơ sở dữ liệu...',
    persisting: 'Đang lưu đồ thị vào cơ sở dữ liệu...',
    auto_linking: 'Đang liên kết Cross-Source...',
    done: 'Hoàn tất Build Graph',
    failed: 'Build thất bại',
    cancelled: 'Build đã bị dừng',
    cancelling: 'Đang dừng quá trình Build...',
};

const STATUS_LABELS_VI = {
    queued: 'Chờ chạy',
    running: 'Đang chạy',
    cancelling: 'Đang dừng',
    cancelled: 'Đã dừng',
    done: 'Hoàn tất',
    failed: 'Thất bại',
};

const TERMINAL_STATUSES = new Set(['done', 'failed', 'cancelled']);
const ACTIVE_STATUSES = new Set(['queued', 'running', 'cancelling']);

// ---------------------------------------------------------------------------
// Module Runtime State
// ---------------------------------------------------------------------------

const cfg = {
    initialized: false,
    getAuthHeaders: null,
    apiFetch: null,
    getActiveProjectId: null,
    getAccount: null,
    onPreviewSnapshot: null,
    onBuildComplete: null,
    onToast: null,
    unsubAccount: null,
};

const pickerState = {
    roots: [],
    serverMode: '',
    engagementName: '',
    unconfigured: false,
    unconfiguredMessage: '',
    activeRootId: '',
    currentRelPath: '',
    parentRelPath: null,
    breadcrumbs: [],
    entries: [],
    truncated: false,
    searchQuery: '',
    loadingRoots: false,
    loadingBrowse: false,
    loadingPreview: false,
    submitting: false,
    errorMessage: '',
    selectedTarget: null, // { root_id, rel_path, name, suggested_source_id, git_branch }
    previewData: null,
    batchSelected: new Map(), // key `${root_id}::${rel_path}` -> item
    options: {
        source_id: '',
        branch: 'main',
        mode: 'full',
        auto_split_docs: true,
        auto_link_sources: true,
    },
};

const liveState = {
    jobId: null,
    projectId: '',
    sourceId: '',
    branch: 'main',
    status: 'idle', // idle | queued | running | cancelling | cancelled | done | failed
    phase: 'queued',
    phaseLabel: '',
    progressPct: 0,
    totalFiles: 0,
    processedFiles: 0,
    currentFile: '',
    nodesCount: 0,
    edgesCount: 0,
    docsSplitCount: 0,
    docsIngestedCount: 0,
    crossLinksCount: 0,
    errorCode: null,
    errorDetail: null,
    startedAtMs: null,
    durationMs: null,
    logs: [], // capped at MAX_CONSOLE_LINES
    logFilter: 'all', // all | warn | error
    autoScroll: true,
    cancelling: false,
    lastEventId: '',
    abortController: null,
    reconnectTimer: null,
    streamGeneration: 0,
};

const historyState = {
    projectId: '',
    jobs: [],
    loading: false,
    error: '',
};

// ---------------------------------------------------------------------------
// Pure Helpers & Escaping
// ---------------------------------------------------------------------------

function esc(val) {
    if (val === null || val === undefined) return '';
    return String(val).replace(/[&<>'"]/g, (ch) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        "'": '&#39;',
        '"': '&quot;',
    }[ch] || ch));
}

function normalizeCapabilities(raw) {
    if (Array.isArray(raw)) {
        return raw.map((item) => String(item || '').trim()).filter(Boolean);
    }
    if (typeof raw === 'string' && raw.trim()) {
        try {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) {
                return parsed.map((item) => String(item || '').trim()).filter(Boolean);
            }
        } catch (_) {
            return raw.split(',').map((item) => item.trim()).filter(Boolean);
        }
    }
    return [];
}

/**
 * RBAC check for Server Source Picker & Build Graph controls.
 * Non-builder roles (developer, ba, qc, dev_fe, dev_be, trainee, auditor)
 * return false and only see live build status & build history read-only.
 */
export function canBuildGraph(account) {
    if (!account || typeof account !== 'object') return false;
    const caps = normalizeCapabilities(account.capabilities ?? account.effective_capabilities);
    if (caps.includes('portal:only')) return false;
    if (caps.includes('graph:build') || caps.includes('*')) return true;
    const roleVal = String(account.role_preset || account.role || '').trim().toLowerCase();
    return ['admin', 'pm', 'tech_lead'].includes(roleVal);
}

function slugifySourceId(name) {
    const cleaned = String(name || '')
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9_-]+/g, '-')
        .replace(/-{2,}/g, '-')
        .replace(/^[-_]+|[-_]+$/g, '');
    if (!cleaned) return 'source';
    const safe = /^[a-z0-9]/.test(cleaned) ? cleaned : `src-${cleaned}`;
    return safe.slice(0, 64);
}

function formatNumber(n) {
    const num = Number(n);
    if (!Number.isFinite(num)) return '0';
    return num.toLocaleString('en-US');
}

function formatDurationMs(ms) {
    const totalMs = Number(ms);
    if (!Number.isFinite(totalMs) || totalMs < 0) return '—';
    if (totalMs < 1000) return `${Math.round(totalMs)}ms`;
    const totalSec = totalMs / 1000;
    if (totalSec < 60) return `${totalSec.toFixed(1)}s`;
    const mins = Math.floor(totalSec / 60);
    const secs = Math.round(totalSec % 60);
    return `${mins}m ${secs}s`;
}

function formatEtaSec(sec) {
    const s = Number(sec);
    if (!Number.isFinite(s) || s <= 0) return '< 1s';
    if (s < 60) return `~${Math.ceil(s)}s`;
    const mins = Math.floor(s / 60);
    const rem = Math.ceil(s % 60);
    return `~${mins}m ${rem}s`;
}

function formatTimeShort(ts) {
    if (!ts) return '—';
    const ms = Number(ts) > 1e12 ? Number(ts) : Number(ts) * 1000;
    if (!Number.isFinite(ms)) return '—';
    try {
        const d = new Date(ms);
        const pad = (v) => String(v).padStart(2, '0');
        return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    } catch (_) {
        return '—';
    }
}

function formatDateTimeShort(ts) {
    if (!ts) return '—';
    const ms = Number(ts) > 1e12 ? Number(ts) : Number(ts) * 1000;
    if (!Number.isFinite(ms)) return '—';
    try {
        const d = new Date(ms);
        const pad = (v) => String(v).padStart(2, '0');
        return `${pad(d.getDate())}/${pad(d.getMonth() + 1)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
    } catch (_) {
        return '—';
    }
}

function normalizeStepIndex(phase) {
    const key = String(phase || 'queued').trim().toLowerCase();
    return Object.prototype.hasOwnProperty.call(PHASE_TO_STEP_INDEX, key)
        ? PHASE_TO_STEP_INDEX[key]
        : 0;
}

function getPhaseDisplayLabel(phase, customLabel = '') {
    if (customLabel && String(customLabel).trim()) return String(customLabel).trim();
    const key = String(phase || 'queued').trim().toLowerCase();
    return PHASE_LABELS_VI[key] || key || 'Đang xử lý...';
}

function resolveAuthHeaders() {
    if (typeof cfg.getAuthHeaders === 'function') {
        const res = cfg.getAuthHeaders();
        if (res && typeof res === 'object') return { ...res };
    }
    if (typeof window !== 'undefined' && typeof window.PBWorkbench?.getAuthHeaders === 'function') {
        const res = window.PBWorkbench.getAuthHeaders();
        if (res && typeof res === 'object') return { ...res };
    }
    return {};
}

function resolveAccount() {
    if (typeof cfg.getAccount === 'function') {
        return cfg.getAccount();
    }
    if (typeof window !== 'undefined' && typeof window.PBWorkbench?.getAccount === 'function') {
        return window.PBWorkbench.getAccount();
    }
    return null;
}

function resolveActiveProjectId() {
    if (typeof cfg.getActiveProjectId === 'function') {
        const pid = cfg.getActiveProjectId();
        if (pid) return String(pid).trim();
    }
    if (typeof window !== 'undefined' && typeof window.PBGraphExplorer?.getActiveProjectId === 'function') {
        const pid = window.PBGraphExplorer.getActiveProjectId();
        if (pid) return String(pid).trim();
    }
    if (typeof document !== 'undefined') {
        const select = document.getElementById('cgProjectSelect');
        if (select && select.value) return String(select.value).trim();
    }
    if (typeof window !== 'undefined' && typeof window.PBWorkbench?.getContext === 'function') {
        const ctx = window.PBWorkbench.getContext();
        if (ctx?.projectId) return String(ctx.projectId).trim();
    }
    return '';
}

function notifyToast(message, type = 'info') {
    if (!message) return;
    if (typeof cfg.onToast === 'function') {
        cfg.onToast(String(message), type);
        return;
    }
    if (typeof window !== 'undefined' && typeof window.PBWorkbench?.showToast === 'function') {
        window.PBWorkbench.showToast(String(message), type);
    }
}

async function performApiFetch(url, options = {}) {
    const mergedHeaders = {
        ...resolveAuthHeaders(),
        ...(options.headers || {}),
    };
    const fetchOpts = {
        credentials: 'same-origin',
        ...options,
        headers: mergedHeaders,
    };
    if (typeof cfg.apiFetch === 'function') {
        return cfg.apiFetch(url, fetchOpts);
    }
    if (typeof window !== 'undefined' && typeof window.PBWorkbench?.apiFetch === 'function') {
        return window.PBWorkbench.apiFetch(url, fetchOpts);
    }
    return fetch(url, fetchOpts);
}

async function parseErrorResponse(res, fallbackMsg = 'Yêu cầu thất bại') {
    let payload = null;
    try {
        payload = await res.json();
    } catch (_) {
        payload = null;
    }
    const detail = payload?.detail;
    let code = payload?.error_code || payload?.code || '';
    let message = '';
    let activeJobId = payload?.active_job_id || '';

    if (typeof detail === 'string') {
        message = detail;
        if (!code && detail === 'workspace_root_unconfigured') code = detail;
    } else if (detail && typeof detail === 'object') {
        code = code || detail.code || detail.error_code || detail.error || '';
        message = detail.message || detail.detail || detail.error || '';
        activeJobId = activeJobId || detail.active_job_id || '';
    }
    if (!message) {
        message = payload?.message || payload?.error || `${fallbackMsg} (HTTP ${res.status})`;
    }
    return { status: res.status, code: String(code || ''), message: String(message), activeJobId: String(activeJobId || ''), payload };
}

function batchKey(rootId, relPath) {
    return `${rootId}::${relPath || ''}`;
}

// ---------------------------------------------------------------------------
// Toolbar & RBAC Synchronization
// ---------------------------------------------------------------------------

function syncRbacVisibility() {
    if (typeof document === 'undefined') return;
    const allowed = canBuildGraph(resolveAccount());

    const pickerButtons = document.querySelectorAll(
        `#${OPEN_PICKER_BTN_ID}, #btnOpenGraphSourcePicker, [data-gb-action="open-picker"]`
    );
    pickerButtons.forEach((btn) => {
        btn.hidden = !allowed;
        btn.disabled = !allowed;
    });

    const cancelBtn = document.getElementById('gbCancelBuildBtn');
    if (cancelBtn) {
        const isActive = ACTIVE_STATUSES.has(liveState.status);
        cancelBtn.hidden = !(allowed && isActive);
        cancelBtn.disabled = !allowed || !isActive || liveState.cancelling;
    }
}

function ensureToolbarButton() {
    if (typeof document === 'undefined') return;
    const existing = document.querySelector(
        `#${OPEN_PICKER_BTN_ID}, #btnOpenGraphSourcePicker, [data-gb-action="open-picker"]`
    );
    if (existing) {
        if (!existing.dataset.gbBound) {
            existing.dataset.gbBound = '1';
            existing.addEventListener('click', () => {
                openSourcePickerModal();
            });
        }
        syncRbacVisibility();
        return;
    }

    const toolbarGrid = document.querySelector('#codeGraphTab .codegraph-toolbar-grid');
    if (!toolbarGrid) return;

    const wrap = document.createElement('div');
    wrap.className = 'form-group gb-toolbar-actions';
    wrap.innerHTML = `
        <button type="button" id="${OPEN_PICKER_BTN_ID}" class="gb-btn gb-btn-primary gb-toolbar-btn" data-gb-action="open-picker">
            <i class="fa-solid fa-folder-tree" aria-hidden="true"></i>
            <span>Chọn thư mục Server &amp; Build Graph</span>
        </button>
    `;
    toolbarGrid.appendChild(wrap);
    const btn = wrap.querySelector(`#${OPEN_PICKER_BTN_ID}`);
    if (btn) {
        btn.dataset.gbBound = '1';
        btn.addEventListener('click', () => {
            openSourcePickerModal();
        });
    }
    syncRbacVisibility();
}

// ---------------------------------------------------------------------------
// Source Picker Modal (<dialog id="gbSourcePickerModal" class="gb-modal">)
// ---------------------------------------------------------------------------

function attachClosedByFallback(dialog) {
    if (typeof HTMLDialogElement === 'undefined') return;
    if ('closedBy' in HTMLDialogElement.prototype) return;
    if (dialog.dataset.gbClosedByFallback) return;
    dialog.dataset.gbClosedByFallback = '1';

    const isOutside = (e) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    dialog.addEventListener('pointerdown', (e) => {
        pressedOutside = isOutside(e);
    });
    dialog.addEventListener('pointerup', (e) => {
        if (pressedOutside && isOutside(e) && dialog.open) {
            dialog.close('backdrop');
        }
        pressedOutside = false;
    });
}

function ensureSourcePickerModal() {
    if (typeof document === 'undefined') return null;
    let dialog = document.getElementById(MODAL_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = MODAL_ID;
        dialog.className = 'gb-modal';
        dialog.setAttribute('aria-labelledby', 'gbSourcePickerTitle');
        dialog.setAttribute('closedby', 'any');
        document.body.appendChild(dialog);
    }

    if (!dialog.dataset.gbBound) {
        dialog.dataset.gbBound = '1';
        attachClosedByFallback(dialog);

        dialog.addEventListener('close', () => {
            dialog.returnValue = '';
        });

        dialog.addEventListener('click', handleModalClick);
        dialog.addEventListener('dblclick', handleModalDblClick);
        dialog.addEventListener('change', handleModalChange);
        dialog.addEventListener('input', handleModalInput);
    }
    return dialog;
}

function renderUnconfiguredNotice() {
    return `
        <div class="gb-empty-state" role="status">
            <i class="fa-solid fa-server fa-2x" aria-hidden="true"></i>
            <strong>Chưa cấu hình thư mục Workspace trên Server</strong>
            <p style="margin:0; max-width:520px; line-height:1.5;">
                Quản trị viên (Admin) cần thiết lập biến môi trường
                <code>PB_PROJECT_WORKSPACE_ROOT</code> trong tệp <code>.env</code> của máy chủ
                và khởi động lại dịch vụ ProjectBrain để bật tính năng duyệt thư mục &amp; Build Graph trực tiếp.
            </p>
            ${pickerState.unconfiguredMessage ? `<div class="gb-preview-path">${esc(pickerState.unconfiguredMessage)}</div>` : ''}
        </div>
    `;
}

function renderBreadcrumbsHtml() {
    const crumbs = pickerState.breadcrumbs.length > 0
        ? pickerState.breadcrumbs
        : [{ label: pickerState.activeRootId || 'Root', rel_path: '' }];

    return crumbs.map((crumb, idx) => {
        const isLast = idx === crumbs.length - 1;
        const sep = idx > 0 ? '<span class="gb-crumb-sep" aria-hidden="true">/</span>' : '';
        if (isLast) {
            return `${sep}<span class="gb-crumb is-current" aria-current="location">${esc(crumb.label)}</span>`;
        }
        return `${sep}<button type="button" class="gb-crumb" data-gb-crumb="${esc(crumb.rel_path || '')}">${esc(crumb.label)}</button>`;
    }).join('');
}

function renderDirEntriesHtml() {
    if (pickerState.loadingRoots || pickerState.loadingBrowse) {
        return `
            <div class="gb-empty-state">
                <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                <span>Đang đọc danh sách thư mục trên server...</span>
            </div>
        `;
    }

    const q = pickerState.searchQuery.trim().toLowerCase();
    const filtered = q
        ? pickerState.entries.filter((entry) => {
            const nameMatch = String(entry.name || '').toLowerCase().includes(q);
            const branchMatch = String(entry.git_branch || '').toLowerCase().includes(q);
            const langs = (entry.languages || entry.detected_languages || []).join(' ').toLowerCase();
            return nameMatch || branchMatch || langs.includes(q);
        })
        : pickerState.entries;

    if (filtered.length === 0) {
        return `
            <div class="gb-empty-state">
                <i class="fa-regular fa-folder-open" aria-hidden="true"></i>
                <span>${q ? 'Không tìm thấy thư mục khớp từ khóa lọc.' : 'Không có thư mục con nào trong đường dẫn này.'}</span>
                <button type="button" class="gb-btn gb-btn-secondary gb-btn-sm" data-gb-action="preview-current">
                    <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i>
                    Xem trước thư mục hiện tại
                </button>
            </div>
        `;
    }

    return filtered.map((entry) => {
        const relPath = String(entry.rel_path || '');
        const key = batchKey(pickerState.activeRootId, relPath);
        const isSymlink = Boolean(entry.is_symlink || entry.selectable === false);
        const isSelected = Boolean(
            pickerState.selectedTarget
            && pickerState.selectedTarget.root_id === pickerState.activeRootId
            && pickerState.selectedTarget.rel_path === relPath
        );
        const isBatchChecked = pickerState.batchSelected.has(key);
        const langs = Array.isArray(entry.languages)
            ? entry.languages
            : (Array.isArray(entry.detected_languages) ? entry.detected_languages : []);
        const alreadyBuilt = Boolean(entry.already_built || entry.existing_build?.is_built);
        const activeJobId = entry.existing_build?.active_job_id || '';
        const gitBranch = entry.git_branch ? String(entry.git_branch) : '';
        const isDetached = gitBranch.toLowerCase().includes('detached') || /^[0-9a-f]{7,40}$/i.test(gitBranch);

        const itemClasses = [
            'gb-dir-item',
            isSelected ? 'is-selected' : '',
            isSymlink ? 'is-symlink is-disabled' : '',
        ].filter(Boolean).join(' ');

        const badges = [];
        if (entry.is_git_repo) {
            badges.push(
                `<span class="gb-git-badge${isDetached ? ' is-detached' : ''}" title="Git branch">`
                + `<i class="fa-solid fa-code-branch" aria-hidden="true"></i> ${esc(gitBranch || 'git')}</span>`
            );
        }
        langs.slice(0, 4).forEach((lang) => {
            badges.push(`<span class="gb-lang-tag">${esc(lang)}</span>`);
        });
        if (alreadyBuilt) {
            badges.push('<span class="gb-built-badge"><i class="fa-solid fa-check" aria-hidden="true"></i> Đã build</span>');
        }
        if (activeJobId) {
            badges.push('<span class="gb-active-job-badge"><i class="fa-solid fa-bolt" aria-hidden="true"></i> Đang build</span>');
        }
        if (isSymlink || entry.warning) {
            badges.push(`<span class="gb-warn-badge">${esc(entry.warning || 'Symlink bị bỏ qua')}</span>`);
        }

        return `
            <div class="${itemClasses}" data-gb-dir-rel="${esc(relPath)}" data-gb-disabled="${isSymlink ? '1' : '0'}">
                <input type="checkbox"
                       class="gb-dir-checkbox"
                       data-gb-batch-rel="${esc(relPath)}"
                       aria-label="Chọn ${esc(entry.name)} vào hàng đợi batch"
                       ${isBatchChecked ? 'checked' : ''}
                       ${isSymlink ? 'disabled' : ''}>
                <span class="gb-dir-icon" aria-hidden="true">
                    <i class="fa-solid ${isSymlink ? 'fa-link-slash' : (entry.is_git_repo ? 'fa-folder-tree' : 'fa-folder')}"></i>
                </span>
                <div class="gb-dir-main">
                    <div class="gb-dir-name-row">
                        <span class="gb-dir-name" title="${esc(relPath)}">${esc(entry.name)}</span>
                        ${!isSymlink ? `<button type="button" class="gb-dir-enter-btn" data-gb-enter-rel="${esc(relPath)}" title="Mở thư mục con">Mở →</button>` : ''}
                    </div>
                    ${badges.length > 0 ? `<div class="gb-dir-badges">${badges.join('')}</div>` : ''}
                </div>
            </div>
        `;
    }).join('');
}

function renderPreviewAndOptionsHtml() {
    const batchCount = pickerState.batchSelected.size;
    if (batchCount > 1) {
        const itemsHtml = Array.from(pickerState.batchSelected.values())
            .map((item) => `<li>${esc(item.suggested_source_id || item.name)} — ${esc(item.rel_path || '/')} (${esc(item.git_branch || 'main')})</li>`)
            .join('');
        return `
            <div class="gb-preview-card">
                <div class="gb-preview-card-header">
                    <h4 class="gb-preview-card-title">Chế độ Batch Queue (${batchCount}/${MAX_BATCH_REPOS} repo)</h4>
                    <button type="button" class="gb-btn gb-btn-ghost gb-btn-sm" data-gb-action="clear-batch">Xóa chọn</button>
                </div>
                <div class="gb-preview-path">Các thư mục đã chọn sẽ chạy tuần tự qua hàng đợi server.</div>
                <ul class="gb-sample-list">${itemsHtml}</ul>
            </div>
            <div class="gb-options-form">
                <div class="gb-field">
                    <label for="gbOptionMode">Chế độ Build cho Batch</label>
                    <select id="gbOptionMode" data-gb-option="mode">
                        <option value="full" ${pickerState.options.mode === 'full' ? 'selected' : ''}>Full (Build lại toàn bộ)</option>
                        <option value="incremental" ${pickerState.options.mode === 'incremental' ? 'selected' : ''}>Incremental (Cập nhật phần thay đổi)</option>
                    </select>
                </div>
                <div class="gb-checkbox-group">
                    <label class="gb-checkbox-row">
                        <input type="checkbox" id="gbOptAutoSplitDocs" data-gb-option="auto_split_docs" ${pickerState.options.auto_split_docs ? 'checked' : ''}>
                        <span>Tự động tách tài liệu sang Document Hub (<code>auto_split_docs</code>)</span>
                    </label>
                    <label class="gb-checkbox-row">
                        <input type="checkbox" id="gbOptAutoLinkSources" data-gb-option="auto_link_sources" ${pickerState.options.auto_link_sources ? 'checked' : ''}>
                        <span>Tự động liên kết Cross-Source sau khi build (<code>auto_link_sources</code>)</span>
                    </label>
                </div>
            </div>
        `;
    }

    if (pickerState.loadingPreview) {
        return `
            <div class="gb-preview-card">
                <div class="gb-empty-state">
                    <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                    <span>Đang chạy Dry-Run kiểm tra file Code &amp; Tài liệu...</span>
                </div>
            </div>
        `;
    }

    const preview = pickerState.previewData;
    if (!preview) {
        return `
            <div class="gb-preview-card">
                <div class="gb-empty-state">
                    <i class="fa-solid fa-diagram-project" aria-hidden="true"></i>
                    <span>Chọn một thư mục ở cột bên trái để chạy kiểm tra nhanh (Dry-Run) và cấu hình Build Graph.</span>
                    ${pickerState.activeRootId ? `
                        <button type="button" class="gb-btn gb-btn-secondary gb-btn-sm" data-gb-action="preview-current">
                            <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i>
                            Kiểm tra thư mục hiện tại
                        </button>
                    ` : ''}
                </div>
            </div>
        `;
    }

    const codeCount = Number(preview.code_files_count ?? 0);
    const docCount = Number(preview.doc_files_count ?? 0);
    const ignoredDirs = Number(preview.ignored_dirs_skipped ?? preview.skipped_ignored_dirs ?? 0);
    const skippedSymlinks = Number(preview.skipped_symlinks ?? 0);
    const skippedSensitive = Number(preview.skipped_sensitive ?? 0);
    const skippedOversized = Number(preview.skipped_oversized ?? 0);
    const totalSkipped = ignoredDirs + skippedSymlinks + skippedSensitive + skippedOversized;

    const langObj = preview.languages || preview.code_by_language || {};
    const langChips = Object.entries(langObj)
        .slice(0, 8)
        .map(([lang, count]) => `<span class="gb-lang-tag">${esc(lang)}: ${formatNumber(count)}</span>`)
        .join('');

    const codeSamples = Array.isArray(preview.sample_code_files)
        ? preview.sample_code_files
        : (Array.isArray(preview.code_samples) ? preview.code_samples : []);
    const docSamples = Array.isArray(preview.sample_doc_files)
        ? preview.sample_doc_files
        : (Array.isArray(preview.doc_samples) ? preview.doc_samples : []);
    const mergedSamples = [
        ...codeSamples.slice(0, 6).map((p) => `[CODE] ${p}`),
        ...docSamples.slice(0, 4).map((p) => `[DOC] ${p}`),
    ];

    const estSec = Number(preview.estimated_duration_sec ?? 0);

    return `
        <div class="gb-preview-card">
            <div class="gb-preview-card-header">
                <h4 class="gb-preview-card-title">Kết quả Dry-Run Preview</h4>
                <button type="button" class="gb-btn gb-btn-ghost gb-btn-sm" data-gb-action="rerun-preview" title="Quét lại Dry-Run">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> Quét lại
                </button>
            </div>
            <div class="gb-preview-path" title="${esc(preview.rel_path || '/')}">
                ${esc(preview.root_id || pickerState.activeRootId)} / ${esc(preview.rel_path || '.')}
            </div>

            <div class="gb-preview-stats">
                <div class="gb-stat-box is-code">
                    <span class="gb-stat-label">Code (AST)</span>
                    <span class="gb-stat-value">${formatNumber(codeCount)}</span>
                    <span class="gb-stat-sub">tệp mã nguồn</span>
                </div>
                <div class="gb-stat-box is-docs">
                    <span class="gb-stat-label">Tài liệu (Hub)</span>
                    <span class="gb-stat-value">${formatNumber(docCount)}</span>
                    <span class="gb-stat-sub">tự tách sang Hub</span>
                </div>
                <div class="gb-stat-box is-ignored">
                    <span class="gb-stat-label">Bỏ qua / An toàn</span>
                    <span class="gb-stat-value">${formatNumber(totalSkipped)}</span>
                    <span class="gb-stat-sub">${skippedSymlinks} sym · ${skippedSensitive} ẩn · ${skippedOversized} lớn</span>
                </div>
            </div>

            ${langChips ? `<div class="gb-lang-breakdown">${langChips}</div>` : ''}

            ${mergedSamples.length > 0 ? `
                <ul class="gb-sample-list" aria-label="Tệp mẫu phát hiện được">
                    ${mergedSamples.map((line) => `<li title="${esc(line)}">${esc(line)}</li>`).join('')}
                </ul>
            ` : ''}

            <div class="gb-estimate-row">
                <span>Ước tính thời gian: <strong>${estSec > 0 ? formatEtaSec(estSec) : '—'}</strong></span>
                <span>Thư mục bỏ qua: <strong>${formatNumber(ignoredDirs)}</strong></span>
            </div>

            ${preview.truncated ? `
                <div class="gb-truncated-note">
                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                    Đạt giới hạn quét nhanh (truncated). Một số tệp sâu hơn sẽ được quét đầy đủ khi Build.
                </div>
            ` : ''}
        </div>

        <div class="gb-options-form">
            <div class="gb-field-row">
                <div class="gb-field">
                    <label for="gbOptionSourceId">Source ID</label>
                    <input type="text"
                           id="gbOptionSourceId"
                           data-gb-option="source_id"
                           value="${esc(pickerState.options.source_id)}"
                           placeholder="vd: core-emr"
                           maxlength="64"
                           autocomplete="off">
                </div>
                <div class="gb-field">
                    <label for="gbOptionBranch">Branch</label>
                    <input type="text"
                           id="gbOptionBranch"
                           data-gb-option="branch"
                           value="${esc(pickerState.options.branch)}"
                           placeholder="main"
                           maxlength="128"
                           autocomplete="off">
                </div>
            </div>

            <div class="gb-field">
                <label for="gbOptionMode">Chế độ Build</label>
                <select id="gbOptionMode" data-gb-option="mode">
                    <option value="full" ${pickerState.options.mode === 'full' ? 'selected' : ''}>Full (Build lại toàn bộ)</option>
                    <option value="incremental" ${pickerState.options.mode === 'incremental' ? 'selected' : ''}>Incremental (Cập nhật phần thay đổi)</option>
                </select>
            </div>

            <div class="gb-checkbox-group">
                <label class="gb-checkbox-row">
                    <input type="checkbox" id="gbOptAutoSplitDocs" data-gb-option="auto_split_docs" ${pickerState.options.auto_split_docs ? 'checked' : ''}>
                    <span>Tự động tách tài liệu sang Document Hub (<code>auto_split_docs</code>)</span>
                </label>
                <label class="gb-checkbox-row">
                    <input type="checkbox" id="gbOptAutoLinkSources" data-gb-option="auto_link_sources" ${pickerState.options.auto_link_sources ? 'checked' : ''}>
                    <span>Tự động liên kết Cross-Source sau khi build (<code>auto_link_sources</code>)</span>
                </label>
            </div>
        </div>
    `;
}

function renderSourcePickerModal() {
    const dialog = ensureSourcePickerModal();
    if (!dialog) return;

    const projectId = resolveActiveProjectId();
    const batchCount = pickerState.batchSelected.size;
    const canSubmit = !pickerState.unconfigured
        && !pickerState.submitting
        && !pickerState.loadingRoots
        && (batchCount > 1 || Boolean(pickerState.selectedTarget && pickerState.previewData));

    const ctaLabel = pickerState.submitting
        ? 'Đang khởi tạo Build...'
        : (batchCount > 1 ? `Bắt đầu Build Batch (${batchCount} repo)` : 'Bắt đầu Build Graph');

    const rootSelectorHtml = pickerState.roots.length > 1
        ? `
            <div class="gb-root-selector-wrap">
                <label for="gbRootSelect">Workspace Root</label>
                <select id="gbRootSelect" class="gb-root-select" data-gb-action="switch-root">
                    ${pickerState.roots.map((r) => `
                        <option value="${esc(r.root_id)}" ${r.root_id === pickerState.activeRootId ? 'selected' : ''}>
                            ${esc(r.label || r.root_id)}${r.is_primary ? ' (Chính)' : ''}
                        </option>
                    `).join('')}
                </select>
            </div>
        `
        : (pickerState.roots.length === 1
            ? `<div class="gb-root-selector-wrap"><label>Root:</label><span class="gb-lang-tag">${esc(pickerState.roots[0].label || pickerState.roots[0].root_id)}</span></div>`
            : '');

    const controlsHtml = pickerState.unconfigured ? '' : `
        <div class="gb-picker-controls">
            <div class="gb-picker-top-row">
                ${rootSelectorHtml}
                <button type="button"
                        class="gb-btn gb-btn-secondary gb-btn-sm"
                        data-gb-action="go-up"
                        ${pickerState.parentRelPath === null || pickerState.loadingBrowse ? 'disabled' : ''}>
                    <i class="fa-solid fa-arrow-up" aria-hidden="true"></i> Lên 1 cấp
                </button>
                <input type="search"
                       id="gbDirSearchInput"
                       class="gb-search-input"
                       data-gb-action="filter-dirs"
                       value="${esc(pickerState.searchQuery)}"
                       placeholder="Lọc nhanh tên thư mục, branch, ngôn ngữ..."
                       aria-label="Lọc thư mục">
            </div>
            <nav class="gb-breadcrumb" aria-label="Đường dẫn hiện tại">
                ${renderBreadcrumbsHtml()}
            </nav>
        </div>
    `;

    const bodyHtml = pickerState.unconfigured
        ? `<div class="gb-modal-body" style="grid-template-columns:1fr;">${renderUnconfiguredNotice()}</div>`
        : `
            <div class="gb-modal-body">
                <div class="gb-picker-pane">
                    <div class="gb-pane-header">
                        <span>Thư mục trên Server (${pickerState.entries.length}${pickerState.truncated ? '+' : ''})</span>
                        <button type="button" class="gb-btn gb-btn-ghost gb-btn-sm" data-gb-action="preview-current">
                            <i class="fa-solid fa-eye" aria-hidden="true"></i> Chọn thư mục hiện tại
                        </button>
                    </div>
                    <div class="gb-error-banner" ${pickerState.errorMessage ? '' : 'hidden'} role="alert">
                        <i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i>
                        <span>${esc(pickerState.errorMessage)}</span>
                    </div>
                    <div class="gb-batch-bar" ${batchCount > 0 ? '' : 'hidden'}>
                        <span><strong>Đã chọn ${batchCount}/${MAX_BATCH_REPOS}</strong> thư mục cho hàng đợi Batch</span>
                        <button type="button" class="gb-btn gb-btn-ghost gb-btn-sm" data-gb-action="clear-batch">Bỏ chọn</button>
                    </div>
                    <div class="gb-dir-list" role="list">
                        ${renderDirEntriesHtml()}
                    </div>
                </div>
                <div class="gb-config-pane">
                    <div class="gb-pane-header">
                        <span>Dry-Run Preview &amp; Cấu hình Build</span>
                    </div>
                    ${renderPreviewAndOptionsHtml()}
                </div>
            </div>
        `;

    dialog.innerHTML = `
        <div class="gb-modal-header">
            <div class="gb-modal-title-group">
                <h1 id="gbSourcePickerTitle" class="gb-modal-title">
                    <i class="fa-solid fa-folder-tree" aria-hidden="true"></i>
                    <span>Chọn thư mục Server &amp; Build CodeGraph</span>
                </h1>
                <p class="gb-modal-subtitle">
                    Dự án đích: <strong>${esc(projectId || 'Chưa chọn dự án')}</strong>
                    ${pickerState.engagementName ? ` · ${esc(pickerState.engagementName)}` : ''}
                </p>
            </div>
            <button type="button" class="gb-modal-close" data-gb-action="close-modal" aria-label="Đóng hộp thoại" title="Đóng">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
            </button>
        </div>
        ${controlsHtml}
        ${bodyHtml}
        <div class="gb-modal-footer">
            <div class="gb-modal-footer-meta">
                ${batchCount > 1
                    ? `Sẵn sàng xếp hàng ${batchCount} kho mã nguồn.`
                    : (pickerState.selectedTarget
                        ? `Đích: <code>${esc(pickerState.selectedTarget.rel_path || '.')}</code>`
                        : 'Nhấp vào thư mục để xem trước, hoặc nhấn "Mở →" để duyệt sâu hơn.')}
            </div>
            <div class="gb-modal-footer-actions">
                <button type="button" class="gb-btn gb-btn-secondary" data-gb-action="close-modal">Đóng</button>
                <button type="button"
                        id="gbStartBuildBtn"
                        class="gb-btn gb-btn-primary"
                        data-gb-action="start-build"
                        ${canSubmit ? '' : 'disabled'}>
                    <i class="fa-solid ${pickerState.submitting ? 'fa-spinner fa-spin' : 'fa-play'}" aria-hidden="true"></i>
                    <span>${esc(ctaLabel)}</span>
                </button>
            </div>
        </div>
    `;
}

async function loadWorkspaceRoots() {
    pickerState.loadingRoots = true;
    pickerState.unconfigured = false;
    pickerState.unconfiguredMessage = '';
    pickerState.errorMessage = '';
    renderSourcePickerModal();

    const projectId = resolveActiveProjectId();
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    try {
        const res = await performApiFetch(`/graphify/workspace-roots${qs}`, { method: 'GET' });
        if (res.status === 503) {
            const err = await parseErrorResponse(res, 'Workspace chưa được cấu hình');
            pickerState.roots = [];
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = err.message;
            pickerState.loadingRoots = false;
            renderSourcePickerModal();
            return;
        }
        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Không thể tải danh sách Workspace Root');
            if (err.code === 'workspace_root_unconfigured') {
                pickerState.roots = [];
                pickerState.unconfigured = true;
                pickerState.unconfiguredMessage = err.message;
            } else {
                pickerState.errorMessage = err.message;
            }
            pickerState.loadingRoots = false;
            renderSourcePickerModal();
            return;
        }

        const data = await res.json();
        const roots = Array.isArray(data?.roots) ? data.roots : [];
        pickerState.serverMode = String(data?.server_mode || '');
        pickerState.engagementName = String(data?.engagement_name || '');
        pickerState.roots = roots;
        pickerState.loadingRoots = false;

        if (roots.length === 0) {
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = 'Không có thư mục Workspace hợp lệ nào được cấu hình.';
            renderSourcePickerModal();
            return;
        }

        const primary = roots.find((r) => r.is_primary) || roots[0];
        pickerState.activeRootId = primary.root_id;
        await browseWorkspaceDir(primary.root_id, '');
    } catch (err) {
        pickerState.loadingRoots = false;
        pickerState.errorMessage = `Lỗi kết nối khi tải Workspace Roots: ${err?.message || err}`;
        renderSourcePickerModal();
    }
}

async function browseWorkspaceDir(rootId, relPath = '') {
    pickerState.loadingBrowse = true;
    pickerState.errorMessage = '';
    pickerState.activeRootId = rootId;
    pickerState.searchQuery = '';
    renderSourcePickerModal();

    const projectId = resolveActiveProjectId();
    const params = new URLSearchParams();
    params.set('root_id', rootId);
    params.set('rel_path', relPath || '');
    if (projectId) params.set('project_id', projectId);

    try {
        const res = await performApiFetch(`/graphify/workspace-browse?${params.toString()}`, {
            method: 'GET',
        });
        if (res.status === 503) {
            const err = await parseErrorResponse(res, 'Workspace chưa được cấu hình');
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = err.message;
            pickerState.loadingBrowse = false;
            renderSourcePickerModal();
            return;
        }
        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Không thể duyệt thư mục');
            pickerState.errorMessage = err.message;
            pickerState.loadingBrowse = false;
            renderSourcePickerModal();
            return;
        }

        const data = await res.json();
        pickerState.currentRelPath = String(data?.rel_path ?? data?.current_path ?? relPath ?? '');
        pickerState.parentRelPath = data?.parent_rel_path !== undefined
            ? data.parent_rel_path
            : (data?.parent_path !== undefined ? data.parent_path : null);
        pickerState.breadcrumbs = Array.isArray(data?.breadcrumbs)
            ? data.breadcrumbs
            : buildFallbackBreadcrumbs(data?.root_label || rootId, pickerState.currentRelPath);
        pickerState.entries = Array.isArray(data?.entries) ? data.entries : [];
        pickerState.truncated = Boolean(data?.truncated);
        pickerState.loadingBrowse = false;
        renderSourcePickerModal();
    } catch (err) {
        pickerState.loadingBrowse = false;
        pickerState.errorMessage = `Lỗi kết nối khi duyệt thư mục: ${err?.message || err}`;
        renderSourcePickerModal();
    }
}

function buildFallbackBreadcrumbs(rootLabel, relPath) {
    const crumbs = [{ label: rootLabel || 'Root', rel_path: '' }];
    if (!relPath) return crumbs;
    const acc = [];
    String(relPath).split('/').filter(Boolean).forEach((seg) => {
        acc.push(seg);
        crumbs.push({ label: seg, rel_path: acc.join('/') });
    });
    return crumbs;
}

async function runDirectoryPreview(rootId, relPath, entryMeta = null) {
    pickerState.loadingPreview = true;
    pickerState.errorMessage = '';
    pickerState.selectedTarget = {
        root_id: rootId,
        rel_path: relPath || '',
        name: entryMeta?.name || (relPath ? relPath.split('/').pop() : rootId),
        suggested_source_id: entryMeta?.suggested_source_id || '',
        git_branch: entryMeta?.git_branch || '',
    };
    renderSourcePickerModal();

    const projectId = resolveActiveProjectId();
    try {
        const res = await performApiFetch('/graphify/workspace-preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: projectId || undefined,
                root_id: rootId,
                rel_path: relPath || '',
                include_docs: true,
                auto_split_docs: Boolean(pickerState.options.auto_split_docs),
            }),
        });
        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Dry-Run Preview thất bại');
            pickerState.loadingPreview = false;
            pickerState.previewData = null;
            pickerState.errorMessage = err.message;
            renderSourcePickerModal();
            return;
        }

        const data = await res.json();
        pickerState.previewData = data;
        pickerState.loadingPreview = false;
        pickerState.options.source_id = String(
            data?.suggested_source_id
            || entryMeta?.suggested_source_id
            || slugifySourceId(pickerState.selectedTarget.name)
        );
        pickerState.options.branch = String(
            data?.git_branch
            || entryMeta?.git_branch
            || 'main'
        ).trim() || 'main';
        renderSourcePickerModal();
    } catch (err) {
        pickerState.loadingPreview = false;
        pickerState.previewData = null;
        pickerState.errorMessage = `Lỗi khi chạy Dry-Run Preview: ${err?.message || err}`;
        renderSourcePickerModal();
    }
}

async function submitBuildJob() {
    if (!canBuildGraph(resolveAccount())) {
        notifyToast('Vai trò hiện tại không có quyền khởi tạo Build Graph.', 'warning');
        return;
    }

    const projectId = resolveActiveProjectId();
    if (!projectId) {
        pickerState.errorMessage = 'Vui lòng chọn Active Project trên thanh công cụ trước khi Build Graph.';
        renderSourcePickerModal();
        return;
    }

    const batchCount = pickerState.batchSelected.size;
    let payload = null;

    if (batchCount > 1) {
        if (batchCount > MAX_BATCH_REPOS) {
            pickerState.errorMessage = `Chỉ hỗ trợ tối đa ${MAX_BATCH_REPOS} thư mục mỗi lần Batch Build.`;
            renderSourcePickerModal();
            return;
        }
        const items = Array.from(pickerState.batchSelected.values()).map((item) => ({
            source_id: slugifySourceId(item.suggested_source_id || item.name),
            root_id: item.root_id,
            rel_path: item.rel_path || '',
            branch: String(item.git_branch || 'main').trim() || 'main',
            mode: pickerState.options.mode || 'full',
            auto_split_docs: Boolean(pickerState.options.auto_split_docs),
            auto_link_sources: Boolean(pickerState.options.auto_link_sources),
        }));
        payload = { project_id: projectId, items };
    } else {
        const target = pickerState.selectedTarget;
        if (!target) {
            pickerState.errorMessage = 'Vui lòng chọn một thư mục trước khi bắt đầu Build.';
            renderSourcePickerModal();
            return;
        }
        const rawSourceId = String(pickerState.options.source_id || '').trim().toLowerCase();
        if (!SOURCE_ID_RE.test(rawSourceId)) {
            pickerState.errorMessage = 'Source ID không hợp lệ (chỉ gồm chữ thường a-z, số 0-9, gạch ngang -, gạch dưới _, bắt đầu bằng chữ/số).';
            renderSourcePickerModal();
            return;
        }
        const branch = String(pickerState.options.branch || 'main').trim() || 'main';
        payload = {
            project_id: projectId,
            source_id: rawSourceId,
            root_id: target.root_id,
            rel_path: target.rel_path || '',
            branch,
            mode: pickerState.options.mode || 'full',
            auto_split_docs: Boolean(pickerState.options.auto_split_docs),
            auto_link_sources: Boolean(pickerState.options.auto_link_sources),
        };
    }

    pickerState.submitting = true;
    pickerState.errorMessage = '';
    renderSourcePickerModal();

    try {
        const res = await performApiFetch('/graphify/build-jobs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });

        if (res.status === 409) {
            const err = await parseErrorResponse(res, 'Đã có job Build đang chạy cho kho mã nguồn này');
            pickerState.submitting = false;
            pickerState.errorMessage = err.message;
            renderSourcePickerModal();
            if (err.activeJobId) {
                notifyToast(`Nguồn này đang được build (${err.activeJobId}). Đang gắn vào tiến trình trực tiếp...`, 'info');
                closeSourcePickerModal();
                attachJobStream(err.activeJobId);
            }
            return;
        }

        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Không thể khởi tạo Build Job');
            pickerState.submitting = false;
            pickerState.errorMessage = err.message;
            renderSourcePickerModal();
            return;
        }

        const data = await res.json();
        pickerState.submitting = false;
        pickerState.batchSelected.clear();
        closeSourcePickerModal();

        if (Array.isArray(data?.accepted)) {
            const accepted = data.accepted;
            const rejected = Array.isArray(data.rejected) ? data.rejected : [];
            if (accepted.length > 0) {
                const first = accepted[0];
                notifyToast(
                    `Đã xếp hàng ${accepted.length} Build Job${rejected.length ? ` (${rejected.length} bỏ qua)` : ''}.`,
                    'success'
                );
                seedLiveStateFromJob({
                    job_id: first.job_id,
                    project_id: projectId,
                    source_id: first.source_id,
                    branch: first.branch || 'main',
                    status: first.status || 'queued',
                });
                attachJobStream(first.job_id);
            } else {
                notifyToast(
                    `Không có job nào được xếp hàng (${rejected.length} bị từ chối).`,
                    'warning'
                );
            }
            refreshBuildHistory(projectId);
            return;
        }

        const jobId = data?.job_id;
        if (jobId) {
            seedLiveStateFromJob({
                job_id: jobId,
                project_id: data.project_id || projectId,
                source_id: data.source_id || payload.source_id || '',
                branch: data.branch || payload.branch || 'main',
                status: data.status || 'queued',
            });
            notifyToast(`Đã khởi tạo Build Job cho ${data.source_id || payload.source_id || jobId}.`, 'info');
            attachJobStream(jobId);
            refreshBuildHistory(projectId);
        }
    } catch (err) {
        pickerState.submitting = false;
        pickerState.errorMessage = `Lỗi kết nối khi khởi tạo Build Job: ${err?.message || err}`;
        renderSourcePickerModal();
    }
}

function closeSourcePickerModal() {
    if (typeof document === 'undefined') return;
    const dialog = document.getElementById(MODAL_ID);
    if (dialog && dialog.open) {
        dialog.close('dismiss');
    }
}

function handleModalClick(e) {
    const actionEl = e.target.closest('[data-gb-action]');
    if (actionEl) {
        const action = actionEl.dataset.gbAction;
        if (action === 'close-modal') {
            closeSourcePickerModal();
            return;
        }
        if (action === 'go-up') {
            if (pickerState.parentRelPath !== null && pickerState.activeRootId) {
                browseWorkspaceDir(pickerState.activeRootId, pickerState.parentRelPath);
            }
            return;
        }
        if (action === 'preview-current') {
            if (pickerState.activeRootId) {
                runDirectoryPreview(pickerState.activeRootId, pickerState.currentRelPath, null);
            }
            return;
        }
        if (action === 'rerun-preview') {
            if (pickerState.selectedTarget) {
                runDirectoryPreview(
                    pickerState.selectedTarget.root_id,
                    pickerState.selectedTarget.rel_path,
                    pickerState.selectedTarget
                );
            }
            return;
        }
        if (action === 'clear-batch') {
            pickerState.batchSelected.clear();
            renderSourcePickerModal();
            return;
        }
        if (action === 'start-build') {
            submitBuildJob();
            return;
        }
    }

    const crumbBtn = e.target.closest('[data-gb-crumb]');
    if (crumbBtn) {
        const targetRel = crumbBtn.dataset.gbCrumb || '';
        browseWorkspaceDir(pickerState.activeRootId, targetRel);
        return;
    }

    const enterBtn = e.target.closest('[data-gb-enter-rel]');
    if (enterBtn) {
        e.stopPropagation();
        const targetRel = enterBtn.dataset.gbEnterRel || '';
        browseWorkspaceDir(pickerState.activeRootId, targetRel);
        return;
    }

    if (e.target.closest('.gb-dir-checkbox')) {
        return;
    }

    const dirRow = e.target.closest('.gb-dir-item');
    if (dirRow && dirRow.dataset.gbDisabled !== '1') {
        const relPath = dirRow.dataset.gbDirRel || '';
        const entry = pickerState.entries.find((item) => String(item.rel_path || '') === relPath);
        if (entry) {
            runDirectoryPreview(pickerState.activeRootId, relPath, entry);
        }
    }
}

function handleModalDblClick(e) {
    if (e.target.closest('.gb-dir-checkbox') || e.target.closest('button')) return;
    const dirRow = e.target.closest('.gb-dir-item');
    if (dirRow && dirRow.dataset.gbDisabled !== '1') {
        const relPath = dirRow.dataset.gbDirRel || '';
        browseWorkspaceDir(pickerState.activeRootId, relPath);
    }
}

function handleModalChange(e) {
    const target = e.target;
    if (!target) return;

    if (target.dataset.gbAction === 'switch-root') {
        const nextRoot = target.value;
        if (nextRoot) {
            pickerState.selectedTarget = null;
            pickerState.previewData = null;
            browseWorkspaceDir(nextRoot, '');
        }
        return;
    }

    if (target.dataset.gbBatchRel !== undefined) {
        const relPath = target.dataset.gbBatchRel || '';
        const entry = pickerState.entries.find((item) => String(item.rel_path || '') === relPath);
        const key = batchKey(pickerState.activeRootId, relPath);
        if (target.checked) {
            if (pickerState.batchSelected.size >= MAX_BATCH_REPOS) {
                target.checked = false;
                notifyToast(`Tối đa ${MAX_BATCH_REPOS} thư mục trong một Batch Build.`, 'warning');
                return;
            }
            pickerState.batchSelected.set(key, {
                root_id: pickerState.activeRootId,
                rel_path: relPath,
                name: entry?.name || relPath,
                suggested_source_id: entry?.suggested_source_id || slugifySourceId(entry?.name || relPath),
                git_branch: entry?.git_branch || 'main',
            });
        } else {
            pickerState.batchSelected.delete(key);
        }
        renderSourcePickerModal();
        return;
    }

    const optKey = target.dataset.gbOption;
    if (optKey) {
        if (target.type === 'checkbox') {
            pickerState.options[optKey] = Boolean(target.checked);
        } else {
            pickerState.options[optKey] = target.value;
        }
    }
}

function handleModalInput(e) {
    const target = e.target;
    if (!target) return;

    if (target.dataset.gbAction === 'filter-dirs') {
        pickerState.searchQuery = target.value || '';
        const listEl = typeof document !== 'undefined'
            ? document.querySelector(`#${MODAL_ID} .gb-dir-list`)
            : null;
        if (listEl) {
            listEl.innerHTML = renderDirEntriesHtml();
        }
        return;
    }

    const optKey = target.dataset.gbOption;
    if (optKey && target.type !== 'checkbox') {
        pickerState.options[optKey] = target.value;
    }
}

export function openSourcePickerModal() {
    if (!canBuildGraph(resolveAccount())) {
        notifyToast('Vai trò của bạn chỉ có quyền xem, không được duyệt thư mục Server hoặc Build Graph.', 'warning');
        return;
    }
    const dialog = ensureSourcePickerModal();
    if (!dialog) return;

    pickerState.errorMessage = '';
    pickerState.submitting = false;
    renderSourcePickerModal();
    if (!dialog.open) {
        if (typeof dialog.showModal === 'function') {
            dialog.showModal();
        } else {
            dialog.setAttribute('open', '');
        }
    }
    loadWorkspaceRoots();
}

// ---------------------------------------------------------------------------
// Live Build Split-Pane Drawer (.gb-live-panel) & Preview Badge Overlay
// ---------------------------------------------------------------------------

function ensureLiveBuildPanel() {
    if (typeof document === 'undefined') return null;
    let panel = document.getElementById(LIVE_PANEL_ID);
    if (panel) return panel;

    panel = document.createElement('aside');
    panel.id = LIVE_PANEL_ID;
    panel.className = 'gb-live-panel';
    panel.setAttribute('aria-label', 'Tiến trình Build CodeGraph trực tiếp');
    panel.hidden = true;

    const explicitHost = document.getElementById(LIVE_HOST_ID);
    if (explicitHost) {
        explicitHost.appendChild(panel);
    } else {
        const graphLayout = document.getElementById('graphLayout');
        if (graphLayout) {
            graphLayout.insertBefore(panel, graphLayout.firstChild);
        } else {
            const codeGraphTab = document.getElementById('codeGraphTab');
            if (codeGraphTab) {
                codeGraphTab.appendChild(panel);
            } else {
                return null;
            }
        }
    }

    panel.addEventListener('click', handleLivePanelClick);
    return panel;
}

function handleLivePanelClick(e) {
    const btn = e.target.closest('[data-gb-live-action]');
    if (!btn) return;
    const action = btn.dataset.gbLiveAction;

    if (action === 'close-live') {
        disconnectJobStream();
        const panel = document.getElementById(LIVE_PANEL_ID);
        if (panel) panel.hidden = true;
        removePreviewBadge();
        return;
    }
    if (action === 'cancel-build') {
        cancelActiveJob();
        return;
    }
    if (action === 'filter-log') {
        liveState.logFilter = btn.dataset.gbLogLevel || 'all';
        renderLiveBuildPanel();
        return;
    }
    if (action === 'toggle-autoscroll') {
        liveState.autoScroll = !liveState.autoScroll;
        renderLiveBuildPanel();
        if (liveState.autoScroll) {
            scrollConsoleToBottom();
        }
    }
}

function seedLiveStateFromJob(job) {
    if (!job || typeof job !== 'object') return;
    const isNewJob = job.job_id && job.job_id !== liveState.jobId;
    if (isNewJob) {
        liveState.logs = [];
        liveState.lastEventId = '';
        liveState.startedAtMs = null;
        liveState.durationMs = null;
        liveState.errorCode = null;
        liveState.errorDetail = null;
        liveState.cancelling = false;
    }
    if (job.job_id) liveState.jobId = String(job.job_id);
    if (job.project_id) liveState.projectId = String(job.project_id);
    if (job.source_id !== undefined) liveState.sourceId = String(job.source_id || '');
    if (job.branch !== undefined) liveState.branch = String(job.branch || 'main');
    if (job.status) liveState.status = String(job.status);
    if (job.phase) {
        liveState.phase = String(job.phase);
        liveState.phaseLabel = getPhaseDisplayLabel(job.phase);
    }
    if (job.progress_pct !== undefined && job.progress_pct !== null) {
        liveState.progressPct = Math.max(0, Math.min(100, Number(job.progress_pct) || 0));
    }
    if (job.total_files !== undefined) liveState.totalFiles = Number(job.total_files) || 0;
    if (job.processed_files !== undefined) liveState.processedFiles = Number(job.processed_files) || 0;
    if (job.current_file !== undefined) liveState.currentFile = String(job.current_file || '');
    if (job.nodes_count !== undefined) liveState.nodesCount = Number(job.nodes_count) || 0;
    if (job.edges_count !== undefined) liveState.edgesCount = Number(job.edges_count) || 0;
    if (job.docs_split_count !== undefined) liveState.docsSplitCount = Number(job.docs_split_count) || 0;
    if (job.docs_ingested_count !== undefined) liveState.docsIngestedCount = Number(job.docs_ingested_count) || 0;
    if (job.cross_links_count !== undefined) liveState.crossLinksCount = Number(job.cross_links_count) || 0;
    if (job.error_code !== undefined) liveState.errorCode = job.error_code;
    if (job.error_detail !== undefined) liveState.errorDetail = job.error_detail;
    if (job.started_at) {
        const s = Number(job.started_at);
        liveState.startedAtMs = s > 1e12 ? s : s * 1000;
    }
    if (job.finished_at && job.started_at) {
        const f = Number(job.finished_at);
        const s = Number(job.started_at);
        const fMs = f > 1e12 ? f : f * 1000;
        const sMs = s > 1e12 ? s : s * 1000;
        if (fMs >= sMs) liveState.durationMs = fMs - sMs;
    }
    if (Array.isArray(job.logs_tail) && liveState.logs.length === 0) {
        job.logs_tail.slice(-MAX_CONSOLE_LINES).forEach((entry) => {
            appendLogEntry(entry, { skipRender: true });
        });
    }
}

function appendLogEntry(entry, { skipRender = false } = {}) {
    if (!entry) return;
    const rawLevel = String(entry.level || 'info').trim().toLowerCase();
    const level = rawLevel === 'warning' ? 'warn' : (['info', 'warn', 'error'].includes(rawLevel) ? rawLevel : 'info');
    const message = String(entry.message ?? entry.msg ?? entry.text ?? '');
    if (!message) return;
    const ts = entry.ts || Math.floor(Date.now() / 1000);

    liveState.logs.push({ ts, level, message });
    if (liveState.logs.length > MAX_CONSOLE_LINES) {
        liveState.logs.splice(0, liveState.logs.length - MAX_CONSOLE_LINES);
    }
    if (!skipRender) {
        renderLiveConsoleOnly();
    }
}

function computeSpeedAndEtaText() {
    if (liveState.status === 'done' && liveState.durationMs !== null) {
        return `Hoàn tất trong ${formatDurationMs(liveState.durationMs)}`;
    }
    if (TERMINAL_STATUSES.has(liveState.status)) {
        return STATUS_LABELS_VI[liveState.status] || liveState.status;
    }
    if (!liveState.startedAtMs || liveState.processedFiles <= 0) {
        return 'Đang đo tốc độ...';
    }
    const elapsedSec = Math.max(0.25, (Date.now() - liveState.startedAtMs) / 1000);
    const speed = liveState.processedFiles / elapsedSec;
    const speedStr = `${speed.toFixed(1)} files/s`;
    if (liveState.totalFiles > liveState.processedFiles && speed > 0.05) {
        const remainingSec = (liveState.totalFiles - liveState.processedFiles) / speed;
        return `${speedStr} · ETA ${formatEtaSec(remainingSec)}`;
    }
    if (liveState.totalFiles > 0 && liveState.processedFiles >= liveState.totalFiles) {
        return `${speedStr} · Đang hoàn tất`;
    }
    return speedStr;
}

function renderStepperHtml() {
    const activeIdx = normalizeStepIndex(liveState.phase);
    const status = liveState.status;

    return BUILD_STEPS.map((step, idx) => {
        let cls = 'gb-step';
        let dotContent = esc(step.num);

        if (status === 'done') {
            cls += ' is-done';
            dotContent = '<i class="fa-solid fa-check" aria-hidden="true"></i>';
        } else if (status === 'failed') {
            if (idx < activeIdx) {
                cls += ' is-done';
                dotContent = '<i class="fa-solid fa-check" aria-hidden="true"></i>';
            } else if (idx === activeIdx) {
                cls += ' is-error';
                dotContent = '<i class="fa-solid fa-xmark" aria-hidden="true"></i>';
            }
        } else if (status === 'cancelled') {
            if (idx < activeIdx) {
                cls += ' is-done';
                dotContent = '<i class="fa-solid fa-check" aria-hidden="true"></i>';
            } else if (idx === activeIdx) {
                cls += ' is-cancelled';
                dotContent = '!';
            }
        } else {
            if (idx < activeIdx) {
                cls += ' is-done';
                dotContent = '<i class="fa-solid fa-check" aria-hidden="true"></i>';
            } else if (idx === activeIdx) {
                cls += ' is-active';
            }
        }

        return `
            <li class="${cls}" data-gb-step="${esc(step.key)}">
                <span class="gb-step-dot" aria-hidden="true">${dotContent}</span>
                <span class="gb-step-label" title="${esc(step.label)}">${esc(step.label)}</span>
            </li>
        `;
    }).join('');
}

function renderConsoleLinesHtml() {
    const filter = liveState.logFilter;
    const visible = filter === 'all'
        ? liveState.logs
        : liveState.logs.filter((item) => item.level === filter);

    if (visible.length === 0) {
        return `<div class="gb-log-line is-info"><span class="gb-log-msg">Chưa có dòng nhật ký phù hợp bộ lọc.</span></div>`;
    }

    return visible.map((item) => `
        <div class="gb-log-line is-${esc(item.level)}">
            <span class="gb-log-ts">${esc(formatTimeShort(item.ts))}</span>
            <span class="gb-log-level">${esc(item.level.toUpperCase())}</span>
            <span class="gb-log-msg">${esc(item.message)}</span>
        </div>
    `).join('');
}

function scrollConsoleToBottom() {
    if (typeof document === 'undefined') return;
    const box = document.getElementById('gbLiveConsoleBox');
    if (box) {
        box.scrollTop = box.scrollHeight;
    }
}

function renderLiveConsoleOnly() {
    if (typeof document === 'undefined') return;
    const box = document.getElementById('gbLiveConsoleBox');
    if (!box) {
        renderLiveBuildPanel();
        return;
    }
    box.innerHTML = renderConsoleLinesHtml();
    if (liveState.autoScroll) {
        box.scrollTop = box.scrollHeight;
    }
}

function renderLiveBuildPanel() {
    const panel = ensureLiveBuildPanel();
    if (!panel) return;
    if (!liveState.jobId) {
        panel.hidden = true;
        return;
    }
    panel.hidden = false;

    const status = liveState.status;
    const isActive = ACTIVE_STATUSES.has(status);
    const canCancel = canBuildGraph(resolveAccount()) && isActive;
    const dotCls = status === 'done'
        ? ' is-done'
        : (status === 'failed' ? ' is-error' : (status === 'cancelled' || status === 'cancelling' ? ' is-cancelled' : ''));
    const fillCls = status === 'done'
        ? ' is-done'
        : (status === 'failed' ? ' is-error' : (status === 'cancelled' ? ' is-cancelled' : ''));

    const pct = Math.max(0, Math.min(100, Math.round(Number(liveState.progressPct) || 0)));
    const docsDisplay = liveState.docsIngestedCount > 0
        ? `${formatNumber(liveState.docsIngestedCount)} / ${formatNumber(liveState.docsSplitCount || liveState.docsIngestedCount)}`
        : formatNumber(liveState.docsSplitCount);
    const filesDisplay = liveState.totalFiles > 0
        ? `${formatNumber(liveState.processedFiles)} / ${formatNumber(liveState.totalFiles)}`
        : formatNumber(liveState.processedFiles);

    const warnCount = liveState.logs.filter((l) => l.level === 'warn').length;
    const errCount = liveState.logs.filter((l) => l.level === 'error').length;

    panel.innerHTML = `
        <div class="gb-live-header">
            <div class="gb-live-title-wrap">
                <h3 class="gb-live-title">
                    <span class="gb-live-dot${dotCls}" aria-hidden="true"></span>
                    <span class="gb-live-title-text" title="${esc(liveState.sourceId || liveState.jobId)}">
                        ${esc(liveState.sourceId || 'Build Graph')}
                    </span>
                </h3>
                <div class="gb-live-subtitle" title="${esc(liveState.jobId)}">
                    ${esc(liveState.branch || 'main')} · ${esc(liveState.jobId)}
                </div>
            </div>
            <div class="gb-live-actions">
                <button type="button"
                        id="gbCancelBuildBtn"
                        class="gb-btn gb-btn-danger gb-btn-sm"
                        data-gb-live-action="cancel-build"
                        ${canCancel ? '' : 'hidden'}
                        ${(!canCancel || liveState.cancelling) ? 'disabled' : ''}>
                    <i class="fa-solid fa-stop" aria-hidden="true"></i>
                    <span>${liveState.cancelling ? 'Đang dừng...' : 'Dừng Build'}</span>
                </button>
                <button type="button"
                        class="gb-btn gb-btn-ghost gb-btn-sm"
                        data-gb-live-action="close-live"
                        aria-label="Đóng bảng tiến trình"
                        title="Đóng">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
        </div>

        <ol class="gb-stepper" aria-label="Các bước Build Graph">
            ${renderStepperHtml()}
        </ol>

        <div class="gb-progress-wrap">
            <div class="gb-progress-header">
                <span class="gb-progress-phase" title="${esc(liveState.phaseLabel || getPhaseDisplayLabel(liveState.phase))}">
                    ${esc(liveState.phaseLabel || getPhaseDisplayLabel(liveState.phase))}
                </span>
                <span class="gb-progress-pct">${pct}%</span>
            </div>
            <div class="gb-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}">
                <div class="gb-progress-fill${fillCls}" style="width:${pct}%"></div>
            </div>
            <div class="gb-current-file" title="${esc(liveState.currentFile)}">
                ${liveState.currentFile ? esc(liveState.currentFile) : '&nbsp;'}
            </div>
        </div>

        ${liveState.errorDetail ? `
            <div class="gb-error-banner" role="alert">
                <i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i>
                <span>${esc(liveState.errorDetail)}</span>
            </div>
        ` : ''}

        <div class="gb-kpi-grid">
            <div class="gb-kpi-pill">
                <span class="gb-kpi-label">Files</span>
                <span class="gb-kpi-value">${esc(filesDisplay)}</span>
            </div>
            <div class="gb-kpi-pill">
                <span class="gb-kpi-label">Nodes</span>
                <span class="gb-kpi-value">${formatNumber(liveState.nodesCount)}</span>
            </div>
            <div class="gb-kpi-pill">
                <span class="gb-kpi-label">Edges</span>
                <span class="gb-kpi-value">${formatNumber(liveState.edgesCount)}</span>
            </div>
            <div class="gb-kpi-pill">
                <span class="gb-kpi-label">Docs tách sang Hub</span>
                <span class="gb-kpi-value">${esc(docsDisplay)}</span>
            </div>
            <div class="gb-kpi-pill is-wide">
                <span class="gb-kpi-label">Tốc độ &amp; ETA</span>
                <span class="gb-kpi-value">${esc(computeSpeedAndEtaText())}</span>
            </div>
        </div>

        <div class="gb-console-wrap">
            <div class="gb-console-toolbar">
                <div class="gb-filter-pills" role="group" aria-label="Lọc mức độ nhật ký">
                    <button type="button"
                            class="gb-filter-pill${liveState.logFilter === 'all' ? ' is-active' : ''}"
                            data-gb-live-action="filter-log"
                            data-gb-log-level="all">
                        Tất cả (${liveState.logs.length})
                    </button>
                    <button type="button"
                            class="gb-filter-pill is-warn${liveState.logFilter === 'warn' ? ' is-active' : ''}"
                            data-gb-live-action="filter-log"
                            data-gb-log-level="warn">
                        Cảnh báo (${warnCount})
                    </button>
                    <button type="button"
                            class="gb-filter-pill is-error${liveState.logFilter === 'error' ? ' is-active' : ''}"
                            data-gb-live-action="filter-log"
                            data-gb-log-level="error">
                        Lỗi (${errCount})
                    </button>
                </div>
                <div class="gb-console-controls">
                    <button type="button"
                            class="gb-scroll-toggle${liveState.autoScroll ? '' : ' is-paused'}"
                            data-gb-live-action="toggle-autoscroll"
                            aria-pressed="${liveState.autoScroll ? 'true' : 'false'}">
                        ${liveState.autoScroll ? 'Tự cuộn' : 'Tạm dừng cuộn'}
                    </button>
                </div>
            </div>
            <div id="gbLiveConsoleBox" class="gb-console" role="log" aria-live="polite">
                ${renderConsoleLinesHtml()}
            </div>
        </div>
    `;

    const consoleBox = document.getElementById('gbLiveConsoleBox');
    if (consoleBox) {
        if (liveState.autoScroll) {
            consoleBox.scrollTop = consoleBox.scrollHeight;
        }
        consoleBox.addEventListener('scroll', () => {
            const nearBottom = (consoleBox.scrollHeight - consoleBox.scrollTop - consoleBox.clientHeight) < 28;
            if (!nearBottom && liveState.autoScroll) {
                liveState.autoScroll = false;
                const toggleBtn = panel.querySelector('.gb-scroll-toggle');
                if (toggleBtn) {
                    toggleBtn.classList.add('is-paused');
                    toggleBtn.textContent = 'Tạm dừng cuộn';
                    toggleBtn.setAttribute('aria-pressed', 'false');
                }
            }
        });
    }
}

function updatePreviewBadge(snapshot) {
    if (typeof document === 'undefined') return;
    const container = document.getElementById('graphContainer');
    if (!container) return;

    let badge = document.getElementById(PREVIEW_BADGE_ID);
    if (!badge) {
        badge = document.createElement('div');
        badge.id = PREVIEW_BADGE_ID;
        badge.className = 'gb-preview-badge';
        badge.setAttribute('role', 'status');
        badge.setAttribute('aria-live', 'polite');
        container.appendChild(badge);
    }

    const shownNodes = Number(snapshot?.shown_nodes ?? snapshot?.nodes?.length ?? 0);
    const totalNodes = Number(snapshot?.total_nodes ?? liveState.nodesCount ?? shownNodes);
    const shownEdges = Number(snapshot?.shown_edges ?? snapshot?.edges?.length ?? 0);
    const totalEdges = Number(snapshot?.total_edges ?? liveState.edgesCount ?? shownEdges);

    badge.hidden = false;
    badge.innerHTML = `
        <span class="gb-live-dot" aria-hidden="true"></span>
        <span>Xem trước trực tiếp</span>
        <span class="gb-preview-badge-count">
            ${formatNumber(shownNodes)}/${formatNumber(totalNodes)} nodes · ${formatNumber(shownEdges)}/${formatNumber(totalEdges)} edges
        </span>
    `;
}

function removePreviewBadge() {
    if (typeof document === 'undefined') return;
    const badge = document.getElementById(PREVIEW_BADGE_ID);
    if (badge) {
        badge.remove();
    }
}

async function cancelActiveJob() {
    if (!canBuildGraph(resolveAccount())) {
        notifyToast('Bạn không có quyền dừng tiến trình Build Graph.', 'warning');
        return;
    }
    const jobId = liveState.jobId;
    if (!jobId || liveState.cancelling) return;

    liveState.cancelling = true;
    liveState.status = 'cancelling';
    liveState.phaseLabel = PHASE_LABELS_VI.cancelling;
    renderLiveBuildPanel();

    try {
        const res = await performApiFetch(`/graphify/build-jobs/${encodeURIComponent(jobId)}/cancel`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: 'user_cancelled_via_ui' }),
        });
        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Không thể gửi yêu cầu dừng Build');
            liveState.cancelling = false;
            notifyToast(err.message, 'error');
            renderLiveBuildPanel();
            return;
        }
        const data = await res.json();
        if (data?.status === 'cancelled') {
            handleTerminalEvent('cancelled', data);
        } else {
            appendLogEntry({ level: 'warn', message: 'Đã gửi tín hiệu dừng Build — chờ batch hiện tại kết thúc an toàn.' });
            notifyToast('Đã gửi yêu cầu dừng Build Graph.', 'warning');
        }
    } catch (err) {
        liveState.cancelling = false;
        notifyToast(`Lỗi khi dừng Build: ${err?.message || err}`, 'error');
        renderLiveBuildPanel();
    }
}

// ---------------------------------------------------------------------------
// Secure Fetch + ReadableStream SSE Client (INV-WF-12: Header-only Auth)
// ---------------------------------------------------------------------------

function disconnectJobStream() {
    liveState.streamGeneration += 1;
    if (liveState.reconnectTimer) {
        clearTimeout(liveState.reconnectTimer);
        liveState.reconnectTimer = null;
    }
    if (liveState.abortController) {
        try {
            liveState.abortController.abort();
        } catch (_) {
            // ignore abort error
        }
        liveState.abortController = null;
    }
}

function handleSseFrame(eventName, payload, eventId) {
    if (eventId) {
        liveState.lastEventId = String(eventId);
    } else if (payload && payload.seq !== undefined && payload.seq !== null) {
        liveState.lastEventId = String(payload.seq);
    }

    const evt = String(eventName || payload?.event || 'message').trim().toLowerCase();

    if (evt === 'phase') {
        if (!liveState.startedAtMs) liveState.startedAtMs = Date.now();
        if (liveState.status === 'queued' || liveState.status === 'idle') {
            liveState.status = 'running';
        }
        if (payload?.phase) {
            liveState.phase = String(payload.phase);
            liveState.phaseLabel = getPhaseDisplayLabel(payload.phase, payload.label);
        }
        if (payload?.progress_pct !== undefined) {
            liveState.progressPct = Math.max(0, Math.min(100, Number(payload.progress_pct) || 0));
        }
        renderLiveBuildPanel();
        return false;
    }

    if (evt === 'progress') {
        if (!liveState.startedAtMs) liveState.startedAtMs = Date.now();
        if (liveState.status === 'queued' || liveState.status === 'idle') {
            liveState.status = 'running';
        }
        if (payload?.phase) {
            liveState.phase = String(payload.phase);
            liveState.phaseLabel = getPhaseDisplayLabel(payload.phase, payload.label);
        }
        if (payload?.progress_pct !== undefined) {
            liveState.progressPct = Math.max(0, Math.min(100, Number(payload.progress_pct) || 0));
        }
        if (payload?.total_files !== undefined) liveState.totalFiles = Number(payload.total_files) || 0;
        if (payload?.processed_files !== undefined) liveState.processedFiles = Number(payload.processed_files) || 0;
        if (payload?.current_file !== undefined) liveState.currentFile = String(payload.current_file || '');
        if (payload?.nodes_count !== undefined) liveState.nodesCount = Number(payload.nodes_count) || 0;
        if (payload?.edges_count !== undefined) liveState.edgesCount = Number(payload.edges_count) || 0;
        if (payload?.docs_split_count !== undefined) liveState.docsSplitCount = Number(payload.docs_split_count) || 0;
        if (payload?.docs_ingested_count !== undefined) liveState.docsIngestedCount = Number(payload.docs_ingested_count) || 0;
        renderLiveBuildPanel();
        return false;
    }

    if (evt === 'log') {
        appendLogEntry(payload);
        return false;
    }

    if (evt === 'graph_preview') {
        if (payload?.total_nodes !== undefined) liveState.nodesCount = Number(payload.total_nodes) || liveState.nodesCount;
        if (payload?.total_edges !== undefined) liveState.edgesCount = Number(payload.total_edges) || liveState.edgesCount;
        updatePreviewBadge(payload);
        if (typeof cfg.onPreviewSnapshot === 'function') {
            try {
                cfg.onPreviewSnapshot(payload);
            } catch (err) {
                console.warn('[graph_builder] onPreviewSnapshot error:', err);
            }
        } else if (typeof window !== 'undefined' && typeof window.PBGraphExplorer?.applyIncrementalPreview === 'function') {
            try {
                window.PBGraphExplorer.applyIncrementalPreview(payload);
            } catch (err) {
                console.warn('[graph_builder] PBGraphExplorer.applyIncrementalPreview error:', err);
            }
        }
        renderLiveBuildPanel();
        return false;
    }

    if (evt === 'done' || evt === 'failed' || evt === 'cancelled') {
        handleTerminalEvent(evt, payload);
        return true;
    }

    return false;
}

function handleTerminalEvent(terminalStatus, payload = {}) {
    disconnectJobStream();
    removePreviewBadge();

    liveState.status = terminalStatus;
    liveState.cancelling = false;
    if (terminalStatus === 'done') {
        liveState.phase = 'done';
        liveState.phaseLabel = PHASE_LABELS_VI.done;
        liveState.progressPct = 100;
    } else if (terminalStatus === 'failed') {
        liveState.phaseLabel = PHASE_LABELS_VI.failed;
        liveState.errorCode = payload?.error_code || liveState.errorCode || 'build_failed';
        liveState.errorDetail = payload?.error_detail || payload?.message || liveState.errorDetail || 'Quá trình build gặp sự cố.';
    } else if (terminalStatus === 'cancelled') {
        liveState.phaseLabel = PHASE_LABELS_VI.cancelled;
    }

    if (payload?.duration_ms !== undefined && payload?.duration_ms !== null) {
        liveState.durationMs = Number(payload.duration_ms);
    } else if (liveState.startedAtMs) {
        liveState.durationMs = Math.max(0, Date.now() - liveState.startedAtMs);
    }
    if (payload?.nodes_count !== undefined) liveState.nodesCount = Number(payload.nodes_count) || 0;
    if (payload?.edges_count !== undefined) liveState.edgesCount = Number(payload.edges_count) || 0;
    if (payload?.docs_split_count !== undefined) liveState.docsSplitCount = Number(payload.docs_split_count) || 0;
    if (payload?.docs_ingested_count !== undefined) liveState.docsIngestedCount = Number(payload.docs_ingested_count) || 0;
    if (payload?.cross_links_count !== undefined) liveState.crossLinksCount = Number(payload.cross_links_count) || 0;

    renderLiveBuildPanel();

    const projectId = liveState.projectId || resolveActiveProjectId();
    const completionInfo = {
        projectId,
        sourceId: liveState.sourceId,
        branch: liveState.branch || 'main',
        summary: payload,
    };

    if (terminalStatus === 'done') {
        appendLogEntry({
            level: 'info',
            message: `Hoàn tất: ${formatNumber(liveState.nodesCount)} nodes, ${formatNumber(liveState.edgesCount)} edges, ${formatNumber(liveState.docsIngestedCount || liveState.docsSplitCount)} docs.`,
        });
        notifyToast(
            `Build Graph "${liveState.sourceId || liveState.jobId}" hoàn tất (${formatNumber(liveState.nodesCount)} nodes · ${formatNumber(liveState.edgesCount)} edges).`,
            'success'
        );
        if (typeof cfg.onBuildComplete === 'function') {
            try {
                cfg.onBuildComplete(completionInfo);
            } catch (err) {
                console.warn('[graph_builder] onBuildComplete error:', err);
            }
        } else if (typeof window !== 'undefined' && typeof window.PBGraphExplorer?.finishLivePreviewAndReload === 'function') {
            try {
                window.PBGraphExplorer.finishLivePreviewAndReload(completionInfo);
            } catch (err) {
                console.warn('[graph_builder] finishLivePreviewAndReload error:', err);
            }
        }
    } else if (terminalStatus === 'failed') {
        appendLogEntry({
            level: 'error',
            message: `Build thất bại: ${liveState.errorDetail || liveState.errorCode || 'unknown_error'}`,
        });
        notifyToast(`Build Graph thất bại: ${liveState.errorDetail || liveState.errorCode || 'Lỗi không xác định'}`, 'error');
    } else if (terminalStatus === 'cancelled') {
        appendLogEntry({
            level: 'warn',
            message: 'Tiến trình Build đã được dừng an toàn.',
        });
        notifyToast(`Đã dừng Build Graph "${liveState.sourceId || liveState.jobId}".`, 'warning');
    }

    if (projectId) {
        refreshBuildHistory(projectId);
    }
}

async function hydrateJobMetadata(jobId) {
    try {
        const res = await performApiFetch(`/graphify/build-jobs/${encodeURIComponent(jobId)}`, {
            method: 'GET',
        });
        if (!res.ok) return null;
        const job = await res.json();
        if (job && job.job_id === liveState.jobId) {
            seedLiveStateFromJob(job);
            renderLiveBuildPanel();
            return job;
        }
        return job;
    } catch (_) {
        return null;
    }
}

async function consumeJobSseStream(jobId, generation, attempt = 0) {
    if (generation !== liveState.streamGeneration) return;

    const controller = new AbortController();
    liveState.abortController = controller;

    const headers = {
        ...resolveAuthHeaders(),
        Accept: 'text/event-stream',
        ...(liveState.lastEventId ? { 'Last-Event-ID': String(liveState.lastEventId) } : {}),
    };

    const url = `/graphify/build-jobs/${encodeURIComponent(jobId)}/stream`;
    let sawTerminal = false;

    try {
        const res = await fetch(url, {
            method: 'GET',
            credentials: 'same-origin',
            headers,
            signal: controller.signal,
        });

        if (generation !== liveState.streamGeneration) return;

        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Không thể kết nối luồng SSE');
            // Do not reconnect on permanent auth/not-found/bad-request statuses
            if ([400, 401, 403, 404].includes(res.status)) {
                appendLogEntry({ level: 'error', message: `Luồng SSE từ chối (${res.status}): ${err.message}` });
                notifyToast(err.message, 'error');
                return;
            }
            throw new Error(err.message);
        }

        if (!res.body || typeof res.body.getReader !== 'function') {
            throw new Error('Trình duyệt không hỗ trợ ReadableStream SSE.');
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        let currentEvent = 'message';
        let currentId = '';
        let dataLines = [];

        const flushFrame = () => {
            if (dataLines.length === 0) {
                currentEvent = 'message';
                currentId = '';
                return false;
            }
            const rawData = dataLines.join('\n');
            const evtName = currentEvent || 'message';
            const evtId = currentId;
            dataLines = [];
            currentEvent = 'message';
            currentId = '';

            let parsed = null;
            try {
                parsed = JSON.parse(rawData);
            } catch (_) {
                parsed = { message: rawData };
            }
            return handleSseFrame(evtName, parsed, evtId);
        };

        const processLine = (rawLine) => {
            const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
            if (line === '') {
                return flushFrame();
            }
            if (line.startsWith(':')) {
                return false; // SSE comment / keepalive heartbeat
            }
            const colonIdx = line.indexOf(':');
            const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
            let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
            if (value.startsWith(' ')) value = value.slice(1);

            if (field === 'event') {
                currentEvent = value.trim() || 'message';
            } else if (field === 'id') {
                if (!value.includes('\0')) currentId = value.trim();
            } else if (field === 'data') {
                dataLines.push(value);
            }
            return false;
        };

        while (true) {
            const { value, done } = await reader.read();
            if (generation !== liveState.streamGeneration) {
                try { await reader.cancel(); } catch (_) { /* noop */ }
                return;
            }
            if (done) break;

            buffer += decoder.decode(value, { stream: true });
            let nlIdx = buffer.indexOf('\n');
            while (nlIdx !== -1) {
                const rawLine = buffer.slice(0, nlIdx);
                buffer = buffer.slice(nlIdx + 1);
                if (processLine(rawLine)) {
                    sawTerminal = true;
                    try { await reader.cancel(); } catch (_) { /* noop */ }
                    return;
                }
                nlIdx = buffer.indexOf('\n');
            }
        }

        // Flush remaining buffered bytes at EOF
        buffer += decoder.decode();
        if (buffer.length > 0) {
            const trailingLines = buffer.split('\n');
            for (const rawLine of trailingLines) {
                if (processLine(rawLine)) {
                    sawTerminal = true;
                    return;
                }
            }
        }
        if (flushFrame()) {
            sawTerminal = true;
            return;
        }
    } catch (err) {
        if (controller.signal.aborted || generation !== liveState.streamGeneration) {
            return;
        }
        appendLogEntry({
            level: 'warn',
            message: `Mất kết nối luồng SSE (${err?.message || 'network drop'}).`,
        });
    }

    if (sawTerminal || generation !== liveState.streamGeneration || TERMINAL_STATUSES.has(liveState.status)) {
        return;
    }

    if (attempt < MAX_SSE_RECONNECTS) {
        const nextAttempt = attempt + 1;
        const delayMs = RECONNECT_BASE_DELAY_MS * nextAttempt;
        appendLogEntry({
            level: 'warn',
            message: `Đang kết nối lại SSE lần ${nextAttempt}/${MAX_SSE_RECONNECTS} với Last-Event-ID=${liveState.lastEventId || '0'}...`,
        });
        liveState.reconnectTimer = setTimeout(() => {
            liveState.reconnectTimer = null;
            consumeJobSseStream(jobId, generation, nextAttempt);
        }, delayMs);
    } else {
        appendLogEntry({
            level: 'error',
            message: `Không thể khôi phục kết nối SSE sau ${MAX_SSE_RECONNECTS} lần thử. Đang tải trạng thái cuối cùng...`,
        });
        await hydrateJobMetadata(jobId);
    }
}

export function attachJobStream(jobId) {
    const cleanId = String(jobId || '').trim();
    if (!cleanId) return;

    disconnectJobStream();
    const generation = liveState.streamGeneration;

    if (liveState.jobId !== cleanId) {
        seedLiveStateFromJob({
            job_id: cleanId,
            project_id: resolveActiveProjectId(),
            status: 'running',
            phase: 'queued',
            progress_pct: 0,
        });
    }
    renderLiveBuildPanel();

    // Hydrate metadata in parallel and open Fetch SSE stream unless already terminal
    hydrateJobMetadata(cleanId).then((job) => {
        if (generation !== liveState.streamGeneration) return;
        if (job && TERMINAL_STATUSES.has(String(job.status || ''))) {
            removePreviewBadge();
            renderLiveBuildPanel();
            return;
        }
        consumeJobSseStream(cleanId, generation, 0);
    });
}

// ---------------------------------------------------------------------------
// Build History Section (.gb-history-section)
// ---------------------------------------------------------------------------

function ensureHistoryHost() {
    if (typeof document === 'undefined') return null;
    let host = document.getElementById(HISTORY_HOST_ID);
    if (host) {
        host.classList.add('gb-history-section');
        if (!host.dataset.gbBound) {
            host.dataset.gbBound = '1';
            host.addEventListener('click', handleHistoryClick);
        }
        return host;
    }

    const codeGraphTab = document.getElementById('codeGraphTab');
    if (!codeGraphTab) return null;

    host = document.createElement('section');
    host.id = HISTORY_HOST_ID;
    host.className = 'gb-history-section';
    host.setAttribute('aria-label', 'Lịch sử Build CodeGraph');
    host.dataset.gbBound = '1';
    host.addEventListener('click', handleHistoryClick);
    codeGraphTab.appendChild(host);
    return host;
}

function handleHistoryClick(e) {
    const refreshBtn = e.target.closest('[data-gb-history-action="refresh"]');
    if (refreshBtn) {
        refreshBuildHistory(historyState.projectId || resolveActiveProjectId());
        return;
    }

    const row = e.target.closest('[data-gb-job-id]');
    if (!row) return;
    const jobId = row.dataset.gbJobId;
    const status = String(row.dataset.gbJobStatus || '').toLowerCase();
    if (!jobId) return;

    const jobObj = historyState.jobs.find((j) => String(j.job_id) === jobId);
    if (ACTIVE_STATUSES.has(status)) {
        if (jobObj) seedLiveStateFromJob(jobObj);
        attachJobStream(jobId);
    } else if (jobObj) {
        disconnectJobStream();
        removePreviewBadge();
        seedLiveStateFromJob(jobObj);
        renderLiveBuildPanel();
        hydrateJobMetadata(jobId);
    }
}

function computeJobDurationText(job) {
    if (job?.duration_ms !== undefined && job?.duration_ms !== null) {
        return formatDurationMs(job.duration_ms);
    }
    const start = Number(job?.started_at || 0);
    const finish = Number(job?.finished_at || 0);
    if (start > 0 && finish >= start) {
        const sMs = start > 1e12 ? start : start * 1000;
        const fMs = finish > 1e12 ? finish : finish * 1000;
        return formatDurationMs(fMs - sMs);
    }
    if (ACTIVE_STATUSES.has(String(job?.status || ''))) {
        return 'Đang chạy...';
    }
    return '—';
}

function renderBuildHistory() {
    const host = ensureHistoryHost();
    if (!host) return;

    const jobs = historyState.jobs;
    const rowsHtml = historyState.loading && jobs.length === 0
        ? `<tr><td colspan="6" class="gb-history-mono">Đang tải lịch sử Build...</td></tr>`
        : (historyState.error
            ? `<tr><td colspan="6" style="color:var(--gb-danger);">${esc(historyState.error)}</td></tr>`
            : (jobs.length === 0
                ? `<tr><td colspan="6" style="color:var(--gb-muted);">Chưa có lịch sử Build Graph nào cho dự án này.</td></tr>`
                : jobs.map((job) => {
                    const status = String(job.status || 'queued').toLowerCase();
                    const isActive = ACTIVE_STATUSES.has(status);
                    const isCurrent = liveState.jobId && String(job.job_id) === liveState.jobId;
                    const rowCls = [
                        'gb-history-row',
                        'is-clickable',
                        isCurrent ? 'is-active' : '',
                    ].filter(Boolean).join(' ');

                    const statusLabel = STATUS_LABELS_VI[status] || status;
                    const docsCount = Number(job.docs_ingested_count ?? job.docs_split_count ?? 0);

                    return `
                        <tr class="${rowCls}"
                            data-gb-job-id="${esc(job.job_id)}"
                            data-gb-job-status="${esc(status)}"
                            title="${isActive ? 'Nhấp để theo dõi luồng trực tiếp (Live SSE)' : 'Nhấp để xem chi tiết lần Build'}">
                            <td>
                                <span class="gb-status-tag is-${esc(status)}">
                                    ${isActive ? '<i class="fa-solid fa-circle-notch fa-spin" aria-hidden="true"></i>' : ''}
                                    ${esc(statusLabel)}
                                </span>
                            </td>
                            <td class="gb-history-mono"><strong>${esc(job.source_id || '—')}</strong></td>
                            <td class="gb-history-mono">${esc(job.branch || 'main')}</td>
                            <td class="gb-history-mono">
                                ${formatNumber(job.nodes_count)} nodes · ${formatNumber(job.edges_count)} edges · ${formatNumber(docsCount)} docs
                            </td>
                            <td class="gb-history-mono">${esc(computeJobDurationText(job))}</td>
                            <td class="gb-history-mono">
                                ${esc(formatDateTimeShort(job.created_at))}
                                ${isActive ? ' · <span style="color:var(--gb-accent);font-weight:700;">Xem Live</span>' : ''}
                            </td>
                        </tr>
                    `;
                }).join('')));

    host.innerHTML = `
        <div class="gb-history-header">
            <div>
                <h3 class="gb-history-title">
                    <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i>
                    <span>Lịch sử Build Graph gần nhất</span>
                </h3>
                <span class="gb-history-meta">
                    ${historyState.projectId ? `Dự án: ${esc(historyState.projectId)}` : 'Tất cả dự án được phân quyền'}
                    · Nhấp vào job đang chạy để gắn lại Live Stream
                </span>
            </div>
            <button type="button" class="gb-btn gb-btn-secondary gb-btn-sm" data-gb-history-action="refresh">
                <i class="fa-solid fa-rotate" aria-hidden="true"></i> Làm mới
            </button>
        </div>
        <div class="gb-history-table-wrap">
            <table class="gb-history-list">
                <thead>
                    <tr>
                        <th>Trạng thái</th>
                        <th>Source ID</th>
                        <th>Branch</th>
                        <th>Nodes · Edges · Docs</th>
                        <th>Thời lượng</th>
                        <th>Thời điểm</th>
                    </tr>
                </thead>
                <tbody>
                    ${rowsHtml}
                </tbody>
            </table>
        </div>
    `;
}

export async function refreshBuildHistory(projectId) {
    const targetProject = String(projectId || resolveActiveProjectId() || '').trim();
    historyState.projectId = targetProject;
    historyState.loading = true;
    historyState.error = '';
    renderBuildHistory();

    const params = new URLSearchParams();
    if (targetProject) params.set('project_id', targetProject);
    params.set('limit', '15');

    try {
        const res = await performApiFetch(`/graphify/build-jobs?${params.toString()}`, {
            method: 'GET',
        });
        if (!res.ok) {
            const err = await parseErrorResponse(res, 'Không thể tải lịch sử Build');
            historyState.loading = false;
            historyState.error = err.message;
            renderBuildHistory();
            return [];
        }
        const data = await res.json();
        const jobs = Array.isArray(data?.jobs) ? data.jobs : (Array.isArray(data) ? data : []);
        historyState.jobs = jobs;
        historyState.loading = false;
        historyState.error = '';
        renderBuildHistory();
        return jobs;
    } catch (err) {
        historyState.loading = false;
        historyState.error = `Lỗi tải lịch sử Build: ${err?.message || err}`;
        renderBuildHistory();
        return [];
    }
}

// ---------------------------------------------------------------------------
// Module Initializer
// ---------------------------------------------------------------------------

export function initGraphBuilder({
    getAuthHeaders,
    apiFetch,
    getActiveProjectId,
    getAccount,
    onPreviewSnapshot,
    onBuildComplete,
    onToast,
} = {}) {
    cfg.getAuthHeaders = typeof getAuthHeaders === 'function' ? getAuthHeaders : cfg.getAuthHeaders;
    cfg.apiFetch = typeof apiFetch === 'function' ? apiFetch : cfg.apiFetch;
    cfg.getActiveProjectId = typeof getActiveProjectId === 'function' ? getActiveProjectId : cfg.getActiveProjectId;
    cfg.getAccount = typeof getAccount === 'function' ? getAccount : cfg.getAccount;
    cfg.onPreviewSnapshot = typeof onPreviewSnapshot === 'function' ? onPreviewSnapshot : cfg.onPreviewSnapshot;
    cfg.onBuildComplete = typeof onBuildComplete === 'function' ? onBuildComplete : cfg.onBuildComplete;
    cfg.onToast = typeof onToast === 'function' ? onToast : cfg.onToast;

    ensureToolbarButton();
    ensureLiveBuildPanel();
    ensureHistoryHost();
    syncRbacVisibility();

    if (!cfg.initialized) {
        cfg.initialized = true;
        if (typeof window !== 'undefined' && typeof window.PBWorkbench?.subscribeAccount === 'function') {
            cfg.unsubAccount = window.PBWorkbench.subscribeAccount(() => {
                syncRbacVisibility();
                if (liveState.jobId) renderLiveBuildPanel();
            });
        }
        if (typeof window !== 'undefined') {
            window.PBGraphBuilder = {
                initGraphBuilder,
                openSourcePickerModal,
                attachJobStream,
                refreshBuildHistory,
                canBuildGraph,
            };
        }
    }

    const activeProject = resolveActiveProjectId();
    if (activeProject) {
        refreshBuildHistory(activeProject);
    } else {
        renderBuildHistory();
    }
}
