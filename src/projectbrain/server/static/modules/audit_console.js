/**
 * ProjectBrain GES — Read-Only Security Auditor & Admin Audit Console (`audit_console.js`)
 *
 * Implements the read-only `/app/admin/audit` surface (Plan GES-32, Spec §3.5):
 * 1. Gateway Audit Logs (`GET /audit/gateway-logs`) with project, username,
 *    status (`ok` / `blocked` / `rate_limited` / `error`), and model_alias filters.
 * 2. DLP Security Alerts (`GET /audit/dlp-alerts`) highlighting blocked/masked
 *    secret incidents with rule badges and actor/project metadata.
 * 3. Access Matrix (`GET /audit/access-matrix`) read-only users × role presets ×
 *    base roles × managed_by × allowed_projects × status × active key counts.
 * 4. Token Usage, Savings, Cache & Quota Cap (`GET /audit/token-savings?days=1|7|30`,
 *    `GET /audit/usage?days=1|7|30`) per-project and per-user breakdowns plus daily/model telemetry.
 * 5. Global Auth & Security Policy (`GET/PUT /auth/settings`, Admin-only tab
 *    `policy` — rendered and fetchable strictly when `account.role === 'admin'`).
 *
 * Security: non-admin auditors call ONLY `/audit/*` endpoints and never see or
 * fetch `/auth/settings`; every dynamic value is escaped with
 * `PBWorkbench.escapeHTML`, actions use delegated listeners (no inline
 * event-handler attributes), and `/audit/*` renders nothing on HTTP 403.
 */

import { PBWorkbench } from './workbench_bridge.js';
import { subscribeLocale } from './i18n.js';

const STYLE_ID = 'ges-aud-styles';
const esc = (value) => PBWorkbench.escapeHTML(value);

const LABELS = {
    title: { en: 'Security & Audit Console', vi: 'Kiểm toán Bảo mật & Giám sát Gateway' },
    subtitle: {
        en: 'Read-only logs of AI calls, blocked secret alerts, user access matrix, and token usage.',
        vi: 'Theo dõi chỉ đọc toàn bộ lượt gọi AI, cảnh báo lộ bí mật (DLP), phân quyền người dùng và thống kê token.'
    },
    refresh: { en: 'Refresh', vi: 'Làm mới' },
    loading: { en: 'Loading audit data...', vi: 'Đang tải dữ liệu kiểm toán...' },
    retry: { en: 'Retry', vi: 'Thử lại' },
    tabsAria: { en: 'Audit Console sections', vi: 'Các mục của Bảng kiểm toán' },
    'tab.logs': { en: 'Gateway Audit Logs', vi: 'Nhật ký Gateway' },
    'tab.dlp': { en: 'DLP Security Alerts', vi: 'Cảnh báo DLP' },
    'tab.matrix': { en: 'Access Matrix', vi: 'Ma trận Quyền' },
    'tab.usage': { en: 'Token Usage & Telemetry', vi: 'Thống kê Token' },
    'tab.policy': { en: 'Global Auth Policy', vi: 'Chính sách Auth toàn hệ thống' },
    'hint.logs': {
        en: 'Every AI request through the Gateway with user, project, model alias, latency, status, and DLP findings.',
        vi: 'Ghi nhận từng lượt gọi AI qua Gateway: ai gọi, dự án nào, model nào, độ trễ, trạng thái và phát hiện DLP.'
    },
    'hint.dlp': {
        en: 'Requests where DLP detected or blocked API keys, passwords, JWTs, or custom secret patterns before leaving the LAN.',
        vi: 'Các yêu cầu có chứa mật khẩu, API key, JWT hoặc mẫu bí mật bị bộ lọc DLP chặn hoặc che trước khi gửi đi.'
    },
    'hint.matrix': {
        en: 'Read-only snapshot of every account, role preset, managing PM, project scope, LLM access, and active key count.',
        vi: 'Tổng quan chỉ đọc về vai trò, người quản lý, dự án được phép, quyền dùng AI và số khóa đang hoạt động của từng tài khoản.'
    },
    'hint.usage': {
        en: 'Track token savings (before → after), prompt cache hit rate, deduped tool calls, and daily quota caps by project and user, with raw daily/model telemetry below.',
        vi: 'Theo dõi lượng token tiết kiệm (trước → sau), tỷ lệ cache prompt, dedup công cụ và hạn mức ngày theo từng dự án và từng người dùng, kèm thống kê gốc theo ngày/model bên dưới.'
    },
    'hint.policy': {
        en: 'Admin-only server authentication & security policy: self-registration, default signup role, session TTL, and REST authentication enforcement.',
        vi: 'Chính sách xác thực & bảo mật toàn hệ thống dành riêng cho Admin: tự đăng ký, vai trò mặc định, thời hạn phiên và bắt buộc xác thực REST.'
    },
    'filter.project': { en: 'Project', vi: 'Dự án' },
    'filter.projectPlaceholder': { en: 'e.g. ges-alpha', vi: 'VD: ges-alpha' },
    'filter.username': { en: 'Username', vi: 'Tên đăng nhập' },
    'filter.usernamePlaceholder': { en: 'actor username', vi: 'tên người dùng' },
    'filter.status': { en: 'Status', vi: 'Trạng thái' },
    'filter.statusAll': { en: 'All statuses', vi: 'Tất cả trạng thái' },
    'filter.statusOk': { en: 'OK (ok)', vi: 'Thành công (ok)' },
    'filter.statusBlocked': { en: 'Blocked (blocked)', vi: 'Bị chặn DLP (blocked)' },
    'filter.statusRateLimited': { en: 'Rate limited (rate_limited)', vi: 'Quá giới hạn (rate_limited)' },
    'filter.statusError': { en: 'Error (error)', vi: 'Lỗi (error)' },
    'filter.model': { en: 'Model Alias', vi: 'Model / Alias' },
    'filter.modelPlaceholder': { en: 'e.g. ges-coder-fast', vi: 'VD: ges-coder-fast' },
    'filter.apply': { en: 'Apply Filters', vi: 'Lọc dữ liệu' },
    'filter.reset': { en: 'Reset', vi: 'Đặt lại' },
    'logs.heading': { en: 'Gateway Audit Logs', vi: 'Nhật ký kiểm toán Gateway' },
    'logs.count': { en: 'log entries', vi: 'bản ghi' },
    'logs.empty': {
        en: 'No gateway audit log entries match the current filters. Try clearing filters or wait until members send AI requests via CodeVista.',
        vi: 'Chưa có lượt gọi AI nào khớp bộ lọc hiện tại. Hãy thử bấm "Đặt lại" hoặc chờ thành viên gửi yêu cầu qua CodeVista.'
    },
    'logs.timestamp': { en: 'Timestamp', vi: 'Thời gian' },
    'logs.actor': { en: 'Actor', vi: 'Người gọi' },
    'logs.role': { en: 'Role', vi: 'Vai trò' },
    'logs.project': { en: 'Project', vi: 'Dự án' },
    'logs.ip': { en: 'IP', vi: 'Địa chỉ IP' },
    'logs.model': { en: 'Model', vi: 'Model' },
    'logs.promptTokens': { en: 'Prompt Tokens', vi: 'Token đầu vào' },
    'logs.completionTokens': { en: 'Completion Tokens', vi: 'Token đầu ra' },
    'logs.latency': { en: 'Latency', vi: 'Độ trễ' },
    'logs.status': { en: 'Status', vi: 'Trạng thái' },
    'logs.dlpFindings': { en: 'DLP Findings', vi: 'Cảnh báo DLP' },
    'dlp.heading': { en: 'DLP Security Alerts', vi: 'Cảnh báo Bảo mật DLP' },
    'dlp.count': { en: 'incidents', vi: 'sự cố' },
    'dlp.empty': {
        en: 'No DLP secret incidents recorded. Blocked or masked API keys, passwords, and tokens will appear here automatically.',
        vi: 'Tuyệt vời! Chưa ghi nhận sự cố lộ bí mật DLP nào. Mọi yêu cầu chứa mật khẩu, API key hoặc JWT bị chặn/che sẽ tự động hiện tại đây.'
    },
    'dlp.findings': { en: 'findings', vi: 'phát hiện' },
    'dlp.rules': { en: 'Detected rules', vi: 'Quy tắc phát hiện' },
    'dlp.incident': { en: 'Secret incident', vi: 'Sự cố bí mật' },
    'dlp.errorMessage': { en: 'Masked error message', vi: 'Thông báo lỗi đã che' },
    'dlp.keyAlias': { en: 'Key alias', vi: 'Tên khóa' },
    'dlp.endpoint': { en: 'Endpoint', vi: 'Đường dẫn API' },
    'dlp.traceId': { en: 'Trace ID', vi: 'Mã truy vết' },
    'dlp.blockedTitle': { en: 'Blocked secret incident', vi: 'Đã chặn yêu cầu lộ bí mật' },
    'dlp.maskedTitle': { en: 'Masked secret incident', vi: 'Đã che thông tin bí mật' },
    'matrix.heading': { en: 'Access Matrix', vi: 'Ma trận Quyền truy cập' },
    'matrix.note': {
        en: 'Read-only effective IAM matrix. Password hashes and tokens are never exposed.',
        vi: 'Bảng quyền truy cập hiệu lực (chỉ đọc). Mật khẩu băm và token không bao giờ được hiển thị.'
    },
    'matrix.empty': {
        en: 'No user access records found. Create team members in PM Team Management or Admin settings to see them here.',
        vi: 'Chưa có dữ liệu phân quyền người dùng. Hãy thêm thành viên ở mục Quản lý Đội ngũ để theo dõi tại đây.'
    },
    'matrix.user': { en: 'User', vi: 'Người dùng' },
    'matrix.rolePreset': { en: 'Role Preset', vi: 'Vai trò mẫu' },
    'matrix.baseRole': { en: 'Base Role', vi: 'Vai trò gốc' },
    'matrix.managedBy': { en: 'Managed By', vi: 'Quản lý bởi' },
    'matrix.allowedProjects': { en: 'Allowed Projects', vi: 'Dự án được phép' },
    'matrix.llm': { en: 'LLM Access', vi: 'Quyền dùng AI' },
    'matrix.status': { en: 'Status', vi: 'Trạng thái' },
    'matrix.activeKeys': { en: 'Active Keys', vi: 'Khóa đang bật' },
    'matrix.yes': { en: 'Enabled', vi: 'Cho phép' },
    'matrix.no': { en: 'Denied', vi: 'Từ chối' },
    'matrix.none': { en: 'None', vi: 'Không có' },
    'usage.heading': { en: 'Token Usage & Telemetry', vi: 'Thống kê Token & Lưu lượng' },
    'usage.window': { en: 'Window', vi: 'Khoảng thời gian' },
    'usage.1d': { en: '1 day (Today)', vi: '1 ngày (Hôm nay)' },
    'usage.7d': { en: 'Last 7 days', vi: '7 ngày qua' },
    'usage.30d': { en: 'Last 30 days', vi: '30 ngày qua' },
    'usage.projectFilter': { en: 'Project', vi: 'Dự án' },
    'usage.allProjects': { en: 'All projects', vi: 'Tất cả dự án' },
    'usage.userSearch': { en: 'Search user', vi: 'Tìm người dùng' },
    'usage.userSearchPlaceholder': { en: 'Username, display name, role...', vi: 'Username, tên hiển thị, vai trò...' },
    'usage.showAllProjects': { en: 'Show all', vi: 'Xem tất cả' },
    'usage.filteredBadge': { en: 'Filtering', vi: 'Đang lọc' },
    'usage.summaryAria': { en: 'Token savings summary', vi: 'Tổng hợp tiết kiệm token' },
    'usage.cardBeforeAfter': { en: 'Before → After', vi: 'Trước → Sau' },
    'usage.cardSaved': { en: 'Tokens Saved', vi: 'Token Tiết Kiệm' },
    'usage.cardCacheHit': { en: 'Prompt Cache Hit', vi: 'Prompt Cache Hit' },
    'usage.cardFilteredDedup': { en: 'Filtered & Dedup', vi: 'Lượt lọc & Dedup' },
    'usage.cardProjectsUsers': { en: 'Projects & Users', vi: 'Dự án & Người dùng' },
    'usage.cachedUnit': { en: 'cached', vi: 'cached' },
    'usage.dedupUnit': { en: 'dedup', vi: 'dedup' },
    'usage.kbUnit': { en: 'KB', vi: 'KB' },
    'usage.projectsUnit': { en: 'projects', vi: 'dự án' },
    'usage.projectUnit': { en: 'project', vi: 'dự án' },
    'usage.usersUnit': { en: 'users', vi: 'user' },
    'usage.userUnit': { en: 'user', vi: 'user' },
    'usage.totalTokUnit': { en: 'total tok', vi: 'tổng tok' },
    'usage.distilledUnit': { en: 'filtered', vi: 'lọc' },
    'usage.todayUnit': { en: 'today', vi: 'hôm nay' },
    'usage.savingsProjectsTitle': { en: 'Summary by Project', vi: 'Tổng hợp theo Dự án' },
    'usage.savingsProjectsHint': {
        en: 'Click a project row to filter the per-user table.',
        vi: 'Nhấn vào dòng dự án để lọc bảng theo từng người dùng.'
    },
    'usage.savingsUsersTitle': { en: 'Per-User Breakdown & Daily Cap', vi: 'Chi tiết theo Từng Người & Hạn mức Cap' },
    'usage.colProject': { en: 'Project', vi: 'Dự án' },
    'usage.colUsers': { en: 'Users', vi: 'Users' },
    'usage.colRequests': { en: 'Requests', vi: 'Requests' },
    'usage.colBefore': { en: 'Before', vi: 'Trước (Before)' },
    'usage.colAfter': { en: 'After', vi: 'Sau (After)' },
    'usage.colSaved': { en: 'Saved / %', vi: 'Tiết kiệm (Saved / %)' },
    'usage.colCache': { en: 'Cache / %', vi: 'Cache (Cached / %)' },
    'usage.colDedup': { en: 'Dedup', vi: 'Dedup' },
    'usage.colUser': { en: 'User', vi: 'Người dùng' },
    'usage.colBeforeAfter': { en: 'Before → After', vi: 'Trước → Sau' },
    'usage.colDailyCap': { en: 'Daily Cap', vi: 'Hạn mức ngày (Cap)' },
    'usage.unlimited': { en: 'Unlimited', vi: 'Không giới hạn' },
    'usage.llmOff': { en: 'LLM off', vi: 'LLM tắt' },
    'usage.savingsEmpty': {
        en: 'No token savings data for the selected window and project.',
        vi: 'Chưa có dữ liệu tiết kiệm token trong khoảng thời gian và dự án đã chọn.'
    },
    'usage.usersSearchEmpty': {
        en: 'No users match the search filter.',
        vi: 'Không tìm thấy người dùng khớp từ khóa tìm kiếm.'
    },
    'usage.legacyHeading': {
        en: 'Daily, Project & Model Raw Telemetry',
        vi: 'Thống kê lưu lượng gốc theo Ngày / Dự án / Model'
    },
    'usage.errSavings': {
        en: 'Unable to load per-project/user token savings telemetry.',
        vi: 'Không thể tải thống kê tiết kiệm token theo dự án/người dùng.'
    },
    'usage.errLegacy': {
        en: 'Unable to load raw daily/model usage telemetry.',
        vi: 'Không thể tải thống kê lưu lượng gốc theo ngày/model.'
    },
    'usage.requests': { en: 'Requests', vi: 'Lượt gọi' },
    'usage.blocked': { en: 'Blocked', vi: 'Bị chặn' },
    'usage.errors': { en: 'Errors', vi: 'Lỗi' },
    'usage.prompt': { en: 'Prompt Tokens', vi: 'Token đầu vào' },
    'usage.completion': { en: 'Completion Tokens', vi: 'Token đầu ra' },
    'usage.total': { en: 'Total Tokens', vi: 'Tổng Token' },
    'usage.byDay': { en: 'Daily Breakdown', vi: 'Chi tiết theo ngày' },
    'usage.byProject': { en: 'Project Breakdown', vi: 'Chi tiết theo dự án' },
    'usage.byModel': { en: 'Model Breakdown', vi: 'Chi tiết theo model' },
    'usage.date': { en: 'Date', vi: 'Ngày' },
    'usage.project': { en: 'Project', vi: 'Dự án' },
    'usage.model': { en: 'Model', vi: 'Model' },
    'usage.empty': {
        en: 'No token usage telemetry for the selected window. Try switching to Last 30 days once requests are sent.',
        vi: 'Chưa có lưu lượng token trong khoảng thời gian đã chọn. Bạn có thể chọn "30 ngày qua" hoặc chờ phát sinh lượt gọi AI.'
    },
    'err.logs': { en: 'Unable to load gateway audit logs.', vi: 'Không thể tải nhật ký kiểm toán gateway.' },
    'err.dlp': { en: 'Unable to load DLP security alerts.', vi: 'Không thể tải cảnh báo bảo mật DLP.' },
    'err.matrix': { en: 'Unable to load access matrix.', vi: 'Không thể tải ma trận quyền.' },
    'err.usage': { en: 'Unable to load token usage telemetry.', vi: 'Không thể tải thống kê token.' },
    'policy.heading': { en: 'Global Auth & Security Policy', vi: 'Chính sách Xác thực & Bảo mật Toàn hệ thống' },
    'policy.adminOnlyBadge': { en: 'Admin Only', vi: 'Chỉ Admin' },
    'policy.allowRegistration': { en: 'Allow self-registration', vi: 'Cho phép tự đăng ký tài khoản' },
    'policy.allowRegistrationHint': {
        en: 'Permit new users to register accounts directly from the login screen.',
        vi: 'Cho phép người dùng mới tự đăng ký tài khoản ngay tại màn hình đăng nhập.'
    },
    'policy.defaultRole': { en: 'Default Role', vi: 'Vai trò mặc định' },
    'policy.defaultRoleHint': {
        en: 'Base role assigned automatically to newly self-registered accounts.',
        vi: 'Vai trò gốc được tự động gán cho các tài khoản mới tự đăng ký.'
    },
    'policy.roleReader': { en: 'reader', vi: 'reader (Chỉ đọc)' },
    'policy.roleCollaborator': { en: 'collaborator', vi: 'collaborator (Cộng tác viên)' },
    'policy.sessionTtl': { en: 'Session TTL (hours)', vi: 'Thời hạn phiên (giờ)' },
    'policy.sessionTtlHint': {
        en: 'Allowed range: 1 to 8760 hours (up to 1 year).',
        vi: 'Khoảng hợp lệ: từ 1 đến 8760 giờ (tối đa 1 năm).'
    },
    'policy.requireRestAuth': { en: 'Require REST auth', vi: 'Bắt buộc xác thực REST auth' },
    'policy.requireRestAuthHint': {
        en: 'Require a valid session or API token on protected REST API endpoints.',
        vi: 'Yêu cầu phiên đăng nhập hoặc API token hợp lệ trên các API REST được bảo vệ.'
    },
    'policy.save': { en: 'Save Policy', vi: 'Lưu chính sách' },
    'policy.saving': { en: 'Saving...', vi: 'Đang lưu...' },
    'policy.savedToast': {
        en: 'Global auth & security policy updated.',
        vi: 'Đã cập nhật chính sách xác thực & bảo mật toàn hệ thống.'
    },
    'policy.odcLockBadge': { en: 'Locked (ODC Local-Only)', vi: 'Đã khóa (ODC nội bộ)' },
    'policy.odcLockBanner': {
        en: 'ODC Local-Only mode (PB_ODC_LOCAL_ONLY=true) is active. Self-registration is locked OFF and REST authentication is locked ON.',
        vi: 'Chế độ ODC Local-Only (PB_ODC_LOCAL_ONLY=true) đang hoạt động. Tự đăng ký bị khóa TẮT và bắt buộc xác thực REST bị khóa BẬT.'
    },
    'policy.invalidTtl': {
        en: 'Session TTL must be an integer between 1 and 8760 hours.',
        vi: 'Thời hạn phiên phải là số nguyên từ 1 đến 8760 giờ.'
    },
    'err.policyLoad': {
        en: 'Unable to load global auth & security policy.',
        vi: 'Không thể tải chính sách xác thực & bảo mật toàn hệ thống.'
    },
    'err.policySave': {
        en: 'Failed to save global auth & security policy.',
        vi: 'Không thể lưu chính sách xác thực & bảo mật toàn hệ thống.'
    }
};

