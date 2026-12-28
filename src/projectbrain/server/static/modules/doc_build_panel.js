/**
 * ProjectBrain — Unified Build & Sync Document Panel (`doc_build_panel.js`)
 *
 * Air-gap ES module (zero CDN dependencies, zero external URLs, zero decorative CSS animations,
 * zero inline event handlers, strict XSS escaping via PBWorkbench.escapeHTML, header/cookie-only
 * Fetch + ReadableStream SSE with Last-Event-ID reconnect).
 *
 * Features:
 * 1. Saved Document Build Target Toolbar Strip (`renderDocBuildToolbarStrip`) with 1-click
 *    `Sync nhanh Tài liệu`, `Cấu hình & Build Tài liệu`, RBAC + `kb_reader`/`doc_reader` gating,
 *    and graceful `403 project_workspace_not_bound` / `503 workspace_root_unconfigured` notices.
 * 2. Unified 2-Column Build & Sync Document Modal (`openDocBuildModal`) matching Live Graph Builder:
 *    - Left column: Jailed server folder browser (`scope_kind=docs`), auto-opening at the project's
 *      saved `docs_rel_path`, saved targets selector/list, and `"Lưu đường dẫn này cho lần sync sau"`.
 *    - Right column: Dry-Run Preview grouped by the 11 Fixed Taxonomy Folders (`01-requirements`..`11-general`)
 *      with per-group `Mới / Đã sửa / Giữ nguyên` counts, group/file tick-select, per-file `doc_role`
 *      override, and 5-Phase Live SSE Progress Strip (`scanning -> classifying -> parsing -> indexing -> done`).
 */

import { PBWorkbench } from './workbench_bridge.js';

const STYLE_LINK_ID = 'docBuildPanelStyles';
const STYLE_HREF = '/static/modules/doc_build_panel.css';
const MODAL_ID = 'docBuildPanelModal';
const MAX_CONSOLE_LINES = 200;
const MAX_SSE_RECONNECTS = 3;
const RECONNECT_BASE_DELAY_MS = 1000;
const FALLBACK_POLL_INTERVAL_MS = 2500;
const IDLE_HINT_THRESHOLD_MS = 90000;
const IDLE_WATCHDOG_CHECK_INTERVAL_MS = 5000;

const esc = (val) => PBWorkbench.escapeHTML(val);

// ---------------------------------------------------------------------------
// Built-in 11 Fixed Taxonomy Folders & 36 Canonical Roles (Air-Gap Fallback)
// Mirrors `src/projectbrain/graphify_engine/doc_taxonomy.py` verbatim.
// ---------------------------------------------------------------------------

export const DEFAULT_DOC_TAXONOMY = Object.freeze({
    groups: [
        { id: '01-requirements', folder_path: '/01-requirements', label_en: 'Requirements', label_vi: 'Yêu cầu nghiệp vụ', sort_order: 1, roles: ['brd', 'prd', 'srs', 'user_story', 'change_request'] },
        { id: '02-design', folder_path: '/02-design', label_en: 'Design', label_vi: 'Thiết kế', sort_order: 2, roles: ['ui_ux_design', 'screen_spec', 'system_design', 'db_design'] },
        { id: '03-architecture', folder_path: '/03-architecture', label_en: 'Architecture', label_vi: 'Kiến trúc', sort_order: 3, roles: ['architecture', 'adr', 'api_contract', 'tech_spec'] },
        { id: '04-development', folder_path: '/04-development', label_en: 'Development', label_vi: 'Phát triển', sort_order: 4, roles: ['coding_guideline', 'setup_guide', 'module_doc'] },
        { id: '05-testing-qa', folder_path: '/05-testing-qa', label_en: 'Testing & QA', label_vi: 'Kiểm thử & QA', sort_order: 5, roles: ['test_plan', 'test_case', 'checklist', 'uat_report'] },
        { id: '06-user-guide', folder_path: '/06-user-guide', label_en: 'User Guide', label_vi: 'Hướng dẫn sử dụng', sort_order: 6, roles: ['user_guide', 'admin_guide', 'onboarding_guide', 'faq'] },
        { id: '07-operations', folder_path: '/07-operations', label_en: 'Operations', label_vi: 'Vận hành', sort_order: 7, roles: ['runbook', 'deployment_guide', 'release_notes'] },
        { id: '08-security-compliance', folder_path: '/08-security-compliance', label_en: 'Security & Compliance', label_vi: 'Bảo mật & Tuân thủ', sort_order: 8, roles: ['security_policy', 'audit_report'] },
        { id: '09-project-management', folder_path: '/09-project-management', label_en: 'Project Management', label_vi: 'Quản lý dự án', sort_order: 9, roles: ['project_plan', 'meeting_notes', 'handover'] },
        { id: '10-client-qa', folder_path: '/10-client-qa', label_en: 'Client Q&A', label_vi: 'Hỏi đáp khách hàng', sort_order: 10, roles: ['qa_log', 'clarification', 'client_decision'] },
        { id: '11-general', folder_path: '/11-general', label_en: 'General', label_vi: 'Tài liệu chung', sort_order: 11, roles: ['general'] }
    ],
    types: [
        { id: 'brd', group_id: '01-requirements', label_en: 'BRD', label_vi: 'Tài liệu yêu cầu nghiệp vụ (BRD)', default_folder: '/01-requirements' },
        { id: 'prd', group_id: '01-requirements', label_en: 'PRD', label_vi: 'Tài liệu yêu cầu sản phẩm (PRD)', default_folder: '/01-requirements' },
        { id: 'srs', group_id: '01-requirements', label_en: 'SRS', label_vi: 'Đặc tả yêu cầu phần mềm (SRS)', default_folder: '/01-requirements' },
        { id: 'user_story', group_id: '01-requirements', label_en: 'User Story', label_vi: 'User Story', default_folder: '/01-requirements' },
        { id: 'change_request', group_id: '01-requirements', label_en: 'Change Request', label_vi: 'Yêu cầu thay đổi (CR)', default_folder: '/01-requirements' },
        { id: 'ui_ux_design', group_id: '02-design', label_en: 'UI/UX Design', label_vi: 'Thiết kế UI/UX', default_folder: '/02-design' },
        { id: 'screen_spec', group_id: '02-design', label_en: 'Screen Spec', label_vi: 'Đặc tả màn hình', default_folder: '/02-design' },
        { id: 'system_design', group_id: '02-design', label_en: 'System Design', label_vi: 'Thiết kế hệ thống', default_folder: '/02-design' },
        { id: 'db_design', group_id: '02-design', label_en: 'DB Design', label_vi: 'Thiết kế cơ sở dữ liệu', default_folder: '/02-design' },
        { id: 'architecture', group_id: '03-architecture', label_en: 'Architecture', label_vi: 'Kiến trúc hệ thống', default_folder: '/03-architecture' },
        { id: 'adr', group_id: '03-architecture', label_en: 'ADR', label_vi: 'Quyết định kiến trúc (ADR)', default_folder: '/03-architecture' },
        { id: 'api_contract', group_id: '03-architecture', label_en: 'API Contract', label_vi: 'Đặc tả API Contract', default_folder: '/03-architecture' },
        { id: 'tech_spec', group_id: '03-architecture', label_en: 'Tech Spec', label_vi: 'Đặc tả kỹ thuật', default_folder: '/03-architecture' },
        { id: 'coding_guideline', group_id: '04-development', label_en: 'Coding Guideline', label_vi: 'Quy chuẩn lập trình', default_folder: '/04-development' },
        { id: 'setup_guide', group_id: '04-development', label_en: 'Setup Guide', label_vi: 'Hướng dẫn cài đặt môi trường', default_folder: '/04-development' },
        { id: 'module_doc', group_id: '04-development', label_en: 'Module Doc', label_vi: 'Tài liệu module / README', default_folder: '/04-development' },
        { id: 'test_plan', group_id: '05-testing-qa', label_en: 'Test Plan', label_vi: 'Kế hoạch kiểm thử', default_folder: '/05-testing-qa' },
        { id: 'test_case', group_id: '05-testing-qa', label_en: 'Test Case', label_vi: 'Kịch bản kiểm thử (Test Case)', default_folder: '/05-testing-qa' },
        { id: 'checklist', group_id: '05-testing-qa', label_en: 'Checklist', label_vi: 'Danh mục kiểm tra (Checklist)', default_folder: '/05-testing-qa' },
        { id: 'uat_report', group_id: '05-testing-qa', label_en: 'UAT Report', label_vi: 'Báo cáo UAT', default_folder: '/05-testing-qa' },
        { id: 'user_guide', group_id: '06-user-guide', label_en: 'User Guide', label_vi: 'Hướng dẫn người dùng', default_folder: '/06-user-guide' },
        { id: 'admin_guide', group_id: '06-user-guide', label_en: 'Admin Guide', label_vi: 'Hướng dẫn quản trị', default_folder: '/06-user-guide' },
        { id: 'onboarding_guide', group_id: '06-user-guide', label_en: 'Onboarding Guide', label_vi: 'Tài liệu hội nhập (Onboarding)', default_folder: '/06-user-guide' },
        { id: 'faq', group_id: '06-user-guide', label_en: 'FAQ', label_vi: 'Câu hỏi thường gặp (FAQ)', default_folder: '/06-user-guide' },
        { id: 'runbook', group_id: '07-operations', label_en: 'Runbook', label_vi: 'Sổ tay vận hành (Runbook)', default_folder: '/07-operations' },
        { id: 'deployment_guide', group_id: '07-operations', label_en: 'Deployment Guide', label_vi: 'Hướng dẫn triển khai', default_folder: '/07-operations' },
        { id: 'release_notes', group_id: '07-operations', label_en: 'Release Notes', label_vi: 'Ghi chú phát hành', default_folder: '/07-operations' },
        { id: 'security_policy', group_id: '08-security-compliance', label_en: 'Security Policy', label_vi: 'Chính sách bảo mật', default_folder: '/08-security-compliance' },
        { id: 'audit_report', group_id: '08-security-compliance', label_en: 'Audit Report', label_vi: 'Báo cáo kiểm toán / đánh giá', default_folder: '/08-security-compliance' },
        { id: 'project_plan', group_id: '09-project-management', label_en: 'Project Plan', label_vi: 'Kế hoạch dự án', default_folder: '/09-project-management' },
        { id: 'meeting_notes', group_id: '09-project-management', label_en: 'Meeting Notes', label_vi: 'Biên bản họp (MOM)', default_folder: '/09-project-management' },
        { id: 'handover', group_id: '09-project-management', label_en: 'Handover', label_vi: 'Tài liệu bàn giao', default_folder: '/09-project-management' },
        { id: 'qa_log', group_id: '10-client-qa', label_en: 'Q&A Log', label_vi: 'Nhật ký hỏi đáp (Q&A)', default_folder: '/10-client-qa' },
        { id: 'clarification', group_id: '10-client-qa', label_en: 'Clarification', label_vi: 'Làm rõ yêu cầu', default_folder: '/10-client-qa' },
        { id: 'client_decision', group_id: '10-client-qa', label_en: 'Client Decision', label_vi: 'Quyết định của khách hàng', default_folder: '/10-client-qa' },
        { id: 'general', group_id: '11-general', label_en: 'General', label_vi: 'Tài liệu chung', default_folder: '/11-general' }
    ],
    aliases: { spec: 'tech_spec' }
});

// ---------------------------------------------------------------------------
// 5-Phase Live SSE Constants (scanning -> classifying -> parsing -> indexing -> done)
// ---------------------------------------------------------------------------

const DOC_BUILD_STEPS = [
    { key: 'scanning', label_vi: 'Quét file', label_en: 'Scanning', num: '1' },
    { key: 'classifying', label_vi: 'Phân loại', label_en: 'Classifying', num: '2' },
    { key: 'parsing', label_vi: 'Phân tích', label_en: 'Parsing', num: '3' },
    { key: 'indexing', label_vi: 'Lập chỉ mục', label_en: 'Indexing', num: '4' },
    { key: 'done', label_vi: 'Hoàn tất', label_en: 'Done', num: '5' }
];

const PHASE_TO_STEP_INDEX = {
    queued: 0,
    scan: 0,
    scanning: 0,
    classify: 1,
    classifying: 1,
    parse: 2,
    parsing: 2,
    index: 3,
    indexing: 3,
    persisting: 3,
    done: 4,
    completed: 4
};

const PHASE_LABELS = {
    queued: { vi: 'Đang chờ trong hàng đợi...', en: 'Queued...' },
    scanning: { vi: 'Đang quét thư mục tài liệu Server...', en: 'Scanning server document folder...' },
    classifying: { vi: 'Đang phân loại theo 11 nhóm Taxonomy...', en: 'Classifying into 11 taxonomy folders...' },
    parsing: { vi: 'Đang trích xuất & phân tích nội dung...', en: 'Parsing document contents...' },
    indexing: { vi: 'Đang lưu phiên bản & lập chỉ mục KB...', en: 'Saving versions & indexing KB...' },
    done: { vi: 'Hoàn tất Build & Sync Tài liệu', en: 'Document Build & Sync Completed' },
    failed: { vi: 'Build tài liệu thất bại', en: 'Document build failed' },
    cancelled: { vi: 'Đã dừng tiến trình Build tài liệu', en: 'Document build cancelled' },
    cancelling: { vi: 'Đang gửi yêu cầu dừng an toàn...', en: 'Cancelling safely...' }
};

const ACTIVE_STATUSES = new Set(['queued', 'running', 'cancelling']);
const TERMINAL_STATUSES = new Set(['done', 'completed', 'failed', 'cancelled']);

// ---------------------------------------------------------------------------
// Inline Air-Gap SVG Icons (Zero External URLs / Zero CDN)
// ---------------------------------------------------------------------------

const ICONS = {
    server: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M3.5 3A1.5 1.5 0 0 0 2 4.5v3A1.5 1.5 0 0 0 3.5 9h13A1.5 1.5 0 0 0 18 7.5v-3A1.5 1.5 0 0 0 16.5 3h-13ZM5 6.75a.75.75 0 1 1 0-1.5.75.75 0 0 1 0 1.5ZM3.5 11A1.5 1.5 0 0 0 2 12.5v3A1.5 1.5 0 0 0 3.5 17h13a1.5 1.5 0 0 0 1.5-1.5v-3A1.5 1.5 0 0 0 16.5 11h-13ZM5 14.75a.75.75 0 1 1 0-1.5.75.75 0 0 1 0 1.5Z"/></svg>',
    folder: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M2 5.5A1.5 1.5 0 0 1 3.5 4h4.17a1.5 1.5 0 0 1 1.06.44l1.12 1.12c.28.28.66.44 1.06.44H16.5A1.5 1.5 0 0 1 18 7.5v7A1.5 1.5 0 0 1 16.5 16h-13A1.5 1.5 0 0 1 2 14.5v-9Z"/></svg>',
    sync: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M15.312 11.424a5.5 5.5 0 0 1-9.201 2.466l-.312-.311h2.433a.75.75 0 0 0 0-1.5H3.989a.75.75 0 0 0-.75.75v4.242a.75.75 0 0 0 1.5 0v-2.43l.31.31a7 7 0 0 0 11.712-3.138.75.75 0 0 0-1.449-.39Zm-10.624-2.85a5.5 5.5 0 0 1 9.201-2.465l.312.31H11.77a.75.75 0 0 0 0 1.5h4.243a.75.75 0 0 0 .75-.75V2.927a.75.75 0 0 0-1.5 0v2.43l-.31-.31A7 7 0 0 0 3.239 8.188a.75.75 0 1 0 1.449.386Z" clip-rule="evenodd"/></svg>',
    sliders: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M10 3.75a2 2 0 1 0-3.873.7H3.75a.75.75 0 0 0 0 1.5h2.377a2 2 0 0 0 3.873 0h6.25a.75.75 0 0 0 0-1.5H10a2 2 0 0 0 0-.7Zm-6.25 6.5a.75.75 0 0 0 0 1.5h6.25a2 2 0 1 0 3.873 0h2.377a.75.75 0 0 0 0-1.5h-2.377a2 2 0 0 0-3.873 0H3.75Zm0 4.5a.75.75 0 0 0 0 1.5h2.377a2 2 0 1 0 3.873 0h6.25a.75.75 0 0 0 0-1.5H10a2 2 0 0 0-3.873 0H3.75Z"/></svg>',
    close: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/></svg>',
    warn: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M8.485 2.495c.673-1.167 2.357-1.167 3.03 0l6.28 10.875c.673 1.167-.17 2.625-1.516 2.625H3.72c-1.347 0-2.189-1.458-1.515-2.625L8.485 2.495ZM10 6a.75.75 0 0 1 .75.75v3.5a.75.75 0 0 1-1.5 0v-3.5A.75.75 0 0 1 10 6Zm0 9a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clip-rule="evenodd"/></svg>',
    check: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M16.704 4.153a.75.75 0 0 1 .143 1.052l-8 10.5a.75.75 0 0 1-1.127.075l-4.5-4.5a.75.75 0 0 1 1.06-1.06l3.894 3.893 7.48-9.817a.75.75 0 0 1 1.05-.143Z" clip-rule="evenodd"/></svg>',
    play: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M6.3 2.84A1.5 1.5 0 0 0 4 4.11v11.78a1.5 1.5 0 0 0 2.3 1.27l9.344-5.891a1.5 1.5 0 0 0 0-2.538L6.3 2.841Z"/></svg>',
    stop: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><rect x="4" y="4" width="12" height="12" rx="1.5"/></svg>',
    up: '<svg class="dbp-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M10 15a.75.75 0 0 1-.75-.75V7.612L6.29 10.77a.75.75 0 0 1-1.08-1.04l4.25-4.5a.75.75 0 0 1 1.08 0l4.25 4.5a.75.75 0 1 1-1.08 1.04l-2.96-3.158v6.638A.75.75 0 0 1 10 15Z" clip-rule="evenodd"/></svg>'
};

// ---------------------------------------------------------------------------
// Module Runtime State
// ---------------------------------------------------------------------------

let cachedTaxonomy = null;
const stripRegistry = new Set(); // Active toolbar strip instances for live refresh sync

const modalState = {
    projectId: 'default',
    account: null,
    sourceId: '',
    branch: 'main',
    taxonomy: null,
    onComplete: null,
    onTargetsChanged: null,

    targets: [],
    activeTargetId: '',
    loadingTargets: false,

    roots: [],
    activeRootId: '',
    activeRootLabel: '',
    boundDocsRelPath: '',
    loadingRoots: false,
    unconfigured: false,
    unconfiguredMessage: '',
    unbound: false,
    unboundMessage: '',
    rootsError: '',

    currentRelPath: '',
    parentRelPath: null,
    breadcrumbs: [],
    directories: [],
    dirFilter: '',
    dirTruncated: false,
    loadingBrowse: false,
    browseError: '',

    recursive: true,
    folderMode: 'taxonomy',
    saveTarget: true,
    targetDisplayName: '',

    folderSettings: {
        expanded: true,
        loading: false,
        loaded: false,
        saving: false,
        dirty: false,
        readOnly: false,
        readOnlyReason: '',
        error: '',
        statusMsg: '',
        strictFixedDocFolders: true,
        folderMapping: {},
        taxonomyGroups: [],
        draftPattern: '',
        draftGroup: '02-design'
    },

    scanning: false,
    hasScanned: false,
    scannedRelPath: '',
    scanError: '',
    scanStats: {
        totalScanned: 0,
        supportedCount: 0,
        skippedSymlinks: 0,
        skippedSensitive: 0,
        truncated: false,
        maxFiles: 0,
        returnedFiles: 0
    },
    files: [],
    expandedGroups: new Set(),
    previewSearch: '',
    previewSyncFilter: '',

    submitting: false,
    submitError: ''
};

const liveState = {
    jobId: null,
    projectId: '',
    targetId: '',
    relPath: '',
    branch: 'main',
    status: 'idle', // idle | queued | running | cancelling | cancelled | done | failed
    phase: 'queued',
    phaseLabel: '',
    progressPct: 0,
    totalFiles: 0,
    processedFiles: 0,
    currentFile: '',
    importedCount: 0,
    updatedCount: 0,
    skippedCount: 0,
    errorCount: 0,
    skippedSymlinks: 0,
    skippedSensitive: 0,
    errorCode: '',
    errorDetail: '',
    startedAtMs: null,
    durationMs: null,
    logs: [],
    logFilter: 'all', // all | warn | error
    showConsole: true,
    cancelling: false,
    lastEventId: '',
    lastNonKeepaliveAt: 0,
    idleHintShown: false,
    fallbackPolling: false,
    abortController: null,
    reconnectTimer: null,
    pollTimer: null,
    watchdogTimer: null,
    streamGeneration: 0,
    onComplete: null,
    onStateChange: null
};

let docLifecycleListenersBound = false;
let docContextUnsub = null;

// ---------------------------------------------------------------------------
// Locale, Formatting & Utility Helpers
// ---------------------------------------------------------------------------

