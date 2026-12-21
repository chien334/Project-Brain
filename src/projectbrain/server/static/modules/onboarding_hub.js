/**
 * ProjectBrain GES ODC — Onboarding & Handover Hub (`onboarding_hub.js`)
 *
 * Lazy-loaded SPA module exporting `init({ workbench, container, route })` and `onActivate()`.
 * Provides two accessible tabs:
 * 1. Client Onboarding Kit (`code-ges-gen` / CodeVista + MCP)
 * 2. Project Onboarding & Handover Pack (role-tailored checklist, Approved Docs,
 *    God Nodes & Communities, Active Learned Rules, Blind-Spots, safe Markdown preview)
 *
 * Security invariants:
 * - Every dynamic value is escaped via `escapeHTML` or rendered via `PBWorkbench.renderSafeMarkdown`.
 * - Issued `pb_pat_*` tokens live strictly in transient memory and are cleared on context/account/client change.
 * - `trainee` users never see the "Issue Scoped PAT Token" or "Download .md" controls.
 * - HTTP 403 responses clear displayed state and render a clean restricted-access message.
 */

import { PBWorkbench } from './workbench_bridge.js';

const STYLE_ID = 'ges-onb-styles';
const CLIENT_TYPES = ['cli', 'vscode', 'desktop'];
const HANDOVER_ROLES = [
    { value: 'developer', label: 'Developer' },
    { value: 'ba', label: 'Business Analyst (BA)' },
    { value: 'pm', label: 'Project Manager (PM)' },
    { value: 'qc', label: 'QC / QA Engineer' },
    { value: 'tech_lead', label: 'Tech Lead / Architect' },
    { value: 'trainee', label: 'Trainee / Intern' }
];

function getOnbLocale() {
    const i18nLoc = (typeof window !== 'undefined' && window.PB_I18N && typeof window.PB_I18N.getLocale === 'function')
        ? window.PB_I18N.getLocale()
        : '';
    const stored = (typeof localStorage !== 'undefined') ? localStorage.getItem('pb_locale') : '';
    const raw = i18nLoc || stored || 'vi';
    return String(raw || 'vi').toLowerCase().startsWith('en') ? 'en' : 'vi';
}

const ONB_LABELS = {
    title: { vi: 'Kết nối CodeVista', en: 'Connect CodeVista' },
    subtitle: { vi: 'Bộ cấu hình CodeVista Gateway + MCP và gói bàn giao theo vai trò cho ngày đầu tiên.', en: 'CodeVista Gateway + MCP configuration kit and role-based Day-1 handover packs.' },
    blockedSubtitle: { vi: 'Bộ kit CodeVista theo dự án và gói bàn giao theo vai trò.', en: 'Project-scoped CodeVista kit and role-tailored handover pack.' },
    blockedTitle: { vi: 'Không có quyền truy cập (403):', en: 'Restricted Access (403):' },
    blockedMsg: { vi: 'Onboarding Hub không khả dụng cho tài khoản auditor hoặc client.', en: 'Onboarding Hub is not available for auditor or client accounts.' },
    projectBadge: { vi: 'Dự án', en: 'Project' },
    refresh: { vi: 'Làm mới', en: 'Refresh' },
    tabKit: { vi: 'Cài đặt CodeVista (3 bước)', en: 'CodeVista Setup (3 steps)' },
    tabPack: { vi: 'Gói bàn giao', en: 'Handover Pack' },
    toolsCount: { vi: '{count} công cụ', en: '{count} tools' },
    tablistAria: { vi: 'Các mục Onboarding Hub', en: 'Onboarding Hub sections' },
    clientType: { vi: 'Loại ứng dụng CodeVista', en: 'CodeVista Client Type' },
    loadTemplate: { vi: 'Tải bộ kit mẫu', en: 'Load Template Kit' },
    loading: { vi: 'Đang tải…', en: 'Loading…' },
    ttl: { vi: 'Hạn token (ngày, tối đa {max})', en: 'PAT TTL (days, max {max})' },
    minting: { vi: 'Đang tạo token…', en: 'Minting…' },
    oneClick: { vi: 'Tạo Token & Copy cấu hình CodeVista', en: 'Create Token & Copy CodeVista Config' },
    templateOnly: { vi: 'Chỉ xem mẫu (tài khoản trainee không được tạo token)', en: 'Template mode only (trainee cannot issue PATs)' },
    kitLoading: { vi: 'Đang tải bộ cài đặt…', en: 'Fetching onboarding kit…' },
    kitLoaded: { vi: 'Đã tải bộ kit {client} cho dự án {project}.', en: 'Loaded {client} kit for project {project}.' },
    errorPrefix: { vi: 'Lỗi:', en: 'Error:' },
    restrictedPrefix: { vi: 'Không có quyền truy cập (403):', en: 'Restricted Access (403):' },
    tokenWarnTitle: { vi: 'Token PAT một lần đã được nhúng:', en: 'One-Time Scoped PAT Embedded:' },
    tokenWarnBody: { vi: 'Token {prefix} (hết hạn sau {ttl} ngày) đã được nhúng trong .mcp.json bên dưới. Token không lưu trong trình duyệt và sẽ bị xóa nếu bạn đổi dự án hoặc tải lại trang. Không commit token lên Git.', en: 'A scoped {prefix} token (expires in {ttl} day(s)) is embedded in .mcp.json below. It is NOT saved in browser storage and will be cleared if you switch project or refresh. Never commit it to Git.' },
    step1Title: { vi: 'Bước 1: Kiểm tra / Cài đặt CodeVista CLI', en: 'Step 1: Check / Install CodeVista CLI' },
    step1Desc: { vi: 'Kiểm tra CodeVista CLI đã được cài trên máy chưa. Nếu chưa, cài bằng npm toàn cục rồi kiểm tra phiên bản.', en: 'Check whether CodeVista CLI is installed. If not, install it globally with npm and verify the version.' },
    step1CopyLabel: { vi: 'Lệnh cài đặt & kiểm tra CLI', en: 'Install & check CLI commands' },
    step1InstallBlockTitle: { vi: 'Kiểm tra / cài đặt CLI', en: 'Check / install CLI' },
    step2Title: { vi: 'Bước 2: Quyền MCP theo Vai trò của bạn + Lấy Cấu hình & Token', en: 'Step 2: Your Role MCP Permissions + Get Config & Token' },
    step2Desc: { vi: 'Xem các công cụ MCP được phép theo vai trò của bạn, sau đó tạo token và sao chép codevista.json + .mcp.json.', en: 'Review the MCP tools allowed for your role, then issue a token and copy codevista.json + .mcp.json.' },
    rolePresetLabel: { vi: 'Vai trò MCP (role_preset)', en: 'MCP Role (role_preset)' },
    allowedToolsLabel: { vi: 'Công cụ MCP được phép', en: 'Allowed MCP tools' },
    allTools: { vi: 'Tất cả công cụ (*)', en: 'All tools (*)' },
    noRoleData: { vi: 'Tải bộ kit mẫu để xem quyền MCP theo vai trò của bạn.', en: 'Load the template kit to view the MCP permissions for your role.' },
    oneClickHint: { vi: 'Một cú nhấp tạo token dùng một lần và điền sẵn vào .mcp.json để bạn sao chép ngay.', en: 'One click issues a one-time scoped token and fills it into .mcp.json for immediate copy.' },
    codevistaTitle: { vi: 'codevista.json (Gateway quản lý)', en: 'codevista.json (Managed Gateway)' },
    mcpTitle: { vi: '.mcp.json (Project-Brain MCP + Proxy)', en: '.mcp.json (Project-Brain MCP + Proxy)' },
    copy: { vi: 'Sao chép', en: 'Copy' },
    copied: { vi: 'Đã sao chép', en: 'Copied' },
    copyFailed: { vi: 'Sao chép thất bại', en: 'Copy failed' },
    kitNeeded: { vi: 'Chọn loại ứng dụng và bấm "Tải bộ kit mẫu" cho dự án {project} để xem cấu hình và quyền MCP.', en: 'Select a client type and load the onboarding kit for project {project} to view configuration and MCP permissions.' },
    step3Title: { vi: 'Bước 3: Kiểm tra kết nối (codevista whoami & codevista mcp list)', en: 'Step 3: Verify connection (codevista whoami & codevista mcp list)' },
    step3Desc: { vi: 'Chạy các lệnh kiểm tra để xác nhận đã đăng nhập và MCP Project-Brain hoạt động.', en: 'Run the verification commands to confirm sign-in and that Project-Brain MCP is live.' },
    verifyCommandsTitle: { vi: 'Lệnh kiểm tra kết nối', en: 'Connection verification commands' },
    loginCommandsTitle: { vi: 'Lệnh đăng nhập nhanh', en: 'Quick Sign-In Commands' },
    setupStepsTitle: { vi: 'Các bước thiết lập', en: 'Setup Steps' },
    lockdownTitle: { vi: 'CodeVista lockProviders & Tương thích MCP', en: 'CodeVista lockProviders & MCP Compatibility' },
    packRole: { vi: 'Vai trò bàn giao', en: 'Handover Role' },
    packBranch: { vi: 'Nhánh', en: 'Branch' },
    packGenerate: { vi: 'Tạo gói bàn giao', en: 'Generate Handover Pack' },
    packGenerating: { vi: 'Đang tạo…', en: 'Generating…' },
    packDownload: { vi: 'Tải xuống .md', en: 'Download .md' },
    packTraineeNote: { vi: 'Chỉ xem tài liệu đã duyệt (trainee không được tải xuống)', en: 'Approved-only preview (download disabled for trainee)' },
    packBuilding: { vi: 'Đang tổng hợp gói bàn giao…', en: 'Building handover pack…' },
    packReady: { vi: 'Gói bàn giao đã sẵn sàng cho {role} trên nhánh {branch}.', en: 'Handover pack ready for {role} on branch {branch}.' },
    packIntro: { vi: 'Chọn vai trò và bấm Tạo gói bàn giao để tổng hợp tài liệu, kiến trúc và quy tắc đã học của dự án.', en: 'Choose a role and click Generate Handover Pack to aggregate project docs, architecture, and learned rules.' },
    approvedDocs: { vi: 'Tài liệu đã duyệt', en: 'Approved Docs' },
    codeGraphNodes: { vi: 'Node CodeGraph', en: 'CodeGraph Nodes' },
    activeRules: { vi: 'Quy tắc AI đang hoạt động', en: 'Active Learned Rules' },
    docCoverage: { vi: 'Độ phủ tài liệu', en: 'Doc Coverage' },
    checklistTitle: { vi: 'Checklist ngày đầu tiên', en: 'Day-1 Onboarding Checklist' },
    approvedDocsCatalog: { vi: 'Danh mục tài liệu đã duyệt', en: 'Approved Docs Catalog' },
    noApprovedDocs: { vi: 'Chưa có tài liệu đã duyệt nào được lập chỉ mục cho nhánh này.', en: 'No approved documents indexed for this branch yet.' },
    godNodesTitle: { vi: 'Node kiến trúc trọng tâm (God Nodes)', en: 'Top Architecture God Nodes' },
    codeGraphEmpty: { vi: 'CodeGraph chưa được lập chỉ mục cho dự án/nhánh này.', en: 'CodeGraph is not indexed yet for this project/branch.' },
    topCommunities: { vi: 'Cộng đồng tiêu biểu:', en: 'Top Communities:' },
    rulesTitle: { vi: 'Quy tắc đã học & lưu ý nghiệp vụ (M8)', en: 'Active Learned Rules & Domain Gotchas (M8)' },
    noRules: { vi: 'Chưa có quy tắc đã học nào đang hoạt động.', en: 'No active learned rules recorded yet.' },
    blindSpotsTitle: { vi: 'Checklist điểm mù tài liệu', en: 'Documentation Blind-Spots Checklist' },
    noBlindSpots: { vi: 'Không có module nào bị đánh dấu thiếu tài liệu.', en: 'No undocumented modules flagged.' },
    stackRisks: { vi: 'Rủi ro stack tĩnh:', en: 'Static Stack Risks:' },
    markdownPreview: { vi: 'Xem trước Markdown', en: 'Markdown Preview' },
    docKeyCol: { vi: 'Mã tài liệu', en: 'Doc Key' },
    titleCol: { vi: 'Tiêu đề', en: 'Title' },
    verCol: { vi: 'Phiên bản', en: 'Ver' },
    roleCol: { vi: 'Loại', en: 'Role' },
    symbolCol: { vi: 'Biểu tượng', en: 'Symbol' },
    moduleCol: { vi: 'Module', en: 'Module' },
    degCol: { vi: 'Bậc', en: 'Deg' },
    exportNotAllowed: { vi: 'Tài khoản trainee không được phép xuất Markdown.', en: 'Markdown export is not permitted for trainee accounts.' },
    tokenTraineeDenied: { vi: 'Tài khoản trainee không thể tạo token PAT nhúng.', en: 'Trainee accounts cannot issue embedded PAT tokens.' },
    tokenIssuedToast: { vi: 'Đã tạo token PAT dùng một lần. Hãy lưu an toàn — token sẽ không hiển thị lại.', en: 'Scoped PAT token issued once. Save it securely — it will not be shown again.' },
    forbidden403: { vi: 'Không có quyền truy cập (403).', en: 'Access forbidden (HTTP 403).' },
    kitLoadFail: { vi: 'Không thể tải bộ cài đặt (HTTP {status}).', en: 'Failed to load onboarding kit (HTTP {status}).' },
    packLoadFail: { vi: 'Không thể tải gói bàn giao (HTTP {status}).', en: 'Failed to load handover pack (HTTP {status}).' },
    kitLoadError: { vi: 'Không thể tải bộ cài đặt.', en: 'Unable to load onboarding kit.' },
    packLoadError: { vi: 'Không thể tải gói bàn giao.', en: 'Unable to load handover pack.' }
};