let lastEventLocale = '';

function getStoredLocaleSafe(key) {
    try {
        return typeof localStorage !== 'undefined' && localStorage ? (localStorage.getItem(key) || '') : '';
    } catch (_) {
        return '';
    }
}

function activeLocale() {
    const i18nLoc = (typeof window !== 'undefined' && window.PB_I18N && typeof window.PB_I18N.getLocale === 'function')
        ? window.PB_I18N.getLocale()
        : '';
    const raw = i18nLoc || getStoredLocaleSafe('pb_locale') || lastEventLocale || getStoredLocaleSafe('pb_ui_locale') || 'vi';
    return String(raw).trim().toLowerCase().startsWith('en') ? 'en' : 'vi';
}

function tr(key) {
    const entry = LABELS[key];
    if (!entry) return key;
    return activeLocale() === 'vi' ? entry.vi : entry.en;
}

const state = {
    activeTab: 'logs', // logs | dlp | matrix | usage | policy (admin-only)
    logsFilters: {
        project: '',
        username: '',
        status: '',
        model: ''
    },
    logs: [],
    dlpAlerts: [],
    matrixRows: [],
    usage: null,
    usageDays: 7,
    usageProject: '',
    usageUserSearch: '',
    tokenSavings: null,
    tokenSavingsError: '',
    usageLegacyError: '',
    usageLegacyOpen: true,
    policy: {
        loaded: false,
        saving: false,
        saveError: '',
        allow_registration: false,
        default_signup_role: 'collaborator',
        session_ttl_hours: 24,
        require_rest_auth: true,
        odcLocalOnly: false,
        lockedFields: new Set()
    },
    sections: {
        logs: { loading: false, error: '', forbidden: false },
        dlp: { loading: false, error: '', forbidden: false },
        matrix: { loading: false, error: '', forbidden: false },
        usage: { loading: false, error: '', forbidden: false },
        policy: { loading: false, error: '', forbidden: false }
    }
};

const fetchSeq = {
    logs: 0,
    dlp: 0,
    matrix: 0,
    usage: 0,
    policy: 0
};

let hostContainer = null;
let initialized = false;