function getLocale() {
    const i18nLoc = (typeof window !== 'undefined' && window.PB_I18N && typeof window.PB_I18N.getLocale === 'function')
        ? window.PB_I18N.getLocale()
        : '';
    let stored = '';
    try {
        stored = typeof localStorage !== 'undefined' ? (localStorage.getItem('pb_locale') || '') : '';
    } catch (_) {
        stored = '';
    }
    const raw = i18nLoc || stored || 'vi';
    return String(raw).toLowerCase().startsWith('en') ? 'en' : 'vi';
}

function t(viText, enText) {
    return getLocale() === 'en' ? enText : viText;
}

function formatNumber(n) {
    const num = Number(n);
    if (!Number.isFinite(num)) return '0';
    return num.toLocaleString('en-US');
}

function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return '0 B';
    if (n < 1024) return `${Math.round(n)} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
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
    if (!ts) return t('Chưa sync', 'Never synced');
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

function resolveAccount(explicitAccount = null) {
    if (explicitAccount && typeof explicitAccount === 'object') return explicitAccount;
    if (typeof PBWorkbench.getAccount === 'function') {
        return PBWorkbench.getAccount();
    }
    return null;
}

function resolveProjectId(explicitProjectId = '') {
    const clean = String(explicitProjectId || '').trim();
    if (clean) return clean;
    if (typeof PBWorkbench.getContext === 'function') {
        const ctx = PBWorkbench.getContext();
        if (ctx?.projectId) return String(ctx.projectId).trim();
    }
    return 'default';
}

function resolveBranch(explicitBranch = '') {
    const clean = String(explicitBranch || '').trim();
    if (clean) return clean;
    if (typeof PBWorkbench.getContext === 'function') {
        const ctx = PBWorkbench.getContext();
        if (ctx?.branch) return String(ctx.branch).trim();
    }
    return 'main';
}

/**
 * Resolve the user's effective membership role for a specific project:
 * `'admin' | 'lead' | 'member' | 'kb_reader' | 'doc_reader' | ''`.
 */
export function getEffectiveProjectMembershipRole(account, projectId = '') {
    const acc = resolveAccount(account);
    if (!acc || typeof acc !== 'object') return '';
    const caps = normalizeCapabilities(acc.capabilities ?? acc.effective_capabilities);
    const role = String(acc.role || '').trim().toLowerCase();
    if (role === 'admin' || caps.includes('*')) return 'admin';

    const pid = resolveProjectId(projectId);
    const memberships = acc.project_memberships;
    if (memberships && typeof memberships === 'object' && pid) {
        if (Object.prototype.hasOwnProperty.call(memberships, pid)) {
            return String(memberships[pid] || '').trim().toLowerCase();
        }
        const pidLower = pid.toLowerCase();
        for (const [k, v] of Object.entries(memberships)) {
            if (String(k || '').trim().toLowerCase() === pidLower) {
                return String(v || '').trim().toLowerCase();
            }
        }
    }
    return '';
}

/**
 * Capability + Scoped Membership Gate for Server Document Build & Sync UI.
 * Returns false when user lacks `docs:import_server`, is `portal:only`,
 * or holds read-only `kb_reader` / `doc_reader` membership on the active project.
 */
export function canImportServerDocs(account, projectId = '') {
    const acc = resolveAccount(account);
    if (!acc || typeof acc !== 'object') return false;

    const caps = normalizeCapabilities(acc.capabilities ?? acc.effective_capabilities);
    if (caps.includes('portal:only')) return false;

    const membershipRole = getEffectiveProjectMembershipRole(acc, projectId);
    if (membershipRole === 'admin') return true;
    if (membershipRole === 'kb_reader' || membershipRole === 'doc_reader') return false;
    if (membershipRole === 'lead') return true;

    return caps.includes('docs:import_server');
}

function isAdminUser(account = null) {
    return getEffectiveProjectMembershipRole(account) === 'admin';
}

const FOLDER_SETTINGS_BLOCKED_ROLES = new Set(['client', 'auditor', 'trainee', 'kb_reader', 'doc_reader']);

/**
 * Capability + Scoped Membership Gate for saving per-project document folder settings
 * (`PUT /sources/doc-build/folder-settings`). Mirrors backend `_require_folder_settings_manager`.
 */
export function canManageDocFolderSettings(account, projectId = '') {
    const acc = resolveAccount(account);
    if (!acc || typeof acc !== 'object') return false;

    const caps = normalizeCapabilities(acc.capabilities ?? acc.effective_capabilities);
    if (caps.includes('portal:only')) return false;

    const role = String(acc.role || '').trim().toLowerCase();
    const membershipRole = getEffectiveProjectMembershipRole(acc, projectId);
    if (role === 'admin' || membershipRole === 'admin' || caps.includes('*')) return true;

    const persona = String(acc.primary_persona || '').trim().toLowerCase();
    const preset = String(acc.role_preset || '').trim().toLowerCase();
    if (
        FOLDER_SETTINGS_BLOCKED_ROLES.has(membershipRole)
        || FOLDER_SETTINGS_BLOCKED_ROLES.has(persona)
        || FOLDER_SETTINGS_BLOCKED_ROLES.has(preset)
    ) {
        return false;
    }

    if (role === 'reader' || role === 'viewer') return false;
    if (membershipRole === 'lead') return true;
    return caps.includes('docs:manage_folders');
}

// ---------------------------------------------------------------------------
// Idempotent Stylesheet Injection
// ---------------------------------------------------------------------------

export function ensureDocBuildPanelStyles() {
    if (typeof document === 'undefined' || !document.head) return;
    if (document.getElementById(STYLE_LINK_ID)) return;
    const existing = document.querySelector(`link[rel="stylesheet"][href="${STYLE_HREF}"]`);
    if (existing) {
        if (!existing.id) existing.id = STYLE_LINK_ID;
        return;
    }
    const link = document.createElement('link');
    link.id = STYLE_LINK_ID;
    link.rel = 'stylesheet';
    link.href = STYLE_HREF;
    document.head.appendChild(link);
}

// ---------------------------------------------------------------------------
// Taxonomy Normalization & Role/Group Helpers
// ---------------------------------------------------------------------------

function normalizeTaxonomy(raw) {
    const src = raw && Array.isArray(raw.groups) && raw.groups.length > 0 ? raw : DEFAULT_DOC_TAXONOMY;
    const groups = src.groups.map((g, idx) => ({
        id: String(g.id || ''),
        folder_path: String(g.folder_path || `/${g.id || ''}`),
        label_en: String(g.label_en || g.label || g.id || ''),
        label_vi: String(g.label_vi || g.label_en || g.id || ''),
        sort_order: Number(g.sort_order ?? idx + 1),
        roles: Array.isArray(g.roles) ? g.roles.map((r) => String(r)) : []
    })).filter((g) => g.id);

    const types = Array.isArray(src.types) && src.types.length > 0
        ? src.types.map((item) => ({
            id: String(item.id || ''),
            group_id: String(item.group_id || '11-general'),
            label_en: String(item.label_en || item.id || ''),
            label_vi: String(item.label_vi || item.label_en || item.id || ''),
            default_folder: String(item.default_folder || `/${item.group_id || '11-general'}`)
        })).filter((item) => item.id)
        : DEFAULT_DOC_TAXONOMY.types.slice();

    const aliases = (src.aliases && typeof src.aliases === 'object')
        ? { ...src.aliases }
        : { ...DEFAULT_DOC_TAXONOMY.aliases };

    const groupById = new Map();
    groups.forEach((g) => groupById.set(g.id, g));

    const roleToGroup = new Map();
    types.forEach((item) => roleToGroup.set(item.id, item.group_id));
    groups.forEach((g) => {
        g.roles.forEach((r) => {
            if (!roleToGroup.has(r)) roleToGroup.set(r, g.id);
        });
    });
    Object.entries(aliases).forEach(([alias, target]) => {
        roleToGroup.set(alias, roleToGroup.get(target) || '03-architecture');
    });

    return { groups, types, aliases, groupById, roleToGroup };
}

function resolveDocGroup(docRole, taxonomyObj = null) {
    const tax = taxonomyObj?.roleToGroup ? taxonomyObj : normalizeTaxonomy(taxonomyObj || cachedTaxonomy);
    const key = String(docRole || '').trim().toLowerCase();
    if (!key) return '11-general';
    return tax.roleToGroup.get(key) || '11-general';
}

function buildRoleSelectOptionsHtml(selectedRole, taxonomyObj = null) {
    const tax = taxonomyObj?.groups ? taxonomyObj : normalizeTaxonomy(taxonomyObj || cachedTaxonomy);
    const locale = getLocale();
    const sel = String(selectedRole || 'general').trim().toLowerCase() || 'general';
    const parts = [];
    let matched = false;

    tax.groups.forEach((group) => {
        const gLabel = locale === 'en' ? group.label_en : group.label_vi;
        const optgroupLabel = `${group.id} · ${gLabel}`;
        const groupTypes = tax.types.filter((item) => item.group_id === group.id);
        const roleOpts = groupTypes.map((item) => {
            const isSel = item.id === sel;
            if (isSel) matched = true;
            const label = locale === 'en' ? item.label_en : item.label_vi;
            return `<option value="${esc(item.id)}"${isSel ? ' selected' : ''}>${esc(label)} (${esc(item.id)})</option>`;
        });
        if (roleOpts.length > 0) {
            parts.push(`<optgroup label="${esc(optgroupLabel)}">${roleOpts.join('')}</optgroup>`);
        }
    });

    if (sel && !matched) {
        parts.unshift(`<option value="${esc(sel)}" selected>${esc(sel)}</option>`);
    }
    return parts.join('');
}

async function loadTaxonomy(passedTaxonomy = null) {
    if (passedTaxonomy && Array.isArray(passedTaxonomy.groups) && passedTaxonomy.groups.length > 0) {
        cachedTaxonomy = normalizeTaxonomy(passedTaxonomy);
        return cachedTaxonomy;
    }
    if (cachedTaxonomy) return cachedTaxonomy;
    try {
        const data = await PBWorkbench.apiJson('/sources/taxonomy');
        if (data && Array.isArray(data.groups) && data.groups.length > 0) {
            cachedTaxonomy = normalizeTaxonomy(data);
            return cachedTaxonomy;
        }
    } catch (_) {
        // Silent air-gap fallback to built-in 11-group taxonomy
    }
    cachedTaxonomy = normalizeTaxonomy(DEFAULT_DOC_TAXONOMY);
    return cachedTaxonomy;
}

// ---------------------------------------------------------------------------
// API Helpers & Error Parsing (503 / 403 project_workspace_not_bound / 409)
// ---------------------------------------------------------------------------

async function parseErrorInfo(resOrErr, fallbackMsg = 'Yêu cầu thất bại') {
    let status = 0;
    let payload = null;
    let message = '';
    let code = '';
    let activeJobId = '';

    if (resOrErr && typeof resOrErr.status === 'number' && typeof resOrErr.json === 'function') {
        status = resOrErr.status;
        try {
            const cloned = typeof resOrErr.clone === 'function' ? resOrErr.clone() : resOrErr;
            payload = await cloned.json();
        } catch (_) {
            payload = null;
        }
    } else if (resOrErr) {
        status = Number(resOrErr.status || resOrErr.response?.status || 0);
        message = resOrErr.message ? String(resOrErr.message) : '';
        if (resOrErr.response && typeof resOrErr.response.clone === 'function') {
            try {
                payload = await resOrErr.response.clone().json();
            } catch (_) {
                payload = null;
            }
        }
    }

    if (payload && typeof payload === 'object') {
        const detail = payload.detail;
        code = String(payload.error_code || payload.code || payload.error || '');
        activeJobId = String(payload.active_job_id || '');
        if (typeof detail === 'string') {
            message = message || detail;
            if (!code && (detail === 'workspace_root_unconfigured' || detail === 'project_workspace_not_bound' || detail === 'build_lock_conflict')) {
                code = detail;
            }
        } else if (detail && typeof detail === 'object') {
            code = code || String(detail.error || detail.code || detail.error_code || '');
            message = String(detail.message || detail.detail || detail.error || message || '');
            activeJobId = activeJobId || String(detail.active_job_id || '');
        }
        if (!message) {
            message = String(payload.message || payload.error || '');
        }
    }

    if (!message) {
        message = `${fallbackMsg}${status ? ` (HTTP ${status})` : ''}`;
    }

    const hay = `${code} ${message}`.toLowerCase();
    const isUnconfigured = status === 503
        || hay.includes('workspace_root_unconfigured')
        || hay.includes('workspace_root_not_configured');
    const isUnbound = (status === 403 && hay.includes('project_workspace_not_bound'))
        || code === 'project_workspace_not_bound';
    const isConflict = status === 409 || hay.includes('build_lock_conflict');

    return { status, code, message, activeJobId, isUnconfigured, isUnbound, isConflict, payload };
}

function renderWorkspaceNotBoundNotice(detailMsg = '', compact = false) {
    const adminAction = isAdminUser()
        ? `<button type="button" class="dbp-btn dbp-btn-secondary dbp-btn-xs" data-dbp-nav-projects="1">${esc(t('Mở /app/workspace/projects', 'Open /app/workspace/projects'))}</button>`
        : '';

    return `
        <div class="dbp-banner dbp-banner-warn" role="status">
            ${ICONS.warn}
            <div class="dbp-banner-body">
                <div class="dbp-banner-title">
                    ${esc(t(
                        'Dự án chưa được gắn thư mục Workspace (project_workspace_not_bound)',
                        'Project Workspace Not Bound (project_workspace_not_bound)'
                    ))}
                </div>
                <p class="dbp-banner-desc">
                    ${esc(t(
                        'Chế độ cô lập thư mục theo dự án đang bật. Quản trị viên (Admin) cần gắn thư mục cho dự án tại',
                        'Per-project workspace isolation is active. An Administrator must bind this project folder in'
                    ))}
                    <code>/app/workspace/projects</code>
                    ${esc(t('trước khi duyệt hoặc đồng bộ tài liệu từ Server.', 'before browsing or syncing server documents.'))}
                </p>
                ${!compact && detailMsg ? `<div class="dbp-strip-meta">${esc(detailMsg)}</div>` : ''}
            </div>
            ${adminAction}
        </div>
    `;
}

function renderWorkspaceUnconfiguredNotice(detailMsg = '') {
    return `
        <div class="dbp-banner dbp-banner-warn" role="status">
            ${ICONS.warn}
            <div class="dbp-banner-body">
                <div class="dbp-banner-title">
                    ${esc(t('Chưa cấu hình Workspace Root trên Server (503)', 'Server Workspace Root Not Configured (503)'))}
                </div>
                <p class="dbp-banner-desc">
                    ${esc(t(
                        'Quản trị viên cần thiết lập biến môi trường',
                        'An Administrator must configure'
                    ))}
                    <code>PB_PROJECT_WORKSPACE_ROOT</code>
                    ${esc(t('trong tệp .env và khởi động lại ProjectBrain.', 'in .env and restart ProjectBrain.'))}
                </p>
                ${detailMsg ? `<div class="dbp-strip-meta">${esc(detailMsg)}</div>` : ''}
            </div>
        </div>
    `;
}

function navigateToWorkspaceProjects() {
    if (typeof PBWorkbench.navigateTo === 'function') {
        PBWorkbench.navigateTo('/app/workspace/projects');
        return;
    }
    if (typeof window !== 'undefined' && window.location) {
        window.location.href = '/app/workspace/projects';
    }
}

export async function fetchDocBuildTargets(projectId) {
    const pid = resolveProjectId(projectId);
    const qs = new URLSearchParams({ project_id: pid });
    const res = await PBWorkbench.apiFetch(`/sources/doc-build/targets?${qs.toString()}`, { method: 'GET' });
    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Không thể tải danh sách nguồn tài liệu đã lưu', 'Failed to load saved document targets'));
        const err = new Error(info.message);
        err.info = info;
        err.status = info.status;
        throw err;
    }
    const data = await res.json();
    const list = Array.isArray(data) ? data : (Array.isArray(data?.targets) ? data.targets : []);
    return { targets: list, raw: data };
}

export async function fetchDocFolderSettings(projectId) {
    const pid = resolveProjectId(projectId);
    const qs = new URLSearchParams({ project_id: pid });
    const res = await PBWorkbench.apiFetch(`/sources/doc-build/folder-settings?${qs.toString()}`, { method: 'GET' });
    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Không thể tải cấu hình thư mục dự án', 'Failed to load project folder settings'));
        const err = new Error(info.message);
        err.info = info;
        err.status = info.status;
        throw err;
    }
    return res.json();
}

export async function saveDocFolderSettings({ projectId, strictFixedDocFolders, folderMapping } = {}) {
    const pid = resolveProjectId(projectId);
    const payload = {
        project_id: pid,
        strict_fixed_doc_folders: Boolean(strictFixedDocFolders),
        folder_mapping: (folderMapping && typeof folderMapping === 'object') ? { ...folderMapping } : {}
    };
    const res = await PBWorkbench.apiFetch('/sources/doc-build/folder-settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Không thể lưu cấu hình thư mục dự án', 'Failed to save project folder settings'));
        const err = new Error(info.message);
        err.info = info;
        err.status = info.status;
        throw err;
    }
    return res.json();
}

export async function runDocBuildPreview(params = {}) {
    const payload = {
        project_id: resolveProjectId(params.projectId || params.project_id),
        root_id: String(params.rootId || params.root_id || 'primary'),
        rel_path: String(params.relPath ?? params.rel_path ?? ''),
        branch: resolveBranch(params.branch),
        source_id: params.sourceId || params.source_id || null,
        folder_mode: String(params.folderMode || params.folder_mode || 'taxonomy'),
        recursive: params.recursive !== false
    };
    const res = await PBWorkbench.apiFetch('/sources/doc-build/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Dry-Run Preview thất bại', 'Dry-run preview failed'));
        const err = new Error(info.message);
        err.info = info;
        err.status = info.status;
        throw err;
    }
    return res.json();
}

// ---------------------------------------------------------------------------
// 5-Phase Live SSE Engine (Header/Cookie Auth Only — zero query-string token)
// ---------------------------------------------------------------------------

function normalizeStepIndex(phase) {
    const key = String(phase || 'queued').trim().toLowerCase();
    return Object.prototype.hasOwnProperty.call(PHASE_TO_STEP_INDEX, key)
        ? PHASE_TO_STEP_INDEX[key]
        : 0;
}

function getPhaseLabel(phase, customLabel = '') {
    if (customLabel && String(customLabel).trim()) return String(customLabel).trim();
    const key = String(phase || 'queued').trim().toLowerCase();
    const entry = PHASE_LABELS[key];
    if (entry) return getLocale() === 'en' ? entry.en : entry.vi;
    return key || t('Đang xử lý...', 'Processing...');
}

function normalizeDocJobStatus(rawStatus) {
    const clean = String(rawStatus || '').trim().toLowerCase();
    return clean === 'completed' ? 'done' : clean;
}

function seedLiveStateFromJob(job = {}) {
    if (!job || typeof job !== 'object') return;
    const isNewJob = job.job_id && job.job_id !== liveState.jobId;
    if (isNewJob) {
        liveState.logs = [];
        liveState.lastEventId = '';
        liveState.lastNonKeepaliveAt = Date.now();
        liveState.idleHintShown = false;
        liveState.startedAtMs = null;
        liveState.durationMs = null;
        liveState.errorCode = '';
        liveState.errorDetail = '';
        liveState.cancelling = false;
    }
    if (job.job_id) liveState.jobId = String(job.job_id);
    if (job.project_id) liveState.projectId = String(job.project_id);
    if (job.target_id !== undefined) liveState.targetId = String(job.target_id || '');
    if (job.rel_path !== undefined) liveState.relPath = String(job.rel_path || '');
    if (job.branch !== undefined) liveState.branch = String(job.branch || 'main');
    if (job.status) liveState.status = normalizeDocJobStatus(job.status);
    if (job.phase) {
        liveState.phase = String(job.phase);
        liveState.phaseLabel = getPhaseLabel(job.phase, job.phase_label || job.label || '');
    }
    if (job.progress_pct !== undefined && job.progress_pct !== null) {
        liveState.progressPct = Math.max(0, Math.min(100, Number(job.progress_pct) || 0));
    }
    if (job.total_files !== undefined) liveState.totalFiles = Number(job.total_files) || 0;
    if (job.processed_files !== undefined) liveState.processedFiles = Number(job.processed_files) || 0;
    if (job.current_file !== undefined) liveState.currentFile = String(job.current_file || '');
    if (job.imported_count !== undefined) liveState.importedCount = Number(job.imported_count) || 0;
    if (job.updated_count !== undefined) liveState.updatedCount = Number(job.updated_count) || 0;
    if (job.skipped_unchanged_count !== undefined) liveState.skippedCount = Number(job.skipped_unchanged_count) || 0;
    else if (job.skipped_count !== undefined) liveState.skippedCount = Number(job.skipped_count) || 0;
    if (job.error_count !== undefined) liveState.errorCount = Number(job.error_count) || 0;
    if (job.skipped_symlinks !== undefined) liveState.skippedSymlinks = Number(job.skipped_symlinks) || 0;
    if (job.skipped_sensitive !== undefined) liveState.skippedSensitive = Number(job.skipped_sensitive) || 0;
    if (job.error_code !== undefined) liveState.errorCode = String(job.error_code || '');
    if (job.error_detail !== undefined) liveState.errorDetail = String(job.error_detail || '');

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
        job.logs_tail.slice(-MAX_CONSOLE_LINES).forEach((entry) => appendLiveLog(entry, true));
    }
}

function appendLiveLog(entry, skipNotify = false) {
    if (!entry) return;
    const rawLevel = String(entry.level || 'info').trim().toLowerCase();
    const level = rawLevel === 'warning' ? 'warn' : (['info', 'warn', 'error'].includes(rawLevel) ? rawLevel : 'info');
    const message = String(entry.message ?? entry.msg ?? entry.text ?? (typeof entry === 'string' ? entry : '')).trim();
    if (!message) return;
    const ts = entry.ts || Math.floor(Date.now() / 1000);
    liveState.logs.push({ ts, level, message });
    if (liveState.logs.length > MAX_CONSOLE_LINES) {
        liveState.logs.splice(0, liveState.logs.length - MAX_CONSOLE_LINES);
    }
    if (!skipNotify) {
        notifyLiveStateChanged();
    }
}

function notifyLiveStateChanged() {
    renderModalLiveSlot();
    stripRegistry.forEach((strip) => {
        if (strip.projectId === liveState.projectId || !liveState.projectId) {
            strip.renderLiveSlot();
        }
    });
    if (typeof liveState.onStateChange === 'function') {
        try {
            liveState.onStateChange({ ...liveState });
        } catch (_) {
            // Keep UI resilient
        }
    }
}

function stopDocFallbackPolling() {
    liveState.fallbackPolling = false;
    if (liveState.pollTimer) {
        clearTimeout(liveState.pollTimer);
        liveState.pollTimer = null;
    }
}

function stopDocIdleWatchdog() {
    if (liveState.watchdogTimer) {
        clearInterval(liveState.watchdogTimer);
        liveState.watchdogTimer = null;
    }
}

function markDocNonKeepaliveActivity() {
    liveState.lastNonKeepaliveAt = Date.now();
    if (liveState.idleHintShown) {
        liveState.idleHintShown = false;
        return true;
    }
    return false;
}

function checkDocIdleWatchdog(generation) {
    if (generation !== liveState.streamGeneration || !liveState.jobId) {
        stopDocIdleWatchdog();
        return;
    }
    if (TERMINAL_STATUSES.has(normalizeDocJobStatus(liveState.status))) {
        stopDocIdleWatchdog();
        return;
    }
    if (typeof document !== 'undefined' && document.hidden) return;
    if (liveState.status === 'running' && liveState.lastNonKeepaliveAt > 0) {
        const idleMs = Date.now() - liveState.lastNonKeepaliveAt;
        if (idleMs > IDLE_HINT_THRESHOLD_MS && !liveState.idleHintShown) {
            liveState.idleHintShown = true;
            notifyLiveStateChanged();
        }
    }
}

function startDocIdleWatchdog(generation) {
    stopDocIdleWatchdog();
    if (generation !== liveState.streamGeneration || !liveState.jobId) return;
    liveState.watchdogTimer = setInterval(() => {
        checkDocIdleWatchdog(generation);
    }, IDLE_WATCHDOG_CHECK_INTERVAL_MS);
}

function handleDocPageHide() {
    disconnectDocBuildJobStream();
}

function handleDocVisibilityChange() {
    if (typeof document === 'undefined' || document.hidden) return;
    const generation = liveState.streamGeneration;
    if (!liveState.jobId || TERMINAL_STATUSES.has(normalizeDocJobStatus(liveState.status))) {
        stopDocFallbackPolling();
        stopDocIdleWatchdog();
        return;
    }
    checkDocIdleWatchdog(generation);
    if (liveState.fallbackPolling && !liveState.pollTimer) {
        runDocFallbackPollTick(liveState.jobId, generation);
    }
}

function ensureDocLifecycleListeners() {
    if (docLifecycleListenersBound) return;
    docLifecycleListenersBound = true;
    if (typeof window !== 'undefined') {
        window.addEventListener('pagehide', handleDocPageHide);
    }
    if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', handleDocVisibilityChange);
    }
    if (PBWorkbench && typeof PBWorkbench.subscribeContext === 'function') {
        docContextUnsub = PBWorkbench.subscribeContext((nextCtx) => {
            const nextPid = String(nextCtx?.projectId || '').trim();
            if (nextPid && liveState.jobId && liveState.projectId && nextPid !== liveState.projectId) {
                disconnectDocBuildJobStream();
            }
        });
    }
}

function getDocProgressSignature() {
    return [
        liveState.status,
        liveState.phase,
        liveState.progressPct,
        liveState.processedFiles,
        liveState.totalFiles,
        liveState.currentFile,
        liveState.importedCount,
        liveState.updatedCount,
        liveState.skippedCount,
        liveState.errorCount,
        liveState.logs.length
    ].join('|');
}

function scheduleNextDocFallbackPoll(jobId, generation) {
    if (!liveState.fallbackPolling || generation !== liveState.streamGeneration) {
        stopDocFallbackPolling();
        return;
    }
    if (TERMINAL_STATUSES.has(normalizeDocJobStatus(liveState.status))) {
        stopDocFallbackPolling();
        return;
    }
    if (typeof document !== 'undefined' && document.hidden) {
        // Visibility-aware: stay paused while hidden; visibilitychange resumes immediately
        return;
    }
    if (liveState.pollTimer) return;
    liveState.pollTimer = setTimeout(() => {
        liveState.pollTimer = null;
        runDocFallbackPollTick(jobId, generation);
    }, FALLBACK_POLL_INTERVAL_MS);
}

async function runDocFallbackPollTick(jobId, generation) {
    if (!liveState.fallbackPolling || generation !== liveState.streamGeneration) {
        stopDocFallbackPolling();
        return;
    }
    if (TERMINAL_STATUSES.has(normalizeDocJobStatus(liveState.status))) {
        stopDocFallbackPolling();
        return;
    }
    if (typeof document !== 'undefined' && document.hidden) {
        return;
    }

    const prevSig = getDocProgressSignature();
    const result = await hydrateDocBuildJob(jobId, { includeStatus: true });
    if (generation !== liveState.streamGeneration) {
        stopDocFallbackPolling();
        return;
    }

    if (result && [401, 403, 404].includes(result.httpStatus)) {
        stopDocFallbackPolling();
        return;
    }

    const job = result?.job || null;
    if (job) {
        const nextStatus = normalizeDocJobStatus(job.status);
        if (TERMINAL_STATUSES.has(nextStatus)) {
            markDocNonKeepaliveActivity();
            handleDocTerminalEvent(nextStatus, job);
            return;
        }
        const nextSig = getDocProgressSignature();
        if (nextSig !== prevSig) {
            if (markDocNonKeepaliveActivity()) {
                notifyLiveStateChanged();
            }
        }
    }

    scheduleNextDocFallbackPoll(jobId, generation);
}

function startDocFallbackPolling(jobId, generation) {
    if (!jobId || generation !== liveState.streamGeneration) return;
    if (TERMINAL_STATUSES.has(normalizeDocJobStatus(liveState.status))) return;
    ensureDocLifecycleListeners();
    if (liveState.fallbackPolling) {
        if (!liveState.pollTimer && !(typeof document !== 'undefined' && document.hidden)) {
            scheduleNextDocFallbackPoll(jobId, generation);
        }
        return;
    }
    liveState.fallbackPolling = true;
    scheduleNextDocFallbackPoll(jobId, generation);
}

export function disconnectDocBuildJobStream() {
    liveState.streamGeneration += 1;
    if (liveState.reconnectTimer) {
        clearTimeout(liveState.reconnectTimer);
        liveState.reconnectTimer = null;
    }
    stopDocFallbackPolling();
    stopDocIdleWatchdog();
    liveState.idleHintShown = false;
    if (liveState.abortController) {
        try {
            liveState.abortController.abort();
        } catch (_) {
            // ignore abort error
        }
        liveState.abortController = null;
    }
}

async function hydrateDocBuildJob(jobId, options = {}) {
    const includeStatus = Boolean(options && options.includeStatus);
    try {
        const res = await PBWorkbench.apiFetch(`/sources/doc-build/jobs/${encodeURIComponent(jobId)}`, { method: 'GET' });
        if (!res.ok) {
            return includeStatus ? { job: null, httpStatus: res.status } : null;
        }
        const job = await res.json();
        if (job && String(job.job_id || '') === String(liveState.jobId || jobId)) {
            seedLiveStateFromJob(job);
            notifyLiveStateChanged();
        }
        return includeStatus ? { job, httpStatus: res.status } : job;
    } catch (_) {
        return includeStatus ? { job: null, httpStatus: 0 } : null;
    }
}

function handleDocSseFrame(eventName, payload, eventId) {
    if (eventId) {
        liveState.lastEventId = String(eventId);
    } else if (payload && payload.seq !== undefined && payload.seq !== null) {
        liveState.lastEventId = String(payload.seq);
    }

    const evt = String(eventName || payload?.event || 'message').trim().toLowerCase();

    if (evt === 'keepalive' || evt === 'ping' || evt === 'heartbeat') {
        return false;
    }

    // Real non-keepalive SSE event received — reset idle watchdog & pause fallback polling
    const clearedIdleHint = markDocNonKeepaliveActivity();
    if (liveState.fallbackPolling) {
        stopDocFallbackPolling();
    }

    if (evt === 'snapshot') {
        seedLiveStateFromJob(payload);
        notifyLiveStateChanged();
        const snapStatus = normalizeDocJobStatus(payload?.status);
        if (TERMINAL_STATUSES.has(snapStatus)) {
            handleDocTerminalEvent(snapStatus, payload);
            return true;
        }
        return false;
    }

    if (evt === 'phase') {
        if (!liveState.startedAtMs) liveState.startedAtMs = Date.now();
        if (liveState.status === 'queued' || liveState.status === 'idle') {
            liveState.status = 'running';
        }
        if (payload?.phase) {
            liveState.phase = String(payload.phase);
            liveState.phaseLabel = getPhaseLabel(payload.phase, payload.label || payload.message || '');
        }
        if (payload?.progress_pct !== undefined) {
            liveState.progressPct = Math.max(0, Math.min(100, Number(payload.progress_pct) || 0));
        }
        notifyLiveStateChanged();
        return false;
    }

    if (evt === 'progress' || evt === 'file_done') {
        if (!liveState.startedAtMs) liveState.startedAtMs = Date.now();
        if (liveState.status === 'queued' || liveState.status === 'idle') {
            liveState.status = 'running';
        }
        seedLiveStateFromJob(payload);
        notifyLiveStateChanged();
        return false;
    }

    if (evt === 'log') {
        appendLiveLog(payload);
        return false;
    }

    if (evt === 'done' || evt === 'completed' || evt === 'failed' || evt === 'cancelled') {
        handleDocTerminalEvent(normalizeDocJobStatus(evt), payload);
        return true;
    }

    if (clearedIdleHint) {
        notifyLiveStateChanged();
    }
    return false;
}

function handleDocTerminalEvent(terminalStatus, payload = {}) {
    disconnectDocBuildJobStream();
    seedLiveStateFromJob(payload);
    liveState.status = terminalStatus;
    liveState.cancelling = false;

    if (terminalStatus === 'done') {
        liveState.phase = 'done';
        liveState.phaseLabel = getPhaseLabel('done');
        liveState.progressPct = 100;
        appendLiveLog({
            level: 'info',
            message: t(
                `Hoàn tất: ${formatNumber(liveState.importedCount)} mới, ${formatNumber(liveState.updatedCount)} cập nhật, ${formatNumber(liveState.skippedCount)} giữ nguyên, ${formatNumber(liveState.errorCount)} lỗi.`,
                `Completed: ${formatNumber(liveState.importedCount)} imported, ${formatNumber(liveState.updatedCount)} updated, ${formatNumber(liveState.skippedCount)} skipped, ${formatNumber(liveState.errorCount)} errors.`
            )
        }, true);
        PBWorkbench.showToast(
            t(
                `Sync tài liệu hoàn tất (${formatNumber(liveState.importedCount)} mới · ${formatNumber(liveState.updatedCount)} đã sửa · ${formatNumber(liveState.skippedCount)} giữ nguyên).`,
                `Document sync completed (${formatNumber(liveState.importedCount)} new · ${formatNumber(liveState.updatedCount)} updated · ${formatNumber(liveState.skippedCount)} unchanged).`
            ),
            liveState.errorCount > 0 ? 'warning' : 'success'
        );
    } else if (terminalStatus === 'failed') {
        liveState.phaseLabel = getPhaseLabel('failed');
        liveState.errorDetail = String(payload?.error_detail || payload?.message || liveState.errorDetail || t('Build tài liệu gặp sự cố.', 'Document build failed.'));
        appendLiveLog({ level: 'error', message: liveState.errorDetail }, true);
        PBWorkbench.showToast(liveState.errorDetail, 'error');
    } else if (terminalStatus === 'cancelled') {
        liveState.phaseLabel = getPhaseLabel('cancelled');
        appendLiveLog({ level: 'warn', message: t('Tiến trình đã được dừng an toàn.', 'Build stopped safely.') }, true);
        PBWorkbench.showToast(t('Đã dừng tiến trình Build tài liệu.', 'Document build cancelled.'), 'warning');
    }

    notifyLiveStateChanged();

    const summary = {
        jobId: liveState.jobId,
        projectId: liveState.projectId,
        targetId: liveState.targetId,
        branch: liveState.branch,
        status: terminalStatus,
        importedCount: liveState.importedCount,
        updatedCount: liveState.updatedCount,
        skippedCount: liveState.skippedCount,
        errorCount: liveState.errorCount,
        raw: payload
    };

    if (terminalStatus === 'done') {
        // Refresh all mounted toolbar strips and modal targets
        stripRegistry.forEach((strip) => {
            if (!liveState.projectId || strip.projectId === liveState.projectId) {
                strip.refreshTargets();
            }
        });
        if (typeof liveState.onComplete === 'function') {
            try {
                liveState.onComplete(summary);
            } catch (_) {
                // Keep UI resilient
            }
        }
        if (typeof modalState.onComplete === 'function' && modalState.onComplete !== liveState.onComplete) {
            try {
                modalState.onComplete(summary);
            } catch (_) {
                // Keep UI resilient
            }
        }
    }
}

async function consumeDocJobSseStream(jobId, generation, attempt = 0) {
    if (generation !== liveState.streamGeneration) return;

    const controller = new AbortController();
    liveState.abortController = controller;

    // Header/cookie auth ONLY — zero query-string auth tokens (INV-BLD-03)
    const headers = {
        Accept: 'text/event-stream',
        ...(liveState.lastEventId ? { 'Last-Event-ID': String(liveState.lastEventId) } : {})
    };
    const url = `/sources/doc-build/jobs/${encodeURIComponent(jobId)}/stream`;
    let sawTerminal = false;

    try {
        const res = await PBWorkbench.apiFetch(url, {
            method: 'GET',
            headers,
            signal: controller.signal
        });

        if (generation !== liveState.streamGeneration) return;

        if (!res.ok) {
            const info = await parseErrorInfo(res, t('Không thể kết nối luồng SSE', 'Failed to connect SSE stream'));
            if ([400, 401, 403, 404].includes(res.status)) {
                appendLiveLog({ level: 'error', message: `SSE (${res.status}): ${info.message}` });
                PBWorkbench.showToast(info.message, 'error');
                return;
            }
            throw new Error(info.message);
        }

        if (!res.body || typeof res.body.getReader !== 'function') {
            throw new Error(t('Trình duyệt không hỗ trợ ReadableStream SSE.', 'Browser does not support ReadableStream SSE.'));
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
            return handleDocSseFrame(evtName, parsed, evtId);
        };

        const processLine = (rawLine) => {
            const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
            if (line === '') return flushFrame();
            if (line.startsWith(':')) return false; // SSE heartbeat keepalive
            const colonIdx = line.indexOf(':');
            const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
            let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
            if (value.startsWith(' ')) value = value.slice(1);

            if (field === 'event') currentEvent = value.trim() || 'message';
            else if (field === 'id' && !value.includes('\0')) currentId = value.trim();
            else if (field === 'data') dataLines.push(value);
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

        buffer += decoder.decode();
        if (buffer.length > 0) {
            for (const rawLine of buffer.split('\n')) {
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
        if (controller.signal.aborted || generation !== liveState.streamGeneration) return;
        appendLiveLog({
            level: 'warn',
            message: t(
                `Mất kết nối luồng SSE (${err?.message || 'network drop'}).`,
                `SSE stream interrupted (${err?.message || 'network drop'}).`
            )
        });
    }

    if (sawTerminal || generation !== liveState.streamGeneration || TERMINAL_STATUSES.has(normalizeDocJobStatus(liveState.status))) {
        return;
    }

    // Start visibility-aware fallback polling whenever SSE disconnects on a non-terminal job
    startDocFallbackPolling(jobId, generation);

    if (attempt < MAX_SSE_RECONNECTS) {
        const nextAttempt = attempt + 1;
        const delayMs = RECONNECT_BASE_DELAY_MS * nextAttempt;
        appendLiveLog({
            level: 'warn',
            message: t(
                `Đang kết nối lại SSE (${nextAttempt}/${MAX_SSE_RECONNECTS}, Last-Event-ID=${liveState.lastEventId || '0'})...`,
                `Reconnecting SSE (${nextAttempt}/${MAX_SSE_RECONNECTS}, Last-Event-ID=${liveState.lastEventId || '0'})...`
            )
        });
        liveState.reconnectTimer = setTimeout(() => {
            liveState.reconnectTimer = null;
            consumeDocJobSseStream(jobId, generation, nextAttempt);
        }, delayMs);
    } else {
        appendLiveLog({
            level: 'warn',
            message: t(
                'Không thể khôi phục kết nối SSE. Chuyển sang chế độ polling định kỳ để theo dõi tiến trình...',
                'Unable to restore SSE stream. Switching to periodic fallback polling for live status...'
            )
        });
        const snap = await hydrateDocBuildJob(jobId);
        if (generation !== liveState.streamGeneration) return;
        const snapStatus = normalizeDocJobStatus(snap?.status);
        if (snap && TERMINAL_STATUSES.has(snapStatus)) {
            handleDocTerminalEvent(snapStatus, snap);
            return;
        }
        startDocFallbackPolling(jobId, generation);
    }
}

export function attachDocBuildJobStream(jobId, options = {}) {
    const cleanId = String(jobId || '').trim();
    if (!cleanId) return;

    disconnectDocBuildJobStream();
    ensureDocLifecycleListeners();
    const generation = liveState.streamGeneration;
    liveState.lastNonKeepaliveAt = Date.now();
    liveState.idleHintShown = false;

    if (typeof options.onComplete === 'function') liveState.onComplete = options.onComplete;
    if (typeof options.onStateChange === 'function') liveState.onStateChange = options.onStateChange;

    if (liveState.jobId !== cleanId) {
        seedLiveStateFromJob({
            job_id: cleanId,
            project_id: resolveProjectId(options.projectId),
            target_id: options.targetId || '',
            rel_path: options.relPath || '',
            branch: resolveBranch(options.branch),
            status: options.status || 'queued',
            phase: options.phase || 'scanning',
            progress_pct: 0
        });
    }
    notifyLiveStateChanged();

    hydrateDocBuildJob(cleanId).then((job) => {
        if (generation !== liveState.streamGeneration) return;
        const hydratedStatus = normalizeDocJobStatus(job?.status);
        if (job && TERMINAL_STATUSES.has(hydratedStatus)) {
            notifyLiveStateChanged();
            return;
        }
        liveState.lastNonKeepaliveAt = Date.now();
        startDocIdleWatchdog(generation);
        consumeDocJobSseStream(cleanId, generation, 0);
    });
}

async function cancelActiveDocBuildJob() {
    if (!liveState.jobId || liveState.cancelling) return;
    if (!canImportServerDocs(null, liveState.projectId)) {
        PBWorkbench.showToast(t('Bạn không có quyền dừng tiến trình này.', 'You lack permission to cancel this job.'), 'warning');
        return;
    }

    liveState.cancelling = true;
    liveState.status = 'cancelling';
    liveState.phaseLabel = getPhaseLabel('cancelling');
    notifyLiveStateChanged();

    try {
        const res = await PBWorkbench.apiFetch(`/sources/doc-build/jobs/${encodeURIComponent(liveState.jobId)}/cancel`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: 'user_cancelled_via_ui' })
        });
        if (!res.ok) {
            const info = await parseErrorInfo(res, t('Không thể dừng tiến trình', 'Failed to cancel job'));
            liveState.cancelling = false;
            PBWorkbench.showToast(info.message, 'error');
            notifyLiveStateChanged();
            return;
        }
        const data = await res.json();
        if (String(data?.status || '').toLowerCase() === 'cancelled') {
            handleDocTerminalEvent('cancelled', data);
        } else {
            appendLiveLog({ level: 'warn', message: t('Đã gửi tín hiệu dừng an toàn.', 'Safe cancellation requested.') });
        }
    } catch (err) {
        liveState.cancelling = false;
        PBWorkbench.showToast(String(err?.message || err), 'error');
        notifyLiveStateChanged();
    }
}

// ---------------------------------------------------------------------------
// 5-Phase Live SSE Progress Strip HTML Renderer (Shared by Toolbar & Modal)
// ---------------------------------------------------------------------------

function renderLiveStepperHtml() {
    const activeIdx = normalizeStepIndex(liveState.phase);
    const status = liveState.status;
    const isEn = getLocale() === 'en';

    return DOC_BUILD_STEPS.map((step, idx) => {
        let cls = 'dbp-step';
        let dotContent = esc(step.num);

        if (status === 'done') {
            cls += ' is-done';
            dotContent = '✓';
        } else if (status === 'failed') {
            if (idx < activeIdx) {
                cls += ' is-done';
                dotContent = '✓';
            } else if (idx === activeIdx) {
                cls += ' is-error';
                dotContent = '✕';
            }
        } else if (status === 'cancelled') {
            if (idx < activeIdx) {
                cls += ' is-done';
                dotContent = '✓';
            } else if (idx === activeIdx) {
                cls += ' is-cancelled';
                dotContent = '!';
            }
        } else if (idx < activeIdx) {
            cls += ' is-done';
            dotContent = '✓';
        } else if (idx === activeIdx) {
            cls += ' is-active';
        }

        const label = isEn ? step.label_en : step.label_vi;
        return `
            <li class="${cls}" data-dbp-step="${esc(step.key)}">
                <span class="dbp-step-dot" aria-hidden="true">${dotContent}</span>
                <span class="dbp-step-label" title="${esc(label)}">${esc(label)}</span>
            </li>
        `;
    }).join('');
}

function renderLiveConsoleLinesHtml() {
    const filter = liveState.logFilter;
    const visible = filter === 'all'
        ? liveState.logs
        : liveState.logs.filter((item) => item.level === filter);

    if (visible.length === 0) {
        return `<div class="dbp-log-line is-info"><span class="dbp-log-msg">${esc(t('Chưa có nhật ký phù hợp bộ lọc.', 'No log entries matching filter.'))}</span></div>`;
    }

    return visible.map((item) => `
        <div class="dbp-log-line is-${esc(item.level)}">
            <span class="dbp-log-ts">${esc(formatTimeShort(item.ts))}</span>
            <span class="dbp-log-level">${esc(item.level.toUpperCase())}</span>
            <span class="dbp-log-msg">${esc(item.message)}</span>
        </div>
    `).join('');
}

function renderLiveProgressStripHtml({ compact = false } = {}) {
    if (!liveState.jobId) return '';

    const status = liveState.status;
    const isActive = ACTIVE_STATUSES.has(status);
    const canCancel = isActive && canImportServerDocs(null, liveState.projectId);
    const dotCls = status === 'done'
        ? ' is-done'
        : (status === 'failed' ? ' is-error' : (status === 'cancelled' || status === 'cancelling' ? ' is-cancelled' : ''));
    const barCls = status === 'done'
        ? ' is-done'
        : (status === 'failed' ? ' is-error' : (status === 'cancelled' ? ' is-cancelled' : ''));
    const pct = Math.max(0, Math.min(100, Math.round(Number(liveState.progressPct) || 0)));
    const phaseText = liveState.phaseLabel || getPhaseLabel(liveState.phase);
    const fileCounter = liveState.totalFiles > 0
        ? `${formatNumber(liveState.processedFiles)}/${formatNumber(liveState.totalFiles)} files`
        : `${formatNumber(liveState.processedFiles)} files`;
    const warnCount = liveState.logs.filter((l) => l.level === 'warn').length;
    const errCount = liveState.logs.filter((l) => l.level === 'error').length;

    return `
        <section class="dbp-live-strip" aria-label="${esc(t('Tiến trình Build Tài liệu trực tiếp', 'Live Document Build Progress'))}">
            <div class="dbp-live-header">
                <div class="dbp-live-title-wrap">
                    <div class="dbp-live-title">
                        <span class="dbp-dot${dotCls}" aria-hidden="true"></span>
                        <span>${esc(t('Tiến trình Sync & Build Tài liệu', 'Live Document Build & Sync'))}</span>
                        <span class="dbp-badge dbp-badge-mono">${esc(fileCounter)}</span>
                    </div>
                    <div class="dbp-live-subtitle" title="${esc(liveState.relPath || liveState.jobId)}">
                        ${liveState.relPath ? `${esc(liveState.relPath)} · ` : ''}${esc(liveState.branch || 'main')} · ${esc(liveState.jobId)}
                    </div>
                </div>
                <div class="dbp-live-actions">
                    ${canCancel ? `
                        <button type="button" class="dbp-btn dbp-btn-danger dbp-btn-xs" data-dbp-live-action="cancel" ${liveState.cancelling ? 'disabled' : ''}>
                            ${ICONS.stop}
                            <span>${esc(liveState.cancelling ? t('Đang dừng...', 'Stopping...') : t('Dừng', 'Cancel'))}</span>
                        </button>
                    ` : ''}
                    ${compact ? `
                        <button type="button" class="dbp-btn dbp-btn-ghost dbp-btn-xs" data-dbp-live-action="toggle-console">
                            ${esc(liveState.showConsole ? t('Ẩn log', 'Hide log') : t('Xem log', 'Show log'))}
                        </button>
                    ` : ''}
                    ${!isActive ? `
                        <button type="button" class="dbp-btn dbp-btn-ghost dbp-btn-xs" data-dbp-live-action="dismiss-live" aria-label="${esc(t('Đóng tiến trình', 'Dismiss progress'))}">
                            ${ICONS.close}
                        </button>
                    ` : ''}
                </div>
            </div>

            <ol class="dbp-stepper" aria-label="${esc(t('5 giai đoạn Build tài liệu', '5 Document Build Phases'))}">
                ${renderLiveStepperHtml()}
            </ol>

            <div class="dbp-progress-wrap">
                <div class="dbp-progress-header">
                    <span class="dbp-progress-phase" role="status" aria-live="polite" title="${esc(phaseText)}">${esc(phaseText)}</span>
                    <span class="dbp-progress-pct">${pct}%</span>
                </div>
                <progress class="dbp-progress-bar${barCls}" max="100" value="${pct}" aria-label="${esc(phaseText)}"></progress>
                <div class="dbp-current-file" title="${esc(liveState.currentFile)}">
                    ${liveState.currentFile ? esc(liveState.currentFile) : '&nbsp;'}
                </div>
            </div>

            ${liveState.status === 'running' && liveState.idleHintShown ? `
                <div class="dbp-banner dbp-banner-info" role="status" aria-live="polite" data-dbp-idle-hint="1">
                    ${ICONS.warn}
                    <div class="dbp-banner-body">
                        <p class="dbp-banner-desc">${esc(t(
                            'Tiến trình vẫn đang chạy (chưa có tiến độ mới hơn 90 giây — có thể đang xử lý tệp lớn). Nếu cần dừng lại an toàn, bạn có thể nhấn nút "Hủy" (Dừng).',
                            'Build is still running (no progress update for > 90s — may be processing a large file). You can click "Cancel" cleanly at any time if needed.'
                        ))}</p>
                    </div>
                </div>
            ` : ''}

            ${liveState.errorDetail ? `
                <div class="dbp-banner dbp-banner-danger" role="alert">
                    ${ICONS.warn}
                    <div class="dbp-banner-body">
                        <div class="dbp-banner-title">${esc(liveState.errorCode || t('Lỗi đồng bộ', 'Sync Error'))}</div>
                        <p class="dbp-banner-desc">${esc(liveState.errorDetail)}</p>
                    </div>
                </div>
            ` : ''}

            <div class="dbp-kpi-row">
                <div class="dbp-kpi-pill is-new">
                    <span class="dbp-kpi-label">${esc(t('Mới (Imported)', 'Imported'))}</span>
                    <span class="dbp-kpi-value">${formatNumber(liveState.importedCount)}</span>
                </div>
                <div class="dbp-kpi-pill is-updated">
                    <span class="dbp-kpi-label">${esc(t('Đã sửa (Updated)', 'Updated'))}</span>
                    <span class="dbp-kpi-value">${formatNumber(liveState.updatedCount)}</span>
                </div>
                <div class="dbp-kpi-pill is-skipped">
                    <span class="dbp-kpi-label">${esc(t('Giữ nguyên', 'Skipped'))}</span>
                    <span class="dbp-kpi-value">${formatNumber(liveState.skippedCount)}</span>
                </div>
                <div class="dbp-kpi-pill is-error">
                    <span class="dbp-kpi-label">${esc(t('Lỗi (Errors)', 'Errors'))}</span>
                    <span class="dbp-kpi-value">${formatNumber(liveState.errorCount)}</span>
                </div>
            </div>

            ${(!compact || liveState.showConsole) ? `
                <div class="dbp-console-toolbar">
                    <div class="dbp-filter-pills" role="group" aria-label="${esc(t('Lọc log', 'Filter logs'))}">
                        <button type="button" class="dbp-filter-pill${liveState.logFilter === 'all' ? ' is-active' : ''}" data-dbp-live-action="filter-log" data-dbp-log-level="all">
                            ${esc(t('Tất cả', 'All'))} (${liveState.logs.length})
                        </button>
                        <button type="button" class="dbp-filter-pill${liveState.logFilter === 'warn' ? ' is-active' : ''}" data-dbp-live-action="filter-log" data-dbp-log-level="warn">
                            ${esc(t('Cảnh báo', 'Warn'))} (${warnCount})
                        </button>
                        <button type="button" class="dbp-filter-pill${liveState.logFilter === 'error' ? ' is-active' : ''}" data-dbp-live-action="filter-log" data-dbp-log-level="error">
                            ${esc(t('Lỗi', 'Error'))} (${errCount})
                        </button>
                    </div>
                </div>
                <div class="dbp-console" role="log" aria-live="polite">
                    ${renderLiveConsoleLinesHtml()}
                </div>
            ` : ''}
        </section>
    `;
}

function handleLiveStripAction(actionEl) {
    const action = actionEl.dataset.dbpLiveAction;
    if (action === 'cancel') {
        cancelActiveDocBuildJob();
        return true;
    }
    if (action === 'toggle-console') {
        liveState.showConsole = !liveState.showConsole;
        notifyLiveStateChanged();
        return true;
    }
    if (action === 'filter-log') {
        liveState.logFilter = actionEl.dataset.dbpLogLevel || 'all';
        notifyLiveStateChanged();
        return true;
    }
    if (action === 'dismiss-live') {
        disconnectDocBuildJobStream();
        liveState.jobId = null;
        liveState.status = 'idle';
        notifyLiveStateChanged();
        return true;
    }
    return false;
}

// ---------------------------------------------------------------------------
// Quick 1-Click Sync Trigger (`triggerQuickDocSync`)
// ---------------------------------------------------------------------------

export async function triggerQuickDocSync(options = {}) {
    const projectId = resolveProjectId(options.projectId);
    const branch = resolveBranch(options.branch);
    const sourceId = String(options.sourceId || '').trim();
    const account = resolveAccount(options.account);

    if (!canImportServerDocs(account, projectId)) {
        PBWorkbench.showToast(
            t('Tài khoản hiện tại không có quyền đồng bộ tài liệu từ Server.', 'Current account lacks permission to sync server documents.'),
            'warning'
        );
        return null;
    }

    let target = options.target || null;
    if (!target && options.targetId) {
        try {
            const { targets } = await fetchDocBuildTargets(projectId);
            target = targets.find((item) => String(item.target_id) === String(options.targetId)) || null;
        } catch (_) {
            target = null;
        }
    }

    if (!target) {
        openDocBuildModal({
            projectId,
            sourceId,
            branch,
            taxonomy: options.taxonomy,
            onComplete: options.onComplete
        });
        return null;
    }

    const body = {
        project_id: projectId,
        target_id: target.target_id,
        branch: String(target.branch || branch || 'main'),
        root_id: String(target.workspace_root_id || 'primary'),
        rel_path: String(target.workspace_rel_path || ''),
        folder_mode: String(target.folder_mode || 'taxonomy')
    };
    if (sourceId) body.source_id = sourceId;

    const res = await PBWorkbench.apiFetch('/sources/doc-build/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
    });

    if (res.status === 409) {
        const info = await parseErrorInfo(res, t('Đang có tiến trình đồng bộ tài liệu đang chạy', 'A document sync job is already active'));
        PBWorkbench.showToast(info.message, 'info');
        if (info.activeJobId) {
            attachDocBuildJobStream(info.activeJobId, {
                projectId,
                targetId: target.target_id,
                relPath: target.workspace_rel_path,
                branch: body.branch,
                onComplete: options.onComplete
            });
            return { job_id: info.activeJobId, attached: true };
        }
        return null;
    }

    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Không thể khởi tạo Sync tài liệu', 'Failed to start document sync'));
        PBWorkbench.showToast(info.message, info.isUnbound || info.isUnconfigured ? 'warning' : 'error');
        const err = new Error(info.message);
        err.info = info;
        throw err;
    }

    const job = await res.json();
    const jobId = String(job?.job_id || '');
    if (jobId) {
        PBWorkbench.showToast(
            t(`Đã bắt đầu đồng bộ nhanh từ "${target.display_name || target.workspace_rel_path || '.'}"...`, `Quick sync started from "${target.display_name || target.workspace_rel_path || '.'}"...`),
            'info'
        );
        attachDocBuildJobStream(jobId, {
            projectId,
            targetId: target.target_id,
            relPath: target.workspace_rel_path || '',
            branch: body.branch,
            status: job.status || 'queued',
            phase: job.phase || 'scanning',
            onComplete: options.onComplete
        });
    }
    return job;
}

// ---------------------------------------------------------------------------
// Component 1: Saved Document Build Target Toolbar Strip
// ---------------------------------------------------------------------------

export function renderDocBuildToolbarStrip(containerEl, options = {}) {
    if (!containerEl || typeof document === 'undefined') {
        return { refresh: async () => {}, triggerQuickSync: async () => {}, openModal: () => {}, destroy: () => {} };
    }

    ensureDocBuildPanelStyles();

    const state = {
        el: containerEl,
        projectId: resolveProjectId(options.projectId),
        sourceId: String(options.sourceId || '').trim(),
        branch: resolveBranch(options.branch),
        account: options.account || null,
        taxonomy: options.taxonomy || null,
        onComplete: typeof options.onComplete === 'function' ? options.onComplete : null,
        onTargetsLoaded: typeof options.onTargetsLoaded === 'function' ? options.onTargetsLoaded : null,
        targets: [],
        selectedTargetId: '',
        loading: false,
        syncing: false,
        unbound: false,
        unboundMessage: '',
        unconfigured: false,
        unconfiguredMessage: '',
        errorMessage: '',
        destroyed: false
    };

    const getActiveTarget = () => {
        if (state.targets.length === 0) return null;
        return state.targets.find((item) => String(item.target_id) === String(state.selectedTargetId)) || state.targets[0];
    };

    const renderLiveSlot = () => {
        if (state.destroyed || !state.el.isConnected) return;
        const slot = state.el.querySelector('.dbp-strip-live-slot');
        if (!slot) return;
        const showForProject = liveState.jobId && (!liveState.projectId || liveState.projectId === state.projectId);
        if (!showForProject) {
            slot.hidden = true;
            slot.innerHTML = '';
            return;
        }
        slot.hidden = false;
        slot.innerHTML = renderLiveProgressStripHtml({ compact: true });
        const consoleBox = slot.querySelector('.dbp-console');
        if (consoleBox) consoleBox.scrollTop = consoleBox.scrollHeight;
    };

    const render = () => {
        if (state.destroyed) return;
        const allowed = canImportServerDocs(state.account, state.projectId);
        if (!allowed) {
            state.el.hidden = true;
            state.el.innerHTML = '';
            return;
        }

        state.el.hidden = false;
        state.el.classList.add('dbp-toolbar-strip');

        if (state.unconfigured) {
            state.el.innerHTML = renderWorkspaceUnconfiguredNotice(state.unconfiguredMessage);
            return;
        }

        if (state.unbound) {
            state.el.innerHTML = renderWorkspaceNotBoundNotice(state.unboundMessage, true);
            return;
        }

        const activeTarget = getActiveTarget();
        const isJobRunning = liveState.jobId
            && (!liveState.projectId || liveState.projectId === state.projectId)
            && ACTIVE_STATUSES.has(liveState.status);

        let infoHtml = '';
        if (state.loading) {
            infoHtml = `
                <span class="dbp-dot is-idle" aria-hidden="true"></span>
                <span class="dbp-strip-label">${esc(t('Đang kiểm tra nguồn tài liệu Server đã lưu...', 'Checking saved server document targets...'))}</span>
            `;
        } else if (state.errorMessage) {
            infoHtml = `
                <span class="dbp-dot is-warn" aria-hidden="true"></span>
                <span class="dbp-strip-meta">${esc(state.errorMessage)}</span>
            `;
        } else if (activeTarget) {
            const pathLabel = activeTarget.workspace_rel_path || activeTarget.display_name || '.';
            const lastSyncText = activeTarget.last_synced_at
                ? formatDateTimeShort(activeTarget.last_synced_at)
                : t('Chưa sync', 'Not synced yet');
            const fileCountText = Number(activeTarget.last_file_count || 0) > 0
                ? ` (${formatNumber(activeTarget.last_file_count)} files)`
                : '';

            const targetSelectorHtml = state.targets.length > 1
                ? `
                    <select class="dbp-select dbp-strip-target-select" data-dbp-strip-select="target" aria-label="${esc(t('Chọn nguồn tài liệu đã lưu', 'Select saved document target'))}">
                        ${state.targets.map((item) => `
                            <option value="${esc(item.target_id)}" ${String(item.target_id) === String(activeTarget.target_id) ? 'selected' : ''}>
                                ${esc(item.display_name || item.workspace_rel_path || item.target_id)}
                            </option>
                        `).join('')}
                    </select>
                `
                : `<span class="dbp-strip-path" title="${esc(pathLabel)}">${esc(pathLabel)}</span>`;

            infoHtml = `
                <span class="dbp-dot ${isJobRunning ? '' : 'is-done'}" aria-hidden="true"></span>
                <span class="dbp-strip-label">${esc(t('Nguồn Server:', 'Server Source:'))}</span>
                ${targetSelectorHtml}
                <span class="dbp-strip-meta">· ${esc(t('Sync gần nhất:', 'Last sync:'))} <strong>${esc(lastSyncText)}</strong>${esc(fileCountText)}</span>
            `;
        } else {
            infoHtml = `
                <span class="dbp-dot is-idle" aria-hidden="true"></span>
                <span class="dbp-strip-label">${esc(t('Nguồn Server:', 'Server Source:'))}</span>
                <span class="dbp-strip-meta">${esc(t('Chưa lưu thư mục tài liệu cho dự án này.', 'No saved document folder configured for this project yet.'))}</span>
            `;
        }

        const quickSyncLabel = isJobRunning
            ? t('Đang Sync Tài liệu...', 'Syncing Documents...')
            : t('Sync nhanh Tài liệu', 'Quick Sync Docs');

        state.el.innerHTML = `
            <div class="dbp-strip-row">
                <div class="dbp-strip-info">${infoHtml}</div>
                <div class="dbp-strip-actions">
                    <button type="button"
                            class="dbp-btn dbp-btn-primary dbp-btn-sm"
                            data-dbp-strip-action="quick-sync"
                            ${state.syncing || isJobRunning ? 'disabled' : ''}>
                        ${ICONS.sync}
                        <span>${esc(quickSyncLabel)}</span>
                    </button>
                    <button type="button"
                            class="dbp-btn dbp-btn-secondary dbp-btn-sm"
                            data-dbp-strip-action="open-modal">
                        ${ICONS.sliders}
                        <span>${esc(t('Cấu hình & Build Tài liệu', 'Configure & Build Docs'))}</span>
                    </button>
                </div>
            </div>
            <div class="dbp-strip-live-slot" hidden></div>
        `;

        renderLiveSlot();
    };

    const refreshTargets = async () => {
        if (state.destroyed) return;
        if (!canImportServerDocs(state.account, state.projectId)) {
            render();
            return;
        }
        state.loading = true;
        state.unbound = false;
        state.unconfigured = false;
        state.errorMessage = '';
        render();

        try {
            const { targets } = await fetchDocBuildTargets(state.projectId);
            state.targets = targets;
            if (targets.length > 0 && !targets.some((item) => String(item.target_id) === String(state.selectedTargetId))) {
                state.selectedTargetId = String(targets[0].target_id || '');
            }
            if (typeof state.onTargetsLoaded === 'function') {
                try { state.onTargetsLoaded(targets); } catch (_) { /* noop */ }
            }
        } catch (err) {
            const info = err?.info || await parseErrorInfo(err);
            if (info.isUnconfigured) {
                state.unconfigured = true;
                state.unconfiguredMessage = info.message;
            } else if (info.isUnbound) {
                state.unbound = true;
                state.unboundMessage = info.message;
            } else if (info.status === 403) {
                state.el.hidden = true;
                state.el.innerHTML = '';
                state.loading = false;
                return;
            } else {
                state.errorMessage = info.message;
            }
        } finally {
            state.loading = false;
            render();
        }
    };

    const runQuickSyncFromStrip = async () => {
        const target = getActiveTarget();
        if (!target) {
            openModalFromStrip();
            return;
        }
        state.syncing = true;
        render();
        try {
            await triggerQuickDocSync({
                projectId: state.projectId,
                sourceId: state.sourceId,
                branch: state.branch,
                account: state.account,
                target,
                taxonomy: state.taxonomy,
                onComplete: (summary) => {
                    refreshTargets();
                    if (typeof state.onComplete === 'function') state.onComplete(summary);
                }
            });
        } catch (err) {
            const info = err?.info || await parseErrorInfo(err);
            if (info.isUnbound) {
                state.unbound = true;
                state.unboundMessage = info.message;
            } else if (info.isUnconfigured) {
                state.unconfigured = true;
                state.unconfiguredMessage = info.message;
            }
        } finally {
            state.syncing = false;
            render();
        }
    };

    const openModalFromStrip = () => {
        const target = getActiveTarget();
        openDocBuildModal({
            projectId: state.projectId,
            sourceId: state.sourceId,
            branch: state.branch,
            targetId: target ? target.target_id : '',
            taxonomy: state.taxonomy,
            onComplete: (summary) => {
                refreshTargets();
                if (typeof state.onComplete === 'function') state.onComplete(summary);
            },
            onTargetsChanged: () => {
                refreshTargets();
            }
        });
    };

    const handleClick = (e) => {
        const navBtn = e.target.closest('[data-dbp-nav-projects]');
        if (navBtn) {
            navigateToWorkspaceProjects();
            return;
        }
        const liveBtn = e.target.closest('[data-dbp-live-action]');
        if (liveBtn) {
            handleLiveStripAction(liveBtn);
            return;
        }
        const actionBtn = e.target.closest('[data-dbp-strip-action]');
        if (!actionBtn) return;
        const action = actionBtn.dataset.dbpStripAction;
        if (action === 'quick-sync') {
            runQuickSyncFromStrip();
        } else if (action === 'open-modal') {
            openModalFromStrip();
        }
    };

    const handleChange = (e) => {
        const sel = e.target.closest('[data-dbp-strip-select="target"]');
        if (sel) {
            state.selectedTargetId = String(sel.value || '');
            render();
        }
    };

    containerEl.addEventListener('click', handleClick);
    containerEl.addEventListener('change', handleChange);

    const entry = {
        get projectId() { return state.projectId; },
        renderLiveSlot,
        refreshTargets
    };
    stripRegistry.add(entry);

    // Initial render & target hydration
    refreshTargets();

    return {
        refresh: refreshTargets,
        triggerQuickSync: runQuickSyncFromStrip,
        openModal: openModalFromStrip,
        destroy: () => {
            state.destroyed = true;
            stripRegistry.delete(entry);
            containerEl.removeEventListener('click', handleClick);
            containerEl.removeEventListener('change', handleChange);
            const modalEl = typeof document !== 'undefined' ? document.getElementById(MODAL_ID) : null;
            const modalOpen = Boolean(modalEl && modalEl.open);
            if (stripRegistry.size === 0 && !modalOpen && !liveState.onStateChange) {
                disconnectDocBuildJobStream();
            }
        }
    };
}

// ---------------------------------------------------------------------------
// Component 2: Unified 2-Column Build & Sync Document Modal
// ---------------------------------------------------------------------------

function attachClosedByFallback(dialog) {
    if (typeof HTMLDialogElement === 'undefined') return;
    if ('closedBy' in HTMLDialogElement.prototype) return;
    if (dialog.dataset.dbpClosedByFallback) return;
    dialog.dataset.dbpClosedByFallback = '1';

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

function ensureModalDialog() {
    if (typeof document === 'undefined') return null;
    ensureDocBuildPanelStyles();
    let dialog = document.getElementById(MODAL_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = MODAL_ID;
        dialog.className = 'dbp-modal';
        dialog.setAttribute('aria-labelledby', 'dbpModalTitle');
        dialog.setAttribute('closedby', 'any');
        document.body.appendChild(dialog);
    }

    if (!dialog.dataset.dbpBound) {
        dialog.dataset.dbpBound = '1';
        attachClosedByFallback(dialog);
        dialog.addEventListener('close', () => {
            dialog.returnValue = '';
        });
        dialog.addEventListener('click', handleModalClick);
        dialog.addEventListener('dblclick', handleModalDblClick);
        dialog.addEventListener('change', handleModalChange);
        dialog.addEventListener('input', handleModalInput);
        dialog.addEventListener('keydown', handleModalKeyDown);
    }
    return dialog;
}

function normalizeScanFileRow(raw, idx) {
    const relativePath = String(raw.relative_path || raw.rel_path || raw.filename || '').replace(/\\/g, '/');
    const filename = String(raw.filename || relativePath.split('/').pop() || relativePath);
    const subFolder = raw.sub_folder !== undefined && raw.sub_folder !== null
        ? String(raw.sub_folder).replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
        : (relativePath.includes('/') ? relativePath.slice(0, relativePath.lastIndexOf('/')) : '');
    const supported = raw.supported !== false;
    const exceedsLimit = Boolean(raw.exceeds_limit);
    const isEmpty = Boolean(raw.is_empty);
    const selectable = supported && !exceedsLimit && !isEmpty;

    const suggestedRole = String(raw.suggested_doc_role || raw.doc_role || 'general').trim().toLowerCase() || 'general';
    const suggestedGroup = String(raw.suggested_doc_group || raw.doc_group || resolveDocGroup(suggestedRole, modalState.taxonomy));
    const syncStatus = String(raw.sync_status || 'new').trim().toLowerCase();

    return {
        idx,
        relativePath,
        filename,
        subFolder,
        sizeBytes: Number(raw.size_bytes || 0),
        supported,
        exceedsLimit,
        isEmpty,
        selectable,
        selected: selectable && (raw.selected_default !== undefined ? Boolean(raw.selected_default) : syncStatus !== 'unchanged'),
        suggestedRole,
        suggestedGroup,
        overrideRole: '',
        syncStatus
    };
}

function getEffectiveFileRole(row) {
    return row.overrideRole || row.suggestedRole || 'general';
}

function getEffectiveFileGroup(row) {
    if (row.overrideRole) {
        return resolveDocGroup(row.overrideRole, modalState.taxonomy);
    }
    return row.suggestedGroup || resolveDocGroup(row.suggestedRole, modalState.taxonomy);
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

function renderModalBreadcrumbsHtml() {
    const crumbs = modalState.breadcrumbs.length > 0
        ? modalState.breadcrumbs
        : buildFallbackBreadcrumbs(modalState.activeRootLabel || modalState.activeRootId || 'Root', modalState.currentRelPath);

    return crumbs.map((crumb, idx) => {
        const isLast = idx === crumbs.length - 1;
        const sep = idx > 0 ? '<span class="dbp-crumb-sep" aria-hidden="true">/</span>' : '';
        if (isLast) {
            return `${sep}<span class="dbp-crumb is-current" aria-current="location">${esc(crumb.label)}</span>`;
        }
        return `${sep}<button type="button" class="dbp-crumb" data-dbp-crumb="${esc(crumb.rel_path || '')}">${esc(crumb.label)}</button>`;
    }).join('');
}

function renderModalDirectoriesHtml() {
    if (modalState.loadingRoots || modalState.loadingBrowse) {
        return `<div class="dbp-empty-state"><span>${esc(t('Đang đọc thư mục trên Server...', 'Loading server directories...'))}</span></div>`;
    }

    const q = modalState.dirFilter.trim().toLowerCase();
    const filtered = q
        ? modalState.directories.filter((d) => String(d.name || d.rel_path || '').toLowerCase().includes(q))
        : modalState.directories;

    if (filtered.length === 0) {
        return `
            <div class="dbp-empty-state">
                <span>${esc(q ? t('Không có thư mục khớp bộ lọc.', 'No folders match filter.') : t('Không có thư mục con ở cấp này.', 'No subdirectories at this level.'))}</span>
                <button type="button" class="dbp-btn dbp-btn-secondary dbp-btn-xs" data-dbp-action="scan-current">
                    ${esc(t('Quét Dry-Run thư mục hiện tại', 'Dry-Run Scan Current Folder'))}
                </button>
            </div>
        `;
    }

    return filtered.map((entry) => {
        const relPath = String(entry.rel_path || '');
        const isSymlink = Boolean(entry.is_symlink || entry.selectable === false);
        const isCurrent = relPath === modalState.scannedRelPath && modalState.hasScanned;
        const cls = [
            'dbp-dir-item',
            isCurrent ? 'is-selected' : '',
            isSymlink ? 'is-disabled' : ''
        ].filter(Boolean).join(' ');

        return `
            <div class="${cls}" data-dbp-dir-rel="${esc(relPath)}" data-dbp-disabled="${isSymlink ? '1' : '0'}">
                ${ICONS.folder}
                <span class="dbp-dir-name" title="${esc(relPath)}">${esc(entry.name || relPath)}</span>
                ${isSymlink
                    ? `<span class="dbp-badge dbp-badge-modified">${esc(t('Symlink bị chặn', 'Symlink blocked'))}</span>`
                    : `<button type="button" class="dbp-dir-enter-btn" data-dbp-enter-rel="${esc(relPath)}">${esc(t('Mở →', 'Open →'))}</button>`}
            </div>
        `;
    }).join('');
}

function getFolderSettingsTaxonomyGroups() {
    const fs = modalState.folderSettings;
    if (Array.isArray(fs.taxonomyGroups) && fs.taxonomyGroups.length > 0) {
        return fs.taxonomyGroups;
    }
    if (modalState.taxonomy && Array.isArray(modalState.taxonomy.groups) && modalState.taxonomy.groups.length > 0) {
        return modalState.taxonomy.groups;
    }
    return DEFAULT_DOC_TAXONOMY.groups;
}

function renderProjectFolderSettingsCardHtml() {
    const fs = modalState.folderSettings;
    const isEn = getLocale() === 'en';
    const groups = getFolderSettingsTaxonomyGroups();
    const groupLabelMap = new Map();
    groups.forEach((g) => {
        const gid = String(g.id || '');
        if (!gid) return;
        const label = isEn ? (g.label_en || g.label || gid) : (g.label_vi || g.label_en || gid);
        groupLabelMap.set(gid, label);
    });

    const entries = Object.entries(fs.folderMapping || {});
    const isReadOnly = Boolean(fs.readOnly);
    const isDisabled = isReadOnly || fs.saving || fs.loading;
    const defaultDraftGroup = groupLabelMap.has(fs.draftGroup)
        ? fs.draftGroup
        : (groups[0]?.id || '01-requirements');

    const groupOptionsHtml = groups.map((g) => {
        const gid = String(g.id || '');
        const label = isEn ? (g.label_en || g.label || gid) : (g.label_vi || g.label_en || gid);
        return `<option value="${esc(gid)}" ${gid === defaultDraftGroup ? 'selected' : ''}>${esc(gid)} · ${esc(label)}</option>`;
    }).join('');

    const mappingRowsHtml = entries.length === 0
        ? `<div class="dbp-strip-meta" style="padding:0.25rem 0;">${esc(t(
            'Chưa có ánh xạ thư mục tùy chỉnh nào. Thêm mẫu đường dẫn bên dưới để ưu tiên phân nhóm.',
            'No custom folder mappings yet. Add a folder pattern below to route matching paths.'
        ))}</div>`
        : entries.map(([pattern, groupId]) => {
            const gLabel = groupLabelMap.get(groupId) || groupId;
            return `
                <div class="dbp-target-item" style="padding:0.3rem 0.48rem;">
                    <div class="dbp-target-main" style="flex-direction:row;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                        <code class="dbp-badge dbp-badge-mono" title="${esc(pattern)}" style="max-width:100%;overflow:hidden;text-overflow:ellipsis;">${esc(pattern)}</code>
                        <span class="dbp-strip-meta" aria-hidden="true">→</span>
                        <span class="dbp-badge dbp-badge-new" title="${esc(groupId)}">${esc(groupId)} · ${esc(gLabel)}</span>
                    </div>
                    ${!isReadOnly ? `
                        <button type="button"
                                class="dbp-btn dbp-btn-ghost dbp-btn-xs"
                                data-dbp-folder-map-remove="${esc(pattern)}"
                                aria-label="${esc(t('Xóa ánh xạ', 'Remove mapping'))} ${esc(pattern)}"
                                title="${esc(t('Xóa quy tắc ánh xạ', 'Remove mapping rule'))}"
                                ${fs.saving ? 'disabled' : ''}>
                            ${esc(t('Xóa', 'Remove'))}
                        </button>
                    ` : ''}
                </div>
            `;
        }).join('');

    return `
        <div class="dbp-card" id="dbpProjectFolderRulesCard" style="margin-top:0.35rem;padding:0.62rem 0.72rem;gap:0.48rem;">
            <div class="dbp-card-title">
                <button type="button"
                        class="dbp-group-toggle-btn"
                        data-dbp-action="toggle-folder-settings"
                        aria-expanded="${fs.expanded ? 'true' : 'false'}"
                        aria-controls="dbpFolderRulesBody"
                        style="width:100%;justify-content:space-between;font-size:0.78rem;">
                    <span>${esc(t('Quy tắc thư mục dự án (Folder Rules)', 'Per-Project Folder Rules'))}</span>
                    <span style="display:inline-flex;align-items:center;gap:0.3rem;">
                        ${fs.dirty ? `<span class="dbp-badge dbp-badge-modified">${esc(t('Chưa lưu', 'Unsaved'))}</span>` : ''}
                        <span class="dbp-badge">${entries.length} ${esc(t('ánh xạ', 'rules'))}</span>
                        <span aria-hidden="true">${fs.expanded ? '▾' : '▸'}</span>
                    </span>
                </button>
            </div>

            <div id="dbpFolderRulesBody" ${fs.expanded ? '' : 'hidden'} style="display:flex;flex-direction:column;gap:0.5rem;">
                ${fs.loading ? `<div class="dbp-strip-meta">${esc(t('Đang tải cấu hình thư mục dự án...', 'Loading project folder settings...'))}</div>` : ''}

                <label class="dbp-check-label" style="align-items:flex-start;">
                    <input type="checkbox"
                           id="dbpStrictFixedFoldersCheck"
                           class="dbp-checkbox"
                           data-dbp-folder-opt="strictFixedDocFolders"
                           style="margin-top:0.12rem;"
                           ${fs.strictFixedDocFolders ? 'checked' : ''}
                           ${isDisabled ? 'disabled' : ''}>
                    <span>${esc(t(
                        'Bắt buộc gom vào 11 thư mục chuẩn (tắt để cho phép giữ nguyên cấu trúc thư mục tùy chỉnh trên Server — không ép về 11 thư mục chuẩn)',
                        'Enforce 11 fixed taxonomy folders (turn off to allow preserving custom server folder structure without forcing into 11 fixed folders)'
                    ))}</span>
                </label>

                ${!fs.strictFixedDocFolders ? `
                    <div class="dbp-banner dbp-banner-info" role="status" style="padding:0.42rem 0.58rem;font-size:0.74rem;">
                        <div class="dbp-banner-body">
                            <span>${esc(t(
                                'Cho phép giữ nguyên cấu trúc thư mục tùy chỉnh trên Server (không ép về 11 thư mục chuẩn). Bạn vẫn có thể thêm ánh xạ thư mục bên dưới nếu muốn gom riêng một số thư mục vào nhóm Taxonomy.',
                                'Allow preserving custom server folder structure (do not force into 11 fixed folders). You can still add custom folder mappings below for specific project subfolders.'
                            ))}</span>
                        </div>
                    </div>
                ` : ''}

                <div class="dbp-field" style="gap:0.32rem;">
                    <label for="dbpMapPatternInput">${esc(t('Ánh xạ thư mục tùy chỉnh (Folder → Taxonomy Group)', 'Custom Folder-to-Group Mapping'))}</label>
                    <div id="dbpFolderMappingList" class="dbp-saved-targets-list" style="max-height:132px;">
                        ${mappingRowsHtml}
                    </div>

                    ${!isReadOnly ? `
                        <div style="display:flex;flex-direction:column;gap:0.35rem;margin-top:0.15rem;">
                            <input type="text"
                                   id="dbpMapPatternInput"
                                   class="dbp-input dbp-input-mono"
                                   data-dbp-folder-opt="draftPattern"
                                   value="${esc(fs.draftPattern)}"
                                   placeholder="${esc(t('vd: 02_基本設計 hoặc Specs/Screen', 'e.g. 02_基本設計 or Specs/Screen'))}"
                                   maxlength="160"
                                   autocomplete="off"
                                   ${isDisabled ? 'disabled' : ''}>
                            <div style="display:flex;align-items:center;gap:0.35rem;">
                                <select id="dbpMapGroupSelect"
                                        class="dbp-select"
                                        data-dbp-folder-opt="draftGroup"
                                        aria-label="${esc(t('Chọn nhóm Taxonomy đích', 'Select target taxonomy group'))}"
                                        ${isDisabled ? 'disabled' : ''}>
                                    ${groupOptionsHtml}
                                </select>
                                <button type="button"
                                        id="dbpMapAddBtn"
                                        class="dbp-btn dbp-btn-secondary dbp-btn-sm"
                                        data-dbp-action="add-folder-mapping"
                                        ${isDisabled ? 'disabled' : ''}>
                                    ${esc(t('Thêm', 'Add'))}
                                </button>
                            </div>
                        </div>
                    ` : ''}
                </div>

                ${fs.error ? `
                    <div class="dbp-banner dbp-banner-danger" role="alert" style="padding:0.42rem 0.58rem;font-size:0.74rem;">
                        <div class="dbp-banner-body"><span>${esc(fs.error)}</span></div>
                    </div>
                ` : ''}

                ${fs.statusMsg ? `
                    <div class="dbp-banner dbp-banner-info" role="status" style="padding:0.42rem 0.58rem;font-size:0.74rem;">
                        <div class="dbp-banner-body"><span>${esc(fs.statusMsg)}</span></div>
                    </div>
                ` : ''}

                ${isReadOnly ? `
                    <div class="dbp-banner dbp-banner-warn" role="status" style="padding:0.42rem 0.58rem;font-size:0.73rem;">
                        <div class="dbp-banner-body">
                            <span>${esc(fs.readOnlyReason || t(
                                'Chế độ chỉ đọc: Cần quyền docs:manage_folders hoặc Quản trị viên để lưu cấu hình thư mục dự án.',
                                'Read-only: docs:manage_folders permission or Admin role is required to save project folder settings.'
                            ))}</span>
                        </div>
                    </div>
                ` : ''}

                <div style="display:flex;align-items:center;justify-content:flex-end;gap:0.4rem;">
                    <button type="button"
                            id="dbpSaveFolderSettingsBtn"
                            class="dbp-btn dbp-btn-primary dbp-btn-sm"
                            data-dbp-action="save-folder-settings"
                            ${isReadOnly ? 'hidden disabled aria-disabled="true"' : (fs.saving || fs.loading ? 'disabled' : '')}>
                        ${esc(fs.saving ? t('Đang lưu...', 'Saving...') : t('Lưu cấu hình thư mục dự án', 'Save project folder settings'))}
                    </button>
                </div>
            </div>
        </div>
    `;
}

function renderSavedTargetsListHtml() {
    if (modalState.loadingTargets) {
        return `<div class="dbp-strip-meta">${esc(t('Đang tải danh sách đã lưu...', 'Loading saved targets...'))}</div>`;
    }
    if (modalState.targets.length === 0) {
        return `<div class="dbp-strip-meta">${esc(t('Chưa có đường dẫn tài liệu nào được lưu cho dự án này.', 'No saved document build targets yet.'))}</div>`;
    }

    return `
        <div class="dbp-saved-targets-list">
            ${modalState.targets.map((target) => {
                const isActive = String(target.target_id) === String(modalState.activeTargetId);
                const syncInfo = target.last_synced_at
                    ? `${formatDateTimeShort(target.last_synced_at)} · ${formatNumber(target.last_file_count || 0)} files`
                    : t('Chưa sync', 'Never synced');
                return `
                    <div class="dbp-target-item${isActive ? ' is-active' : ''}">
                        <div class="dbp-target-main">
                            <span class="dbp-target-name" title="${esc(target.display_name || target.workspace_rel_path)}">${esc(target.display_name || target.workspace_rel_path || '.')}</span>
                            <span class="dbp-target-sub" title="${esc(target.workspace_rel_path || '.')}">${esc(target.workspace_rel_path || '.')} · ${esc(syncInfo)}</span>
                        </div>
                        <div class="dbp-target-actions">
                            <button type="button" class="dbp-btn dbp-btn-secondary dbp-btn-xs" data-dbp-target-sync="${esc(target.target_id)}">
                                ${esc(t('Sync lại', 'Re-sync'))}
                            </button>
                            <button type="button" class="dbp-btn dbp-btn-ghost dbp-btn-xs" data-dbp-target-delete="${esc(target.target_id)}" title="${esc(t('Xóa cấu hình lưu', 'Delete saved target'))}">
                                ${esc(t('Xóa', 'Delete'))}
                            </button>
                        </div>
                    </div>
                `;
            }).join('')}
        </div>
    `;
}

function getGroupedPreviewData() {
    const tax = modalState.taxonomy || normalizeTaxonomy(DEFAULT_DOC_TAXONOMY);
    const q = modalState.previewSearch.trim().toLowerCase();
    const syncFilter = modalState.previewSyncFilter.trim().toLowerCase();

    const buckets = new Map();
    tax.groups.forEach((g) => {
        buckets.set(g.id, {
            group: g,
            files: [],
            newCount: 0,
            modifiedCount: 0,
            unchangedCount: 0,
            selectedCount: 0,
            selectableCount: 0
        });
    });

    modalState.files.forEach((row) => {
        if (syncFilter && row.syncStatus !== syncFilter) return;
        const effectiveRole = getEffectiveFileRole(row);
        const effectiveGroup = getEffectiveFileGroup(row);
        if (q) {
            const hay = `${row.filename} ${row.relativePath} ${effectiveRole} ${effectiveGroup}`.toLowerCase();
            if (!hay.includes(q)) return;
        }
        const bucket = buckets.get(effectiveGroup) || buckets.get('11-general');
        if (!bucket) return;
        bucket.files.push(row);
        if (row.syncStatus === 'modified') bucket.modifiedCount += 1;
        else if (row.syncStatus === 'unchanged') bucket.unchangedCount += 1;
        else bucket.newCount += 1;
        if (row.selectable) {
            bucket.selectableCount += 1;
            if (row.selected) bucket.selectedCount += 1;
        }
    });

    return Array.from(buckets.values());
}

function renderTaxonomyGroupsPreviewHtml() {
    if (modalState.scanning) {
        return `<div class="dbp-empty-state"><span>${esc(t('Đang quét Dry-Run và phân loại theo 11 nhóm Taxonomy...', 'Running Dry-Run scan & 11-folder taxonomy classification...'))}</span></div>`;
    }

    if (modalState.scanError) {
        return `
            <div class="dbp-banner dbp-banner-danger" role="alert">
                ${ICONS.warn}
                <div class="dbp-banner-body">
                    <div class="dbp-banner-title">${esc(t('Quét Dry-Run thất bại', 'Dry-Run Scan Failed'))}</div>
                    <p class="dbp-banner-desc">${esc(modalState.scanError)}</p>
                </div>
            </div>
        `;
    }

    if (!modalState.hasScanned) {
        return `
            <div class="dbp-empty-state">
                ${ICONS.folder}
                <span>${esc(t('Chọn thư mục tài liệu ở cột trái rồi nhấn "Quét Dry-Run (11 nhóm)" để xem trước tài liệu mới / đã sửa / giữ nguyên.', 'Select a folder on the left and click "Dry-Run Scan (11 groups)" to preview new / modified / unchanged documents.'))}</span>
                <button type="button" class="dbp-btn dbp-btn-secondary dbp-btn-sm" data-dbp-action="scan-current">
                    ${esc(t('Quét Dry-Run thư mục hiện tại', 'Dry-Run Scan Current Folder'))}
                </button>
            </div>
        `;
    }

    const groups = getGroupedPreviewData();
    const isEn = getLocale() === 'en';
    const tax = modalState.taxonomy || normalizeTaxonomy(DEFAULT_DOC_TAXONOMY);

    return `
        <div class="dbp-preview-toolbar">
            <div class="dbp-preview-filters">
                <input type="search"
                       class="dbp-input"
                       data-dbp-preview-filter="search"
                       value="${esc(modalState.previewSearch)}"
                       placeholder="${esc(t('Lọc tên tệp, đường dẫn, loại...', 'Filter filename, path, role...'))}"
                       aria-label="${esc(t('Lọc tài liệu xem trước', 'Filter preview files'))}">
                <select class="dbp-select" data-dbp-preview-filter="sync" aria-label="${esc(t('Lọc trạng thái đồng bộ', 'Filter sync status'))}">
                    <option value="" ${modalState.previewSyncFilter === '' ? 'selected' : ''}>${esc(t('Mọi trạng thái', 'All statuses'))}</option>
                    <option value="new" ${modalState.previewSyncFilter === 'new' ? 'selected' : ''}>${esc(t('Mới (New)', 'New'))}</option>
                    <option value="modified" ${modalState.previewSyncFilter === 'modified' ? 'selected' : ''}>${esc(t('Đã sửa (Modified)', 'Modified'))}</option>
                    <option value="unchanged" ${modalState.previewSyncFilter === 'unchanged' ? 'selected' : ''}>${esc(t('Giữ nguyên (Unchanged)', 'Unchanged'))}</option>
                </select>
            </div>
            <div class="dbp-filter-pills">
                <button type="button" class="dbp-btn dbp-btn-ghost dbp-btn-xs" data-dbp-action="select-changed">${esc(t('Mới & Đã sửa', 'New & Modified'))}</button>
                <button type="button" class="dbp-btn dbp-btn-ghost dbp-btn-xs" data-dbp-action="select-all">${esc(t('Chọn tất cả', 'Select all'))}</button>
                <button type="button" class="dbp-btn dbp-btn-ghost dbp-btn-xs" data-dbp-action="select-none">${esc(t('Bỏ chọn', 'Clear'))}</button>
            </div>
        </div>

        <div class="dbp-preview-stats-bar">
            <span>
                ${esc(t('Đã quét:', 'Scanned:'))} <strong>${formatNumber(modalState.scanStats.totalScanned)}</strong>
                · ${esc(t('Hợp lệ:', 'Supported:'))} <strong>${formatNumber(modalState.scanStats.supportedCount)}</strong>
            </span>
            <span>
                ${esc(t('Bỏ qua an toàn:', 'Safely skipped:'))}
                <strong>${formatNumber(modalState.scanStats.skippedSymlinks)}</strong> symlink ·
                <strong>${formatNumber(modalState.scanStats.skippedSensitive)}</strong> sensitive
            </span>
        </div>

        ${modalState.scanStats.truncated ? (() => {
            const previewLimit = Number(modalState.scanStats.maxFiles || modalState.scanStats.returnedFiles || 10000);
            const limitLabel = formatNumber(previewLimit);
            return `
            <div class="dbp-banner dbp-banner-info">
                <div class="dbp-banner-body">
                    <span>${esc(t(`Đạt giới hạn hiển thị xem trước (${limitLabel} tệp). Quá trình Build sẽ quét đầy đủ toàn bộ thư mục.`, `Preview limit reached (${limitLabel} files). The build job will scan the full directory.`))}</span>
                </div>
            </div>
            `;
        })() : ''}

        <div class="dbp-taxonomy-groups">
            ${groups.map((bucket) => {
                const gid = bucket.group.id;
                const gName = isEn ? bucket.group.label_en : bucket.group.label_vi;
                const isEmpty = bucket.files.length === 0;
                const isExpanded = !isEmpty && modalState.expandedGroups.has(gid);
                const allChecked = bucket.selectableCount > 0 && bucket.selectedCount === bucket.selectableCount;
                const cardCls = ['dbp-group-card', isEmpty ? 'is-empty' : '', isExpanded ? 'is-expanded' : ''].filter(Boolean).join(' ');

                const filesHtml = isExpanded ? `
                    <div class="dbp-group-files">
                        ${bucket.files.map((row) => {
                            const effRole = getEffectiveFileRole(row);
                            const syncBadge = row.syncStatus === 'modified'
                                ? `<span class="dbp-badge dbp-badge-modified">${esc(t('Đã sửa', 'Modified'))}</span>`
                                : (row.syncStatus === 'unchanged'
                                    ? `<span class="dbp-badge dbp-badge-synced">${esc(t('Giữ nguyên', 'Unchanged'))}</span>`
                                    : `<span class="dbp-badge dbp-badge-new">${esc(t('Mới', 'New'))}</span>`);

                            return `
                                <div class="dbp-file-row${row.selectable ? '' : ' is-disabled'}">
                                    <input type="checkbox"
                                           class="dbp-checkbox"
                                           data-dbp-file-idx="${row.idx}"
                                           aria-label="${esc(row.filename)}"
                                           ${row.selected ? 'checked' : ''}
                                           ${row.selectable ? '' : 'disabled'}>
                                    <div class="dbp-file-meta">
                                        <span class="dbp-file-name" title="${esc(row.relativePath)}">${esc(row.filename)}</span>
                                        <span class="dbp-file-sub" title="${esc(row.relativePath)}">${esc(row.subFolder || '/')} · ${esc(formatBytes(row.sizeBytes))}</span>
                                    </div>
                                    ${syncBadge}
                                    <select class="dbp-select dbp-role-select"
                                            data-dbp-role-idx="${row.idx}"
                                            aria-label="${esc(t('Loại tài liệu cho', 'Document role for'))} ${esc(row.filename)}"
                                            ${row.selectable ? '' : 'disabled'}>
                                        ${buildRoleSelectOptionsHtml(effRole, tax)}
                                    </select>
                                </div>
                            `;
                        }).join('')}
                    </div>
                ` : '';

                return `
                    <div class="${cardCls}" data-dbp-group-card="${esc(gid)}">
                        <div class="dbp-group-header">
                            <div class="dbp-group-left">
                                <input type="checkbox"
                                       class="dbp-checkbox"
                                       data-dbp-group-check="${esc(gid)}"
                                       aria-label="${esc(gid)}"
                                       ${allChecked ? 'checked' : ''}
                                       ${bucket.selectableCount === 0 ? 'disabled' : ''}>
                                <button type="button"
                                        class="dbp-group-toggle-btn"
                                        data-dbp-group-toggle="${esc(gid)}"
                                        aria-expanded="${isExpanded ? 'true' : 'false'}"
                                        ${isEmpty ? 'disabled' : ''}>
                                    <span class="dbp-group-code">${esc(gid)}</span>
                                    <span class="dbp-group-name">${esc(gName)}</span>
                                    <span class="dbp-badge">${bucket.selectedCount}/${bucket.files.length}</span>
                                </button>
                            </div>
                            <div class="dbp-group-counts">
                                ${bucket.newCount > 0 ? `<span class="dbp-badge dbp-badge-new">${esc(t('Mới', 'New'))}: ${bucket.newCount}</span>` : ''}
                                ${bucket.modifiedCount > 0 ? `<span class="dbp-badge dbp-badge-modified">${esc(t('Đã sửa', 'Mod'))}: ${bucket.modifiedCount}</span>` : ''}
                                ${bucket.unchangedCount > 0 ? `<span class="dbp-badge dbp-badge-synced">${esc(t('Giữ nguyên', 'Same'))}: ${bucket.unchangedCount}</span>` : ''}
                                ${isEmpty ? `<span class="dbp-badge">0</span>` : ''}
                            </div>
                        </div>
                        ${filesHtml}
                    </div>
                `;
            }).join('')}
        </div>
    `;
}

function syncGroupIndeterminateStates(dialog) {
    if (!dialog) return;
    const groups = getGroupedPreviewData();
    groups.forEach((bucket) => {
        const cb = dialog.querySelector(`input[data-dbp-group-check="${CSS.escape ? CSS.escape(bucket.group.id) : bucket.group.id}"]`);
        if (!cb) return;
        cb.indeterminate = bucket.selectedCount > 0 && bucket.selectedCount < bucket.selectableCount;
    });
}

function renderModalLiveSlot() {
    if (typeof document === 'undefined') return;
    const dialog = document.getElementById(MODAL_ID);
    if (!dialog || !dialog.open) return;
    const slot = dialog.querySelector('#dbpModalLiveSlot');
    if (!slot) return;
    const show = liveState.jobId && (!liveState.projectId || liveState.projectId === modalState.projectId);
    if (!show) {
        slot.hidden = true;
        slot.innerHTML = '';
        return;
    }
    slot.hidden = false;
    slot.innerHTML = renderLiveProgressStripHtml({ compact: false });
    const consoleBox = slot.querySelector('.dbp-console');
    if (consoleBox) consoleBox.scrollTop = consoleBox.scrollHeight;
}

function computeFooterSummary() {
    let selected = 0;
    let newCount = 0;
    let modCount = 0;
    let sameCount = 0;
    const groupsTouched = new Set();

    modalState.files.forEach((row) => {
        if (!row.selected || !row.selectable) return;
        selected += 1;
        groupsTouched.add(getEffectiveFileGroup(row));
        if (row.syncStatus === 'modified') modCount += 1;
        else if (row.syncStatus === 'unchanged') sameCount += 1;
        else newCount += 1;
    });

    return { selected, newCount, modCount, sameCount, groupsCount: groupsTouched.size };
}

function renderDocBuildModal() {
    const dialog = ensureModalDialog();
    if (!dialog) return;

    const summary = computeFooterSummary();
    const isBlocked = modalState.unconfigured || modalState.unbound;
    const isJobActive = liveState.jobId && liveState.projectId === modalState.projectId && ACTIVE_STATUSES.has(liveState.status);
    const canStartBuild = !isBlocked
        && !modalState.submitting
        && !modalState.loadingRoots
        && !isJobActive
        && Boolean(modalState.activeRootId)
        && (!modalState.hasScanned || summary.selected > 0);

    const savedTargetOptionsHtml = `
        <option value="">${esc(t('-- Chọn đường dẫn mới --', '-- Pick new folder --'))}</option>
        ${modalState.targets.map((item) => `
            <option value="${esc(item.target_id)}" ${String(item.target_id) === String(modalState.activeTargetId) ? 'selected' : ''}>
                ${esc(item.display_name || item.workspace_rel_path || item.target_id)} (${esc(item.workspace_rel_path || '.')})
            </option>
        `).join('')}
    `;

    const rootSelectorHtml = modalState.roots.length > 1
        ? `
            <div class="dbp-control-group">
                <label for="dbpRootSelect">${esc(t('Root:', 'Root:'))}</label>
                <select id="dbpRootSelect" class="dbp-select" data-dbp-action="switch-root">
                    ${modalState.roots.map((r) => `
                        <option value="${esc(r.root_id)}" ${r.root_id === modalState.activeRootId ? 'selected' : ''}>
                            ${esc(r.label || r.root_id)}${r.is_primary ? ' (Chính)' : ''}
                        </option>
                    `).join('')}
                </select>
            </div>
        `
        : (modalState.roots.length === 1
            ? `<span class="dbp-ctx-pill">root: ${esc(modalState.roots[0].label || modalState.roots[0].root_id)}</span>`
            : '');

    const controlsHtml = isBlocked ? '' : `
        <div class="dbp-controls-bar">
            <div class="dbp-controls-row">
                <div class="dbp-control-group">
                    <label for="dbpSavedTargetSelect">${esc(t('Nguồn đã lưu:', 'Saved Target:'))}</label>
                    <select id="dbpSavedTargetSelect" class="dbp-select" data-dbp-action="select-saved-target">
                        ${savedTargetOptionsHtml}
                    </select>
                </div>
                ${rootSelectorHtml}
                <button type="button"
                        class="dbp-btn dbp-btn-secondary dbp-btn-sm"
                        data-dbp-action="go-up"
                        ${modalState.parentRelPath === null || modalState.loadingBrowse ? 'disabled' : ''}>
                    ${ICONS.up}
                    <span>${esc(t('Lên 1 cấp', 'Up'))}</span>
                </button>
                <input type="search"
                       class="dbp-input dbp-search-box"
                       data-dbp-action="filter-dirs"
                       value="${esc(modalState.dirFilter)}"
                       placeholder="${esc(t('Lọc thư mục con...', 'Filter folders...'))}"
                       aria-label="${esc(t('Lọc thư mục con', 'Filter subdirectories'))}">
            </div>
            <nav class="dbp-breadcrumb" aria-label="${esc(t('Đường dẫn hiện tại', 'Current folder path'))}">
                ${renderModalBreadcrumbsHtml()}
            </nav>
        </div>
    `;

    let bodyHtml = '';
    if (modalState.unconfigured) {
        bodyHtml = `<div class="dbp-modal-body is-single-col">${renderWorkspaceUnconfiguredNotice(modalState.unconfiguredMessage)}</div>`;
    } else if (modalState.unbound) {
        bodyHtml = `<div class="dbp-modal-body is-single-col">${renderWorkspaceNotBoundNotice(modalState.unboundMessage, false)}</div>`;
    } else {
        bodyHtml = `
            <div class="dbp-modal-body">
                <aside class="dbp-left-pane" aria-label="${esc(t('Trình duyệt thư mục Server', 'Server Folder Browser'))}">
                    <div class="dbp-pane-heading">
                        <span>${esc(t('1. Thư mục Tài liệu Server', '1. Server Document Folders'))}</span>
                        <button type="button" class="dbp-btn dbp-btn-primary dbp-btn-xs" data-dbp-action="scan-current" ${modalState.scanning || !modalState.activeRootId ? 'disabled' : ''}>
                            ${esc(modalState.scanning ? t('Đang quét...', 'Scanning...') : t('Quét Dry-Run (11 nhóm)', 'Dry-Run Scan (11 groups)'))}
                        </button>
                    </div>

                    ${modalState.rootsError || modalState.browseError ? `
                        <div class="dbp-banner dbp-banner-danger" role="alert">
                            ${ICONS.warn}
                            <div class="dbp-banner-body"><span>${esc(modalState.rootsError || modalState.browseError)}</span></div>
                        </div>
                    ` : ''}

                    <div class="dbp-dir-list" role="list">
                        ${renderModalDirectoriesHtml()}
                    </div>

                    <div class="dbp-card dbp-card-surface">
                        <h2 class="dbp-card-title">
                            <span>${esc(t('Cấu hình Build & Lưu đường dẫn', 'Build Options & Save Target'))}</span>
                        </h2>
                        <label class="dbp-check-label">
                            <input type="checkbox" id="dbpRecursiveCheck" class="dbp-checkbox" data-dbp-opt="recursive" ${modalState.recursive ? 'checked' : ''}>
                            <span>${esc(t('Quét đệ quy các thư mục con', 'Scan subdirectories recursively'))}</span>
                        </label>
                        <div class="dbp-field">
                            <label for="dbpFolderModeSelect" style="display:flex;align-items:center;justify-content:space-between;gap:0.35rem;flex-wrap:wrap;">
                                <span>${esc(t('Chế độ sắp xếp thư mục', 'Folder routing mode'))}</span>
                                ${!modalState.folderSettings.strictFixedDocFolders && modalState.folderMode === 'preserve'
                                    ? `<span class="dbp-badge dbp-badge-new">${esc(t('Preserve đang bật', 'Preserve active'))}</span>`
                                    : ''}
                            </label>
                            <select id="dbpFolderModeSelect"
                                    class="dbp-select"
                                    data-dbp-opt="folderMode"
                                    ${!modalState.folderSettings.strictFixedDocFolders && modalState.folderMode === 'preserve'
                                        ? 'style="border-color:var(--dbp-accent);background:var(--dbp-accent-soft);font-weight:600;"'
                                        : ''}>
                                <option value="taxonomy" ${modalState.folderMode === 'taxonomy' ? 'selected' : ''}>${esc(t('11 Fixed Taxonomy Folders (Khuyên dùng)', '11 Fixed Taxonomy Folders (Recommended)'))}</option>
                                <option value="preserve" ${modalState.folderMode === 'preserve' ? 'selected' : ''}>${esc(t('Giữ cấu trúc thư mục gốc (Preserve)', 'Preserve source subfolder layout'))}</option>
                                <option value="flat" ${modalState.folderMode === 'flat' ? 'selected' : ''}>${esc(t('Phẳng (Flat)', 'Flat'))}</option>
                            </select>
                        </div>
                        ${renderProjectFolderSettingsCardHtml()}
                        <label class="dbp-check-label">
                            <input type="checkbox" id="dbpSaveTargetCheck" class="dbp-checkbox" data-dbp-opt="saveTarget" ${modalState.saveTarget ? 'checked' : ''}>
                            <span><strong>${esc(t('Lưu đường dẫn này cho lần sync sau', 'Save this path for future quick sync'))}</strong></span>
                        </label>
                        ${modalState.saveTarget ? `
                            <div class="dbp-field">
                                <label for="dbpTargetNameInput">${esc(t('Tên hiển thị nguồn tài liệu', 'Saved target display name'))}</label>
                                <input type="text"
                                       id="dbpTargetNameInput"
                                       class="dbp-input dbp-input-mono"
                                       data-dbp-opt="targetDisplayName"
                                       value="${esc(modalState.targetDisplayName)}"
                                       placeholder="vd: child-alpha/document"
                                       maxlength="120"
                                       autocomplete="off">
                            </div>
                        ` : ''}
                    </div>

                    <div class="dbp-card">
                        <h2 class="dbp-card-title">
                            <span>${esc(t('Đường dẫn đã lưu', 'Saved Targets'))} (${modalState.targets.length})</span>
                        </h2>
                        ${renderSavedTargetsListHtml()}
                    </div>
                </aside>

                <section class="dbp-right-pane" aria-label="${esc(t('Xem trước Dry-Run và tiến trình Build trực tiếp', 'Dry-Run Preview & Live Build Progress'))}">
                    <div id="dbpModalLiveSlot" ${liveState.jobId && liveState.projectId === modalState.projectId ? '' : 'hidden'}>
                        ${liveState.jobId && liveState.projectId === modalState.projectId ? renderLiveProgressStripHtml({ compact: false }) : ''}
                    </div>

                    ${modalState.submitError ? `
                        <div class="dbp-banner dbp-banner-danger" role="alert">
                            ${ICONS.warn}
                            <div class="dbp-banner-body"><span>${esc(modalState.submitError)}</span></div>
                        </div>
                    ` : ''}

                    <div class="dbp-pane-heading">
                        <span>${esc(t('2. Dry-Run Preview theo 11 Thư mục Taxonomy cố định', '2. Dry-Run Preview by 11 Fixed Taxonomy Folders'))}</span>
                        ${modalState.hasScanned ? `<span class="dbp-ctx-pill">${esc(modalState.scannedRelPath || '.')}</span>` : ''}
                    </div>

                    ${renderTaxonomyGroupsPreviewHtml()}
                </section>
            </div>
        `;
    }

    dialog.innerHTML = `
        <div class="dbp-modal-header">
            <div class="dbp-modal-title-group">
                <h1 id="dbpModalTitle" class="dbp-modal-title">
                    ${ICONS.server}
                    <span>${esc(t('Cấu hình & Build Tài liệu từ Server', 'Configure & Build Server Documents'))}</span>
                </h1>
                <p class="dbp-modal-subtitle">
                    <span class="dbp-ctx-pill">project: ${esc(modalState.projectId)}</span>
                    <span class="dbp-ctx-pill">branch: ${esc(modalState.branch)}</span>
                    ${modalState.sourceId ? `<span class="dbp-ctx-pill">source: ${esc(modalState.sourceId)}</span>` : ''}
                </p>
            </div>
            <button type="button" class="dbp-modal-close" data-dbp-action="close-modal" aria-label="${esc(t('Đóng hộp thoại', 'Close dialog'))}">
                ${ICONS.close}
            </button>
        </div>
        ${controlsHtml}
        ${bodyHtml}
        <div class="dbp-modal-footer">
            <div class="dbp-footer-summary">
                ${modalState.hasScanned
                    ? `
                        <strong>${formatNumber(summary.selected)} ${esc(t('tệp đã chọn', 'selected'))}</strong>
                        <span>(${summary.groupsCount} ${esc(t('nhóm', 'groups'))})</span>
                        <span class="dbp-badge dbp-badge-new">${summary.newCount} ${esc(t('mới', 'new'))}</span>
                        <span class="dbp-badge dbp-badge-modified">${summary.modCount} ${esc(t('đã sửa', 'modified'))}</span>
                        <span class="dbp-badge dbp-badge-synced">${summary.sameCount} ${esc(t('giữ nguyên', 'unchanged'))}</span>
                    `
                    : `<span>${esc(t('Đường dẫn chọn:', 'Selected path:'))} <code>${esc(modalState.currentRelPath || '.')}</code></span>`}
            </div>
            <div class="dbp-footer-actions">
                <button type="button" class="dbp-btn dbp-btn-secondary" data-dbp-action="close-modal">${esc(t('Đóng', 'Close'))}</button>
                <button type="button"
                        id="dbpStartBuildBtn"
                        class="dbp-btn dbp-btn-primary"
                        data-dbp-action="start-doc-build"
                        ${canStartBuild ? '' : 'disabled'}>
                    ${ICONS.play}
                    <span>${esc(modalState.submitting ? t('Đang khởi tạo...', 'Starting...') : t('Bắt đầu Build & Sync Tài liệu', 'Start Document Build & Sync'))}</span>
                </button>
            </div>
        </div>
    `;

    syncGroupIndeterminateStates(dialog);
    const consoleBox = dialog.querySelector('#dbpModalLiveSlot .dbp-console');
    if (consoleBox) consoleBox.scrollTop = consoleBox.scrollHeight;
}

// ---------------------------------------------------------------------------
// Modal Data Flows (Roots, Browse, Scan Dry-Run, Save Target, Submit Job)
// ---------------------------------------------------------------------------

async function loadModalFolderSettings(projectId, account = null) {
    const fs = modalState.folderSettings;
    fs.loading = true;
    fs.error = '';
    fs.statusMsg = '';
    fs.readOnly = !canManageDocFolderSettings(account, projectId);
    fs.readOnlyReason = fs.readOnly
        ? t(
            'Chế độ chỉ đọc: Cần quyền docs:manage_folders hoặc Quản trị viên để lưu cấu hình thư mục dự án.',
            'Read-only: docs:manage_folders permission or Admin role is required to save project folder settings.'
        )
        : '';

    try {
        const data = await fetchDocFolderSettings(projectId);
        if (modalState.projectId !== projectId) return;
        fs.strictFixedDocFolders = data?.strict_fixed_doc_folders !== undefined
            ? Boolean(data.strict_fixed_doc_folders)
            : true;
        fs.folderMapping = (data?.folder_mapping && typeof data.folder_mapping === 'object')
            ? { ...data.folder_mapping }
            : {};
        if (Array.isArray(data?.taxonomy_groups) && data.taxonomy_groups.length > 0) {
            fs.taxonomyGroups = data.taxonomy_groups;
        } else {
            fs.taxonomyGroups = modalState.taxonomy?.groups || DEFAULT_DOC_TAXONOMY.groups;
        }
        fs.loaded = true;
        fs.dirty = false;
        if (!fs.strictFixedDocFolders && !modalState.activeTargetId) {
            modalState.folderMode = 'preserve';
        }
    } catch (err) {
        if (modalState.projectId !== projectId) return;
        const info = err?.info || await parseErrorInfo(err, t('Không thể tải cấu hình thư mục dự án', 'Failed to load project folder settings'));
        if (info.status === 403) {
            fs.readOnly = true;
            fs.readOnlyReason = info.message;
        } else if (info.status !== 404) {
            fs.error = info.message;
        }
        fs.taxonomyGroups = modalState.taxonomy?.groups || DEFAULT_DOC_TAXONOMY.groups;
    } finally {
        if (modalState.projectId === projectId) {
            fs.loading = false;
            renderDocBuildModal();
        }
    }
}

function addDraftFolderMapping() {
    const fs = modalState.folderSettings;
    if (fs.readOnly || fs.saving || fs.loading) return;

    const rawPattern = String(fs.draftPattern || '');
    const normalized = rawPattern.replace(/\\/g, '/').trim().replace(/^\/+|\/+$/g, '');
    if (!normalized) {
        fs.error = t(
            'Vui lòng nhập mẫu tên thư mục (vd: 02_基本設計 hoặc Specs/Screen).',
            'Please enter a folder pattern (e.g. 02_基本設計 or Specs/Screen).'
        );
        fs.statusMsg = '';
        renderDocBuildModal();
        return;
    }
    if (
        /(^|\/)\.\.(\/|$)/.test(normalized)
        || /^[a-zA-Z]:/.test(normalized)
        || /[\u0000-\u001F\u007F]/.test(normalized)
    ) {
        fs.error = t(
            'Mẫu đường dẫn không hợp lệ (không được chứa "..", ổ đĩa hoặc ký tự điều khiển).',
            'Invalid folder pattern (cannot contain "..", drive prefix, or control characters).'
        );
        fs.statusMsg = '';
        renderDocBuildModal();
        return;
    }

    const groups = getFolderSettingsTaxonomyGroups();
    const validGroupIds = new Set(groups.map((g) => String(g.id || '')).filter(Boolean));
    const chosenGroup = validGroupIds.has(fs.draftGroup)
        ? fs.draftGroup
        : (groups[0]?.id || '11-general');

    const existingKeys = Object.keys(fs.folderMapping || {});
    if (!Object.prototype.hasOwnProperty.call(fs.folderMapping || {}, normalized) && existingKeys.length >= 100) {
        fs.error = t('Đã đạt giới hạn tối đa 100 quy tắc ánh xạ thư mục.', 'Maximum of 100 custom folder mapping rules reached.');
        fs.statusMsg = '';
        renderDocBuildModal();
        return;
    }

    fs.folderMapping = {
        ...(fs.folderMapping || {}),
        [normalized]: chosenGroup
    };
    fs.draftPattern = '';
    fs.dirty = true;
    fs.error = '';
    fs.statusMsg = '';
    renderDocBuildModal();

    const inputEl = document.querySelector(`#${MODAL_ID} #dbpMapPatternInput`);
    if (inputEl && typeof inputEl.focus === 'function') {
        inputEl.focus();
    }
}