function tr(key, vars = null) {
    const entry = ONB_LABELS[key];
    if (!entry) return key;
    const locale = getOnbLocale();
    let text = locale === 'vi' ? entry.vi : entry.en;
    if (vars && typeof vars === 'object') {
        text = text.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, token) => {
            return Object.prototype.hasOwnProperty.call(vars, token) ? String(vars[token]) : match;
        });
    }
    return text;
}

let wb = PBWorkbench;
let hostContainer = null;
let initialized = false;
let boundRoot = null;
let copyFeedbackTimers = new WeakMap();
let lastAnnouncement = '';
let kitFetchSeq = 0;
let packFetchSeq = 0;
let unsubscribeContext = null;
let unsubscribeAccount = null;
let localeListenerBound = false;

const state = {
    activeTab: 'kit', // 'kit' | 'pack'
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    clientType: 'cli',
    ttlDays: 30,
    role: 'developer',
    kit: null,
    kitLoading: false,
    kitError: '',
    kitForbidden: false,
    issuingToken: false,
    pack: null,
    packLoading: false,
    packError: '',
    packForbidden: false,
    checkedItems: new Set()
};

function esc(value) {
    return wb.escapeHTML(value);
}

function renderMd(markdown) {
    if (typeof wb.renderSafeMarkdown === 'function') {
        return wb.renderSafeMarkdown(markdown);
    }
    if (typeof PBWorkbench.renderSafeMarkdown === 'function') {
        return PBWorkbench.renderSafeMarkdown(markdown);
    }
    return `<pre>${esc(markdown)}</pre>`;
}

function getAccount() {
    return typeof wb.getAccount === 'function' ? wb.getAccount() : null;
}

function isTraineeAccount(account = getAccount()) {
    if (!account) return true;
    const role = String(account.role || 'reader').trim().toLowerCase();
    if (role === 'admin') return false;
    const primary = String(account.primary_persona || '').trim().toLowerCase();
    const active = String(account.active_persona || primary).trim().toLowerCase();
    return primary === 'trainee' || active === 'trainee' || role === 'reader';
}

function isBlockedAccount(account = getAccount()) {
    if (!account) return false;
    const role = String(account.role || 'reader').trim().toLowerCase();
    if (role === 'admin') return false;
    const primary = String(account.primary_persona || '').trim().toLowerCase();
    const active = String(account.active_persona || primary).trim().toLowerCase();
    const caps = Array.isArray(account.capabilities) ? account.capabilities : [];
    return (
        primary === 'auditor' ||
        active === 'auditor' ||
        primary === 'client' ||
        active === 'client' ||
        caps.includes('portal:only')
    );
}

function defaultRoleForAccount(account = getAccount()) {
    if (!account) return 'developer';
    const candidate = String(account.active_persona || account.primary_persona || 'developer')
        .trim()
        .toLowerCase();
    if (HANDOVER_ROLES.some((r) => r.value === candidate)) {
        return candidate;
    }
    return 'developer';
}

function syncContextState() {
    const ctx = typeof wb.getContext === 'function' ? (wb.getContext() || {}) : {};
    const nextProject = String(ctx.projectId || 'default').trim() || 'default';
    const nextSource = String(ctx.sourceId || '').trim();
    const rawBranch = String(ctx.branch || 'main').trim();
    const nextBranch = (!rawBranch || rawBranch === '%') ? 'main' : rawBranch;

    const projectChanged = nextProject !== state.projectId || nextSource !== state.sourceId;
    state.projectId = nextProject;
    state.sourceId = nextSource;
    state.branch = nextBranch;

    if (projectChanged) {
        clearEphemeralKitToken();
        state.checkedItems.clear();
        state.pack = null;
        state.kit = null;
    }
    return projectChanged;
}