// ---------------------------------------------------------------------------
// Generic helpers
// ---------------------------------------------------------------------------

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .ges-aud-shell { display: flex; flex-direction: column; gap: 1rem; }
        .ges-aud-header-actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .ges-aud-tabs {
            display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap;
            border-bottom: 1px solid var(--border-subtle, #d5dfe8); padding-bottom: 0.5rem;
        }
        .ges-aud-tab {
            display: inline-flex; align-items: center; gap: 0.4rem;
            padding: 0.45rem 0.8rem; border-radius: var(--radius-sm, 6px);
            border: 1px solid var(--border-subtle, #d5dfe8); background: var(--bg-surface, #ffffff);
            color: var(--text-muted, #475569); font-size: 0.82rem; font-weight: 600; cursor: pointer;
        }
        .ges-aud-tab:hover { color: var(--text-primary, #0f172a); border-color: var(--border-strong, #b8c7d6); background: var(--bg-elevated, #edf2f7); }
        .ges-aud-tab.is-active { background: var(--brand-tint, rgba(15, 118, 110, 0.11)); color: var(--brand, #0f766e); border-color: var(--brand, #0f766e); }
        .ges-aud-body { display: flex; flex-direction: column; gap: 0.9rem; }
        .ges-aud-filters {
            display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
            gap: 0.6rem; align-items: end; padding: 0.8rem;
            border-radius: var(--radius-md, 10px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-surface, #ffffff);
        }
        .ges-aud-field { display: flex; flex-direction: column; gap: 0.25rem; min-width: 0; }
        .ges-aud-field label { font-size: 0.74rem; font-weight: 600; color: var(--text-muted, #475569); }
        .ges-aud-input, .ges-aud-select {
            width: 100%; box-sizing: border-box; padding: 0.45rem 0.6rem;
            border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-canvas, #f4f7f9); color: var(--text-primary, #0f172a);
            font-size: 0.84rem; font-family: var(--font-sans, inherit);
        }
        .ges-aud-input:focus, .ges-aud-select:focus { outline: 2px solid color-mix(in oklab, var(--brand, #0f766e) 35%, transparent); border-color: var(--brand, #0f766e); }
        .ges-aud-actions { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .ges-aud-panel {
            display: flex; flex-direction: column; gap: 0.65rem; padding: 0.9rem;
            border-radius: var(--radius-md, 10px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-surface, #ffffff);
        }
        .ges-aud-panel-title { margin: 0; font-size: 0.92rem; font-weight: 700; color: var(--text-primary, #0f172a); display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .ges-aud-count { font-size: 0.76rem; font-weight: 600; color: var(--text-muted, #475569); }
        .ges-aud-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle, #d5dfe8); border-radius: var(--radius-sm, 6px); }
        .ges-aud-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
        .ges-aud-table th, .ges-aud-table td { padding: 0.52rem 0.6rem; text-align: left; border-bottom: 1px solid var(--border-subtle, #d5dfe8); vertical-align: top; }
        .ges-aud-table th { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted, #475569); background: var(--bg-elevated, #edf2f7); white-space: nowrap; }
        .ges-aud-table tbody tr:last-child td { border-bottom: none; }
        .ges-aud-mono { font-family: var(--font-mono, monospace); font-size: 0.77rem; }
        .ges-aud-nowrap { white-space: nowrap; }
        .ges-aud-num { text-align: right; font-family: var(--font-mono, monospace); font-variant-numeric: tabular-nums; white-space: nowrap; }
        .ges-aud-muted { color: var(--text-muted, #475569); }
        .ges-aud-sub { display: block; font-size: 0.7rem; color: var(--text-muted, #475569); font-family: var(--font-mono, monospace); font-variant-numeric: tabular-nums; }
        .ges-aud-badge {
            display: inline-flex; align-items: center; gap: 0.25rem; padding: 0.14rem 0.5rem;
            border-radius: 999px; font-size: 0.72rem; font-weight: 700;
            border: 1px solid var(--border-subtle, #d5dfe8); background: var(--bg-elevated, #edf2f7); color: var(--text-primary, #0f172a);
        }
        .ges-aud-badge-success { background: var(--success-tint, rgba(5, 150, 105, 0.12)); color: var(--success, #059669); border-color: color-mix(in oklab, var(--success, #059669) 40%, transparent); }
        .ges-aud-badge-warning { background: var(--amber-tint, rgba(180, 83, 9, 0.12)); color: var(--amber, #b45309); border-color: color-mix(in oklab, var(--amber, #b45309) 40%, transparent); }
        .ges-aud-badge-danger { background: var(--danger-tint, rgba(220, 38, 38, 0.12)); color: var(--danger, #dc2626); border-color: color-mix(in oklab, var(--danger, #dc2626) 40%, transparent); }
        .ges-aud-badge-muted { background: var(--bg-elevated, #edf2f7); color: var(--text-muted, #475569); }
        .ges-aud-pill-row { display: flex; align-items: center; gap: 0.3rem; flex-wrap: wrap; }
        .ges-aud-chip {
            display: inline-flex; align-items: center; padding: 0.12rem 0.45rem; border-radius: 999px;
            font-size: 0.72rem; font-family: var(--font-mono, monospace);
            border: 1px solid var(--border-subtle, #d5dfe8); background: var(--bg-elevated, #edf2f7); color: var(--text-primary, #0f172a);
        }
        .ges-aud-chip-wildcard { border-color: var(--brand, #0f766e); color: var(--brand, #0f766e); background: var(--brand-tint, rgba(15, 118, 110, 0.11)); }
        .ges-aud-alert-list { display: flex; flex-direction: column; gap: 0.75rem; }
        .ges-aud-alert-card {
            display: flex; flex-direction: column; gap: 0.6rem; padding: 0.85rem;
            border-radius: var(--radius-md, 10px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-surface, #ffffff); border-left: 4px solid var(--amber, #b45309);
        }
        .ges-aud-alert-card.is-blocked { border-left-color: var(--danger, #dc2626); background: color-mix(in oklab, var(--danger-tint, rgba(220, 38, 38, 0.12)) 35%, var(--bg-surface, #ffffff)); }
        .ges-aud-alert-head { display: flex; align-items: center; justify-content: space-between; gap: 0.6rem; flex-wrap: wrap; }
        .ges-aud-meta-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 0.45rem 0.75rem; }
        .ges-aud-meta-item { display: flex; flex-direction: column; gap: 0.12rem; min-width: 0; }
        .ges-aud-meta-label { font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted, #475569); font-weight: 700; }
        .ges-aud-meta-value { font-size: 0.8rem; color: var(--text-primary, #0f172a); word-break: break-word; }
        .ges-aud-error-msg {
            padding: 0.5rem 0.65rem; border-radius: var(--radius-sm, 6px);
            background: var(--bg-elevated, #edf2f7); border: 1px solid var(--border-subtle, #d5dfe8);
            font-family: var(--font-mono, monospace); font-size: 0.76rem;
            white-space: pre-wrap; word-break: break-word;
        }
        .ges-aud-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 0.65rem; }
        .ges-aud-kpi {
            display: flex; flex-direction: column; gap: 0.2rem; padding: 0.7rem 0.8rem;
            border-radius: var(--radius-md, 10px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-surface, #ffffff); min-width: 0;
        }
        .ges-aud-kpi-label { font-size: 0.72rem; font-weight: 600; color: var(--text-muted, #475569); }
        .ges-aud-kpi-value { font-size: 1.15rem; font-weight: 700; font-family: var(--font-mono, monospace); font-variant-numeric: tabular-nums; color: var(--text-primary, #0f172a); }
        .ges-aud-savings-toolbar {
            display: flex; align-items: flex-end; justify-content: space-between;
            gap: 0.65rem; flex-wrap: wrap;
        }
        .ges-aud-savings-filters {
            display: flex; align-items: flex-end; gap: 0.6rem; flex-wrap: wrap; flex: 1 1 520px; min-width: 0;
        }
        .ges-aud-savings-filters .ges-aud-field { flex: 0 1 185px; min-width: 140px; }
        .ges-aud-savings-filters .ges-aud-field-search { flex: 1 1 220px; min-width: 180px; }
        .ges-aud-savings-toolbar-actions { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .ges-aud-savings-summary {
            display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 0.6rem;
        }
        .ges-aud-savings-card {
            display: flex; flex-direction: column; gap: 0.24rem; padding: 0.72rem 0.82rem;
            border-radius: var(--radius-md, 10px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-surface, #ffffff); min-width: 0;
        }
        .ges-aud-savings-card-head { display: flex; align-items: center; justify-content: space-between; gap: 0.35rem; min-width: 0; }
        .ges-aud-savings-card-label { font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.03em; color: var(--text-muted, #475569); }
        .ges-aud-savings-card-val {
            font-size: 1.02rem; font-weight: 700; font-family: var(--font-mono, monospace);
            font-variant-numeric: tabular-nums; color: var(--text-primary, #0f172a);
            line-height: 1.25; overflow-wrap: anywhere;
        }
        .ges-aud-savings-card-val.is-success { color: var(--success, #059669); }
        .ges-aud-savings-card-sub {
            font-size: 0.7rem; color: var(--text-muted, #475569);
            font-family: var(--font-mono, monospace); font-variant-numeric: tabular-nums;
            overflow-wrap: anywhere;
        }
        .ges-aud-panel-head-row {
            display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap;
        }
        .ges-aud-panel-hint { margin: 0; font-size: 0.75rem; color: var(--text-muted, #475569); }
        .ges-aud-pill-btn {
            display: inline-flex; align-items: center; gap: 0.3rem;
            padding: 0.2rem 0.55rem; border-radius: 999px; font-size: 0.72rem; font-weight: 600;
            border: 1px solid var(--brand, #0f766e); background: var(--brand-tint, rgba(15, 118, 110, 0.11));
            color: var(--brand, #0f766e); cursor: pointer; white-space: nowrap;
        }
        .ges-aud-pill-btn:hover { background: var(--bg-elevated, #edf2f7); }
        .ges-aud-pill-btn:focus-visible { outline: 2px solid color-mix(in oklab, var(--brand, #0f766e) 35%, transparent); outline-offset: 2px; }
        .ges-aud-project-row { cursor: pointer; }
        .ges-aud-project-row:hover td { background: var(--bg-elevated, #edf2f7); }
        .ges-aud-project-row.is-active td {
            background: var(--brand-tint, rgba(15, 118, 110, 0.11));
            border-bottom-color: color-mix(in oklab, var(--brand, #0f766e) 35%, transparent);
        }
        .ges-aud-project-row:focus-visible { outline: 2px solid var(--brand, #0f766e); outline-offset: -2px; }
        .ges-aud-user-cell { display: flex; flex-direction: column; gap: 0.16rem; min-width: 150px; }
        .ges-aud-user-name { font-weight: 700; color: var(--text-primary, #0f172a); }
        .ges-aud-user-meta { display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }
        .ges-aud-metric-stack { display: flex; flex-direction: column; align-items: flex-end; gap: 0.18rem; }
        .ges-aud-cap-cell { display: flex; flex-direction: column; gap: 0.25rem; min-width: 160px; max-width: 240px; }
        .ges-aud-cap-top { display: flex; align-items: center; justify-content: space-between; gap: 0.4rem; font-family: var(--font-mono, monospace); font-variant-numeric: tabular-nums; font-size: 0.74rem; }
        .ges-aud-cap-pct { font-weight: 700; white-space: nowrap; }
        .ges-aud-cap-pct.is-success { color: var(--success, #059669); }
        .ges-aud-cap-pct.is-warning { color: var(--amber, #b45309); }
        .ges-aud-cap-pct.is-danger { color: var(--danger, #dc2626); }
        progress.ges-aud-cap-progress {
            appearance: none; -webkit-appearance: none;
            display: block; width: 100%; height: 6px; border: 0; border-radius: 999px;
            overflow: hidden; background: var(--bg-elevated, #edf2f7);
        }
        progress.ges-aud-cap-progress::-webkit-progress-bar { background: var(--bg-elevated, #edf2f7); border-radius: 999px; }
        progress.ges-aud-cap-progress.is-success::-webkit-progress-value { background: var(--success, #059669); border-radius: 999px; }
        progress.ges-aud-cap-progress.is-warning::-webkit-progress-value { background: var(--amber, #b45309); border-radius: 999px; }
        progress.ges-aud-cap-progress.is-danger::-webkit-progress-value { background: var(--danger, #dc2626); border-radius: 999px; }
        progress.ges-aud-cap-progress.is-success::-moz-progress-bar { background: var(--success, #059669); border-radius: 999px; }
        progress.ges-aud-cap-progress.is-warning::-moz-progress-bar { background: var(--amber, #b45309); border-radius: 999px; }
        progress.ges-aud-cap-progress.is-danger::-moz-progress-bar { background: var(--danger, #dc2626); border-radius: 999px; }
        .ges-aud-cap-hint { font-size: 0.69rem; color: var(--text-muted, #475569); font-family: var(--font-mono, monospace); font-variant-numeric: tabular-nums; display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }
        .ges-aud-details {
            border-radius: var(--radius-md, 10px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-surface, #ffffff); overflow: hidden;
        }
        .ges-aud-details-summary {
            display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap;
            padding: 0.78rem 0.9rem; cursor: pointer; font-size: 0.88rem; font-weight: 700;
            color: var(--text-primary, #0f172a); background: var(--bg-elevated, #edf2f7);
            list-style: none;
        }
        .ges-aud-details-summary::-webkit-details-marker { display: none; }
        .ges-aud-details-summary-title { display: inline-flex; align-items: center; gap: 0.45rem; }
        .ges-aud-details-body { display: flex; flex-direction: column; gap: 0.8rem; padding: 0.85rem; }
        .ges-aud-usage-toolbar { display: flex; align-items: end; gap: 0.6rem; flex-wrap: wrap; }
        .ges-aud-inline-warn {
            padding: 0.55rem 0.75rem; border-radius: var(--radius-sm, 6px);
            border: 1px solid color-mix(in oklab, var(--amber, #b45309) 40%, transparent);
            background: var(--amber-tint, rgba(180, 83, 9, 0.12));
            color: var(--amber, #b45309); font-size: 0.8rem; font-weight: 600;
        }
        .ges-aud-panel, .ges-aud-savings-card, .ges-aud-details { box-sizing: border-box; min-width: 0; max-width: 100%; }
        .ges-aud-table-wrap { max-width: 100%; }
        @media (max-width: 1180px) {
            .ges-aud-savings-summary { grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); }
        }
        .ges-aud-error-card { padding: 0.8rem; border-radius: var(--radius-md, 10px); border: 1px solid color-mix(in oklab, var(--danger, #dc2626) 35%, transparent); background: var(--danger-tint, rgba(220, 38, 38, 0.12)); display: flex; flex-direction: column; gap: 0.5rem; align-items: flex-start; }
        .ges-aud-error-text { color: var(--danger, #dc2626); font-size: 0.84rem; margin: 0; }
        .ges-aud-policy-form { display: flex; flex-direction: column; gap: 0.9rem; }
        .ges-aud-policy-grid {
            display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
            gap: 0.85rem; align-items: start;
        }
        .ges-aud-policy-card {
            display: flex; flex-direction: column; gap: 0.4rem; padding: 0.75rem 0.85rem;
            border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-canvas, #f4f7f9);
        }
        .ges-aud-checkbox-row {
            display: inline-flex; align-items: center; gap: 0.5rem; flex-wrap: wrap;
            font-size: 0.85rem; font-weight: 600; color: var(--text-primary, #0f172a); cursor: pointer;
        }
        .ges-aud-checkbox-row.is-locked { opacity: 0.8; cursor: not-allowed; }
        .ges-aud-checkbox-row input[type="checkbox"] { width: 1rem; height: 1rem; margin: 0; accent-color: var(--brand, #0f766e); }
        .ges-aud-policy-hint { margin: 0; font-size: 0.76rem; color: var(--text-muted, #475569); line-height: 1.4; }
        .ges-aud-lock-banner {
            display: flex; align-items: flex-start; gap: 0.55rem; padding: 0.65rem 0.8rem;
            border-radius: var(--radius-sm, 6px);
            border: 1px solid color-mix(in oklab, var(--amber, #b45309) 40%, transparent);
            background: var(--amber-tint, rgba(180, 83, 9, 0.12));
            color: var(--amber, #b45309); font-size: 0.8rem; font-weight: 600;
        }
        .ges-aud-policy-footer {
            display: flex; align-items: center; justify-content: flex-end; gap: 0.6rem; flex-wrap: wrap;
            padding-top: 0.35rem; border-top: 1px solid var(--border-subtle, #d5dfe8);
        }
        @media (max-width: 720px) {
            .ges-aud-filters { grid-template-columns: 1fr; }
            .ges-aud-policy-grid { grid-template-columns: 1fr; }
            .ges-aud-savings-summary { grid-template-columns: 1fr; }
            .ges-aud-savings-filters .ges-aud-field,
            .ges-aud-savings-filters .ges-aud-field-search { flex: 1 1 100%; }
        }
    `;
    document.head.appendChild(style);
}

function pick(obj, keys, fallback = '') {
    if (!obj || typeof obj !== 'object') return fallback;
    for (const key of keys) {
        if (obj[key] !== undefined && obj[key] !== null) return obj[key];
    }
    return fallback;
}

function asNumber(value) {
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    const num = Number(value);
    return Number.isFinite(num) ? num : 0;
}

function display(value, fallback = '—') {
    if (value === null || value === undefined || value === '') return esc(fallback);
    return esc(value);
}

function formatTs(value) {
    if (value === null || value === undefined || value === '') return '—';
    const num = Number(value);
    const dt = Number.isFinite(num) && num > 0
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(value);
    if (Number.isNaN(dt.getTime())) return String(value);
    return dt.toLocaleString(activeLocale() === 'vi' ? 'vi-VN' : 'en-US');
}

function extractList(data, keys) {
    if (Array.isArray(data)) return data;
    if (data && typeof data === 'object') {
        for (const key of keys) {
            if (Array.isArray(data[key])) return data[key];
        }
    }
    return [];
}

function toList(value) {
    if (Array.isArray(value)) {
        return value.map(item => String(item ?? '').trim()).filter(Boolean);
    }
    if (value === null || value === undefined) return [];
    if (typeof value === 'object') return [];
    const raw = String(value).trim();
    if (!raw) return [];
    try {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
            return parsed.map(item => String(item ?? '').trim()).filter(Boolean);
        }
    } catch (_) {
        // Fall through to comma-separated parsing.
    }
    return raw.split(',').map(item => item.trim()).filter(Boolean);
}

function parseDlpRules(row) {
    const raw = pick(row, ['dlp_rules_json', 'dlp_rules', 'rules', 'rule_ids'], []);
    if (Array.isArray(raw)) {
        return raw.map(rule => String(rule ?? '').trim()).filter(Boolean);
    }
    if (typeof raw === 'string') {
        const trimmed = raw.trim();
        if (!trimmed) return [];
        try {
            const parsed = JSON.parse(trimmed);
            if (Array.isArray(parsed)) {
                return parsed.map(rule => String(rule ?? '').trim()).filter(Boolean);
            }
        } catch (_) {
            // Fall through to comma-separated parsing.
        }
        return trimmed.split(',').map(rule => rule.trim()).filter(Boolean);
    }
    return [];
}

function statusTone(status) {
    const normalized = String(status || '').trim().toLowerCase();
    if (normalized === 'ok' || normalized === 'success' || normalized === 'active') return 'success';
    if (normalized === 'blocked' || normalized === 'error' || normalized === 'failed' || normalized === 'disabled') return 'danger';
    if (normalized === 'rate_limited' || normalized === 'cancelled' || normalized === 'suspended' || normalized === 'warning' || normalized === 'pending') return 'warning';
    return 'muted';
}

function renderStatusBadge(status) {
    const text = status === null || status === undefined || status === '' ? 'unknown' : String(status);
    return `<span class="ges-aud-badge ges-aud-badge-${statusTone(text)}">${esc(text)}</span>`;
}

function renderDlpBadges(rules, findingsCount) {
    const count = asNumber(findingsCount);
    const pills = [];
    if (count > 0) {
        pills.push(`<span class="ges-aud-badge ges-aud-badge-danger">${esc(count)} ${esc(tr('dlp.findings'))}</span>`);
    }
    for (const rule of rules) {
        pills.push(`<span class="ges-aud-badge ges-aud-badge-warning">${esc(rule)}</span>`);
    }
    if (pills.length === 0) return `<span class="ges-aud-muted">—</span>`;
    return `<div class="ges-aud-pill-row">${pills.join('')}</div>`;
}

function renderProjectChips(value) {
    const projects = toList(value);
    if (projects.length === 0) return `<span class="ges-aud-muted">—</span>`;
    return `<div class="ges-aud-pill-row">${projects.map(project => {
        const wildcard = project === '*';
        return `<span class="ges-aud-chip ${wildcard ? 'ges-aud-chip-wildcard' : ''}">${esc(project)}</span>`;
    }).join('')}</div>`;
}

function appendErrorQuery(params, filter) {
    const project = String(filter.project || '').trim();
    const username = String(filter.username || '').trim();
    const status = String(filter.status || '').trim();
    const model = String(filter.model || '').trim();
    if (project) params.set('project_id', project);
    if (username) params.set('username', username);
    if (status) params.set('status', status);
    if (model) params.set('model_alias', model);
}

function isAdminAccount() {
    try {
        const account = typeof PBWorkbench.getAccount === 'function' ? PBWorkbench.getAccount() : null;
        return String(account?.role || '').trim().toLowerCase() === 'admin';
    } catch (_) {
        return false;
    }
}

function toBoolValue(value, fallback = false) {
    if (typeof value === 'boolean') return value;
    if (typeof value === 'number') return value !== 0;
    if (typeof value === 'string') {
        const normalized = value.trim().toLowerCase();
        if (['1', 'true', 'yes', 'on'].includes(normalized)) return true;
        if (['0', 'false', 'no', 'off'].includes(normalized)) return false;
    }
    return fallback;
}

function extractPolicyLocks(data, settings) {
    const locked = new Set();
    const addKey = (key) => {
        if (key === null || key === undefined || key === '') return;
        const normalized = String(key).trim().toLowerCase();
        if (normalized) locked.add(normalized);
    };

    const odcLocalOnly = toBoolValue(
        pick(data, ['odc_local_only', 'local_only'], null)
        ?? pick(settings, ['odc_local_only', 'local_only'], false),
        false
    );

    const lockSources = [
        data?.locked_fields,
        data?.odc_locked_fields,
        data?.locks,
        data?.env_locks,
        settings?.locked_fields,
        settings?.odc_locked_fields,
        settings?.locks,
        settings?.env_locks
    ];
    for (const src of lockSources) {
        if (Array.isArray(src)) {
            src.forEach(addKey);
        } else if (src && typeof src === 'object') {
            Object.entries(src).forEach(([k, v]) => {
                if (Array.isArray(v)) v.forEach(addKey);
                else if (v) addKey(k);
            });
        }
    }

    if (odcLocalOnly || locked.has('odc_local_only') || locked.has('local_only')) {
        locked.add('allow_registration');
        locked.add('require_rest_auth');
    }

    return {
        odcLocalOnly: odcLocalOnly || locked.has('odc_local_only') || locked.has('local_only'),
        lockedFields: locked
    };
}

function isPolicyFieldLocked(fieldName) {
    if (state.policy.lockedFields instanceof Set && state.policy.lockedFields.has(fieldName)) {
        return true;
    }
    return Boolean(
        state.policy.odcLocalOnly
        && (fieldName === 'allow_registration' || fieldName === 'require_rest_auth')
    );
}

function applyPolicyPayload(data) {
    const settings = (data && typeof data === 'object' && data.settings && typeof data.settings === 'object')
        ? data.settings
        : (data && typeof data === 'object' ? data : {});
    const { odcLocalOnly, lockedFields } = extractPolicyLocks(data, settings);

    const rawRole = String(
        pick(settings, ['default_signup_role', 'default_role'], 'collaborator')
    ).trim().toLowerCase();
    const defaultRole = rawRole === 'reader' ? 'reader' : 'collaborator';
    const rawTtl = Math.trunc(asNumber(pick(settings, ['session_ttl_hours'], 24)));
    const ttlHours = rawTtl >= 1 && rawTtl <= 8760 ? rawTtl : 24;

    const allowReg = (odcLocalOnly || lockedFields.has('allow_registration'))
        ? false
        : toBoolValue(pick(settings, ['allow_registration'], false), false);
    const requireRest = (odcLocalOnly || lockedFields.has('require_rest_auth'))
        ? true
        : toBoolValue(pick(settings, ['require_rest_auth'], true), true);

    state.policy.allow_registration = allowReg;
    state.policy.default_signup_role = defaultRole;
    state.policy.session_ttl_hours = ttlHours;
    state.policy.require_rest_auth = requireRest;
    state.policy.odcLocalOnly = odcLocalOnly;
    state.policy.lockedFields = lockedFields;
    state.policy.loaded = true;
}

function resetPolicyState() {
    state.policy.loaded = false;
    state.policy.saving = false;
    state.policy.saveError = '';
    state.policy.odcLocalOnly = false;
    state.policy.lockedFields = new Set();
    state.sections.policy.loading = false;
    state.sections.policy.error = '';
    state.sections.policy.forbidden = false;
}

// ---------------------------------------------------------------------------
// Section loaders (/audit/* endpoints + Admin-only /auth/settings)
// ---------------------------------------------------------------------------

function markForbidden(section) {
    state.sections[section].forbidden = true;
    state.sections[section].error = '';
}

async function loadLogs() {
    const seq = ++fetchSeq.logs;
    const section = state.sections.logs;
    section.loading = true;
    section.error = '';
    section.forbidden = false;
    render();

    try {
        const params = new URLSearchParams({ limit: '100' });
        appendErrorQuery(params, state.logsFilters);
        const data = await PBWorkbench.apiJson(`/audit/gateway-logs?${params.toString()}`);
        if (seq !== fetchSeq.logs) return;
        const rows = extractList(data, ['logs', 'gateway_logs', 'items', 'records', 'rows', 'data']);
        state.logs = filterLogs(rows);
    } catch (err) {
        if (seq !== fetchSeq.logs) return;
        if (err?.status === 403) {
            markForbidden('logs');
        } else {
            section.error = err?.message || tr('err.logs');
        }
    } finally {
        if (seq === fetchSeq.logs) {
            section.loading = false;
            render();
        }
    }
}

function filterLogs(rows) {
    const filters = state.logsFilters;
    const project = String(filters.project || '').trim().toLowerCase();
    const username = String(filters.username || '').trim().toLowerCase();
    const status = String(filters.status || '').trim().toLowerCase();
    const model = String(filters.model || '').trim().toLowerCase();

    return rows.filter(row => {
        if (!row || typeof row !== 'object') return false;
        if (project && String(pick(row, ['project_id', 'project'], '')).trim().toLowerCase() !== project) return false;
        if (username && !String(pick(row, ['actor_username', 'username', 'actor'], '')).trim().toLowerCase().includes(username)) return false;
        if (status && String(pick(row, ['status'], '')).trim().toLowerCase() !== status) return false;
        if (model && !String(pick(row, ['model_alias', 'model'], '')).trim().toLowerCase().includes(model)) return false;
        return true;
    });
}

async function loadDlp() {
    const seq = ++fetchSeq.dlp;
    const section = state.sections.dlp;
    section.loading = true;
    section.error = '';
    section.forbidden = false;
    render();

    try {
        const data = await PBWorkbench.apiJson('/audit/dlp-alerts?limit=100');
        if (seq !== fetchSeq.dlp) return;
        state.dlpAlerts = extractList(data, ['alerts', 'dlp_alerts', 'logs', 'gateway_logs', 'items', 'records', 'rows', 'data']);
    } catch (err) {
        if (seq !== fetchSeq.dlp) return;
        if (err?.status === 403) {
            markForbidden('dlp');
        } else {
            section.error = err?.message || tr('err.dlp');
        }
    } finally {
        if (seq === fetchSeq.dlp) {
            section.loading = false;
            render();
        }
    }
}

async function loadMatrix() {
    const seq = ++fetchSeq.matrix;
    const section = state.sections.matrix;
    section.loading = true;
    section.error = '';
    section.forbidden = false;
    render();

    try {
        const data = await PBWorkbench.apiJson('/audit/access-matrix');
        if (seq !== fetchSeq.matrix) return;
        state.matrixRows = extractList(data, ['matrix', 'users', 'accounts', 'rows', 'items', 'data']);
    } catch (err) {
        if (seq !== fetchSeq.matrix) return;
        if (err?.status === 403) {
            markForbidden('matrix');
        } else {
            section.error = err?.message || tr('err.matrix');
        }
    } finally {
        if (seq === fetchSeq.matrix) {
            section.loading = false;
            render();
        }
    }
}

function normalizeUsageDays(raw) {
    const n = Number(raw);
    if (n === 1) return 1;
    if (n === 30) return 30;
    return 7;
}

function formatExactTokens(value) {
    return Math.round(asNumber(value)).toLocaleString('en-US');
}

function formatCompactTokens(value) {
    const n = asNumber(value);
    const abs = Math.abs(n);
    if (abs >= 1_000_000) return `${(n / 1_000_000).toFixed(2).replace(/\.?0+$/, '')}M`;
    if (abs >= 10_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, '')}K`;
    return Math.round(n).toLocaleString('en-US');
}

function formatPct(value) {
    const n = asNumber(value);
    return `${(Number.isFinite(n) ? Math.max(0, n) : 0).toFixed(1)}%`;
}

function normalizeTokenSavingsData(data, fallbackDays) {
    const obj = data && typeof data === 'object' ? data : {};
    const summaryRaw = obj.summary && typeof obj.summary === 'object' ? obj.summary : {};
    const availableProjectsRaw = Array.isArray(obj.available_projects) ? obj.available_projects : [];
    const availableSet = new Set(availableProjectsRaw.map(p => String(p ?? '').trim()).filter(Boolean));
    const byProjectRaw = extractList(obj, ['by_project', 'projects']);
    const byUserRaw = extractList(obj, ['by_user', 'users']);

    const byProject = byProjectRaw
        .filter(item => item && typeof item === 'object')
        .map(item => {
            const projectId = String(pick(item, ['project_id', 'project'], '')).trim() || '—';
            if (projectId !== '—') availableSet.add(projectId);
            const before = asNumber(pick(item, ['tokens_before', 'tokens_before_total'], 0));
            const after = asNumber(pick(item, ['tokens_after', 'tokens_after_total'], 0));
            const saved = asNumber(pick(item, ['tokens_saved', 'tokens_saved_total'], Math.max(0, before - after)));
            const savedPctRaw = pick(item, ['saved_pct'], null);
            const savedPct = savedPctRaw !== null ? asNumber(savedPctRaw) : (before > 0 ? (saved / before) * 100 : 0);
            const prompt = asNumber(pick(item, ['prompt_tokens'], 0));
            const completion = asNumber(pick(item, ['completion_tokens'], 0));
            const cached = asNumber(pick(item, ['cached_tokens'], 0));
            const cachePctRaw = pick(item, ['cache_hit_pct'], null);
            const cacheHitPct = cachePctRaw !== null ? asNumber(cachePctRaw) : (prompt > 0 ? (cached / prompt) * 100 : 0);
            return {
                project_id: projectId,
                requests: asNumber(pick(item, ['requests', 'request_count'], 0)),
                distilled_requests: asNumber(pick(item, ['distilled_requests'], 0)),
                active_users: asNumber(pick(item, ['active_users'], 0)),
                tokens_before: before,
                tokens_after: after,
                tokens_saved: saved,
                saved_pct: savedPct,
                prompt_tokens: prompt,
                completion_tokens: completion,
                cached_tokens: cached,
                cache_hit_pct: cacheHitPct,
                deduped_tools: asNumber(pick(item, ['deduped_tools'], 0))
            };
        });

    const byUser = byUserRaw
        .filter(item => item && typeof item === 'object')
        .map(item => {
            const username = String(pick(item, ['username', 'actor_username'], '')).trim() || '—';
            const displayName = String(pick(item, ['display_name', 'full_name', 'name'], '')).trim() || username;
            const rolePreset = String(pick(item, ['role_preset', 'role'], '')).trim();
            const projectId = String(pick(item, ['project_id', 'project'], '')).trim() || '—';
            const before = asNumber(pick(item, ['tokens_before', 'tokens_before_total'], 0));
            const after = asNumber(pick(item, ['tokens_after', 'tokens_after_total'], 0));
            const saved = asNumber(pick(item, ['tokens_saved', 'tokens_saved_total'], Math.max(0, before - after)));
            const savedPctRaw = pick(item, ['saved_pct'], null);
            const savedPct = savedPctRaw !== null ? asNumber(savedPctRaw) : (before > 0 ? (saved / before) * 100 : 0);
            const prompt = asNumber(pick(item, ['prompt_tokens'], 0));
            const completion = asNumber(pick(item, ['completion_tokens'], 0));
            const totalTokens = asNumber(pick(item, ['total_tokens'], prompt + completion));
            const cached = asNumber(pick(item, ['cached_tokens'], 0));
            const cachePctRaw = pick(item, ['cache_hit_pct'], null);
            const cacheHitPct = cachePctRaw !== null ? asNumber(cachePctRaw) : (prompt > 0 ? (cached / prompt) * 100 : 0);
            const dailyCapRaw = pick(item, ['daily_token_cap'], null);
            const dailyCap = (dailyCapRaw === null || dailyCapRaw === '' || !Number.isFinite(Number(dailyCapRaw)))
                ? null
                : Math.max(0, Number(dailyCapRaw));
            const todayTokens = asNumber(pick(item, ['today_tokens'], 0));
            const capUsedPctRaw = pick(item, ['cap_used_pct'], null);
            const capUsedPct = dailyCap && dailyCap > 0
                ? (capUsedPctRaw !== null && Number.isFinite(Number(capUsedPctRaw))
                    ? Math.max(0, Number(capUsedPctRaw))
                    : (todayTokens / dailyCap) * 100)
                : null;
            const rpmCapRaw = pick(item, ['rpm_cap'], null);
            const tpmCapRaw = pick(item, ['tpm_cap'], null);
            const llmEnabledRaw = pick(item, ['llm_enabled'], true);
            return {
                username,
                display_name: displayName,
                role_preset: rolePreset,
                project_id: projectId,
                requests: asNumber(pick(item, ['requests', 'request_count'], 0)),
                distilled_requests: asNumber(pick(item, ['distilled_requests'], 0)),
                tokens_before: before,
                tokens_after: after,
                tokens_saved: saved,
                saved_pct: savedPct,
                prompt_tokens: prompt,
                completion_tokens: completion,
                total_tokens: totalTokens,
                cached_tokens: cached,
                cache_hit_pct: cacheHitPct,
                deduped_tools: asNumber(pick(item, ['deduped_tools'], 0)),
                daily_token_cap: dailyCap && dailyCap > 0 ? dailyCap : null,
                today_tokens: todayTokens,
                cap_used_pct: capUsedPct,
                rpm_cap: (rpmCapRaw !== null && rpmCapRaw !== '' && Number.isFinite(Number(rpmCapRaw))) ? Number(rpmCapRaw) : null,
                tpm_cap: (tpmCapRaw !== null && tpmCapRaw !== '' && Number.isFinite(Number(tpmCapRaw))) ? Number(tpmCapRaw) : null,
                llm_enabled: toBoolValue(llmEnabledRaw, true)
            };
        });

    const summaryBefore = asNumber(pick(summaryRaw, ['tokens_before_total'], 0));
    const summaryAfter = asNumber(pick(summaryRaw, ['tokens_after_total'], 0));
    const summarySaved = asNumber(pick(summaryRaw, ['tokens_saved_total'], Math.max(0, summaryBefore - summaryAfter)));
    const summarySavedPctRaw = pick(summaryRaw, ['saved_pct'], null);
    const summarySavedPct = summarySavedPctRaw !== null
        ? asNumber(summarySavedPctRaw)
        : (summaryBefore > 0 ? (summarySaved / summaryBefore) * 100 : 0);
    const summaryPrompt = asNumber(pick(summaryRaw, ['prompt_tokens_total'], 0));
    const summaryCompletion = asNumber(pick(summaryRaw, ['completion_tokens_total'], 0));
    const summaryTotal = asNumber(pick(summaryRaw, ['total_tokens'], summaryPrompt + summaryCompletion));
    const summaryCached = asNumber(pick(summaryRaw, ['cached_tokens_total'], 0));
    const summaryCachePctRaw = pick(summaryRaw, ['cache_hit_pct'], null);
    const summaryCacheHitPct = summaryCachePctRaw !== null
        ? asNumber(summaryCachePctRaw)
        : (summaryPrompt > 0 ? (summaryCached / summaryPrompt) * 100 : 0);

    if (state.usageProject) availableSet.add(state.usageProject);

    return {
        window_days: normalizeUsageDays(obj.window_days ?? summaryRaw.window_days ?? fallbackDays),
        project_id: obj.project_id ? String(obj.project_id).trim() : '',
        available_projects: Array.from(availableSet).sort((a, b) => a.localeCompare(b)),
        summary: {
            total_requests: asNumber(pick(summaryRaw, ['total_requests'], 0)),
            distilled_requests: asNumber(pick(summaryRaw, ['distilled_requests'], 0)),
            active_projects: asNumber(pick(summaryRaw, ['active_projects'], byProject.length)),
            active_users: asNumber(pick(summaryRaw, ['active_users'], byUser.length)),
            tokens_before_total: summaryBefore,
            tokens_after_total: summaryAfter,
            tokens_saved_total: summarySaved,
            saved_pct: summarySavedPct,
            prompt_tokens_total: summaryPrompt,
            completion_tokens_total: summaryCompletion,
            total_tokens: summaryTotal,
            cached_tokens_total: summaryCached,
            cache_hit_pct: summaryCacheHitPct,
            deduped_tools_total: asNumber(pick(summaryRaw, ['deduped_tools_total'], 0)),
            enriched_requests: asNumber(pick(summaryRaw, ['enriched_requests'], 0))
        },
        by_project: byProject,
        by_user: byUser
    };
}

async function loadUsage() {
    const seq = ++fetchSeq.usage;
    const section = state.sections.usage;
    section.loading = true;
    section.error = '';
    section.forbidden = false;
    state.tokenSavingsError = '';
    state.usageLegacyError = '';
    render();

    try {
        const days = normalizeUsageDays(state.usageDays);
        state.usageDays = days;
        const usageParams = new URLSearchParams({ days: String(days) });
        const savingsParams = new URLSearchParams({ days: String(days) });
        if (state.usageProject) savingsParams.set('project_id', state.usageProject);

        const [savingsRes, usageRes] = await Promise.allSettled([
            PBWorkbench.apiJson(`/audit/token-savings?${savingsParams.toString()}`),
            PBWorkbench.apiJson(`/audit/usage?${usageParams.toString()}`)
        ]);
        if (seq !== fetchSeq.usage) return;

        const savingsErr = savingsRes.status === 'rejected' ? savingsRes.reason : null;
        const usageErr = usageRes.status === 'rejected' ? usageRes.reason : null;

        if (savingsErr?.status === 403 || usageErr?.status === 403) {
            markForbidden('usage');
            return;
        }

        if (savingsRes.status === 'fulfilled') {
            state.tokenSavings = normalizeTokenSavingsData(savingsRes.value, days);
        } else {
            state.tokenSavingsError = savingsErr?.message || tr('usage.errSavings');
        }

        if (usageRes.status === 'fulfilled') {
            state.usage = normalizeUsageData(usageRes.value);
        } else {
            state.usageLegacyError = usageErr?.message || tr('usage.errLegacy');
        }

        if (savingsErr && usageErr) {
            section.error = usageErr?.message || savingsErr?.message || tr('err.usage');
        }
    } finally {
        if (seq === fetchSeq.usage) {
            section.loading = false;
            render();
        }
    }
}

async function loadPolicy() {
    if (!isAdminAccount()) {
        resetPolicyState();
        if (state.activeTab === 'policy') state.activeTab = 'logs';
        render();
        return;
    }

    const seq = ++fetchSeq.policy;
    const section = state.sections.policy;
    section.loading = true;
    section.error = '';
    section.forbidden = false;
    state.policy.saveError = '';
    render();

    try {
        const data = await PBWorkbench.apiJson('/auth/settings');
        if (seq !== fetchSeq.policy) return;
        applyPolicyPayload(data);
    } catch (err) {
        if (seq !== fetchSeq.policy) return;
        section.error = err?.message || tr('err.policyLoad');
    } finally {
        if (seq === fetchSeq.policy) {
            section.loading = false;
            render();
        }
    }
}

async function savePolicy() {
    if (!isAdminAccount() || state.policy.saving || !hostContainer) return;

    const allowEl = hostContainer.querySelector('#ges-aud-policy-allow-registration');
    const roleEl = hostContainer.querySelector('#ges-aud-policy-default-role');
    const ttlEl = hostContainer.querySelector('#ges-aud-policy-session-ttl');
    const restAuthEl = hostContainer.querySelector('#ges-aud-policy-require-rest-auth');

    const rawTtl = String(ttlEl?.value ?? state.policy.session_ttl_hours).trim();
    const parsedTtl = /^\d+$/.test(rawTtl) ? Number.parseInt(rawTtl, 10) : NaN;
    if (!Number.isInteger(parsedTtl) || parsedTtl < 1 || parsedTtl > 8760) {
        const msg = tr('policy.invalidTtl');
        state.policy.saveError = msg;
        PBWorkbench.showToast(msg, 'warning');
        render();
        return;
    }

    const roleRaw = String(roleEl?.value || state.policy.default_signup_role || 'collaborator').trim().toLowerCase();
    const defaultSignupRole = roleRaw === 'reader' ? 'reader' : 'collaborator';
    const allowRegistration = isPolicyFieldLocked('allow_registration')
        ? false
        : Boolean(allowEl?.checked);
    const requireRestAuth = isPolicyFieldLocked('require_rest_auth')
        ? true
        : Boolean(restAuthEl?.checked);

    const payload = {
        allow_registration: allowRegistration,
        default_signup_role: defaultSignupRole,
        session_ttl_hours: parsedTtl,
        require_rest_auth: requireRestAuth
    };

    state.policy.allow_registration = payload.allow_registration;
    state.policy.default_signup_role = payload.default_signup_role;
    state.policy.session_ttl_hours = payload.session_ttl_hours;
    state.policy.require_rest_auth = payload.require_rest_auth;
    state.policy.saving = true;
    state.policy.saveError = '';
    render();

    try {
        const data = await PBWorkbench.apiJson('/auth/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        applyPolicyPayload(data);
        state.policy.saveError = '';

        const tabAuthRegister = typeof document !== 'undefined' ? document.getElementById('tabAuthRegister') : null;
        if (tabAuthRegister) {
            tabAuthRegister.hidden = !state.policy.allow_registration;
        }
        PBWorkbench.showToast(tr('policy.savedToast'), 'success');
    } catch (err) {
        const message = err?.message || tr('err.policySave');
        if (err?.status === 403 && /odc\s*local[-_\s]?only/i.test(message)) {
            state.policy.odcLocalOnly = true;
            state.policy.lockedFields.add('allow_registration');
            state.policy.lockedFields.add('require_rest_auth');
            state.policy.allow_registration = false;
            state.policy.require_rest_auth = true;
        }
        state.policy.saveError = message;
        PBWorkbench.showToast(message, err?.status === 403 ? 'warning' : 'error');
    } finally {
        state.policy.saving = false;
        render();
    }
}

function createBucket() {
    return { requests: 0, blocked: 0, errors: 0, prompt: 0, completion: 0, total: 0 };
}

function bucketFromRow(row) {
    const prompt = asNumber(pick(row, ['prompt_tokens', 'prompt', 'input_tokens'], 0));
    const completion = asNumber(pick(row, ['completion_tokens', 'completion', 'output_tokens'], 0));
    const totalRaw = pick(row, ['total_tokens', 'total', 'tokens'], null);
    const total = totalRaw === null ? prompt + completion : asNumber(totalRaw);
    return {
        requests: asNumber(pick(row, ['request_count', 'requests', 'count'], 0)),
        blocked: asNumber(pick(row, ['blocked_count', 'blocked'], 0)),
        errors: asNumber(pick(row, ['error_count', 'errors'], 0)),
        prompt,
        completion,
        total
    };
}

function mergeBucket(target, source) {
    target.requests += source.requests;
    target.blocked += source.blocked;
    target.errors += source.errors;
    target.prompt += source.prompt;
    target.completion += source.completion;
    target.total += source.total;
}

function addToMap(map, key, bucket) {
    const label = String(key ?? '').trim() || '—';
    if (!map.has(label)) map.set(label, createBucket());
    mergeBucket(map.get(label), bucket);
}

function totalIsEmpty(bucket) {
    return bucket.requests === 0 && bucket.blocked === 0 && bucket.errors === 0
        && bucket.prompt === 0 && bucket.completion === 0 && bucket.total === 0;
}

function normalizeUsageData(data) {
    const dayMap = new Map();
    const projectMap = new Map();
    const modelMap = new Map();

    const rawRows = extractList(data, ['rows', 'usage', 'records', 'items', 'data']);
    if (rawRows.length > 0) {
        for (const row of rawRows) {
            if (!row || typeof row !== 'object') continue;
            const bucket = bucketFromRow(row);
            addToMap(dayMap, pick(row, ['usage_date', 'date', 'day'], '—'), bucket);
            addToMap(projectMap, pick(row, ['project_id', 'project'], '—'), bucket);
            addToMap(modelMap, pick(row, ['model_alias', 'model', 'model_name'], '—'), bucket);
        }
    } else if (data && typeof data === 'object') {
        const byDay = extractList(data, ['by_day', 'daily', 'days']);
        const byProject = extractList(data, ['by_project', 'projects']);
        const byModel = extractList(data, ['by_model', 'models', 'top_models']);
        for (const item of byDay) {
            if (!item || typeof item !== 'object') continue;
            addToMap(dayMap, pick(item, ['usage_date', 'date', 'day'], '—'), bucketFromRow(item));
        }
        for (const item of byProject) {
            if (!item || typeof item !== 'object') continue;
            addToMap(projectMap, pick(item, ['project_id', 'project'], '—'), bucketFromRow(item));
        }
        for (const item of byModel) {
            if (!item || typeof item !== 'object') continue;
            addToMap(modelMap, pick(item, ['model_alias', 'model', 'model_name'], '—'), bucketFromRow(item));
        }
    }

    const totals = createBucket();
    for (const bucket of dayMap.values()) mergeBucket(totals, bucket);
    if (totalIsEmpty(totals) && data && typeof data === 'object' && data.totals && typeof data.totals === 'object') {
        mergeBucket(totals, bucketFromRow(data.totals));
    }
    if (totalIsEmpty(totals)) {
        for (const bucket of projectMap.values()) mergeBucket(totals, bucket);
    }
    if (totalIsEmpty(totals)) {
        for (const bucket of modelMap.values()) mergeBucket(totals, bucket);
    }

    return {
        days: normalizeUsageDays(data?.days ?? state.usageDays),
        totals,
        byDay: mapToEntries(dayMap, true),
        byProject: mapToEntries(projectMap, false),
        byModel: mapToEntries(modelMap, false)
    };
}

function mapToEntries(map, ascending) {
    const entries = Array.from(map.entries()).map(([label, bucket]) => ({ label, ...bucket }));
    if (ascending) {
        entries.sort((a, b) => String(a.label).localeCompare(String(b.label)));
    } else {
        entries.sort((a, b) => b.total - a.total || String(a.label).localeCompare(String(b.label)));
    }
    return entries;
}

// ---------------------------------------------------------------------------
// Render helpers
// ---------------------------------------------------------------------------

function renderLoading() {
    return `
        <div class="card">
            <div class="placeholder-item">
                <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                ${esc(tr('loading'))}
            </div>
        </div>
    `;
}

function renderError(message) {
    return `
        <div class="ges-aud-error-card" role="alert">
            <p class="ges-aud-error-text">${esc(message)}</p>
            <button type="button" class="btn btn-secondary btn-sm" data-ges-aud-action="refresh">
                ${esc(tr('retry'))}
            </button>
        </div>
    `;
}

function renderLogsSection() {
    const filters = state.logsFilters;
    const rows = state.logs;

    const filterHtml = `
        <form class="ges-aud-filters" id="ges-aud-filter-form">
            <div class="ges-aud-field">
                <label for="ges-aud-filter-project">${esc(tr('filter.project'))}</label>
                <input type="text" class="ges-aud-input" id="ges-aud-filter-project"
                    placeholder="${esc(tr('filter.projectPlaceholder'))}" value="${esc(filters.project)}">
            </div>
            <div class="ges-aud-field">
                <label for="ges-aud-filter-username">${esc(tr('filter.username'))}</label>
                <input type="text" class="ges-aud-input" id="ges-aud-filter-username"
                    placeholder="${esc(tr('filter.usernamePlaceholder'))}" value="${esc(filters.username)}">
            </div>
            <div class="ges-aud-field">
                <label for="ges-aud-filter-status">${esc(tr('filter.status'))}</label>
                <select class="ges-aud-select" id="ges-aud-filter-status">
                    <option value="" ${filters.status === '' ? 'selected' : ''}>${esc(tr('filter.statusAll'))}</option>
                    <option value="ok" ${filters.status === 'ok' ? 'selected' : ''}>${esc(tr('filter.statusOk'))}</option>
                    <option value="blocked" ${filters.status === 'blocked' ? 'selected' : ''}>${esc(tr('filter.statusBlocked'))}</option>
                    <option value="rate_limited" ${filters.status === 'rate_limited' ? 'selected' : ''}>${esc(tr('filter.statusRateLimited'))}</option>
                    <option value="error" ${filters.status === 'error' ? 'selected' : ''}>${esc(tr('filter.statusError'))}</option>
                </select>
            </div>
            <div class="ges-aud-field">
                <label for="ges-aud-filter-model">${esc(tr('filter.model'))}</label>
                <input type="text" class="ges-aud-input" id="ges-aud-filter-model"
                    placeholder="${esc(tr('filter.modelPlaceholder'))}" value="${esc(filters.model)}">
            </div>
            <div class="ges-aud-actions">
                <button type="submit" class="btn btn-primary btn-sm">${esc(tr('filter.apply'))}</button>
                <button type="button" class="btn btn-secondary btn-sm" data-ges-aud-action="reset-filters">${esc(tr('filter.reset'))}</button>
            </div>
        </form>
    `;

    if (rows.length === 0) {
        return `
            ${filterHtml}
            <div class="ges-aud-panel">
                <div class="placeholder-item">${esc(tr('logs.empty'))}</div>
            </div>
        `;
    }

    const bodyRows = rows.map(row => {
        const timestamp = formatTs(pick(row, ['created_at', 'timestamp', 'ts'], ''));
        const actor = pick(row, ['actor_username', 'username', 'actor'], '—');
        const role = pick(row, ['role_preset', 'role'], '—');
        const project = pick(row, ['project_id', 'project'], '—');
        const ip = pick(row, ['client_ip', 'ip_address', 'ip'], '—');
        const model = pick(row, ['model_alias', 'model'], '—');
        const promptTokens = asNumber(pick(row, ['prompt_tokens', 'prompt'], 0));
        const completionTokens = asNumber(pick(row, ['completion_tokens', 'completion'], 0));
        const latencyMs = asNumber(pick(row, ['latency_ms', 'latency'], 0));
        const status = pick(row, ['status'], 'unknown');
        const findingsCount = asNumber(pick(row, ['dlp_findings_count', 'dlp_findings'], 0));
        const rules = parseDlpRules(row);

        return `
            <tr>
                <td class="ges-aud-nowrap">${esc(timestamp)}</td>
                <td><strong>${display(actor)}</strong></td>
                <td>${display(role)}</td>
                <td>${display(project)}</td>
                <td class="ges-aud-mono">${display(ip)}</td>
                <td class="ges-aud-mono">${display(model)}</td>
                <td class="ges-aud-num">${esc(promptTokens)}</td>
                <td class="ges-aud-num">${esc(completionTokens)}</td>
                <td class="ges-aud-num">${esc(latencyMs)} ms</td>
                <td>${renderStatusBadge(status)}</td>
                <td>${renderDlpBadges(rules, findingsCount)}</td>
            </tr>
        `;
    }).join('');

    return `
        ${filterHtml}
        <div class="ges-aud-panel">
            <h3 class="ges-aud-panel-title">
                <i class="fa-solid fa-list-check" aria-hidden="true"></i>
                ${esc(tr('logs.heading'))}
                <span class="ges-aud-count">(${esc(rows.length)} ${esc(tr('logs.count'))})</span>
            </h3>
            <div class="ges-aud-table-wrap">
                <table class="ges-aud-table">
                    <thead>
                        <tr>
                            <th>${esc(tr('logs.timestamp'))}</th>
                            <th>${esc(tr('logs.actor'))}</th>
                            <th>${esc(tr('logs.role'))}</th>
                            <th>${esc(tr('logs.project'))}</th>
                            <th>${esc(tr('logs.ip'))}</th>
                            <th>${esc(tr('logs.model'))}</th>
                            <th>${esc(tr('logs.promptTokens'))}</th>
                            <th>${esc(tr('logs.completionTokens'))}</th>
                            <th>${esc(tr('logs.latency'))}</th>
                            <th>${esc(tr('logs.status'))}</th>
                            <th>${esc(tr('logs.dlpFindings'))}</th>
                        </tr>
                    </thead>
                    <tbody>${bodyRows}</tbody>
                </table>
            </div>
        </div>
    `;
}

function renderDlpSection() {
    const alerts = state.dlpAlerts;
    if (alerts.length === 0) {
        return `
            <div class="ges-aud-panel">
                <div class="placeholder-item">${esc(tr('dlp.empty'))}</div>
            </div>
        `;
    }

    const cards = alerts.map(alert => {
        const status = String(pick(alert, ['status'], 'unknown'));
        const isBlocked = status.trim().toLowerCase() === 'blocked';
        const findingsCount = asNumber(pick(alert, ['dlp_findings_count', 'dlp_findings'], 0));
        const rules = parseDlpRules(alert);
        const actor = pick(alert, ['actor_username', 'username', 'actor'], '—');
        const role = pick(alert, ['role_preset', 'role'], '—');
        const project = pick(alert, ['project_id', 'project'], '—');
        const model = pick(alert, ['model_alias', 'model'], '—');
        const ip = pick(alert, ['client_ip', 'ip_address', 'ip'], '—');
        const timestamp = formatTs(pick(alert, ['created_at', 'timestamp', 'ts'], ''));
        const endpoint = pick(alert, ['endpoint'], '—');
        const keyAlias = pick(alert, ['key_alias'], '—');
        const traceId = pick(alert, ['trace_id'], '—');
        const errorMessage = pick(alert, ['error_message', 'message', 'detail'], '');

        const metaItem = (labelKey, value) => `
            <div class="ges-aud-meta-item">
                <span class="ges-aud-meta-label">${esc(tr(labelKey))}</span>
                <span class="ges-aud-meta-value">${display(value)}</span>
            </div>
        `;

        return `
            <article class="ges-aud-alert-card ${isBlocked ? 'is-blocked' : ''}" data-alert-status="${esc(status)}">
                <div class="ges-aud-alert-head">
                    <div class="ges-aud-pill-row">
                        ${renderStatusBadge(status)}
                        <span class="ges-aud-badge ${isBlocked ? 'ges-aud-badge-danger' : 'ges-aud-badge-warning'}">
                            <i class="fa-solid fa-shield-halved" aria-hidden="true"></i>
                            ${esc(isBlocked ? tr('dlp.blockedTitle') : tr('dlp.maskedTitle'))}
                        </span>
                    </div>
                    <div class="ges-aud-pill-row">
                        ${renderDlpBadges(rules, findingsCount)}
                    </div>
                </div>
                <div class="ges-aud-meta-grid">
                    ${metaItem('logs.actor', actor)}
                    ${metaItem('logs.role', role)}
                    ${metaItem('logs.project', project)}
                    ${metaItem('logs.model', model)}
                    ${metaItem('logs.timestamp', timestamp)}
                    ${metaItem('logs.ip', ip)}
                    ${metaItem('dlp.endpoint', endpoint)}
                    ${metaItem('dlp.keyAlias', keyAlias)}
                    ${metaItem('dlp.traceId', traceId)}
                </div>
                ${errorMessage ? `
                    <div>
                        <div class="ges-aud-meta-label">${esc(tr('dlp.errorMessage'))}</div>
                        <div class="ges-aud-error-msg">${esc(errorMessage)}</div>
                    </div>
                ` : ''}
            </article>
        `;
    }).join('');

    return `
        <div class="ges-aud-panel">
            <h3 class="ges-aud-panel-title">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                ${esc(tr('dlp.heading'))}
                <span class="ges-aud-count">(${esc(alerts.length)} ${esc(tr('dlp.count'))})</span>
            </h3>
            <div class="ges-aud-alert-list">${cards}</div>
        </div>
    `;
}

function getActiveKeyInfo(row) {
    const breakdown = pick(row, ['active_key_counts', 'key_counts', 'key_breakdown'], null);
    if (breakdown && typeof breakdown === 'object' && !Array.isArray(breakdown)) {
        const gw = asNumber(pick(breakdown, ['gateway_keys', 'gateway', 'gateway_active', 'active_gateway'], 0));
        const api = asNumber(pick(breakdown, ['api_keys', 'auth_api_keys', 'pat', 'api', 'active_api'], 0));
        const totalRaw = pick(breakdown, ['total', 'all', 'count'], null);
        const total = totalRaw !== null ? asNumber(totalRaw) : (gw + api);
        return { total, detail: (gw || api) ? `GW ${gw} · PAT ${api}` : '' };
    }

    const direct = pick(row, ['active_key_count', 'active_keys', 'key_count'], null);
    if (Array.isArray(direct)) {
        return { total: direct.length, detail: '' };
    }
    if (direct !== null && direct !== undefined && typeof direct !== 'object') {
        const str = String(direct).trim();
        if (/^-?\d+$/.test(str)) return { total: asNumber(str), detail: '' };
        if (str) return { total: 0, detail: str };
    }

    const gw = pick(row, ['gateway_keys_active', 'active_gateway_keys'], null);
    const api = pick(row, ['api_keys_active', 'active_api_keys', 'auth_api_keys_active', 'active_pat_keys'], null);
    if (gw !== null || api !== null) {
        const gwNum = asNumber(gw);
        const apiNum = asNumber(api);
        return { total: gwNum + apiNum, detail: (gwNum || apiNum) ? `GW ${gwNum} · PAT ${apiNum}` : '' };
    }
    return { total: 0, detail: '' };
}

function renderLlmAccess(value) {
    if (value === null || value === undefined || value === '') {
        return `<span class="ges-aud-muted">—</span>`;
    }
    const normalized = typeof value === 'string' ? value.trim().toLowerCase() : value;
    const enabled = normalized === true || normalized === 1 || normalized === '1' || normalized === 'true' || normalized === 'yes';
    return `<span class="ges-aud-badge ${enabled ? 'ges-aud-badge-success' : 'ges-aud-badge-muted'}">${esc(enabled ? tr('matrix.yes') : tr('matrix.no'))}</span>`;
}

function renderMatrixSection() {
    const rows = state.matrixRows;
    if (rows.length === 0) {
        return `
            <div class="ges-aud-panel">
                <div class="placeholder-item">${esc(tr('matrix.empty'))}</div>
            </div>
        `;
    }

    const bodyRows = rows.map(row => {
        const username = pick(row, ['username', 'user'], '—');
        const displayName = pick(row, ['display_name', 'full_name', 'name'], '');
        const rolePreset = pick(row, ['role_preset', 'primary_persona', 'persona'], '—');
        const baseRole = pick(row, ['base_role', 'role'], '—');
        const managedByValue = pick(row, ['managed_by_chain', 'managed_by', 'manager'], '—');
        const managedBy = Array.isArray(managedByValue) ? managedByValue.join(' → ') : managedByValue;
        const allowedProjects = pick(row, ['allowed_projects', 'allowed_projects_json', 'projects'], []);
        const status = pick(row, ['status'], 'unknown');
        const llmEnabled = pick(row, ['llm_enabled', 'llm_allowed'], null);
        const keyInfo = getActiveKeyInfo(row);

        return `
            <tr>
                <td>
                    <div><strong>${display(username)}</strong></div>
                    ${displayName ? `<div class="ges-aud-muted">${esc(displayName)}</div>` : ''}
                </td>
                <td><span class="ges-aud-badge ges-aud-badge-muted">${display(rolePreset)}</span></td>
                <td>${display(baseRole)}</td>
                <td>${display(managedBy)}</td>
                <td>${renderProjectChips(allowedProjects)}</td>
                <td>${renderLlmAccess(llmEnabled)}</td>
                <td>${renderStatusBadge(status)}</td>
                <td>
                    <div class="ges-aud-num"><strong>${esc(keyInfo.total)}</strong></div>
                    ${keyInfo.detail ? `<div class="ges-aud-muted ges-aud-mono">${esc(keyInfo.detail)}</div>` : ''}
                </td>
            </tr>
        `;
    }).join('');

    return `
        <div class="ges-aud-panel">
            <h3 class="ges-aud-panel-title">
                <i class="fa-solid fa-users-gear" aria-hidden="true"></i>
                ${esc(tr('matrix.heading'))}
                <span class="ges-aud-count">(${esc(rows.length)})</span>
            </h3>
            <p class="description-text">${esc(tr('matrix.note'))}</p>
            <div class="ges-aud-table-wrap">
                <table class="ges-aud-table">
                    <thead>
                        <tr>
                            <th>${esc(tr('matrix.user'))}</th>
                            <th>${esc(tr('matrix.rolePreset'))}</th>
                            <th>${esc(tr('matrix.baseRole'))}</th>
                            <th>${esc(tr('matrix.managedBy'))}</th>
                            <th>${esc(tr('matrix.allowedProjects'))}</th>
                            <th>${esc(tr('matrix.llm'))}</th>
                            <th>${esc(tr('matrix.status'))}</th>
                            <th>${esc(tr('matrix.activeKeys'))}</th>
                        </tr>
                    </thead>
                    <tbody>${bodyRows}</tbody>
                </table>
            </div>
        </div>
    `;
}

function renderUsageTable(titleKey, firstHeaderKey, entries) {
    const title = tr(titleKey);
    const firstHeader = tr(firstHeaderKey);
    if (!entries || entries.length === 0) {
        return `
            <div class="ges-aud-panel">
                <h3 class="ges-aud-panel-title">${esc(title)}</h3>
                <div class="placeholder-item">${esc(tr('usage.empty'))}</div>
            </div>
        `;
    }

    const rowsHtml = entries.map(entry => `
        <tr>
            <td class="ges-aud-mono">${esc(entry.label)}</td>
            <td class="ges-aud-num">${esc(entry.requests)}</td>
            <td class="ges-aud-num">${esc(entry.blocked)}</td>
            <td class="ges-aud-num">${esc(entry.errors)}</td>
            <td class="ges-aud-num">${esc(entry.prompt)}</td>
            <td class="ges-aud-num">${esc(entry.completion)}</td>
            <td class="ges-aud-num"><strong>${esc(entry.total)}</strong></td>
        </tr>
    `).join('');

    return `
        <div class="ges-aud-panel">
            <h3 class="ges-aud-panel-title">${esc(title)}</h3>
            <div class="ges-aud-table-wrap">
                <table class="ges-aud-table">
                    <thead>
                        <tr>
                            <th>${esc(firstHeader)}</th>
                            <th>${esc(tr('usage.requests'))}</th>
                            <th>${esc(tr('usage.blocked'))}</th>
                            <th>${esc(tr('usage.errors'))}</th>
                            <th>${esc(tr('usage.prompt'))}</th>
                            <th>${esc(tr('usage.completion'))}</th>
                            <th>${esc(tr('usage.total'))}</th>
                        </tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
            </div>
        </div>
    `;
}

function filterSavingsUsers(users) {
    const query = String(state.usageUserSearch || '').trim().toLowerCase();
    if (!query) return users;
    return users.filter(row => {
        const haystack = [
            row.username,
            row.display_name,
            row.role_preset,
            row.project_id
        ].join(' ').toLowerCase();
        return haystack.includes(query);
    });
}

function renderCapCell(row) {
    const hintParts = [];
    if (row.rpm_cap !== null && row.rpm_cap > 0) hintParts.push(`RPM ${formatExactTokens(row.rpm_cap)}`);
    if (row.tpm_cap !== null && row.tpm_cap > 0) hintParts.push(`TPM ${formatCompactTokens(row.tpm_cap)}`);
    const llmOffBadge = row.llm_enabled === false
        ? `<span class="ges-aud-badge ges-aud-badge-muted">${esc(tr('usage.llmOff'))}</span>`
        : '';
    const hintHtml = (hintParts.length > 0 || llmOffBadge)
        ? `<div class="ges-aud-cap-hint">${hintParts.length > 0 ? `<span>${esc(hintParts.join(' · '))}</span>` : ''}${llmOffBadge}</div>`
        : '';

    if (row.daily_token_cap === null || row.daily_token_cap <= 0) {
        return `
            <div class="ges-aud-cap-cell">
                <div class="ges-aud-cap-top">
                    <span class="ges-aud-badge ges-aud-badge-muted">${esc(tr('usage.unlimited'))}</span>
                    ${row.today_tokens > 0 ? `<span class="ges-aud-muted" title="${esc(formatExactTokens(row.today_tokens))}">${esc(formatCompactTokens(row.today_tokens))} ${esc(tr('usage.todayUnit'))}</span>` : ''}
                </div>
                ${hintHtml}
            </div>
        `;
    }

    const usedPct = asNumber(row.cap_used_pct);
    const barVal = Math.max(0, Math.min(100, usedPct));
    const toneClass = usedPct >= 100 ? 'is-danger' : (usedPct >= 80 ? 'is-warning' : 'is-success');
    const exactTitle = `${formatExactTokens(row.today_tokens)} / ${formatExactTokens(row.daily_token_cap)} (${formatPct(usedPct)})`;
    return `
        <div class="ges-aud-cap-cell" title="${esc(exactTitle)}">
            <div class="ges-aud-cap-top">
                <span>${esc(formatCompactTokens(row.today_tokens))} / ${esc(formatCompactTokens(row.daily_token_cap))}</span>
                <span class="ges-aud-cap-pct ${toneClass}">${esc(formatPct(usedPct))}</span>
            </div>
            <progress class="ges-aud-cap-progress ${toneClass}" value="${esc(barVal.toFixed(1))}" max="100"
                aria-label="${esc(`${row.username} ${exactTitle}`)}"></progress>
            ${hintHtml}
        </div>
    `;
}

function renderSavingsUserRowsHtml(filteredUsers, totalCount) {
    if (totalCount === 0) {
        return `
            <tr>
                <td colspan="7">
                    <div class="placeholder-item">${esc(tr('usage.savingsEmpty'))}</div>
                </td>
            </tr>
        `;
    }
    if (filteredUsers.length === 0) {
        return `
            <tr>
                <td colspan="7">
                    <div class="placeholder-item">${esc(tr('usage.usersSearchEmpty'))}</div>
                </td>
            </tr>
        `;
    }

    return filteredUsers.map(row => {
        const hasSaved = row.tokens_saved > 0;
        const savedBadgeClass = hasSaved ? 'ges-aud-badge-success' : 'ges-aud-badge-muted';
        const savedPctText = hasSaved ? `-${formatPct(row.saved_pct)}` : formatPct(row.saved_pct);
        const cacheBadgeClass = row.cache_hit_pct > 0 ? 'ges-aud-badge-success' : 'ges-aud-badge-muted';
        const beforeAfterExact = `${formatExactTokens(row.tokens_before)} → ${formatExactTokens(row.tokens_after)}`;
        const showDisplayDistinct = row.display_name && row.display_name !== row.username;

        return `
            <tr>
                <td>
                    <div class="ges-aud-user-cell">
                        <span class="ges-aud-user-name">${esc(showDisplayDistinct ? row.display_name : row.username)}</span>
                        <span class="ges-aud-user-meta">
                            <span class="ges-aud-mono ges-aud-muted">@${esc(row.username)}</span>
                            ${row.role_preset ? `<span class="ges-aud-badge ges-aud-badge-muted">${esc(row.role_preset)}</span>` : ''}
                        </span>
                    </div>
                </td>
                <td><span class="ges-aud-chip">${esc(row.project_id)}</span></td>
                <td class="ges-aud-num">
                    <strong>${esc(formatExactTokens(row.requests))}</strong>
                    ${row.distilled_requests > 0 ? `<span class="ges-aud-sub">${esc(row.distilled_requests)}/${esc(row.requests)} ${esc(tr('usage.distilledUnit'))}</span>` : ''}
                </td>
                <td class="ges-aud-num" title="${esc(beforeAfterExact)}">
                    ${esc(formatCompactTokens(row.tokens_before))} → ${esc(formatCompactTokens(row.tokens_after))}
                </td>
                <td class="ges-aud-num" title="${esc(formatExactTokens(row.tokens_saved))}">
                    <div class="ges-aud-metric-stack">
                        <strong>${esc(formatCompactTokens(row.tokens_saved))}</strong>
                        <span class="ges-aud-badge ${savedBadgeClass}">${esc(savedPctText)}</span>
                    </div>
                </td>
                <td class="ges-aud-num" title="${esc(`${formatExactTokens(row.cached_tokens)} / ${formatExactTokens(row.prompt_tokens)}`)}">
                    <div class="ges-aud-metric-stack">
                        <span>${esc(formatCompactTokens(row.cached_tokens))}</span>
                        <span class="ges-aud-badge ${cacheBadgeClass}">${esc(formatPct(row.cache_hit_pct))}</span>
                    </div>
                </td>
                <td>${renderCapCell(row)}</td>
            </tr>
        `;
    }).join('');
}

function updateSavingsUsersTableDom() {
    if (!hostContainer || !state.tokenSavings) return;
    const allUsers = state.tokenSavings.by_user || [];
    const filtered = filterSavingsUsers(allUsers);
    const tbody = hostContainer.querySelector('#ges-aud-savings-users-body');
    const countEl = hostContainer.querySelector('#ges-aud-savings-users-count');
    if (tbody) {
        tbody.innerHTML = renderSavingsUserRowsHtml(filtered, allUsers.length);
    }
    if (countEl) {
        countEl.textContent = filtered.length === allUsers.length
            ? `(${allUsers.length})`
            : `(${filtered.length}/${allUsers.length})`;
    }
}

function renderSavingsSummaryStrip(summary) {
    const hasSaved = summary.tokens_saved_total > 0;
    const savedBadgeClass = hasSaved ? 'ges-aud-badge-success' : 'ges-aud-badge-muted';
    const savedPctLabel = hasSaved ? `-${formatPct(summary.saved_pct)}` : formatPct(summary.saved_pct);
    const beforeAfterExact = `${formatExactTokens(summary.tokens_before_total)} → ${formatExactTokens(summary.tokens_after_total)}`;
    const projUnit = summary.active_projects === 1 ? tr('usage.projectUnit') : tr('usage.projectsUnit');
    const userUnit = summary.active_users === 1 ? tr('usage.userUnit') : tr('usage.usersUnit');
    const filteredSub = summary.enriched_requests > 0
        ? `${formatExactTokens(summary.deduped_tools_total)} ${tr('usage.dedupUnit')} · ${formatExactTokens(summary.enriched_requests)} ${tr('usage.kbUnit')}`
        : `${formatExactTokens(summary.deduped_tools_total)} ${tr('usage.dedupUnit')}`;

    return `
        <div class="ges-aud-savings-summary" id="ges-aud-savings-summary" aria-label="${esc(tr('usage.summaryAria'))}">
            <div class="ges-aud-savings-card" title="${esc(beforeAfterExact)}">
                <span class="ges-aud-savings-card-label">${esc(tr('usage.cardBeforeAfter'))}</span>
                <span class="ges-aud-savings-card-val">${esc(formatCompactTokens(summary.tokens_before_total))} → ${esc(formatCompactTokens(summary.tokens_after_total))}</span>
                <span class="ges-aud-savings-card-sub">${esc(beforeAfterExact)}</span>
            </div>
            <div class="ges-aud-savings-card" title="${esc(formatExactTokens(summary.tokens_saved_total))}">
                <div class="ges-aud-savings-card-head">
                    <span class="ges-aud-savings-card-label">${esc(tr('usage.cardSaved'))}</span>
                    <span class="ges-aud-badge ${savedBadgeClass}">${esc(savedPctLabel)}</span>
                </div>
                <span class="ges-aud-savings-card-val${hasSaved ? ' is-success' : ''}">${esc(formatCompactTokens(summary.tokens_saved_total))}</span>
                <span class="ges-aud-savings-card-sub">${esc(formatExactTokens(summary.tokens_saved_total))} tok</span>
            </div>
            <div class="ges-aud-savings-card" title="${esc(`${formatExactTokens(summary.cached_tokens_total)} / ${formatExactTokens(summary.prompt_tokens_total)}`)}">
                <span class="ges-aud-savings-card-label">${esc(tr('usage.cardCacheHit'))}</span>
                <span class="ges-aud-savings-card-val${summary.cache_hit_pct > 0 ? ' is-success' : ''}">${esc(formatPct(summary.cache_hit_pct))}</span>
                <span class="ges-aud-savings-card-sub">${esc(formatCompactTokens(summary.cached_tokens_total))} ${esc(tr('usage.cachedUnit'))}</span>
            </div>
            <div class="ges-aud-savings-card">
                <span class="ges-aud-savings-card-label">${esc(tr('usage.cardFilteredDedup'))}</span>
                <span class="ges-aud-savings-card-val">${esc(formatExactTokens(summary.distilled_requests))}/${esc(formatExactTokens(summary.total_requests))} req</span>
                <span class="ges-aud-savings-card-sub">${esc(filteredSub)}</span>
            </div>
            <div class="ges-aud-savings-card" title="${esc(`${formatExactTokens(summary.prompt_tokens_total)} in + ${formatExactTokens(summary.completion_tokens_total)} out`)}">
                <span class="ges-aud-savings-card-label">${esc(tr('usage.cardProjectsUsers'))}</span>
                <span class="ges-aud-savings-card-val">${esc(summary.active_projects)} ${esc(projUnit)} · ${esc(summary.active_users)} ${esc(userUnit)}</span>
                <span class="ges-aud-savings-card-sub">${esc(formatCompactTokens(summary.total_tokens))} ${esc(tr('usage.totalTokUnit'))}</span>
            </div>
        </div>
    `;
}

function renderSavingsProjectsTable(projects) {
    const showAllPill = state.usageProject
        ? `<button type="button" class="ges-aud-pill-btn" data-ges-aud-action="clear-savings-project">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                ${esc(tr('usage.showAllProjects'))}
           </button>`
        : '';

    if (!projects || projects.length === 0) {
        return `
            <div class="ges-aud-panel" id="ges-aud-savings-projects">
                <div class="ges-aud-panel-head-row">
                    <h3 class="ges-aud-panel-title">
                        <i class="fa-solid fa-diagram-project" aria-hidden="true"></i>
                        ${esc(tr('usage.savingsProjectsTitle'))}
                        <span class="ges-aud-count">(0)</span>
                    </h3>
                    ${showAllPill}
                </div>
                <div class="placeholder-item">${esc(tr('usage.savingsEmpty'))}</div>
            </div>
        `;
    }

    const rowsHtml = projects.map(row => {
        const isActive = state.usageProject && state.usageProject === row.project_id;
        const hasSaved = row.tokens_saved > 0;
        const savedBadgeClass = hasSaved ? 'ges-aud-badge-success' : 'ges-aud-badge-muted';
        const savedPctText = hasSaved ? `-${formatPct(row.saved_pct)}` : formatPct(row.saved_pct);
        const cacheBadgeClass = row.cache_hit_pct > 0 ? 'ges-aud-badge-success' : 'ges-aud-badge-muted';
        return `
            <tr class="ges-aud-project-row${isActive ? ' is-active' : ''}"
                data-ges-aud-action="select-savings-project"
                data-project-id="${esc(row.project_id)}"
                tabindex="0"
                aria-selected="${isActive ? 'true' : 'false'}">
                <td>
                    <span class="ges-aud-chip${isActive ? ' ges-aud-chip-wildcard' : ''}">${esc(row.project_id)}</span>
                </td>
                <td class="ges-aud-num">${esc(formatExactTokens(row.active_users))}</td>
                <td class="ges-aud-num">
                    <strong>${esc(formatExactTokens(row.requests))}</strong>
                    ${row.distilled_requests > 0 ? `<span class="ges-aud-sub">${esc(row.distilled_requests)}/${esc(row.requests)} ${esc(tr('usage.distilledUnit'))}</span>` : ''}
                </td>
                <td class="ges-aud-num" title="${esc(formatExactTokens(row.tokens_before))}">${esc(formatCompactTokens(row.tokens_before))}</td>
                <td class="ges-aud-num" title="${esc(formatExactTokens(row.tokens_after))}">${esc(formatCompactTokens(row.tokens_after))}</td>
                <td class="ges-aud-num" title="${esc(formatExactTokens(row.tokens_saved))}">
                    <div class="ges-aud-metric-stack">
                        <strong>${esc(formatCompactTokens(row.tokens_saved))}</strong>
                        <span class="ges-aud-badge ${savedBadgeClass}">${esc(savedPctText)}</span>
                    </div>
                </td>
                <td class="ges-aud-num" title="${esc(`${formatExactTokens(row.cached_tokens)} / ${formatExactTokens(row.prompt_tokens)}`)}">
                    <div class="ges-aud-metric-stack">
                        <span>${esc(formatCompactTokens(row.cached_tokens))}</span>
                        <span class="ges-aud-badge ${cacheBadgeClass}">${esc(formatPct(row.cache_hit_pct))}</span>
                    </div>
                </td>
                <td class="ges-aud-num">${esc(formatExactTokens(row.deduped_tools))}</td>
            </tr>
        `;
    }).join('');

    return `
        <div class="ges-aud-panel" id="ges-aud-savings-projects">
            <div class="ges-aud-panel-head-row">
                <div>
                    <h3 class="ges-aud-panel-title">
                        <i class="fa-solid fa-diagram-project" aria-hidden="true"></i>
                        ${esc(tr('usage.savingsProjectsTitle'))}
                        <span class="ges-aud-count">(${esc(projects.length)})</span>
                    </h3>
                    <p class="ges-aud-panel-hint">${esc(tr('usage.savingsProjectsHint'))}</p>
                </div>
                ${showAllPill}
            </div>
            <div class="ges-aud-table-wrap">
                <table class="ges-aud-table">
                    <thead>
                        <tr>
                            <th>${esc(tr('usage.colProject'))}</th>
                            <th>${esc(tr('usage.colUsers'))}</th>
                            <th>${esc(tr('usage.colRequests'))}</th>
                            <th>${esc(tr('usage.colBefore'))}</th>
                            <th>${esc(tr('usage.colAfter'))}</th>
                            <th>${esc(tr('usage.colSaved'))}</th>
                            <th>${esc(tr('usage.colCache'))}</th>
                            <th>${esc(tr('usage.colDedup'))}</th>
                        </tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
            </div>
        </div>
    `;
}

function renderSavingsUsersTable(users) {
    const allUsers = Array.isArray(users) ? users : [];
    const filtered = filterSavingsUsers(allUsers);
    const countLabel = filtered.length === allUsers.length
        ? `(${allUsers.length})`
        : `(${filtered.length}/${allUsers.length})`;
    const activeProjectBadge = state.usageProject
        ? `<span class="ges-aud-chip ges-aud-chip-wildcard">${esc(state.usageProject)}</span>`
        : '';
    const showAllPill = state.usageProject
        ? `<button type="button" class="ges-aud-pill-btn" data-ges-aud-action="clear-savings-project">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                ${esc(tr('usage.showAllProjects'))}
           </button>`
        : '';

    return `
        <div class="ges-aud-panel" id="ges-aud-savings-users">
            <div class="ges-aud-panel-head-row">
                <h3 class="ges-aud-panel-title">
                    <i class="fa-solid fa-user-shield" aria-hidden="true"></i>
                    ${esc(tr('usage.savingsUsersTitle'))}
                    <span class="ges-aud-count" id="ges-aud-savings-users-count">${esc(countLabel)}</span>
                    ${activeProjectBadge}
                </h3>
                ${showAllPill}
            </div>
            <div class="ges-aud-table-wrap">
                <table class="ges-aud-table">
                    <thead>
                        <tr>
                            <th>${esc(tr('usage.colUser'))}</th>
                            <th>${esc(tr('usage.colProject'))}</th>
                            <th>${esc(tr('usage.colRequests'))}</th>
                            <th>${esc(tr('usage.colBeforeAfter'))}</th>
                            <th>${esc(tr('usage.colSaved'))}</th>
                            <th>${esc(tr('usage.colCache'))}</th>
                            <th>${esc(tr('usage.colDailyCap'))}</th>
                        </tr>
                    </thead>
                    <tbody id="ges-aud-savings-users-body">${renderSavingsUserRowsHtml(filtered, allUsers.length)}</tbody>
                </table>
            </div>
        </div>
    `;
}

function renderUsageSection() {
    const savings = state.tokenSavings || normalizeTokenSavingsData({}, state.usageDays);
    const availableProjects = savings.available_projects || [];
    const normalized = state.usage || normalizeUsageData({});
    const totals = normalized.totals || createBucket();
    const kpi = (labelKey, value) => `
        <div class="ges-aud-kpi">
            <span class="ges-aud-kpi-label">${esc(tr(labelKey))}</span>
            <span class="ges-aud-kpi-value">${esc(formatExactTokens(value))}</span>
        </div>
    `;

    const projectOptionsHtml = [
        `<option value=""${state.usageProject === '' ? ' selected' : ''}>${esc(tr('usage.allProjects'))}</option>`,
        ...availableProjects.map(pid =>
            `<option value="${esc(pid)}"${state.usageProject === pid ? ' selected' : ''}>${esc(pid)}</option>`
        )
    ].join('');

    const activeFilterPill = state.usageProject
        ? `<button type="button" class="ges-aud-pill-btn" data-ges-aud-action="clear-savings-project">
                <span>${esc(tr('usage.filteredBadge'))}: ${esc(state.usageProject)}</span>
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
           </button>`
        : '';

    const savingsSectionHtml = state.tokenSavingsError
        ? `<div class="ges-aud-inline-warn" role="alert">${esc(state.tokenSavingsError)}</div>`
        : `
            ${renderSavingsSummaryStrip(savings.summary)}
            ${renderSavingsProjectsTable(savings.by_project)}
            ${renderSavingsUsersTable(savings.by_user)}
        `;

    const legacyBodyHtml = state.usageLegacyError
        ? `<div class="ges-aud-inline-warn" role="alert">${esc(state.usageLegacyError)}</div>`
        : `
            <div class="ges-aud-kpi-grid">
                ${kpi('usage.requests', totals.requests)}
                ${kpi('usage.blocked', totals.blocked)}
                ${kpi('usage.errors', totals.errors)}
                ${kpi('usage.prompt', totals.prompt)}
                ${kpi('usage.completion', totals.completion)}
                ${kpi('usage.total', totals.total)}
            </div>
            ${renderUsageTable('usage.byDay', 'usage.date', normalized.byDay)}
            ${renderUsageTable('usage.byProject', 'usage.project', normalized.byProject)}
            ${renderUsageTable('usage.byModel', 'usage.model', normalized.byModel)}
        `;

    return `
        <div class="ges-aud-panel">
            <div class="ges-aud-savings-toolbar">
                <div class="ges-aud-savings-filters">
                    <div class="ges-aud-field">
                        <label for="ges-aud-usage-days">${esc(tr('usage.window'))}</label>
                        <select class="ges-aud-select" id="ges-aud-usage-days">
                            <option value="1" ${state.usageDays === 1 ? 'selected' : ''}>${esc(tr('usage.1d'))}</option>
                            <option value="7" ${state.usageDays === 7 ? 'selected' : ''}>${esc(tr('usage.7d'))}</option>
                            <option value="30" ${state.usageDays === 30 ? 'selected' : ''}>${esc(tr('usage.30d'))}</option>
                        </select>
                    </div>
                    <div class="ges-aud-field">
                        <label for="ges-aud-savings-project">${esc(tr('usage.projectFilter'))}</label>
                        <select class="ges-aud-select" id="ges-aud-savings-project">
                            ${projectOptionsHtml}
                        </select>
                    </div>
                    <div class="ges-aud-field ges-aud-field-search">
                        <label for="ges-aud-savings-user-search">${esc(tr('usage.userSearch'))}</label>
                        <input type="search" class="ges-aud-input" id="ges-aud-savings-user-search"
                            placeholder="${esc(tr('usage.userSearchPlaceholder'))}"
                            value="${esc(state.usageUserSearch)}">
                    </div>
                </div>
                <div class="ges-aud-savings-toolbar-actions">
                    ${activeFilterPill}
                    <button type="button" class="btn btn-secondary btn-sm" data-ges-aud-action="refresh">
                        <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i>
                        ${esc(tr('refresh'))}
                    </button>
                </div>
            </div>
        </div>
        ${savingsSectionHtml}
        <details class="ges-aud-details" id="ges-aud-legacy-usage-details"${state.usageLegacyOpen ? ' open' : ''}>
            <summary class="ges-aud-details-summary">
                <span class="ges-aud-details-summary-title">
                    <i class="fa-solid fa-chart-column" aria-hidden="true"></i>
                    ${esc(tr('usage.legacyHeading'))}
                </span>
                <span class="ges-aud-count ges-aud-mono">${esc(formatExactTokens(totals.requests))} req · ${esc(formatCompactTokens(totals.total))} tok</span>
            </summary>
            <div class="ges-aud-details-body">
                ${legacyBodyHtml}
            </div>
        </details>
    `;
}

function renderPolicySection() {
    if (!isAdminAccount()) return '';

    const policy = state.policy;
    const allowLocked = isPolicyFieldLocked('allow_registration');
    const restLocked = isPolicyFieldLocked('require_rest_auth');
    const lockBadge = `<span class="ges-aud-badge ges-aud-badge-warning"><i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(tr('policy.odcLockBadge'))}</span>`;

    return `
        <div class="ges-aud-panel">
            <h3 class="ges-aud-panel-title">
                <i class="fa-solid fa-sliders" aria-hidden="true"></i>
                ${esc(tr('policy.heading'))}
                <span class="ges-aud-badge ges-aud-badge-muted">${esc(tr('policy.adminOnlyBadge'))}</span>
            </h3>
            ${policy.odcLocalOnly ? `
                <div class="ges-aud-lock-banner" role="status">
                    <i class="fa-solid fa-shield-halved" aria-hidden="true"></i>
                    <span>${esc(tr('policy.odcLockBanner'))}</span>
                </div>
            ` : ''}
            ${policy.saveError ? `
                <div class="ges-aud-error-card" role="alert">
                    <p class="ges-aud-error-text">${esc(policy.saveError)}</p>
                </div>
            ` : ''}
            <form class="ges-aud-policy-form" id="ges-aud-policy-form">
                <div class="ges-aud-policy-grid">
                    <div class="ges-aud-policy-card">
                        <label class="ges-aud-checkbox-row ${allowLocked ? 'is-locked' : ''}" for="ges-aud-policy-allow-registration">
                            <input type="checkbox" id="ges-aud-policy-allow-registration" name="allow_registration"
                                ${policy.allow_registration ? 'checked' : ''}
                                ${allowLocked || policy.saving ? 'disabled' : ''}>
                            <span>${esc(tr('policy.allowRegistration'))}</span>
                            ${allowLocked ? lockBadge : ''}
                        </label>
                        <p class="ges-aud-policy-hint">${esc(tr('policy.allowRegistrationHint'))}</p>
                    </div>

                    <div class="ges-aud-policy-card">
                        <label class="ges-aud-checkbox-row ${restLocked ? 'is-locked' : ''}" for="ges-aud-policy-require-rest-auth">
                            <input type="checkbox" id="ges-aud-policy-require-rest-auth" name="require_rest_auth"
                                ${policy.require_rest_auth ? 'checked' : ''}
                                ${restLocked || policy.saving ? 'disabled' : ''}>
                            <span>${esc(tr('policy.requireRestAuth'))}</span>
                            ${restLocked ? lockBadge : ''}
                        </label>
                        <p class="ges-aud-policy-hint">${esc(tr('policy.requireRestAuthHint'))}</p>
                    </div>

                    <div class="ges-aud-policy-card">
                        <div class="ges-aud-field">
                            <label for="ges-aud-policy-default-role">${esc(tr('policy.defaultRole'))}</label>
                            <select class="ges-aud-select" id="ges-aud-policy-default-role" name="default_signup_role"
                                ${policy.saving ? 'disabled' : ''}>
                                <option value="reader" ${policy.default_signup_role === 'reader' ? 'selected' : ''}>${esc(tr('policy.roleReader'))}</option>
                                <option value="collaborator" ${policy.default_signup_role === 'collaborator' ? 'selected' : ''}>${esc(tr('policy.roleCollaborator'))}</option>
                            </select>
                        </div>
                        <p class="ges-aud-policy-hint">${esc(tr('policy.defaultRoleHint'))}</p>
                    </div>

                    <div class="ges-aud-policy-card">
                        <div class="ges-aud-field">
                            <label for="ges-aud-policy-session-ttl">${esc(tr('policy.sessionTtl'))}</label>
                            <input type="number" class="ges-aud-input ges-aud-mono" id="ges-aud-policy-session-ttl"
                                name="session_ttl_hours" min="1" max="8760" step="1" required
                                value="${esc(policy.session_ttl_hours)}"
                                ${policy.saving ? 'disabled' : ''}>
                        </div>
                        <p class="ges-aud-policy-hint">${esc(tr('policy.sessionTtlHint'))}</p>
                    </div>
                </div>

                <div class="ges-aud-policy-footer">
                    <button type="submit" id="ges-aud-policy-save" class="btn btn-primary btn-sm"
                        ${policy.saving ? 'disabled' : ''}>
                        <i class="fa-solid ${policy.saving ? 'fa-spinner fa-spin' : 'fa-floppy-disk'}" aria-hidden="true"></i>
                        ${esc(policy.saving ? tr('policy.saving') : tr('policy.save'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderSectionBody() {
    const tab = state.activeTab;
    const section = state.sections[tab];
    if (!section) return '';
    if (section.loading) return renderLoading();
    if (section.error) return renderError(section.error);
    if (tab === 'logs') return renderLogsSection();
    if (tab === 'dlp') return renderDlpSection();
    if (tab === 'matrix') return renderMatrixSection();
    if (tab === 'usage') return renderUsageSection();
    if (tab === 'policy') return isAdminAccount() ? renderPolicySection() : '';
    return '';
}

function render() {
    if (!hostContainer) return;
    if (state.activeTab === 'policy' && !isAdminAccount()) {
        state.activeTab = 'logs';
    }
    const activeSection = state.sections[state.activeTab];
    // Plan GES-30..32: render nothing when the active audit endpoint returns 403.
    if (activeSection && activeSection.forbidden) {
        hostContainer.innerHTML = '';
        return;
    }

    injectStyles();

    const tabs = [
        { id: 'logs', icon: 'fa-list-check', labelKey: 'tab.logs' },
        { id: 'dlp', icon: 'fa-triangle-exclamation', labelKey: 'tab.dlp' },
        { id: 'matrix', icon: 'fa-users-gear', labelKey: 'tab.matrix' },
        { id: 'usage', icon: 'fa-chart-column', labelKey: 'tab.usage' }
    ];
    if (isAdminAccount()) {
        tabs.push({ id: 'policy', icon: 'fa-sliders', labelKey: 'tab.policy' });
    }

    const tabsHtml = tabs.map(tab => {
        const isActive = state.activeTab === tab.id;
        return `
            <button type="button" role="tab" id="ges-aud-tab-${tab.id}"
                class="ges-aud-tab ${isActive ? 'is-active' : ''}"
                aria-selected="${isActive ? 'true' : 'false'}"
                data-ges-aud-action="switch-tab" data-tab="${tab.id}">
                <i class="fa-solid ${tab.icon}" aria-hidden="true"></i>
                ${esc(tr(tab.labelKey))}
            </button>
        `;
    }).join('');
    const activeHintKey = `hint.${state.activeTab}`;
    const activeHint = LABELS[activeHintKey] ? tr(activeHintKey) : '';

    hostContainer.innerHTML = `
        <div class="ges-aud-shell">
            <div class="view-header">
                <div>
                    <h2>${esc(tr('title'))}</h2>
                    <p class="description-text">${esc(tr('subtitle'))}</p>
                </div>
                <div class="ges-aud-header-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-ges-aud-action="refresh">
                        <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i>
                        ${esc(tr('refresh'))}
                    </button>
                </div>
            </div>
            <div class="ges-aud-tabs" role="tablist" aria-label="${esc(tr('tabsAria'))}">
                ${tabsHtml}
            </div>
            ${activeHint ? `<p class="description-text ges-aud-tab-hint" style="margin:0;font-size:0.8rem;">${esc(activeHint)}</p>` : ''}
            <div class="ges-aud-body">${renderSectionBody()}</div>
        </div>
    `;
}

// ---------------------------------------------------------------------------
// Events & lifecycle
// ---------------------------------------------------------------------------

function applyTabFromRoute(route) {
    if (!route) return;
    const path = typeof route === 'string' ? route : (route.path || '');
    const segments = String(path || '').toLowerCase().split('/').filter(Boolean);
    const last = segments[segments.length - 1] || '';
    if (last === 'dlp' || last === 'alerts' || last === 'dlp-alerts') state.activeTab = 'dlp';
    else if (last === 'access-matrix' || last === 'matrix') state.activeTab = 'matrix';
    else if (last === 'usage' || last === 'telemetry') state.activeTab = 'usage';
    else if (last === 'policy' || last === 'auth-policy' || last === 'security-policy') {
        if (isAdminAccount()) state.activeTab = 'policy';
    }
    else if (last === 'gateway-logs' || last === 'logs') state.activeTab = 'logs';
}

function normalizeTabParam(raw) {
    const value = String(raw || '').trim().toLowerCase();
    if (!value) return '';
    if (value === 'logs' || value === 'gateway-logs' || value === 'gateway_logs') return 'logs';
    if (value === 'dlp' || value === 'alerts' || value === 'dlp-alerts') return 'dlp';
    if (value === 'matrix' || value === 'access-matrix' || value === 'access_matrix') return 'matrix';
    if (value === 'usage' || value === 'telemetry' || value === 'tokens') return 'usage';
    if (value === 'policy' || value === 'auth-policy' || value === 'auth_policy' || value === 'security-policy' || value === 'settings') {
        return isAdminAccount() ? 'policy' : '';
    }
    return '';
}

function loadActiveTab() {
    if (!hostContainer) return Promise.resolve();
    if (state.activeTab === 'policy') {
        if (!isAdminAccount()) {
            state.activeTab = 'logs';
            return loadLogs();
        }
        return loadPolicy();
    }
    if (state.activeTab === 'logs') return loadLogs();
    if (state.activeTab === 'dlp') return loadDlp();
    if (state.activeTab === 'matrix') return loadMatrix();
    if (state.activeTab === 'usage') return loadUsage();
    return Promise.resolve();
}

function handleClick(event) {
    const target = event.target?.closest?.('[data-ges-aud-action]');
    if (!target || !hostContainer || !hostContainer.contains(target)) return;
    const action = target.getAttribute('data-ges-aud-action');

    if (action === 'switch-tab') {
        const nextTab = normalizeTabParam(target.getAttribute('data-tab'));
        if (!nextTab || nextTab === state.activeTab) return;
        state.activeTab = nextTab;
        loadActiveTab();
    } else if (action === 'refresh') {
        loadActiveTab();
    } else if (action === 'reset-filters') {
        state.logsFilters = { project: '', username: '', status: '', model: '' };
        loadLogs();
    } else if (action === 'select-savings-project') {
        const pid = String(target.getAttribute('data-project-id') || '').trim();
        if (!pid || pid === '—') return;
        state.usageProject = state.usageProject === pid ? '' : pid;
        loadUsage();
    } else if (action === 'clear-savings-project') {
        if (!state.usageProject) return;
        state.usageProject = '';
        loadUsage();
    }
}

function handleKeydown(event) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const target = event.target?.closest?.('[data-ges-aud-action="select-savings-project"]');
    if (!target || !hostContainer || !hostContainer.contains(target)) return;
    event.preventDefault();
    const pid = String(target.getAttribute('data-project-id') || '').trim();
    if (!pid || pid === '—') return;
    state.usageProject = state.usageProject === pid ? '' : pid;
    loadUsage();
}

function handleInput(event) {
    const target = event.target;
    if (!target || !hostContainer) return;
    if (target.id === 'ges-aud-savings-user-search') {
        state.usageUserSearch = String(target.value || '');
        updateSavingsUsersTableDom();
    }
}

function handleToggle(event) {
    const target = event.target;
    if (!target || target.id !== 'ges-aud-legacy-usage-details') return;
    state.usageLegacyOpen = Boolean(target.open);
}

function handleSubmit(event) {
    const form = event.target;
    if (!form || !hostContainer) return;
    if (form.id === 'ges-aud-filter-form') {
        event.preventDefault();
        state.logsFilters.project = String(hostContainer.querySelector('#ges-aud-filter-project')?.value || '').trim();
        state.logsFilters.username = String(hostContainer.querySelector('#ges-aud-filter-username')?.value || '').trim();
        state.logsFilters.status = String(hostContainer.querySelector('#ges-aud-filter-status')?.value || '').trim();
        state.logsFilters.model = String(hostContainer.querySelector('#ges-aud-filter-model')?.value || '').trim();
        loadLogs();
    } else if (form.id === 'ges-aud-policy-form') {
        event.preventDefault();
        savePolicy();
    }
}

function handleChange(event) {
    const target = event.target;
    if (!target || !hostContainer) return;
    if (target.id === 'ges-aud-usage-days') {
        state.usageDays = normalizeUsageDays(target.value);
        loadUsage();
        return;
    }
    if (target.id === 'ges-aud-savings-project') {
        state.usageProject = String(target.value || '').trim();
        loadUsage();
        return;
    }
    if (!isAdminAccount()) return;
    if (target.id === 'ges-aud-policy-allow-registration' && !isPolicyFieldLocked('allow_registration')) {
        state.policy.allow_registration = Boolean(target.checked);
    } else if (target.id === 'ges-aud-policy-require-rest-auth' && !isPolicyFieldLocked('require_rest_auth')) {
        state.policy.require_rest_auth = Boolean(target.checked);
    } else if (target.id === 'ges-aud-policy-default-role') {
        const val = String(target.value || '').trim().toLowerCase();
        state.policy.default_signup_role = val === 'reader' ? 'reader' : 'collaborator';
    } else if (target.id === 'ges-aud-policy-session-ttl') {
        const raw = String(target.value ?? '').trim();
        if (/^\d+$/.test(raw)) {
            state.policy.session_ttl_hours = Number.parseInt(raw, 10);
        }
    }
}

function attachContainer(container) {
    if (!container) return;
    hostContainer = container;
    if (container._gesAudEventsBound) return;
    container._gesAudEventsBound = true;
    container.addEventListener('click', handleClick);
    container.addEventListener('keydown', handleKeydown);
    container.addEventListener('input', handleInput);
    container.addEventListener('submit', handleSubmit);
    container.addEventListener('change', handleChange);
    container.addEventListener('toggle', handleToggle, true);
}

function resolveContainer(explicitContainer) {
    if (explicitContainer) return explicitContainer;
    if (hostContainer) return hostContainer;
    if (typeof document === 'undefined') return null;
    return document.getElementById('auditConsoleTab') || document.getElementById('gesAuditConsoleTab');
}

function resolveSearchParams(payload) {
    if (payload?.searchParams && typeof payload.searchParams.get === 'function') {
        return payload.searchParams;
    }
    if (typeof window !== 'undefined' && window.location) {
        try {
            return new URLSearchParams(window.location.search);
        } catch (_) {
            return null;
        }
    }
    return null;
}

export async function onActivate(payload = {}) {
    const container = resolveContainer(payload.container);
    if (container) attachContainer(container);
    if (!hostContainer) return;

    if (payload.route) applyTabFromRoute(payload.route);
    const searchParams = resolveSearchParams(payload);
    if (searchParams) {
        const paramTab = normalizeTabParam(searchParams.get('tab') || searchParams.get('view'));
        if (paramTab) state.activeTab = paramTab;
        const daysParam = Number(searchParams.get('days'));
        if (daysParam === 1 || daysParam === 7 || daysParam === 30) state.usageDays = daysParam;
        const projParam = String(searchParams.get('project_id') || '').trim();
        if (searchParams.has('project_id')) state.usageProject = projParam;
    }

    await loadActiveTab();
}

export async function init({ workbench, container, route } = {}) {
    void workbench;
    injectStyles();
    initialized = true;
    const target = resolveContainer(container);
    if (target) attachContainer(target);
    if (route) applyTabFromRoute(route);
}

PBWorkbench.registerTabHooks('auditConsoleTab', onActivate);

if (typeof PBWorkbench.subscribeAccount === 'function') {
    PBWorkbench.subscribeAccount(() => {
        if (!isAdminAccount()) {
            const wasPolicy = state.activeTab === 'policy';
            resetPolicyState();
            if (wasPolicy) {
                state.activeTab = 'logs';
                if (hostContainer) loadLogs();
                return;
            }
        }
        if (!hostContainer) return;
        const activeSection = state.sections[state.activeTab];
        if (activeSection && activeSection.forbidden) return;
        render();
    });
}

function rerenderForLocale(nextRaw) {
    const next = String(nextRaw || '').trim().toLowerCase();
    if (next.startsWith('en')) lastEventLocale = 'en';
    else if (next.startsWith('vi')) lastEventLocale = 'vi';
    else lastEventLocale = '';
    if (!hostContainer) return;
    const activeSection = state.sections[state.activeTab];
    if (activeSection && activeSection.forbidden) return;
    render();
}

subscribeLocale((next) => {
    rerenderForLocale(next);
});

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('pb:locale-changed', (evt) => {
        rerenderForLocale(evt?.detail?.locale);
    });
}

export default {
    init,
    onActivate
};