function removeFolderMapping(pattern) {
    const fs = modalState.folderSettings;
    if (fs.readOnly || fs.saving || fs.loading || !pattern) return;
    if (!fs.folderMapping || !Object.prototype.hasOwnProperty.call(fs.folderMapping, pattern)) return;

    const next = { ...fs.folderMapping };
    delete next[pattern];
    fs.folderMapping = next;
    fs.dirty = true;
    fs.error = '';
    fs.statusMsg = '';
    renderDocBuildModal();
}

async function submitProjectFolderSettings() {
    const fs = modalState.folderSettings;
    if (fs.saving || fs.loading) return;
    if (fs.readOnly || !canManageDocFolderSettings(modalState.account, modalState.projectId)) {
        fs.readOnly = true;
        fs.readOnlyReason = t(
            'Chế độ chỉ đọc: Cần quyền docs:manage_folders hoặc Quản trị viên để lưu cấu hình thư mục dự án.',
            'Read-only: docs:manage_folders permission or Admin role is required to save project folder settings.'
        );
        renderDocBuildModal();
        return;
    }

    fs.saving = true;
    fs.error = '';
    fs.statusMsg = '';
    renderDocBuildModal();

    try {
        const saved = await saveDocFolderSettings({
            projectId: modalState.projectId,
            strictFixedDocFolders: fs.strictFixedDocFolders,
            folderMapping: fs.folderMapping
        });
        fs.strictFixedDocFolders = saved?.strict_fixed_doc_folders !== undefined
            ? Boolean(saved.strict_fixed_doc_folders)
            : fs.strictFixedDocFolders;
        fs.folderMapping = (saved?.folder_mapping && typeof saved.folder_mapping === 'object')
            ? { ...saved.folder_mapping }
            : { ...fs.folderMapping };
        if (Array.isArray(saved?.taxonomy_groups) && saved.taxonomy_groups.length > 0) {
            fs.taxonomyGroups = saved.taxonomy_groups;
        }
        fs.dirty = false;
        fs.saving = false;
        fs.statusMsg = t('Đã lưu cấu hình thư mục dự án thành công.', 'Project folder settings saved.');
        PBWorkbench.showToast(fs.statusMsg, 'success');
        renderDocBuildModal();

        if (modalState.hasScanned && !modalState.scanning && !modalState.unconfigured && !modalState.unbound) {
            scanModalCurrentDirectory();
        }
    } catch (err) {
        fs.saving = false;
        const info = err?.info || await parseErrorInfo(err, t('Không thể lưu cấu hình thư mục dự án', 'Failed to save project folder settings'));
        if (info.status === 403) {
            fs.readOnly = true;
            fs.readOnlyReason = info.message;
        }
        fs.error = info.message;
        PBWorkbench.showToast(info.message, 'error');
        renderDocBuildModal();
    }
}