function clearEphemeralKitToken() {
    if (state.kit && state.kit.token_embedded) {
        state.kit = null;
    }
}

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .ges-onb-shell {
            display: flex;
            flex-direction: column;
            gap: 1rem;
            color: var(--text-primary);
        }
        .ges-onb-header {
            display: flex;
            align-items: flex-start;
            justify-content: space-between;
            gap: 1rem;
            flex-wrap: wrap;
        }
        .ges-onb-title {
            margin: 0;
            font-size: 1.25rem;
            font-weight: 700;
            line-height: 1.3;
        }
        .ges-onb-subtitle {
            margin: 0.25rem 0 0;
            color: var(--text-muted);
            font-size: 0.875rem;
        }
        .ges-onb-header-actions {
            display: flex;
            align-items: center;
            gap: 0.5rem;
            flex-wrap: wrap;
        }
        .ges-onb-badge {
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
            padding: 0.25rem 0.6rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            color: var(--text-primary);
        }
        .ges-onb-badge-brand {
            background: var(--brand-tint);
            color: var(--brand);
            border-color: var(--brand);
        }
        .ges-onb-badge-warn {
            color: var(--amber);
            border-color: var(--amber);
            background: var(--bg-elevated);
        }
        .ges-onb-badge-danger {
            color: var(--danger);
            border-color: var(--danger);
            background: var(--bg-elevated);
        }
        .ges-onb-badge-ok {
            color: var(--success);
            border-color: var(--success);
            background: var(--bg-elevated);
        }
        .ges-onb-tablist {
            display: flex;
            gap: 0.25rem;
            overflow-x: auto;
            border-bottom: 1px solid var(--border-subtle);
            scrollbar-width: thin;
        }
        .ges-onb-tab {
            position: relative;
            flex: none;
            appearance: none;
            border: 0;
            background: transparent;
            color: var(--text-muted);
            font: inherit;
            font-size: 0.9rem;
            font-weight: 600;
            padding: 0.65rem 1rem;
            cursor: pointer;
            white-space: nowrap;
        }
        .ges-onb-tab:hover {
            color: var(--text-primary);
        }
        .ges-onb-tab:focus-visible {
            outline: 2px solid var(--brand);
            outline-offset: -2px;
        }
        .ges-onb-tab[aria-selected="true"] {
            color: var(--brand);
        }
        .ges-onb-tab[aria-selected="true"]::after {
            content: "";
            position: absolute;
            inset: auto 0 0;
            border-block-end: 3px solid var(--brand);
        }
        .ges-onb-panel-inner {
            display: flex;
            flex-direction: column;
            gap: 1rem;
            padding-block-start: 0.75rem;
        }
        .ges-onb-controls {
            display: flex;
            align-items: flex-end;
            gap: 0.75rem;
            flex-wrap: wrap;
            padding: 0.875rem;
            border: 1px solid var(--border-subtle);
            border-radius: 10px;
            background: var(--bg-surface);
        }
        .ges-onb-field {
            display: flex;
            flex-direction: column;
            gap: 0.3rem;
            min-inline-size: 140px;
        }
        .ges-onb-label {
            font-size: 0.78rem;
            font-weight: 600;
            color: var(--text-muted);
        }
        .ges-onb-select,
        .ges-onb-input {
            padding: 0.45rem 0.65rem;
            border-radius: 6px;
            border: 1px solid var(--border-strong);
            background: var(--bg-elevated);
            color: var(--text-primary);
            font: inherit;
            font-size: 0.875rem;
            min-block-size: 34px;
        }
        .ges-onb-btn {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            gap: 0.4rem;
            padding: 0.45rem 0.9rem;
            min-inline-size: 24px;
            min-block-size: 34px;
            border-radius: 6px;
            border: 1px solid var(--border-strong);
            background: var(--bg-elevated);
            color: var(--text-primary);
            font: inherit;
            font-size: 0.85rem;
            font-weight: 600;
            cursor: pointer;
        }
        .ges-onb-btn:hover:not(:disabled) {
            border-color: var(--brand);
            color: var(--brand);
        }
        .ges-onb-btn:disabled {
            opacity: 0.6;
            cursor: not-allowed;
        }
        .ges-onb-btn-primary {
            background: var(--brand);
            border-color: var(--brand);
            color: var(--brand-on);
        }
        .ges-onb-btn-primary:hover:not(:disabled) {
            opacity: 0.92;
            color: var(--brand-on);
        }
        .ges-onb-btn-warn {
            border-color: var(--amber);
            color: var(--amber);
        }
        .ges-onb-card {
            border: 1px solid var(--border-subtle);
            border-radius: 10px;
            background: var(--bg-surface);
            padding: 0.95rem 1rem;
            display: flex;
            flex-direction: column;
            gap: 0.6rem;
        }
        .ges-onb-card-head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.75rem;
            flex-wrap: wrap;
        }
        .ges-onb-card-title {
            margin: 0;
            font-size: 0.95rem;
            font-weight: 700;
        }
        .ges-onb-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
            gap: 1rem;
        }
        .ges-onb-stats {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 0.75rem;
        }
        .ges-onb-stat {
            border: 1px solid var(--border-subtle);
            border-radius: 8px;
            background: var(--bg-elevated);
            padding: 0.65rem 0.85rem;
        }
        .ges-onb-stat-label {
            font-size: 0.75rem;
            color: var(--text-muted);
        }
        .ges-onb-stat-value {
            font-size: 1.25rem;
            font-weight: 700;
            margin-top: 0.15rem;
        }
        .ges-onb-pre-wrap {
            position: relative;
        }
        .ges-onb-pre {
            margin: 0;
            padding: 0.85rem;
            border-radius: 8px;
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            color: var(--text-primary);
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.8rem;
            line-height: 1.45;
            overflow-x: auto;
            max-block-size: 320px;
            white-space: pre;
        }
        .ges-onb-copy-wrap {
            position: relative;
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
        }
        .ges-onb-copy-btn {
            min-inline-size: 24px;
            min-block-size: 28px;
            padding: 0.25rem 0.6rem;
            font-size: 0.78rem;
        }
        .ges-onb-copy-btn[data-copied] {
            border-color: var(--success);
            color: var(--success);
        }
        .ges-onb-copy-btn[data-failed] {
            border-color: var(--danger);
            color: var(--danger);
        }
        .ges-onb-copy-tip {
            font-size: 0.75rem;
            font-weight: 600;
            opacity: 0;
            transition: opacity 0.15s ease;
            color: var(--text-muted);
            min-inline-size: 46px;
        }
        .ges-onb-copy-btn[data-copied] + .ges-onb-copy-tip {
            opacity: 1;
            color: var(--success);
        }
        .ges-onb-copy-btn[data-failed] + .ges-onb-copy-tip {
            opacity: 1;
            color: var(--danger);
        }
        @media (prefers-reduced-motion: reduce) {
            .ges-onb-copy-tip {
                transition: none;
            }
        }
        .ges-onb-alert {
            padding: 0.75rem 0.95rem;
            border-radius: 8px;
            border: 1px solid var(--border-strong);
            background: var(--bg-elevated);
            font-size: 0.85rem;
            line-height: 1.45;
        }
        .ges-onb-alert-warn {
            border-color: var(--amber);
        }
        .ges-onb-alert-danger {
            border-color: var(--danger);
            color: var(--danger);
        }
        .ges-onb-alert-info {
            border-color: var(--info);
        }
        .ges-onb-list {
            margin: 0;
            padding-inline-start: 1.25rem;
            display: flex;
            flex-direction: column;
            gap: 0.45rem;
            font-size: 0.86rem;
            line-height: 1.45;
        }
        .ges-onb-checklist {
            list-style: none;
            margin: 0;
            padding: 0;
            display: flex;
            flex-direction: column;
            gap: 0.55rem;
        }
        .ges-onb-check-item {
            display: flex;
            align-items: flex-start;
            gap: 0.6rem;
            padding: 0.55rem 0.7rem;
            border: 1px solid var(--border-subtle);
            border-radius: 8px;
            background: var(--bg-elevated);
            font-size: 0.86rem;
        }
        .ges-onb-check-item input[type="checkbox"] {
            margin-top: 0.2rem;
            flex: none;
        }
        .ges-onb-check-meta {
            color: var(--text-muted);
            font-size: 0.8rem;
            margin-top: 0.15rem;
        }
        .ges-onb-table-wrap {
            overflow-x: auto;
        }
        .ges-onb-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.84rem;
        }
        .ges-onb-table th,
        .ges-onb-table td {
            padding: 0.5rem 0.65rem;
            text-align: left;
            border-bottom: 1px solid var(--border-subtle);
            vertical-align: top;
        }
        .ges-onb-table th {
            color: var(--text-muted);
            font-weight: 600;
            font-size: 0.78rem;
        }
        .ges-onb-markdown {
            padding: 0.9rem 1rem;
            border-radius: 8px;
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            font-size: 0.87rem;
            line-height: 1.55;
            overflow-x: auto;
        }
        .ges-onb-markdown table {
            width: 100%;
            border-collapse: collapse;
            margin: 0.75rem 0;
        }
        .ges-onb-markdown th,
        .ges-onb-markdown td {
            border: 1px solid var(--border-subtle);
            padding: 0.4rem 0.6rem;
            text-align: left;
        }
        .ges-onb-markdown pre {
            overflow-x: auto;
            padding: 0.65rem;
            border-radius: 6px;
            background: var(--bg-surface);
        }
        .ges-onb-muted {
            color: var(--text-muted);
            font-size: 0.84rem;
            margin: 0;
        }
        .ges-onb-code-inline {
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.82em;
            padding: 0.1rem 0.35rem;
            border-radius: 4px;
            background: var(--bg-surface);
            border: 1px solid var(--border-subtle);
        }
        .ges-step-wizard {
            display: flex;
            flex-direction: column;
            gap: 1rem;
        }
        .ges-step-card {
            position: relative;
        }
        .ges-onb-role-box {
            display: flex;
            flex-direction: column;
            gap: 0.55rem;
            padding: 0.75rem 0.85rem;
            border: 1px solid var(--border-subtle);
            border-radius: 8px;
            background: var(--bg-elevated);
        }
        .ges-onb-role-row {
            display: flex;
            align-items: center;
            gap: 0.6rem;
            flex-wrap: wrap;
        }
        .ges-onb-tool-badges {
            display: flex;
            flex-wrap: wrap;
            gap: 0.35rem;
        }
        .ges-onb-shell {
            gap: 0.65rem;
        }
        .ges-onb-topbar {
            display: flex;
            align-items: center;
            gap: 0.6rem;
            flex-wrap: wrap;
            padding: 0.45rem 0.7rem;
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-md, 10px);
            background: var(--bg-surface);
        }
        .ges-onb-topbar-brand {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            min-width: 0;
        }
        .ges-onb-topbar .ges-onb-title {
            font-size: 1.05rem;
            white-space: nowrap;
        }
        .ges-onb-project-pill {
            font-size: 0.72rem;
            font-weight: 600;
            padding: 0.12rem 0.5rem;
            max-width: 200px;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }
        .ges-onb-tablist.ges-onb-tablist-compact {
            display: flex;
            align-items: center;
            gap: 0.25rem;
            flex: 1 1 auto;
            flex-wrap: wrap;
            border-bottom: 0;
            padding: 0;
            overflow: visible;
        }
        .ges-onb-tablist-compact .ges-onb-tab {
            padding: 0.34rem 0.68rem;
            font-size: 0.8rem;
            font-weight: 600;
            border-radius: var(--radius-sm, 8px);
            border: 1px solid transparent;
        }
        .ges-onb-tablist-compact .ges-onb-tab:hover {
            background: var(--bg-elevated);
        }
        .ges-onb-tablist-compact .ges-onb-tab[aria-selected="true"] {
            background: var(--brand-tint);
            border-color: color-mix(in oklab, var(--brand) 38%, transparent);
            color: var(--brand);
        }
        .ges-onb-tablist-compact .ges-onb-tab[aria-selected="true"]::after {
            content: none;
            display: none;
        }
        .ges-onb-topbar-actions {
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
            margin-inline-start: auto;
        }
        .ges-onb-btn.ges-onb-icon-btn {
            width: 34px;
            min-inline-size: 34px;
            min-block-size: 34px;
            padding: 0;
            border-radius: 8px;
        }
        .ges-onb-panel-inner {
            padding-block-start: 0.25rem;
            gap: 0.7rem;
        }
        .ges-step-wizard {
            gap: 0.75rem;
        }
        .ges-onb-shell .ges-step-card {
            padding: 0.8rem 0.95rem !important;
            gap: 0.45rem;
        }
        .ges-onb-shell .ges-step-card::before {
            content: none !important;
            display: none !important;
        }
        .ges-onb-card-head.ges-step-head {
            justify-content: flex-start;
            align-items: center;
            gap: 0.55rem;
            flex-wrap: nowrap;
        }
        .ges-onb-step-num {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 26px;
            height: 26px;
            flex: 0 0 26px;
            border-radius: 999px;
            border: 1px solid color-mix(in oklab, var(--brand) 42%, transparent);
            background: var(--brand-tint);
            color: var(--brand);
            font-family: var(--font-mono);
            font-size: 0.75rem;
            font-weight: 700;
            line-height: 1;
        }
        .ges-step-card[data-step="1"] .ges-onb-pre {
            max-block-size: 120px;
        }
        .ges-onb-role-row .ges-onb-label {
            display: inline-flex;
            align-items: center;
            gap: 0.3rem;
            flex-wrap: wrap;
        }
    `;
    document.head.appendChild(style);
}

function legacyCopyText(text) {
    if (typeof document === 'undefined') return false;
    const previousFocus = document.activeElement;
    const field = document.createElement('textarea');
    field.value = text;
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0;pointer-events:none';
    document.body.appendChild(field);
    field.select();
    try {
        return document.execCommand('copy');
    } catch (_) {
        return false;
    } finally {
        field.remove();
        if (previousFocus && typeof previousFocus.focus === 'function') {
            previousFocus.focus({ preventScroll: true });
        }
    }
}

function reportCopyResult(button, tipEl, ok) {
    if (!button || !tipEl) return;
    const prevTimer = copyFeedbackTimers.get(button);
    if (prevTimer) clearTimeout(prevTimer);

    button.removeAttribute('data-copied');
    button.removeAttribute('data-failed');
    let msg = ok ? tr('copied') : tr('copyFailed');
    if (msg === lastAnnouncement) msg += '\u00A0';
    lastAnnouncement = msg;

    tipEl.textContent = '';
    button.setAttribute(ok ? 'data-copied' : 'data-failed', '');
    requestAnimationFrame(() => {
        tipEl.textContent = msg;
    });

    const timer = setTimeout(() => {
        button.removeAttribute('data-copied');
        button.removeAttribute('data-failed');
        tipEl.textContent = '';
    }, 2200);
    copyFeedbackTimers.set(button, timer);
}

async function copyFromTargetId(button, targetId, tipId) {
    const target = document.getElementById(targetId);
    const tip = document.getElementById(tipId);
    if (!target) {
        reportCopyResult(button, tip, false);
        return;
    }
    const text = target.matches('input, textarea')
        ? String(target.value || '')
        : String(target.textContent || '').trim();
    if (!text) {
        reportCopyResult(button, tip, false);
        return;
    }
    try {
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            await navigator.clipboard.writeText(text);
            reportCopyResult(button, tip, true);
            return;
        }
    } catch (_) {
        // Fallback below for HTTP LAN contexts
    }
    const ok = legacyCopyText(text);
    reportCopyResult(button, tip, ok);
}

function buildKitUrl({ includeToken = false } = {}) {
    const pid = encodeURIComponent(state.projectId);
    const params = new URLSearchParams();
    params.set('client_type', state.clientType);
    if (state.sourceId) {
        params.set('source_id', state.sourceId);
    }
    if (includeToken) {
        params.set('include_token', 'true');
        const ttl = Number(state.ttlDays);
        if (Number.isInteger(ttl) && ttl >= 1) {
            params.set('ttl_days', String(ttl));
        }
    } else {
        params.set('include_token', 'false');
    }
    return `/pm/projects/${pid}/onboarding-kit?${params.toString()}`;
}

function buildPackUrl() {
    const pid = encodeURIComponent(state.projectId);
    const params = new URLSearchParams();
    params.set('role', state.role);
    params.set('branch', state.branch || 'main');
    return `/pm/projects/${pid}/handover-pack?${params.toString()}`;
}

async function fetchOnboardingKit({ includeToken = false } = {}) {
    const seq = ++kitFetchSeq;
    const ttlInput = document.getElementById('ges-onb-ttl-days');
    if (ttlInput && includeToken) {
        const parsedTtl = Number.parseInt(String(ttlInput.value || ''), 10);
        if (Number.isInteger(parsedTtl) && parsedTtl >= 1) {
            state.ttlDays = parsedTtl;
        }
    }
    const acct = getAccount();
    if (includeToken && isTraineeAccount(acct)) {
        state.kitError = tr('tokenTraineeDenied');
        render();
        return;
    }

    if (includeToken) {
        state.issuingToken = true;
    } else {
        state.kitLoading = true;
    }
    state.kitError = '';
    state.kitForbidden = false;
    render();

    try {
        const res = await wb.apiFetch(buildKitUrl({ includeToken }), {
            headers: { Accept: 'application/json' }
        });
        if (seq !== kitFetchSeq) return;

        if (res.status === 403) {
            const msg = await wb.extractApiError(res, tr('forbidden403'));
            state.kit = null;
            state.kitForbidden = true;
            state.kitError = msg;
            return;
        }
        if (!res.ok) {
            const msg = await wb.extractApiError(res, tr('kitLoadFail', { status: res.status }));
            state.kitError = msg;
            return;
        }

        const data = await res.json();
        if (seq !== kitFetchSeq) return;
        state.kit = data;
        if (includeToken && data?.token_embedded) {
            wb.showToast(tr('tokenIssuedToast'), 'warning', 6000);
        }
    } catch (err) {
        if (seq !== kitFetchSeq) return;
        state.kitError = err?.message || tr('kitLoadError');
    } finally {
        if (seq === kitFetchSeq) {
            state.kitLoading = false;
            state.issuingToken = false;
            render();
        }
    }
}

async function fetchHandoverPack() {
    const seq = ++packFetchSeq;
    const branchInput = document.getElementById('ges-onb-branch-input');
    if (branchInput) {
        state.branch = String(branchInput.value || 'main').trim() || 'main';
    }
    state.packLoading = true;
    state.packError = '';
    state.packForbidden = false;
    render();

    try {
        const res = await wb.apiFetch(buildPackUrl(), {
            headers: { Accept: 'application/json' }
        });
        if (seq !== packFetchSeq) return;

        if (res.status === 403) {
            const msg = await wb.extractApiError(res, tr('forbidden403'));
            state.pack = null;
            state.packForbidden = true;
            state.packError = msg;
            return;
        }
        if (!res.ok) {
            const msg = await wb.extractApiError(res, tr('packLoadFail', { status: res.status }));
            state.packError = msg;
            return;
        }

        const data = await res.json();
        if (seq !== packFetchSeq) return;
        state.pack = data;
        if (data?.role && HANDOVER_ROLES.some((r) => r.value === data.role)) {
            state.role = data.role;
        }
    } catch (err) {
        if (seq !== packFetchSeq) return;
        state.packError = err?.message || tr('packLoadError');
    } finally {
        if (seq === packFetchSeq) {
            state.packLoading = false;
            render();
        }
    }
}

function downloadHandoverMarkdown() {
    const acct = getAccount();
    if (isTraineeAccount(acct) || !state.pack || state.pack.can_download_markdown === false) {
        wb.showToast(tr('exportNotAllowed'), 'warning');
        return;
    }
    const md = String(state.pack.markdown || '');
    if (!md) return;

    const safeProject = String(state.pack.project_id || state.projectId).replace(/[^A-Za-z0-9._-]+/g, '-');
    const safeRole = String(state.pack.role || state.role).replace(/[^A-Za-z0-9._-]+/g, '-');
    const filename = `handover-${safeProject}-${safeRole}.md`;

    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function switchTab(nextTab, { focusTab = false } = {}) {
    if (nextTab !== 'kit' && nextTab !== 'pack') return;
    state.activeTab = nextTab;
    render();
    if (focusTab) {
        const targetBtn = document.getElementById(nextTab === 'kit' ? 'ges-onb-tab-kit' : 'ges-onb-tab-pack');
        targetBtn?.focus();
    }
    if (nextTab === 'kit' && !state.kit && !state.kitLoading && !state.kitForbidden) {
        fetchOnboardingKit({ includeToken: false });
    } else if (nextTab === 'pack' && !state.pack && !state.packLoading && !state.packForbidden) {
        fetchHandoverPack();
    }
}

function renderKitPanelHtml(account) {
    const trainee = isTraineeAccount(account);
    const canIssue = !trainee && (state.kit ? state.kit.can_issue_token !== false : true);
    const kit = state.kit;
    const codevistaStr = kit?.codevista_json ? JSON.stringify(kit.codevista_json, null, 2) : '';
    const mcpStr = kit?.mcp_json ? JSON.stringify(kit.mcp_json, null, 2) : '';
    const commands = Array.isArray(kit?.cli_commands) ? kit.cli_commands.map((c) => String(c || '').trim()).filter(Boolean) : [];
    const verifyCommands = ['codevista whoami', 'codevista mcp list'];
    const commandsStr = Array.from(new Set([...commands, ...verifyCommands])).join('\n');
    const instructions = Array.isArray(kit?.env_instructions) ? kit.env_instructions : [];
    const maxTtl = Number(kit?.max_key_ttl_days || 30);
    const rolePreset = String(kit?.role_preset || '').trim();
    const allowedTools = Array.isArray(kit?.allowed_mcp_tools)
        ? kit.allowed_mcp_tools.map((tool) => String(tool || '').trim()).filter(Boolean)
        : [];
    const installCheckCommands = [
        'codevista --version',
        'npm install -g codevista',
        'codevista login --gateway-url <gateway-url>'
    ].join('\n');
    const statusText = state.kitLoading
        ? tr('kitLoading')
        : (kit ? tr('kitLoaded', { client: esc(kit.client_type), project: esc(kit.project_id) }) : '');

    return `
        <div class="ges-onb-panel-inner">
            <div id="ges-onb-kit-status" role="status" class="ges-onb-muted">${statusText}</div>

            ${state.kitError ? `
                <div id="ges-onb-kit-error" class="ges-onb-alert ges-onb-alert-danger" role="alert">
                    <strong>${state.kitForbidden ? esc(tr('restrictedPrefix')) : esc(tr('errorPrefix'))}</strong> ${esc(state.kitError)}
                </div>
            ` : ''}

            ${kit?.token_embedded ? `
                <div id="ges-onb-token-warning" class="ges-onb-alert ges-onb-alert-warn" role="alert">
                    <strong>${esc(tr('tokenWarnTitle'))}</strong>
                    ${esc(tr('tokenWarnBody', { prefix: kit.issued_key?.key_prefix || 'pb_pat_...', ttl: kit.ttl_days || state.ttlDays }))}
                </div>
            ` : ''}

            <div class="ges-step-wizard">
                <section class="ges-onb-card ges-step-card" data-step="1">
                    <div class="ges-onb-card-head ges-step-head">
                        <span class="ges-onb-step-num" aria-hidden="true">1</span>
                        <h3 class="ges-onb-card-title">${esc(tr('step1Title'))}</h3>
                    </div>
                    <p class="ges-onb-muted">${esc(tr('step1Desc'))}</p>
                    <div class="ges-onb-controls">
                        <div class="ges-onb-field">
                            <label class="ges-onb-label" for="ges-onb-client-type">${esc(tr('clientType'))}</label>
                            <select id="ges-onb-client-type" class="ges-onb-select">
                                ${CLIENT_TYPES.map((ct) => `
                                    <option value="${esc(ct)}"${state.clientType === ct ? ' selected' : ''}>${esc(ct.toUpperCase())}</option>
                                `).join('')}
                            </select>
                        </div>
                        <button type="button" id="ges-onb-load-kit-btn" class="ges-onb-btn ges-onb-btn-primary"${state.kitLoading ? ' disabled' : ''}>
                            ${state.kitLoading ? esc(tr('loading')) : esc(tr('loadTemplate'))}
                        </button>
                    </div>
                    <div class="ges-onb-pre-wrap">
                        <pre class="ges-onb-pre" tabindex="0"><code>${esc(installCheckCommands)}</code></pre>
                    </div>
                </section>

                <section class="ges-onb-card ges-step-card" data-step="2">
                    <div class="ges-onb-card-head ges-step-head">
                        <span class="ges-onb-step-num" aria-hidden="true">2</span>
                        <h3 class="ges-onb-card-title">${esc(tr('step2Title'))}</h3>
                    </div>
                    <p class="ges-onb-muted">${esc(tr('step2Desc'))}</p>

                    ${kit ? `
                        <div class="ges-onb-role-box">
                            <div class="ges-onb-role-row">
                                <span class="ges-onb-label">${esc(tr('rolePresetLabel'))}</span>
                                <span class="ges-onb-badge ges-onb-badge-brand" id="ges-onb-role-preset">${esc(rolePreset || '—')}</span>
                                <span class="ges-onb-badge ges-onb-badge-ok">${esc(tr('toolsCount', { count: allowedTools.length || (kit.allowed_tools === '*' ? 1 : 0) }))}</span>
                            </div>
                            <div class="ges-onb-role-row">
                                <span class="ges-onb-label">${esc(tr('allowedToolsLabel'))}</span>
                                <div class="ges-onb-tool-badges" id="ges-onb-allowed-tools">
                                    ${allowedTools.length > 0
                                        ? allowedTools.map((tool) => `<span class="ges-onb-badge">${esc(tool === '*' ? tr('allTools') : tool)}</span>`).join('')
                                        : `<span class="ges-onb-badge ges-onb-badge-warn">${esc(kit.allowed_tools === '*' ? tr('allTools') : '—')}</span>`}
                                </div>
                            </div>
                        </div>
                    ` : `
                        <p class="ges-onb-muted">${esc(tr('noRoleData'))}</p>
                    `}

                    <div class="ges-onb-controls">
                        ${canIssue ? `
                            <div class="ges-onb-field" style="min-inline-size:100px;max-inline-size:170px;">
                                <label class="ges-onb-label" for="ges-onb-ttl-days">${esc(tr('ttl', { max: maxTtl }))}</label>
                                <input id="ges-onb-ttl-days" class="ges-onb-input" type="number" min="1" max="${esc(maxTtl)}" value="${esc(state.ttlDays)}" />
                            </div>
                            <button type="button" id="ges-onb-issue-token-btn" class="ges-onb-btn ges-onb-btn-primary"${state.issuingToken || state.kitForbidden ? ' disabled' : ''}>
                                <i class="fa-solid fa-key" aria-hidden="true"></i>
                                ${state.issuingToken ? esc(tr('minting')) : esc(tr('oneClick'))}
                            </button>
                        ` : `
                            <span class="ges-onb-badge ges-onb-badge-warn">${esc(tr('templateOnly'))}</span>
                        `}
                    </div>
                    ${canIssue ? `<p class="ges-onb-muted">${esc(tr('oneClickHint'))}</p>` : ''}

                    ${kit ? `
                        <div class="ges-onb-grid">
                            <div class="ges-onb-card">
                                <div class="ges-onb-card-head">
                                    <h3 class="ges-onb-card-title">${esc(tr('codevistaTitle'))}</h3>
                                    <span class="ges-onb-copy-wrap">
                                        <button type="button" id="ges-onb-codevista-copy" class="ges-onb-btn ges-onb-copy-btn" aria-label="${esc(tr('copy'))} codevista.json">${esc(tr('copy'))}</button>
                                        <span id="ges-onb-codevista-copy-tip" class="ges-onb-copy-tip" role="status"></span>
                                    </span>
                                </div>
                                <div class="ges-onb-pre-wrap">
                                    <pre id="ges-onb-codevista-pre" class="ges-onb-pre" tabindex="0"><code>${esc(codevistaStr)}</code></pre>
                                </div>
                            </div>

                            <div class="ges-onb-card">
                                <div class="ges-onb-card-head">
                                    <h3 class="ges-onb-card-title">${esc(tr('mcpTitle'))}</h3>
                                    <span class="ges-onb-copy-wrap">
                                        <button type="button" id="ges-onb-mcp-copy" class="ges-onb-btn ges-onb-copy-btn" aria-label="${esc(tr('copy'))} .mcp.json">${esc(tr('copy'))}</button>
                                        <span id="ges-onb-mcp-copy-tip" class="ges-onb-copy-tip" role="status"></span>
                                    </span>
                                </div>
                                <div class="ges-onb-pre-wrap">
                                    <pre id="ges-onb-mcp-pre" class="ges-onb-pre" tabindex="0"><code>${esc(mcpStr)}</code></pre>
                                </div>
                            </div>
                        </div>
                    ` : (!state.kitLoading && !state.kitError ? `
                        <div class="ges-onb-alert ges-onb-alert-info">
                            ${esc(tr('kitNeeded', { project: state.projectId }))}
                        </div>
                    ` : '')}
                </section>

                <section class="ges-onb-card ges-step-card" data-step="3">
                    <div class="ges-onb-card-head ges-step-head">
                        <span class="ges-onb-step-num" aria-hidden="true">3</span>
                        <h3 class="ges-onb-card-title">${esc(tr('step3Title'))}</h3>
                    </div>
                    <p class="ges-onb-muted">${esc(tr('step3Desc'))}</p>
                    <div class="ges-onb-card">
                        <div class="ges-onb-card-head">
                            <h3 class="ges-onb-card-title">${esc(tr('verifyCommandsTitle'))}</h3>
                            <span class="ges-onb-copy-wrap">
                                <button type="button" id="ges-onb-commands-copy" class="ges-onb-btn ges-onb-copy-btn" aria-label="${esc(tr('copy'))} CodeVista CLI">${esc(tr('copy'))}</button>
                                <span id="ges-onb-commands-copy-tip" class="ges-onb-copy-tip" role="status"></span>
                            </span>
                        </div>
                        <pre id="ges-onb-commands-list" class="ges-onb-pre" tabindex="0"><code>${esc(commandsStr)}</code></pre>
                    </div>

                    ${instructions.length ? `
                        <div class="ges-onb-card">
                            <h3 class="ges-onb-card-title">${esc(tr('setupStepsTitle'))}</h3>
                            <ul id="ges-onb-instructions-list" class="ges-onb-list">
                                ${instructions.map((line) => `<li>${esc(line)}</li>`).join('')}
                            </ul>
                        </div>
                    ` : ''}

                    ${kit ? `
                        <div class="ges-onb-card">
                            <h3 class="ges-onb-card-title">${esc(tr('lockdownTitle'))}</h3>
                            <div id="ges-onb-lockdown-note" class="ges-onb-alert ges-onb-alert-info">
                                ${renderMd(kit.lockdown_mcp_note || '')}
                            </div>
                        </div>
                    ` : ''}
                </section>
            </div>
        </div>
    `;
}

function renderPackPanelHtml(account) {
    const trainee = isTraineeAccount(account);
    const pack = state.pack;
    const canDownload = !trainee && Boolean(pack?.markdown) && pack?.can_download_markdown !== false;
    const docs = Array.isArray(pack?.approved_docs) ? pack.approved_docs : [];
    const godNodes = Array.isArray(pack?.god_nodes) ? pack.god_nodes : [];
    const communities = Array.isArray(pack?.communities) ? pack.communities : [];
    const rules = Array.isArray(pack?.learned_rules) ? pack.learned_rules : [];
    const blindSpots = Array.isArray(pack?.blind_spots) ? pack.blind_spots : [];
    const stackRisks = Array.isArray(pack?.stack_risks) ? pack.stack_risks : [];
    const checklist = Array.isArray(pack?.checklist) ? pack.checklist : [];
    const overview = pack?.overview || {};

    return `
        <div class="ges-onb-panel-inner">
            <div class="ges-onb-controls">
                <div class="ges-onb-field">
                    <label class="ges-onb-label" for="ges-onb-role-select">${esc(tr('packRole'))}</label>
                    <select id="ges-onb-role-select" class="ges-onb-select"${trainee ? ' disabled' : ''}>
                        ${HANDOVER_ROLES.map((r) => `
                            <option value="${esc(r.value)}"${state.role === r.value ? ' selected' : ''}>${esc(r.label)}</option>
                        `).join('')}
                    </select>
                </div>
                <div class="ges-onb-field">
                    <label class="ges-onb-label" for="ges-onb-branch-input">${esc(tr('packBranch'))}</label>
                    <input id="ges-onb-branch-input" class="ges-onb-input" type="text" value="${esc(state.branch)}" placeholder="main" />
                </div>
                <button type="button" id="ges-onb-load-pack-btn" class="ges-onb-btn ges-onb-btn-primary"${state.packLoading ? ' disabled' : ''}>
                    ${state.packLoading ? esc(tr('packGenerating')) : esc(tr('packGenerate'))}
                </button>
                ${canDownload ? `
                    <button type="button" id="ges-onb-download-md-btn" class="ges-onb-btn">
                        ${esc(tr('packDownload'))}
                    </button>
                ` : (trainee ? `
                    <span class="ges-onb-badge ges-onb-badge-warn">${esc(tr('packTraineeNote'))}</span>
                ` : '')}
            </div>

            <div id="ges-onb-pack-status" role="status" class="ges-onb-muted">
                ${state.packLoading
                    ? esc(tr('packBuilding'))
                    : (pack ? esc(tr('packReady', { role: pack.role_label || pack.role, branch: pack.branch })) : '')}
            </div>

            ${state.packError ? `
                <div id="ges-onb-pack-error" class="ges-onb-alert ges-onb-alert-danger" role="alert">
                    <strong>${state.packForbidden ? esc(tr('restrictedPrefix')) : esc(tr('errorPrefix'))}</strong> ${esc(state.packError)}
                </div>
            ` : ''}

            ${pack ? `
                <div id="ges-onb-pack-overview" class="ges-onb-card">
                    <div class="ges-onb-card-head">
                        <h3 class="ges-onb-card-title">${esc(overview.name || pack.project_id)} — ${esc(pack.role_label || pack.role)}</h3>
                        <span class="ges-onb-badge ges-onb-badge-brand">${esc(pack.branch)}</span>
                    </div>
                    <p class="ges-onb-muted">${esc(pack.role_summary || '')}</p>
                    <div class="ges-onb-stats">
                        <div class="ges-onb-stat">
                            <div class="ges-onb-stat-label">${esc(tr('approvedDocs'))}</div>
                            <div class="ges-onb-stat-value">${esc(overview.total_approved_docs ?? docs.length)}</div>
                        </div>
                        <div class="ges-onb-stat">
                            <div class="ges-onb-stat-label">${esc(tr('codeGraphNodes'))}</div>
                            <div class="ges-onb-stat-value">${esc(overview.total_code_nodes ?? 0)}</div>
                        </div>
                        <div class="ges-onb-stat">
                            <div class="ges-onb-stat-label">${esc(tr('activeRules'))}</div>
                            <div class="ges-onb-stat-value">${esc(overview.active_learned_rules ?? rules.length)}</div>
                        </div>
                        ${pack.coverage_ratio !== null && pack.coverage_ratio !== undefined ? `
                            <div class="ges-onb-stat">
                                <div class="ges-onb-stat-label">${esc(tr('docCoverage'))}</div>
                                <div class="ges-onb-stat-value">${esc((Number(pack.coverage_ratio) * 100).toFixed(1))}%</div>
                            </div>
                        ` : ''}
                    </div>
                </div>

                <div id="ges-onb-pack-checklist" class="ges-onb-card">
                    <h3 class="ges-onb-card-title">${esc(tr('checklistTitle'))}</h3>
                    <ul class="ges-onb-checklist">
                        ${checklist.map((item) => {
                            const id = String(item.id || item.title || '');
                            const checked = state.checkedItems.has(id);
                            return `
                                <li class="ges-onb-check-item">
                                    <input type="checkbox" data-check-id="${esc(id)}"${checked ? ' checked' : ''} />
                                    <div>
                                        <div><strong>${esc(item.title)}</strong></div>
                                        <div class="ges-onb-check-meta">${esc(item.description || '')}</div>
                                        ${item.command_or_route ? `<div class="ges-onb-check-meta"><code class="ges-onb-code-inline">${esc(item.command_or_route)}</code></div>` : ''}
                                    </div>
                                </li>
                            `;
                        }).join('')}
                    </ul>
                </div>

                <div class="ges-onb-grid">
                    <div id="ges-onb-pack-docs" class="ges-onb-card">
                        <h3 class="ges-onb-card-title">${esc(tr('approvedDocsCatalog'))}</h3>
                        ${docs.length ? `
                            <div class="ges-onb-table-wrap">
                                <table class="ges-onb-table">
                                    <thead>
                                        <tr><th>${esc(tr('docKeyCol'))}</th><th>${esc(tr('titleCol'))}</th><th>${esc(tr('verCol'))}</th><th>${esc(tr('roleCol'))}</th></tr>
                                    </thead>
                                    <tbody>
                                        ${docs.map((d) => `
                                            <tr>
                                                <td><code class="ges-onb-code-inline">${esc(d.doc_key)}</code></td>
                                                <td>${esc(d.title)}</td>
                                                <td>${esc(d.version)}</td>
                                                <td>${esc(d.doc_role)}</td>
                                            </tr>
                                        `).join('')}
                                    </tbody>
                                </table>
                            </div>
                        ` : `<p class="ges-onb-muted">${esc(tr('noApprovedDocs'))}</p>`}
                    </div>

                    <div id="ges-onb-pack-graph" class="ges-onb-card">
                        <h3 class="ges-onb-card-title">${esc(tr('godNodesTitle'))}</h3>
                        ${godNodes.length ? `
                            <div class="ges-onb-table-wrap">
                                <table class="ges-onb-table">
                                    <thead>
                                        <tr><th>${esc(tr('symbolCol'))}</th><th>${esc(tr('moduleCol'))}</th><th>${esc(tr('degCol'))}</th></tr>
                                    </thead>
                                    <tbody>
                                        ${godNodes.map((g) => `
                                            <tr>
                                                <td><code class="ges-onb-code-inline">${esc(g.label)}</code></td>
                                                <td>${esc(g.module_name)}</td>
                                                <td>${esc(g.degree)} (${esc(g.in_degree)}/${esc(g.out_degree)})</td>
                                            </tr>
                                        `).join('')}
                                    </tbody>
                                </table>
                            </div>
                        ` : `<p class="ges-onb-muted">${esc(tr('codeGraphEmpty'))}</p>`}
                        ${communities.length ? `
                            <p class="ges-onb-muted" style="margin-top:0.5rem;"><strong>${esc(tr('topCommunities'))}</strong></p>
                            <ul class="ges-onb-list">
                                ${communities.map((c) => `
                                    <li>Community <code class="ges-onb-code-inline">${esc(c.community_id)}</code> (${esc(c.node_count)} nodes)${Array.isArray(c.sample_symbols) && c.sample_symbols.length ? `: ${c.sample_symbols.map((s) => esc(s)).join(', ')}` : ''}</li>
                                `).join('')}
                            </ul>
                        ` : ''}
                    </div>
                </div>

                <div id="ges-onb-pack-rules" class="ges-onb-card">
                    <h3 class="ges-onb-card-title">${esc(tr('rulesTitle'))}</h3>
                    ${rules.length ? `
                        <ul class="ges-onb-list">
                            ${rules.map((r) => `
                                <li>
                                    <span class="ges-onb-badge">${esc(r.rule_code || 'LR')}</span>
                                    <strong>${esc(r.trigger_pattern)}</strong> &rarr; ${esc(r.verified_correction)}
                                    <span class="ges-onb-muted">(by @${esc(r.contributed_by || 'team')})</span>
                                </li>
                            `).join('')}
                        </ul>
                    ` : `<p class="ges-onb-muted">${esc(tr('noRules'))}</p>`}
                </div>

                ${(blindSpots.length || stackRisks.length) ? `
                    <div id="ges-onb-pack-blindspots" class="ges-onb-card">
                        <h3 class="ges-onb-card-title">${esc(tr('blindSpotsTitle'))}</h3>
                        ${blindSpots.length ? `
                            <ul class="ges-onb-list">
                                ${blindSpots.map((m) => `
                                    <li><strong>${esc(m.module_name)}</strong> — ${esc(m.files_count)} files, ${esc(m.ast_symbols)} AST symbols, ${esc(m.doc_mentions)} doc mentions</li>
                                `).join('')}
                            </ul>
                        ` : `<p class="ges-onb-muted">${esc(tr('noBlindSpots'))}</p>`}
                        ${stackRisks.length ? `
                            <p class="ges-onb-muted" style="margin-top:0.5rem;"><strong>${esc(tr('stackRisks'))}</strong></p>
                            <ul class="ges-onb-list">
                                ${stackRisks.map((rk) => `
                                    <li><span class="ges-onb-badge ges-onb-badge-warn">${esc(String(rk.severity || 'medium').toUpperCase())}</span> <strong>${esc(rk.signal)}</strong> — ${esc(rk.recommendation)}</li>
                                `).join('')}
                            </ul>
                        ` : ''}
                    </div>
                ` : ''}

                <div class="ges-onb-card">
                    <h3 class="ges-onb-card-title">${esc(tr('markdownPreview'))}</h3>
                    <div id="ges-onb-pack-markdown" class="ges-onb-markdown">
                        ${renderMd(pack.markdown || '')}
                    </div>
                </div>
            ` : (!state.packLoading && !state.packError ? `
                <div class="ges-onb-card">
                    <p class="ges-onb-muted">${esc(tr('packIntro'))}</p>
                </div>
            ` : '')}
        </div>
    `;
}

function render() {
    if (!hostContainer) return;
    const account = getAccount();
    const blocked = isBlockedAccount(account);
    const isKit = state.activeTab === 'kit';

    const bodyHtml = blocked
        ? `
            <div class="ges-onb-header">
                <div>
                    <h2 class="ges-onb-title">${esc(tr('title'))}</h2>
                    <p class="ges-onb-subtitle">${esc(tr('blockedSubtitle'))}</p>
                </div>
            </div>
            <div id="ges-onb-blocked-error" class="ges-onb-alert ges-onb-alert-danger" role="alert">
                <strong>${esc(tr('blockedTitle'))}</strong> ${esc(tr('blockedMsg'))}
            </div>
        `
        : `
            <div class="ges-onb-topbar" role="region" aria-label="${esc(tr('title'))}">
                <div class="ges-onb-topbar-brand">
                    <h2 class="ges-onb-title">${esc(tr('title'))}</h2>
                    <span id="ges-onb-project-badge" class="ges-onb-badge ges-onb-badge-brand ges-onb-project-pill" title="${esc(tr('projectBadge'))}: ${esc(state.projectId)}">
                        <i class="fa-regular fa-folder" aria-hidden="true"></i> ${esc(state.projectId)}
                    </span>
                </div>

                <div id="ges-onb-tablist" class="ges-onb-tablist ges-onb-tablist-compact" role="tablist" aria-label="${esc(tr('tablistAria'))}">
                    <button
                        type="button"
                        id="ges-onb-tab-kit"
                        class="ges-onb-tab"
                        role="tab"
                        aria-selected="${isKit ? 'true' : 'false'}"
                        tabindex="${isKit ? '0' : '-1'}"
                    >${esc(tr('tabKit'))}</button>
                    <button
                        type="button"
                        id="ges-onb-tab-pack"
                        class="ges-onb-tab"
                        role="tab"
                        aria-selected="${!isKit ? 'true' : 'false'}"
                        tabindex="${!isKit ? '0' : '-1'}"
                    >${esc(tr('tabPack'))}</button>
                </div>

                <div class="ges-onb-topbar-actions">
                    <button type="button" id="ges-onb-refresh-btn" class="ges-onb-btn ges-onb-icon-btn" aria-label="${esc(tr('refresh'))}" title="${esc(tr('refresh'))}">
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i>
                    </button>
                </div>
            </div>

            <div
                id="ges-onb-panel-kit"
                role="tabpanel"
                aria-labelledby="ges-onb-tab-kit"
                ${isKit ? '' : 'hidden="until-found"'}
            >${renderKitPanelHtml(account)}</div>

            <div
                id="ges-onb-panel-pack"
                role="tabpanel"
                aria-labelledby="ges-onb-tab-pack"
                ${!isKit ? '' : 'hidden="until-found"'}
            >${renderPackPanelHtml(account)}</div>
        `;

    hostContainer.innerHTML = `<div id="ges-onb-root" class="ges-onb-shell">${bodyHtml}</div>`;
    bindEvents();
}

function bindEvents() {
    const root = hostContainer?.querySelector('#ges-onb-root');
    if (!root || root === boundRoot) return;
    boundRoot = root;

    const kitPanel = root.querySelector('#ges-onb-panel-kit');
    const packPanel = root.querySelector('#ges-onb-panel-pack');
    kitPanel?.addEventListener('beforematch', () => switchTab('kit'));
    packPanel?.addEventListener('beforematch', () => switchTab('pack'));

    root.addEventListener('click', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;

        if (target.closest('#ges-onb-tab-kit')) {
            switchTab('kit', { focusTab: true });
            return;
        }
        if (target.closest('#ges-onb-tab-pack')) {
            switchTab('pack', { focusTab: true });
            return;
        }
        if (target.closest('#ges-onb-refresh-btn')) {
            if (state.activeTab === 'kit') {
                fetchOnboardingKit({ includeToken: false });
            } else {
                fetchHandoverPack();
            }
            return;
        }
        if (target.closest('#ges-onb-load-kit-btn')) {
            fetchOnboardingKit({ includeToken: false });
            return;
        }
        if (target.closest('#ges-onb-issue-token-btn')) {
            fetchOnboardingKit({ includeToken: true });
            return;
        }
        if (target.closest('#ges-onb-load-pack-btn')) {
            fetchHandoverPack();
            return;
        }
        if (target.closest('#ges-onb-download-md-btn')) {
            downloadHandoverMarkdown();
            return;
        }
        const cvCopy = target.closest('#ges-onb-codevista-copy');
        if (cvCopy) {
            copyFromTargetId(cvCopy, 'ges-onb-codevista-pre', 'ges-onb-codevista-copy-tip');
            return;
        }
        const mcpCopy = target.closest('#ges-onb-mcp-copy');
        if (mcpCopy) {
            copyFromTargetId(mcpCopy, 'ges-onb-mcp-pre', 'ges-onb-mcp-copy-tip');
            return;
        }
        const cmdCopy = target.closest('#ges-onb-commands-copy');
        if (cmdCopy) {
            copyFromTargetId(cmdCopy, 'ges-onb-commands-list', 'ges-onb-commands-copy-tip');
        }
    });

    root.addEventListener('keydown', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;
        const tab = target.closest('#ges-onb-tablist [role="tab"]');
        if (!tab) return;
        if (event.key === 'ArrowRight' || event.key === 'ArrowLeft' || event.key === 'Home' || event.key === 'End') {
            event.preventDefault();
            if (event.key === 'Home') {
                switchTab('kit', { focusTab: true });
            } else if (event.key === 'End') {
                switchTab('pack', { focusTab: true });
            } else {
                const next = tab.id === 'ges-onb-tab-kit' ? 'pack' : 'kit';
                switchTab(next, { focusTab: true });
            }
        }
    });

    root.addEventListener('change', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;

        if (target.id === 'ges-onb-client-type') {
            const val = String(target.value || 'cli').toLowerCase();
            if (CLIENT_TYPES.includes(val) && val !== state.clientType) {
                state.clientType = val;
                clearEphemeralKitToken();
                fetchOnboardingKit({ includeToken: false });
            }
            return;
        }
        if (target.id === 'ges-onb-ttl-days') {
            const parsed = Number.parseInt(String(target.value || '30'), 10);
            if (Number.isInteger(parsed) && parsed >= 1) {
                state.ttlDays = parsed;
            }
            return;
        }
        if (target.id === 'ges-onb-role-select') {
            const val = String(target.value || 'developer').toLowerCase();
            if (HANDOVER_ROLES.some((r) => r.value === val)) {
                state.role = val;
                fetchHandoverPack();
            }
            return;
        }
        if (target.id === 'ges-onb-branch-input') {
            state.branch = String(target.value || 'main').trim() || 'main';
            return;
        }
        if (target.matches('input[type="checkbox"][data-check-id]')) {
            const id = target.getAttribute('data-check-id') || '';
            if (id) {
                if (target.checked) state.checkedItems.add(id);
                else state.checkedItems.delete(id);
            }
        }
    });
}

function isContainerVisible() {
    if (!hostContainer) return false;
    return hostContainer.classList.contains('active') || !hostContainer.hidden;
}

export async function init({ workbench, container } = {}) {
    wb = workbench || PBWorkbench;
    if (container) {
        hostContainer = container;
    }
    injectStyles();

    if (!initialized) {
        initialized = true;
        syncContextState();
        state.role = defaultRoleForAccount(getAccount());

        if (typeof wb.subscribeContext === 'function') {
            unsubscribeContext = wb.subscribeContext(() => {
                const changed = syncContextState();
                if (changed && isContainerVisible()) {
                    render();
                    if (state.activeTab === 'kit') {
                        fetchOnboardingKit({ includeToken: false });
                    } else {
                        fetchHandoverPack();
                    }
                }
            });
        }

        if (!localeListenerBound && typeof window !== 'undefined') {
            localeListenerBound = true;
            window.addEventListener('pb:locale-changed', () => {
                if (hostContainer) render();
            });
        }

        if (typeof wb.subscribeAccount === 'function') {
            unsubscribeAccount = wb.subscribeAccount((acct) => {
                clearEphemeralKitToken();
                state.kit = null;
                state.pack = null;
                state.kitForbidden = false;
                state.packForbidden = false;
                state.kitError = '';
                state.packError = '';
                state.role = isTraineeAccount(acct) ? 'trainee' : defaultRoleForAccount(acct);
                if (isContainerVisible() && !isBlockedAccount(acct)) {
                    render();
                    if (state.activeTab === 'kit') {
                        fetchOnboardingKit({ includeToken: false });
                    } else {
                        fetchHandoverPack();
                    }
                } else {
                    render();
                }
            });
        }
    }

    render();
    await onActivate();
}

export async function onActivate() {
    injectStyles();
    syncContextState();
    const acct = getAccount();
    if (isTraineeAccount(acct)) {
        state.role = 'trainee';
    }
    render();
    if (isBlockedAccount(acct)) return;

    if (state.activeTab === 'kit') {
        await fetchOnboardingKit({ includeToken: false });
    } else {
        await fetchHandoverPack();
    }
}

export function dispose() {
    if (typeof unsubscribeContext === 'function') {
        unsubscribeContext();
        unsubscribeContext = null;
    }
    if (typeof unsubscribeAccount === 'function') {
        unsubscribeAccount();
        unsubscribeAccount = null;
    }
    clearEphemeralKitToken();
    initialized = false;
    boundRoot = null;
}

export default { init, onActivate };