async function loadModalTargetsAndRoots(preferredTargetId = '', initialRelPath = '') {
    modalState.loadingTargets = true;
    modalState.loadingRoots = true;
    modalState.unconfigured = false;
    modalState.unbound = false;
    modalState.rootsError = '';
    modalState.browseError = '';
    renderDocBuildModal();

    // 1. Load saved doc build targets & per-project folder settings in parallel
    const folderSettingsPromise = loadModalFolderSettings(modalState.projectId, modalState.account);
    let targets = [];
    try {
        const res = await fetchDocBuildTargets(modalState.projectId);
        targets = res.targets;
    } catch (_) {
        targets = [];
    }
    await folderSettingsPromise;
    modalState.targets = targets;
    modalState.loadingTargets = false;

    let selectedTarget = null;
    if (preferredTargetId) {
        selectedTarget = targets.find((item) => String(item.target_id) === String(preferredTargetId)) || null;
    }
    if (!selectedTarget && targets.length > 0) {
        selectedTarget = targets[0];
    }
    if (selectedTarget) {
        modalState.activeTargetId = String(selectedTarget.target_id || '');
        modalState.folderMode = String(selectedTarget.folder_mode || (modalState.folderSettings.strictFixedDocFolders ? 'taxonomy' : 'preserve'));
        modalState.targetDisplayName = String(selectedTarget.display_name || selectedTarget.workspace_rel_path || '');
    } else {
        modalState.activeTargetId = '';
        modalState.folderMode = modalState.folderSettings.strictFixedDocFolders ? 'taxonomy' : 'preserve';
    }

    // 2. Load jailed workspace roots with scope_kind=docs
    try {
        const qs = new URLSearchParams({
            project_id: modalState.projectId,
            scope_kind: 'docs'
        });
        const res = await PBWorkbench.apiFetch(`/sources/workspace/roots?${qs.toString()}`, { method: 'GET' });
        if (!res.ok) {
            const info = await parseErrorInfo(res, t('Không thể tải Workspace Roots', 'Failed to load workspace roots'));
            if (info.isUnconfigured) {
                modalState.unconfigured = true;
                modalState.unconfiguredMessage = info.message;
            } else if (info.isUnbound) {
                modalState.unbound = true;
                modalState.unboundMessage = info.message;
            } else {
                modalState.rootsError = info.message;
            }
            modalState.loadingRoots = false;
            renderDocBuildModal();
            return;
        }

        const data = await res.json();
        const roots = Array.isArray(data?.roots) ? data.roots : [];
        modalState.roots = roots;
        modalState.boundDocsRelPath = String(data?.docs_rel_path || data?.default_rel_path || '');
        modalState.loadingRoots = false;

        if (roots.length === 0) {
            modalState.unconfigured = true;
            modalState.unconfiguredMessage = t('Không tìm thấy Workspace Root hợp lệ.', 'No valid workspace root found.');
            renderDocBuildModal();
            return;
        }

        const desiredRootId = selectedTarget?.workspace_root_id || '';
        const chosenRoot = roots.find((r) => String(r.root_id) === String(desiredRootId))
            || roots.find((r) => r.is_primary)
            || roots[0];
        modalState.activeRootId = String(chosenRoot.root_id || 'primary');
        modalState.activeRootLabel = String(chosenRoot.label || chosenRoot.root_id || 'primary');

        // Auto-open directly at the project's saved docs_rel_path or saved target path
        const autoPath = String(
            initialRelPath
            || selectedTarget?.workspace_rel_path
            || modalState.boundDocsRelPath
            || ''
        ).replace(/^\/+|\/+$/g, '');

        const ok = await browseModalDirectory(autoPath, { fallbackToRoot: true });
        if (ok) {
            await scanModalCurrentDirectory();
        }
    } catch (err) {
        modalState.loadingRoots = false;
        const info = await parseErrorInfo(err, t('Lỗi kết nối khi tải Workspace Roots', 'Connection error loading workspace roots'));
        if (info.isUnconfigured) {
            modalState.unconfigured = true;
            modalState.unconfiguredMessage = info.message;
        } else if (info.isUnbound) {
            modalState.unbound = true;
            modalState.unboundMessage = info.message;
        } else {
            modalState.rootsError = info.message;
        }
        renderDocBuildModal();
    }
}

async function browseModalDirectory(relPath = '', { fallbackToRoot = false } = {}) {
    if (!modalState.activeRootId || modalState.unconfigured || modalState.unbound) return false;
    modalState.loadingBrowse = true;
    modalState.browseError = '';
    modalState.dirFilter = '';
    renderDocBuildModal();

    const params = new URLSearchParams({
        root_id: modalState.activeRootId,
        rel_path: String(relPath || ''),
        project_id: modalState.projectId,
        scope_kind: 'docs',
        include_files: 'false'
    });

    try {
        const res = await PBWorkbench.apiFetch(`/sources/workspace/browse?${params.toString()}`, { method: 'GET' });
        if (!res.ok) {
            const info = await parseErrorInfo(res, t('Không thể duyệt thư mục', 'Failed to browse directory'));
            if (fallbackToRoot && relPath) {
                modalState.loadingBrowse = false;
                return browseModalDirectory('', { fallbackToRoot: false });
            }
            if (info.isUnconfigured) {
                modalState.unconfigured = true;
                modalState.unconfiguredMessage = info.message;
            } else if (info.isUnbound) {
                modalState.unbound = true;
                modalState.unboundMessage = info.message;
            } else {
                modalState.browseError = info.message;
            }
            modalState.loadingBrowse = false;
            renderDocBuildModal();
            return false;
        }

        const data = await res.json();
        modalState.currentRelPath = String(data?.rel_path ?? relPath ?? '');
        modalState.parentRelPath = data?.parent_rel_path !== undefined ? data.parent_rel_path : null;
        modalState.activeRootLabel = String(data?.root_label || modalState.activeRootLabel || modalState.activeRootId);
        modalState.breadcrumbs = Array.isArray(data?.breadcrumbs)
            ? data.breadcrumbs
            : buildFallbackBreadcrumbs(modalState.activeRootLabel, modalState.currentRelPath);
        modalState.directories = Array.isArray(data?.directories)
            ? data.directories
            : (Array.isArray(data?.entries) ? data.entries : []);
        modalState.dirTruncated = Boolean(data?.truncated);
        if (!modalState.activeTargetId || !modalState.targetDisplayName) {
            modalState.targetDisplayName = modalState.currentRelPath || modalState.activeRootLabel || 'document';
        }
        modalState.loadingBrowse = false;
        renderDocBuildModal();
        return true;
    } catch (err) {
        modalState.loadingBrowse = false;
        modalState.browseError = String(err?.message || err);
        renderDocBuildModal();
        return false;
    }
}

async function scanModalCurrentDirectory(relPathOverride = null) {
    if (!modalState.activeRootId || modalState.unconfigured || modalState.unbound || modalState.scanning) return;
    const targetRelPath = relPathOverride !== null ? String(relPathOverride) : modalState.currentRelPath;

    modalState.scanning = true;
    modalState.scanError = '';
    modalState.submitError = '';
    renderDocBuildModal();

    try {
        const body = {
            root_id: modalState.activeRootId,
            rel_path: targetRelPath,
            project_id: modalState.projectId,
            branch: modalState.branch,
            source_id: modalState.sourceId || null,
            recursive: Boolean(modalState.recursive),
            ext_filter: [],
            keyword: '',
            doc_group_filter: null
        };
        const res = await PBWorkbench.apiFetch('/sources/workspace/scan-docs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });

        if (!res.ok) {
            const info = await parseErrorInfo(res, t('Quét Dry-Run thất bại', 'Dry-run scan failed'));
            if (info.isUnconfigured) {
                modalState.unconfigured = true;
                modalState.unconfiguredMessage = info.message;
            } else if (info.isUnbound) {
                modalState.unbound = true;
                modalState.unboundMessage = info.message;
            } else {
                modalState.scanError = info.message;
                modalState.hasScanned = true;
                modalState.files = [];
            }
            modalState.scanning = false;
            renderDocBuildModal();
            return;
        }

        const data = await res.json();
        const rawFiles = Array.isArray(data?.files) ? data.files : [];
        modalState.files = rawFiles.map((f, idx) => normalizeScanFileRow(f, idx));
        modalState.hasScanned = true;
        modalState.scannedRelPath = String(data?.rel_path ?? targetRelPath);
        modalState.scanStats = {
            totalScanned: Number(data?.total_scanned ?? rawFiles.length),
            supportedCount: Number(data?.supported_count ?? modalState.files.filter((f) => f.supported).length),
            skippedSymlinks: Number(data?.skipped_symlinks ?? 0),
            skippedSensitive: Number(data?.skipped_sensitive ?? 0),
            truncated: Boolean(data?.truncated),
            maxFiles: Number(data?.max_files ?? data?.preview_limit ?? 0) || 0,
            returnedFiles: Number(data?.returned_files ?? rawFiles.length) || 0
        };

        // Auto-expand first non-empty taxonomy groups that have new or modified files
        modalState.expandedGroups = new Set();
        const grouped = getGroupedPreviewData();
        let autoExpanded = 0;
        grouped.forEach((b) => {
            if ((b.newCount > 0 || b.modifiedCount > 0) && autoExpanded < 3) {
                modalState.expandedGroups.add(b.group.id);
                autoExpanded += 1;
            }
        });
        if (autoExpanded === 0) {
            const firstNonEmpty = grouped.find((b) => b.files.length > 0);
            if (firstNonEmpty) modalState.expandedGroups.add(firstNonEmpty.group.id);
        }
    } catch (err) {
        modalState.scanError = String(err?.message || err);
        modalState.hasScanned = true;
        modalState.files = [];
    } finally {
        modalState.scanning = false;
        renderDocBuildModal();
    }
}

async function persistModalTarget(selectedGroups) {
    const relPath = modalState.hasScanned ? modalState.scannedRelPath : modalState.currentRelPath;
    const displayName = String(modalState.targetDisplayName || relPath || modalState.activeRootLabel || 'document').trim().slice(0, 120);
    const payload = {
        project_id: modalState.projectId,
        display_name: displayName,
        workspace_root_id: modalState.activeRootId || 'primary',
        workspace_rel_path: relPath || '',
        branch: modalState.branch || 'main',
        folder_mode: modalState.folderMode || 'taxonomy',
        selected_groups: selectedGroups
    };
    if (modalState.activeTargetId) {
        payload.target_id = modalState.activeTargetId;
    }

    const res = await PBWorkbench.apiFetch('/sources/doc-build/targets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Không thể lưu đường dẫn tài liệu', 'Failed to save document target'));
        throw new Error(info.message);
    }
    const data = await res.json();
    const saved = data?.target || data;
    if (saved?.target_id) {
        modalState.activeTargetId = String(saved.target_id);
        const idx = modalState.targets.findIndex((item) => String(item.target_id) === String(saved.target_id));
        if (idx >= 0) modalState.targets[idx] = saved;
        else modalState.targets.unshift(saved);
    }
    if (typeof modalState.onTargetsChanged === 'function') {
        try { modalState.onTargetsChanged(modalState.targets); } catch (_) { /* noop */ }
    }
    return saved;
}

async function deleteSavedTarget(targetId) {
    if (!targetId) return;
    const qs = new URLSearchParams({ project_id: modalState.projectId });
    const res = await PBWorkbench.apiFetch(`/sources/doc-build/targets/${encodeURIComponent(targetId)}?${qs.toString()}`, {
        method: 'DELETE'
    });
    if (!res.ok) {
        const info = await parseErrorInfo(res, t('Không thể xóa đường dẫn đã lưu', 'Failed to delete saved target'));
        PBWorkbench.showToast(info.message, 'error');
        return;
    }
    modalState.targets = modalState.targets.filter((item) => String(item.target_id) !== String(targetId));
    if (String(modalState.activeTargetId) === String(targetId)) {
        modalState.activeTargetId = '';
    }
    PBWorkbench.showToast(t('Đã xóa đường dẫn đã lưu.', 'Saved target deleted.'), 'info');
    if (typeof modalState.onTargetsChanged === 'function') {
        try { modalState.onTargetsChanged(modalState.targets); } catch (_) { /* noop */ }
    }
    stripRegistry.forEach((strip) => {
        if (strip.projectId === modalState.projectId) strip.refreshTargets();
    });
    renderDocBuildModal();
}

async function submitDocBuildJob() {
    if (modalState.submitting) return;
    if (!canImportServerDocs(null, modalState.projectId)) {
        PBWorkbench.showToast(t('Bạn không có quyền khởi tạo Build Tài liệu.', 'You lack permission to start document build.'), 'warning');
        return;
    }

    const relPath = modalState.hasScanned ? modalState.scannedRelPath : modalState.currentRelPath;
    const selectedRows = modalState.files.filter((row) => row.selected && row.selectable);
    if (modalState.hasScanned && selectedRows.length === 0) {
        modalState.submitError = t('Vui lòng chọn ít nhất một tài liệu để đồng bộ.', 'Please select at least one document to sync.');
        renderDocBuildModal();
        return;
    }

    const selectedGroupsSet = new Set();
    const selectedFilesPayload = selectedRows.map((row) => {
        const role = getEffectiveFileRole(row);
        const group = getEffectiveFileGroup(row);
        selectedGroupsSet.add(group);
        return {
            relative_path: row.relativePath,
            rel_path: row.relativePath,
            doc_role: role,
            doc_group: group,
            folder_path: `/${group}`
        };
    });
    const selectedGroups = Array.from(selectedGroupsSet);

    modalState.submitting = true;
    modalState.submitError = '';
    renderDocBuildModal();

    try {
        let targetId = modalState.activeTargetId || null;
        if (modalState.saveTarget) {
            const saved = await persistModalTarget(selectedGroups);
            if (saved?.target_id) targetId = String(saved.target_id);
        }

        const payload = {
            project_id: modalState.projectId,
            target_id: targetId,
            source_id: modalState.sourceId || '__default__',
            branch: modalState.branch || 'main',
            root_id: modalState.activeRootId || 'primary',
            rel_path: relPath || '',
            folder_mode: modalState.folderMode || 'taxonomy',
            selected_groups: selectedGroups
        };
        if (selectedFilesPayload.length > 0) {
            payload.selected_files = selectedFilesPayload;
            payload.file_overrides = selectedFilesPayload;
        }

        const res = await PBWorkbench.apiFetch('/sources/doc-build/jobs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        if (res.status === 409) {
            const info = await parseErrorInfo(res, t('Đã có tiến trình Build tài liệu đang chạy cho dự án này', 'A document build job is already running'));
            modalState.submitting = false;
            modalState.submitError = info.message;
            renderDocBuildModal();
            if (info.activeJobId) {
                PBWorkbench.showToast(t('Đang gắn vào tiến trình Build tài liệu hiện tại...', 'Attaching to active document build job...'), 'info');
                attachDocBuildJobStream(info.activeJobId, {
                    projectId: modalState.projectId,
                    targetId: targetId || '',
                    relPath,
                    branch: modalState.branch,
                    onComplete: modalState.onComplete
                });
            }
            return;
        }

        if (!res.ok) {
            const info = await parseErrorInfo(res, t('Không thể khởi tạo Build Tài liệu', 'Failed to start document build'));
            modalState.submitting = false;
            if (info.isUnbound) {
                modalState.unbound = true;
                modalState.unboundMessage = info.message;
            } else if (info.isUnconfigured) {
                modalState.unconfigured = true;
                modalState.unconfiguredMessage = info.message;
            } else {
                modalState.submitError = info.message;
            }
            renderDocBuildModal();
            return;
        }

        const job = await res.json();
        modalState.submitting = false;
        const jobId = String(job?.job_id || '');
        if (jobId) {
            PBWorkbench.showToast(t('Đã khởi tạo tiến trình Build & Sync Tài liệu.', 'Document build & sync started.'), 'info');
            attachDocBuildJobStream(jobId, {
                projectId: modalState.projectId,
                targetId: targetId || '',
                relPath,
                branch: modalState.branch,
                status: job.status || 'queued',
                phase: job.phase || 'scanning',
                onComplete: modalState.onComplete
            });
        }
        renderDocBuildModal();
    } catch (err) {
        modalState.submitting = false;
        modalState.submitError = String(err?.message || err);
        renderDocBuildModal();
    }
}

// ---------------------------------------------------------------------------
// Modal Delegated Event Handlers (Zero Inline Handlers)
// ---------------------------------------------------------------------------

function handleModalClick(e) {
    const navBtn = e.target.closest('[data-dbp-nav-projects]');
    if (navBtn) {
        closeDocBuildModal();
        navigateToWorkspaceProjects();
        return;
    }

    const liveBtn = e.target.closest('[data-dbp-live-action]');
    if (liveBtn) {
        handleLiveStripAction(liveBtn);
        return;
    }

    const targetSyncBtn = e.target.closest('[data-dbp-target-sync]');
    if (targetSyncBtn) {
        const tid = targetSyncBtn.dataset.dbpTargetSync || '';
        const target = modalState.targets.find((item) => String(item.target_id) === tid);
        if (target) {
            triggerQuickDocSync({
                projectId: modalState.projectId,
                sourceId: modalState.sourceId,
                branch: target.branch || modalState.branch,
                target,
                onComplete: modalState.onComplete
            });
        }
        return;
    }

    const targetDelBtn = e.target.closest('[data-dbp-target-delete]');
    if (targetDelBtn) {
        deleteSavedTarget(targetDelBtn.dataset.dbpTargetDelete || '');
        return;
    }

    const mapRemoveBtn = e.target.closest('[data-dbp-folder-map-remove]');
    if (mapRemoveBtn) {
        removeFolderMapping(mapRemoveBtn.dataset.dbpFolderMapRemove || '');
        return;
    }

    const actionEl = e.target.closest('[data-dbp-action]');
    if (actionEl) {
        const action = actionEl.dataset.dbpAction;
        if (action === 'toggle-folder-settings') {
            modalState.folderSettings.expanded = !modalState.folderSettings.expanded;
            renderDocBuildModal();
            return;
        }
        if (action === 'add-folder-mapping') {
            addDraftFolderMapping();
            return;
        }
        if (action === 'save-folder-settings') {
            submitProjectFolderSettings();
            return;
        }
        if (action === 'close-modal') {
            closeDocBuildModal();
            return;
        }
        if (action === 'go-up') {
            if (modalState.parentRelPath !== null) {
                browseModalDirectory(modalState.parentRelPath);
            }
            return;
        }
        if (action === 'scan-current') {
            scanModalCurrentDirectory();
            return;
        }
        if (action === 'select-changed') {
            modalState.files.forEach((row) => {
                if (row.selectable) row.selected = row.syncStatus !== 'unchanged';
            });
            renderDocBuildModal();
            return;
        }
        if (action === 'select-all') {
            modalState.files.forEach((row) => {
                if (row.selectable) row.selected = true;
            });
            renderDocBuildModal();
            return;
        }
        if (action === 'select-none') {
            modalState.files.forEach((row) => {
                row.selected = false;
            });
            renderDocBuildModal();
            return;
        }
        if (action === 'start-doc-build') {
            submitDocBuildJob();
            return;
        }
    }

    const crumbBtn = e.target.closest('[data-dbp-crumb]');
    if (crumbBtn) {
        browseModalDirectory(crumbBtn.dataset.dbpCrumb || '');
        return;
    }

    const enterBtn = e.target.closest('[data-dbp-enter-rel]');
    if (enterBtn) {
        e.stopPropagation();
        browseModalDirectory(enterBtn.dataset.dbpEnterRel || '');
        return;
    }

    const toggleGroupBtn = e.target.closest('[data-dbp-group-toggle]');
    if (toggleGroupBtn) {
        const gid = toggleGroupBtn.dataset.dbpGroupToggle || '';
        if (gid) {
            if (modalState.expandedGroups.has(gid)) modalState.expandedGroups.delete(gid);
            else modalState.expandedGroups.add(gid);
            renderDocBuildModal();
        }
        return;
    }

    const dirRow = e.target.closest('.dbp-dir-item');
    if (dirRow && dirRow.dataset.dbpDisabled !== '1') {
        const relPath = dirRow.dataset.dbpDirRel || '';
        modalState.currentRelPath = relPath;
        if (!modalState.activeTargetId) {
            modalState.targetDisplayName = relPath || modalState.activeRootLabel || 'document';
        }
        scanModalCurrentDirectory(relPath);
    }
}

function handleModalDblClick(e) {
    if (e.target.closest('button')) return;
    const dirRow = e.target.closest('.dbp-dir-item');
    if (dirRow && dirRow.dataset.dbpDisabled !== '1') {
        browseModalDirectory(dirRow.dataset.dbpDirRel || '');
    }
}

function handleModalChange(e) {
    const target = e.target;
    if (!target) return;

    if (target.dataset.dbpAction === 'switch-root') {
        const nextRoot = String(target.value || '');
        if (nextRoot) {
            modalState.activeRootId = nextRoot;
            const found = modalState.roots.find((r) => String(r.root_id) === nextRoot);
            modalState.activeRootLabel = String(found?.label || nextRoot);
            modalState.hasScanned = false;
            modalState.files = [];
            browseModalDirectory('');
        }
        return;
    }

    if (target.dataset.dbpAction === 'select-saved-target') {
        const tid = String(target.value || '');
        modalState.activeTargetId = tid;
        const found = modalState.targets.find((item) => String(item.target_id) === tid);
        if (found) {
            modalState.activeRootId = String(found.workspace_root_id || modalState.activeRootId || 'primary');
            modalState.folderMode = String(found.folder_mode || 'taxonomy');
            modalState.targetDisplayName = String(found.display_name || found.workspace_rel_path || '');
            browseModalDirectory(String(found.workspace_rel_path || ''), { fallbackToRoot: true }).then((ok) => {
                if (ok) scanModalCurrentDirectory();
            });
        } else {
            modalState.targetDisplayName = modalState.currentRelPath || modalState.activeRootLabel || 'document';
            renderDocBuildModal();
        }
        return;
    }

    const folderOptKey = target.dataset.dbpFolderOpt;
    if (folderOptKey) {
        const fs = modalState.folderSettings;
        if (folderOptKey === 'strictFixedDocFolders') {
            const nextStrict = Boolean(target.checked);
            fs.strictFixedDocFolders = nextStrict;
            fs.dirty = true;
            fs.error = '';
            fs.statusMsg = '';
            if (!nextStrict) {
                modalState.folderMode = 'preserve';
            } else if (modalState.folderMode === 'preserve') {
                modalState.folderMode = 'taxonomy';
            }
            renderDocBuildModal();
            return;
        }
        if (folderOptKey === 'draftGroup') {
            fs.draftGroup = String(target.value || '').trim();
            return;
        }
    }

    const optKey = target.dataset.dbpOpt;
    if (optKey) {
        if (target.type === 'checkbox') {
            modalState[optKey] = Boolean(target.checked);
        } else {
            modalState[optKey] = target.value;
        }
        renderDocBuildModal();
        return;
    }

    if (target.dataset.dbpPreviewFilter === 'sync') {
        modalState.previewSyncFilter = String(target.value || '');
        renderDocBuildModal();
        return;
    }

    if (target.dataset.dbpGroupCheck) {
        const gid = target.dataset.dbpGroupCheck;
        const checked = Boolean(target.checked);
        modalState.files.forEach((row) => {
            if (row.selectable && getEffectiveFileGroup(row) === gid) {
                row.selected = checked;
            }
        });
        renderDocBuildModal();
        return;
    }

    if (target.dataset.dbpFileIdx !== undefined) {
        const idx = Number(target.dataset.dbpFileIdx);
        const row = modalState.files.find((r) => r.idx === idx);
        if (row && row.selectable) {
            row.selected = Boolean(target.checked);
            renderDocBuildModal();
        }
        return;
    }

    if (target.dataset.dbpRoleIdx !== undefined) {
        const idx = Number(target.dataset.dbpRoleIdx);
        const row = modalState.files.find((r) => r.idx === idx);
        if (row) {
            row.overrideRole = String(target.value || '').trim().toLowerCase();
            const nextGroup = getEffectiveFileGroup(row);
            modalState.expandedGroups.add(nextGroup);
            renderDocBuildModal();
        }
    }
}

function handleModalInput(e) {
    const target = e.target;
    if (!target) return;

    if (target.dataset.dbpAction === 'filter-dirs') {
        modalState.dirFilter = String(target.value || '');
        const listEl = document.querySelector(`#${MODAL_ID} .dbp-dir-list`);
        if (listEl) listEl.innerHTML = renderModalDirectoriesHtml();
        return;
    }

    if (target.dataset.dbpOpt === 'targetDisplayName') {
        modalState.targetDisplayName = String(target.value || '');
        return;
    }

    if (target.dataset.dbpFolderOpt === 'draftPattern') {
        modalState.folderSettings.draftPattern = String(target.value || '');
        return;
    }

    if (target.dataset.dbpPreviewFilter === 'search') {
        modalState.previewSearch = String(target.value || '');
        const groupsEl = document.querySelector(`#${MODAL_ID} .dbp-taxonomy-groups`);
        if (groupsEl) {
            renderDocBuildModal();
            const restored = document.querySelector(`#${MODAL_ID} input[data-dbp-preview-filter="search"]`);
            if (restored) {
                restored.focus();
                restored.setSelectionRange(restored.value.length, restored.value.length);
            }
        }
    }
}

function handleModalKeyDown(e) {
    if (e.key === 'Enter' && e.target && e.target.id === 'dbpMapPatternInput') {
        e.preventDefault();
        addDraftFolderMapping();
    }
}

export function closeDocBuildModal() {
    if (typeof document === 'undefined') return;
    const dialog = document.getElementById(MODAL_ID);
    if (dialog && dialog.open) {
        dialog.close('dismiss');
    }
}

export async function openDocBuildModal(options = {}) {
    const projectId = resolveProjectId(options.projectId);
    const account = resolveAccount(options.account);

    if (!canImportServerDocs(account, projectId)) {
        PBWorkbench.showToast(
            t('Tài khoản hiện tại không có quyền cấu hình hoặc Build tài liệu từ Server.', 'Current account lacks permission to configure or build server documents.'),
            'warning'
        );
        return;
    }

    const taxonomy = await loadTaxonomy(options.taxonomy || null);

    modalState.projectId = projectId;
    modalState.account = account || null;
    modalState.sourceId = String(options.sourceId || '').trim();
    modalState.branch = resolveBranch(options.branch);
    modalState.taxonomy = taxonomy;
    modalState.folderMode = 'taxonomy';
    modalState.onComplete = typeof options.onComplete === 'function' ? options.onComplete : null;
    modalState.onTargetsChanged = typeof options.onTargetsChanged === 'function' ? options.onTargetsChanged : null;

    modalState.hasScanned = false;
    modalState.files = [];
    modalState.scanError = '';
    modalState.submitError = '';
    modalState.previewSearch = '';
    modalState.previewSyncFilter = '';
    modalState.saveTarget = true;
    modalState.submitting = false;
    modalState.folderSettings = {
        expanded: true,
        loading: false,
        loaded: false,
        saving: false,
        dirty: false,
        readOnly: !canManageDocFolderSettings(account, projectId),
        readOnlyReason: !canManageDocFolderSettings(account, projectId)
            ? t(
                'Chế độ chỉ đọc: Cần quyền docs:manage_folders hoặc Quản trị viên để lưu cấu hình thư mục dự án.',
                'Read-only: docs:manage_folders permission or Admin role is required to save project folder settings.'
            )
            : '',
        error: '',
        statusMsg: '',
        strictFixedDocFolders: true,
        folderMapping: {},
        taxonomyGroups: taxonomy?.groups || DEFAULT_DOC_TAXONOMY.groups,
        draftPattern: '',
        draftGroup: taxonomy?.groups?.[0]?.id || '01-requirements'
    };

    const dialog = ensureModalDialog();
    if (!dialog) return;

    renderDocBuildModal();
    if (!dialog.open) {
        if (typeof dialog.showModal === 'function') {
            dialog.showModal();
        } else {
            dialog.setAttribute('open', '');
        }
    }

    await loadModalTargetsAndRoots(options.targetId || '', options.initialRelPath || '');
}

// ---------------------------------------------------------------------------
// Global Export Bridge (`window.PBDocBuildPanel`)
// ---------------------------------------------------------------------------

const PBDocBuildPanel = {
    ensureDocBuildPanelStyles,
    canImportServerDocs,
    canManageDocFolderSettings,
    getEffectiveProjectMembershipRole,
    renderDocBuildToolbarStrip,
    openDocBuildModal,
    closeDocBuildModal,
    attachDocBuildJobStream,
    disconnectDocBuildJobStream,
    triggerQuickDocSync,
    fetchDocBuildTargets,
    fetchDocFolderSettings,
    saveDocFolderSettings,
    runDocBuildPreview,
    DEFAULT_DOC_TAXONOMY
};

if (typeof window !== 'undefined') {
    window.PBDocBuildPanel = PBDocBuildPanel;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBDocBuildPanel = PBDocBuildPanel;
}

export default PBDocBuildPanel;
