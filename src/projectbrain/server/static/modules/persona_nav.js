/**
 * ProjectBrain — Role-First Sidebar Navigation, Persona Preview Switcher & Notification Bell
 *
 * Responsibilities:
 * - Organizes existing sidebar `.menu-link` elements into 3 core ODC sections inside
 *   `#gesCoreNavList` (Knowledge Base, Automation, AI Gateway & IAM) plus a collapsed
 *   disclosure drawer (`#gesMoreNavToggle` + `#gesMoreNavList`) for unused/specialized
 *   tools, strictly gated by role.
 * - Renders Persona Preview Switcher inside `#personaSwitcherSlot` (hosted in the Avatar menu)
 *   backed by `POST /auth/me/active-persona` with labels for all 10 ODC roles + `client`.
 * - Enforces strict `/app/portal` isolation for `portal:only` (`client`) accounts.
 * - Updates the topbar Quick Action Pill (`#gesQuickConnectBtn`) and localizes nav labels live
 *   when `pb:locale-changed` fires.
 * - Renders subtle Notification Bell (`#notificationBellSlot`) backed by `GET /notifications/feed`.
 */

import { PBWorkbench } from './workbench_bridge.js';
import { getLocale, t } from './i18n.js';

const ADMIN_PREVIEW_STORAGE_KEY = 'pb_admin_preview_persona';
const MORE_NAV_STORAGE_KEY = 'pb_nav_more_expanded';
const ALL_ODC_PREVIEW_ROLES = [
    'admin', 'pm', 'tech_lead', 'ba', 'developer',
    'dev_fe', 'dev_be', 'qc', 'trainee', 'auditor'
];

const SHORT_ROLE_LABELS = {
    admin: { vi: 'Quản trị', en: 'Admin' },
    pm: { vi: 'PM', en: 'PM' },
    tech_lead: { vi: 'Tech Lead', en: 'Tech Lead' },
    ba: { vi: 'BA', en: 'BA' },
    developer: { vi: 'Lập trình viên', en: 'Developer' },
    dev_fe: { vi: 'Frontend Dev', en: 'Frontend Dev' },
    dev_be: { vi: 'Backend Dev', en: 'Backend Dev' },
    qc: { vi: 'QC / Tester', en: 'QC / Tester' },
    trainee: { vi: 'Thực tập sinh', en: 'Trainee' },
    auditor: { vi: 'Kiểm toán', en: 'Auditor' },
    client: { vi: 'Khách hàng', en: 'Client' }
};

const PERSONA_META = {
    admin: {
        icon: 'fa-user-shield',
        defaultRoute: '/app/overview',
        labels: { vi: 'Quản trị viên (Admin)', en: 'Administrator' }
    },
    pm: {
        icon: 'fa-rocket',
        defaultRoute: '/app/overview',
        labels: { vi: 'Quản lý dự án (PM)', en: 'PM / Delivery' }
    },
    tech_lead: {
        icon: 'fa-shield-halved',
        defaultRoute: '/app/copilot',
        labels: { vi: 'Trưởng nhóm Kỹ thuật (Tech Lead)', en: 'Tech Lead' }
    },
    ba: {
        icon: 'fa-list-check',
        defaultRoute: '/app/copilot',
        labels: { vi: 'Phân tích Nghiệp vụ (BA)', en: 'Business Analyst' }
    },
    developer: {
        icon: 'fa-code',
        defaultRoute: '/app/copilot',
        labels: { vi: 'Lập trình viên (Dev)', en: 'Developer' }
    },
    dev_fe: {
        icon: 'fa-palette',
        defaultRoute: '/app/copilot',
        labels: { vi: 'Lập trình Frontend (FE)', en: 'Frontend Developer' }
    },
    dev_be: {
        icon: 'fa-server',
        defaultRoute: '/app/copilot',
        labels: { vi: 'Lập trình Backend (BE)', en: 'Backend Developer' }
    },
    qc: {
        icon: 'fa-flask-vial',
        defaultRoute: '/app/qa/workbench',
        labels: { vi: 'Kiểm thử (QC / Tester)', en: 'QC / Tester' }
    },
    trainee: {
        icon: 'fa-graduation-cap',
        defaultRoute: '/app/onboarding',
        labels: { vi: 'Thực tập sinh (Trainee)', en: 'Trainee' }
    },
    auditor: {
        icon: 'fa-file-shield',
        defaultRoute: '/app/admin/audit',
        labels: { vi: 'Kiểm toán Bảo mật (Auditor)', en: 'Security Auditor' }
    },
    client: {
        icon: 'fa-building-user',
        defaultRoute: '/app/portal',
        labels: { vi: 'Khách hàng (Portal)', en: 'Client Portal' }
    }
};

/**
 * Core ODC sidebar organized into 4 labeled primary sections inside `#gesCoreNavList`.
 * Empty sections are hidden automatically per role/RBAC.
 */
const CORE_NAV_SECTIONS = [
    {
        key: 'knowledge_base',
        vi: 'Tri thức cốt lõi',
        en: 'Knowledge Base',
        items: [
            { id: 'btnTabCopilot', vi: 'Hỏi đáp AI', en: 'AI Copilot' },
            { id: 'btnTabDocHub', vi: 'Kho Tri thức', en: 'Knowledge Hub' },
            { id: 'btnTabCodeGraph', vi: 'Mã nguồn (Codebase)', en: 'Codebase Graph' },
            { id: 'btnTabSources', vi: 'Nguồn & Liên kết', en: 'Sources & Relations' },
            { id: 'btnTabKb', vi: 'Unified KB & Trace', en: 'Unified KB & Trace' },
            { id: 'btnTabLearningHub', vi: 'AI Learning Hub', en: 'AI Learning Hub' },
            { id: 'btnTabDashboard', vi: 'Trung tâm Điều hành', en: 'Command Center' }
        ]
    },
    {
        key: 'quality_assurance',
        vi: 'Kiểm thử & Công cụ',
        en: 'Quality & Tools',
        items: [
            { id: 'btnTabQcWorkbench', vi: 'Kiểm thử & UAT', en: 'QC Workbench' },
            { id: 'btnTabQcCompare', vi: 'So sánh Test Case', en: 'Test Case Compare' },
            { id: 'btnTabQcUat', vi: 'Chu kỳ UAT', en: 'UAT Cycles' },
            { id: 'btnTabQcRca', vi: 'Phân loại RCA', en: 'RCA Triage' },
            { id: 'btnTabTranslate', vi: 'Dịch thuật', en: 'Translation Studio' },
            { id: 'btnTabTemplates', vi: 'Quản lý Template', en: 'Template Hub' }
        ]
    },
    {
        key: 'automation',
        vi: 'Tự động hóa',
        en: 'Automation',
        items: [
            { id: 'btnTabWorkflows', vi: 'Quy trình tự động', en: 'Workflow Studio' }
        ]
    },
    {
        key: 'gateway_iam',
        vi: 'AI Gateway & Phân quyền',
        en: 'AI Gateway & IAM',
        items: [
            { id: 'btnTabAdminGateway', vi: 'AI Gateway & 10 Role MCP', en: 'AI Gateway & 10 Role MCP' },
            { id: 'btnTabOnboarding', vi: 'Kết nối CodeVista', en: 'Connect CodeVista' },
            { id: 'btnTabPmTeam', vi: 'Đội ngũ & Phân quyền', en: 'Team & Permissions' },
            { id: 'btnTabAuditConsole', vi: 'Bảo mật & Audit', en: 'Security & Audit' },
            { id: 'btnTabProjectRegistry', vi: 'Dự án & Cơ sở dữ liệu', en: 'Projects & Databases' },
            { id: 'btnTabProfile', vi: 'Tài khoản & API Keys', en: 'My Profile & Keys' }
        ]
    }
];

const CLIENT_STANDALONE_ITEM = {
    id: 'btnTabClientPortal',
    vi: 'Cổng Khách hàng',
    en: 'Client Portal'
};

const AUDITOR_ALLOWED_IDS = new Set([
    'btnTabAuditConsole',
    'btnTabDocHub',
    'btnTabProfile'
]);

const TRAINEE_ALLOWED_IDS = new Set([
    'btnTabOnboarding',
    'btnTabCopilot',
    'btnTabDocHub',
    'btnTabProfile'
]);

const KB_READER_ALLOWED_IDS = new Set([
    'btnTabCopilot',
    'btnTabDocHub',
    'btnTabCodeGraph',
    'btnTabProfile'
]);

const DOC_READER_ALLOWED_IDS = new Set([
    'btnTabCopilot',
    'btnTabDocHub',
    'btnTabProfile'
]);

const VALID_MEMBERSHIP_ROLES = new Set(['lead', 'member', 'kb_reader', 'doc_reader']);

const PROJECT_MEMBERSHIP_META = {
    admin: {
        vi: 'Admin',
        en: 'Admin',
        descVi: 'Toàn quyền quản trị hệ thống',
        descEn: 'Full system administrator',
        badgeClass: 'is-admin',
        icon: 'fa-user-shield'
    },
    lead: {
        vi: 'Trưởng dự án (Lead)',
        en: 'Lead',
        descVi: 'Quản lý dự án con: Docs, Graph & Phân quyền dự án',
        descEn: 'Project lead: Docs, Graph & Project memberships',
        badgeClass: 'is-lead',
        icon: 'fa-shield-halved'
    },
    member: {
        vi: 'Thành viên',
        en: 'Member',
        descVi: 'Quyền tiêu chuẩn theo vai trò trên dự án này',
        descEn: 'Standard role capabilities on this project',
        badgeClass: 'is-member',
        icon: 'fa-user-check'
    },
    kb_reader: {
        vi: 'Chỉ đọc KB (Docs + Graph)',
        en: 'KB Reader',
        descVi: 'Chỉ đọc Tài liệu, Graph Explorer và Copilot trên dự án này',
        descEn: 'Read-only Docs, Graph Explorer & Copilot on this project',
        badgeClass: 'is-kb-reader',
        icon: 'fa-book-open'
    },
    doc_reader: {
        vi: 'Chỉ đọc Tài liệu',
        en: 'Doc Reader',
        descVi: 'Chỉ đọc Tài liệu và Copilot (Docs-only) trên dự án này',
        descEn: 'Read-only Docs & Docs-only Copilot on this project',
        badgeClass: 'is-doc-reader',
        icon: 'fa-file-lines'
    }
};

/**
 * Specialized/infrequent tools placed inside the collapsed `#gesMoreNavList` disclosure.
 * Exact order matches spec §3.2.
 */
const SECONDARY_NAV_ORDER = [
    { id: 'btnTabCompare', vi: 'So sánh Nhánh (Diff)', en: 'Branch Diff' },
    { id: 'btnTabClientPortal', vi: 'Cổng Khách hàng', en: 'Client Portal' },
    { id: 'btnTabPmReleaseHub', vi: 'PM Release Hub', en: 'PM Release Hub' },
    { id: 'btnTabBaWorkspace', vi: 'Không gian BA & Spec', en: 'BA Workspace & Spec' },
    { id: 'btnTabBaRtm', vi: 'Ma trận RTM', en: 'RTM Matrix' },
    { id: 'btnTabBaSpecStudio', vi: 'Spec Studio', en: 'Spec Studio' }
];

const ALL_NAV_LINK_IDS = Array.from(new Set([
    CLIENT_STANDALONE_ITEM.id,
    ...CORE_NAV_SECTIONS.flatMap(sec => sec.items.map(item => item.id)),
    ...SECONDARY_NAV_ORDER.map(item => item.id)
]));

let initialized = false;
let notificationsOpen = false;
let notificationsLoading = false;
let lastNotifications = [];
let bellDocumentClickBound = false;
let moreToggleBound = false;
let localeListenerBound = false;
let moreNavExpanded = false;
let previewBannerBound = false;

function readMoreNavExpanded() {
    try {
        if (typeof localStorage !== 'undefined') {
            return localStorage.getItem(MORE_NAV_STORAGE_KEY) === '1';
        }
    } catch (_) {
        // Ignore storage errors
    }
    return false;
}

function writeMoreNavExpanded(expanded) {
    try {
        if (typeof localStorage !== 'undefined') {
            localStorage.setItem(MORE_NAV_STORAGE_KEY, expanded ? '1' : '0');
        }
    } catch (_) {
        // Ignore storage errors
    }
}

function normalizePersonaAlias(raw) {
    const clean = String(raw || '').trim().toLowerCase();
    return clean === 'tester' ? 'qc' : clean;
}

function readAdminPreviewPersona() {
    try {
        if (typeof localStorage !== 'undefined') {
            const val = normalizePersonaAlias(localStorage.getItem(ADMIN_PREVIEW_STORAGE_KEY));
            if (val) return val;
        }
        return '';
    } catch (_) {
        return '';
    }
}

function writeAdminPreviewPersona(persona) {
    try {
        const clean = String(persona || '').trim().toLowerCase();
        if (typeof localStorage !== 'undefined') {
            if (!clean || clean === 'admin') {
                localStorage.removeItem(ADMIN_PREVIEW_STORAGE_KEY);
            } else {
                localStorage.setItem(ADMIN_PREVIEW_STORAGE_KEY, clean);
            }
        }
        if (typeof sessionStorage !== 'undefined') {
            sessionStorage.removeItem(ADMIN_PREVIEW_STORAGE_KEY);
        }
    } catch (_) {
        // Ignore storage errors
    }
}

function normalizeNavPath(rawPath) {
    const clean = String(rawPath || '').split('?')[0].split('#')[0].trim().replace(/\/+$/, '') || '/';
    if (clean === '/' || clean === '/app') return '';
    if (clean === '/dashboard') return '/app/overview';
    return clean;
}

function isLinkMatchingCurrentPath(el) {
    if (!el) return false;
    const currentPath = normalizeNavPath(window.location.pathname);
    const linkRoute = normalizeNavPath(el.getAttribute('data-route') || el.getAttribute('href') || '');
    return Boolean(linkRoute && linkRoute !== '/' && currentPath === linkRoute);
}

function getShortRoleLabel(personaKey) {
    const key = normalizePersonaAlias(personaKey || 'developer');
    const lang = getUiLang();
    const entry = SHORT_ROLE_LABELS[key];
    if (entry) return entry[lang] || entry.vi;
    return getPersonaLabel(key);
}

function getUiLang() {
    const loc = String(getLocale() || 'vi').toLowerCase();
    return loc === 'en' ? 'en' : 'vi';
}

function formatRelativeTime(epochOrIso) {
    if (!epochOrIso) return '';
    const num = Number(epochOrIso);
    const dt = Number.isFinite(num)
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(epochOrIso);
    if (Number.isNaN(dt.getTime())) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
    const isEn = getUiLang() === 'en';
    if (diffSec < 60) return isEn ? 'just now' : 'vừa xong';
    if (diffSec < 3600) return isEn ? `${Math.floor(diffSec / 60)}m ago` : `${Math.floor(diffSec / 60)} phút trước`;
    if (diffSec < 86400) return isEn ? `${Math.floor(diffSec / 3600)}h ago` : `${Math.floor(diffSec / 3600)} giờ trước`;
    return dt.toLocaleDateString(isEn ? 'en-US' : 'vi-VN');
}

/**
 * Resolve the effective role key for sidebar, landing page, and quick actions.
 * Unprofiled backend `admin` accounts default to `primary_persona="developer"`,
 * so admins default to `'admin'` unless they explicitly preview another persona.
 */
export function resolveEffectiveRole(accountInput = null) {
    const account = accountInput ?? PBWorkbench.getAccount();
    if (PBWorkbench.isPortalOnly()) return 'client';
    if (!account) return 'developer';

    const baseRole = String(account.role || '').trim().toLowerCase();
    const activePersona = normalizePersonaAlias(account.active_persona || account.primary_persona);

    if (baseRole === 'admin') {
        const preview = readAdminPreviewPersona();
        if (preview && preview !== 'admin' && PERSONA_META[preview]) {
            return preview;
        }
        if (activePersona && activePersona !== 'developer' && activePersona !== 'admin' && PERSONA_META[activePersona]) {
            return activePersona;
        }
        return 'admin';
    }

    if (activePersona && PERSONA_META[activePersona]) {
        return activePersona;
    }
    return 'developer';
}

export function getPersonaLabel(personaKey) {
    const key = normalizePersonaAlias(personaKey || 'developer');
    const lang = getUiLang();
    const meta = PERSONA_META[key];
    if (meta && meta.labels) {
        return meta.labels[lang] || meta.labels.vi;
    }
    return key.replace(/_/g, ' ');
}

export function getPersonaDefaultRoute(personaOrAccount) {
    const key = (personaOrAccount && typeof personaOrAccount === 'object')
        ? resolveEffectiveRole(personaOrAccount)
        : normalizePersonaAlias(personaOrAccount || 'developer');
    return PERSONA_META[key]?.defaultRoute || '/app/copilot';
}

/**
 * Enforce strict portal-only guard for `client` (`portal:only`) accounts.
 */
export function enforcePortalRouteGuard(routePath) {
    if (!PBWorkbench.isPortalOnly()) return routePath;
    const normalized = String(routePath || '/app/portal').split('?')[0];
    if (normalized === '/app/portal' || normalized === '/login' || normalized === '/register') {
        return routePath;
    }
    return '/app/portal';
}

function normalizeBaseProjectId(rawProjectId) {
    const cleaned = String(rawProjectId || '').trim();
    if (!cleaned || cleaned === '*' || cleaned === '__none__') return '';
    const beforeBranch = cleaned.split(':')[0].trim();
    return beforeBranch.split('@')[0].trim();
}

export function resolveActiveProjectId(projectIdInput = '') {
    const explicit = normalizeBaseProjectId(projectIdInput);
    if (explicit) return explicit;
    try {
        const ctx = PBWorkbench.getContext();
        const fromCtx = normalizeBaseProjectId(ctx?.projectId);
        if (fromCtx) return fromCtx;
    } catch (_) {
        // Ignore bridge timing issues
    }
    if (typeof document !== 'undefined') {
        const sel = document.getElementById('currentProject');
        const fromSel = normalizeBaseProjectId(sel?.value);
        if (fromSel) return fromSel;
    }
    try {
        if (typeof localStorage !== 'undefined') {
            return normalizeBaseProjectId(localStorage.getItem('activeProject'));
        }
    } catch (_) {
        // Ignore storage errors
    }
    return '';
}

function parseAllowedProjectsList(rawAllowed) {
    if (Array.isArray(rawAllowed)) {
        return rawAllowed.map(v => String(v || '').trim()).filter(Boolean);
    }
    const str = String(rawAllowed || '').trim();
    if (!str) return ['*'];
    return str.split(',').map(v => v.trim()).filter(Boolean);
}

/**
 * Resolve effective project membership role for `(account, projectId)`:
 * `'admin' | 'lead' | 'member' | 'kb_reader' | 'doc_reader' | ''`.
 * Falls back to `'member'` for legacy `allowed_projects` entries without explicit rows.
 */
export function getEffectiveProjectMembershipRole(accountInput = null, projectIdInput = '') {
    const account = accountInput ?? PBWorkbench.getAccount();
    if (!account || typeof account !== 'object') return '';

    const baseRole = String(account.role || '').trim().toLowerCase();
    const caps = Array.isArray(account.capabilities) ? account.capabilities : [];
    if (baseRole === 'admin' || caps.includes('*')) {
        return 'admin';
    }

    const baseProj = resolveActiveProjectId(projectIdInput);
    const memberships = account.project_memberships;
    if (memberships && typeof memberships === 'object' && baseProj) {
        if (Object.prototype.hasOwnProperty.call(memberships, baseProj)) {
            const direct = String(memberships[baseProj] || '').trim().toLowerCase();
            if (VALID_MEMBERSHIP_ROLES.has(direct)) return direct;
        }
        const targetLower = baseProj.toLowerCase();
        for (const [k, v] of Object.entries(memberships)) {
            if (String(k || '').trim().toLowerCase() === targetLower) {
                const matched = String(v || '').trim().toLowerCase();
                if (VALID_MEMBERSHIP_ROLES.has(matched)) return matched;
            }
        }
    }

    const allowedList = parseAllowedProjectsList(account.allowed_projects);
    if (allowedList.includes('__none__')) return '';
    if (allowedList.includes('*')) return 'member';
    if (baseProj && allowedList.some(p => normalizeBaseProjectId(p).toLowerCase() === baseProj.toLowerCase())) {
        return 'member';
    }
    return '';
}

export function getMembershipBadgeMeta(membershipRole) {
    const key = String(membershipRole || '').trim().toLowerCase();
    const meta = PROJECT_MEMBERSHIP_META[key];
    if (!meta) return null;
    const isEn = getUiLang() === 'en';
    return {
        role: key,
        label: isEn ? meta.en : meta.vi,
        description: isEn ? meta.descEn : meta.descVi,
        badgeClass: meta.badgeClass,
        icon: meta.icon
    };
}

function updateProjectMembershipBadge(account, membershipRole, activeProjectId) {
    if (typeof document !== 'undefined' && document.documentElement) {
        if (account && membershipRole) {
            document.documentElement.setAttribute('data-pb-membership', membershipRole);
        } else {
            document.documentElement.removeAttribute('data-pb-membership');
        }
    }

    const badgeEl = document.getElementById('gesProjectMembershipBadge');
    if (!badgeEl) return;

    if (!account || !activeProjectId || !membershipRole || membershipRole === 'admin') {
        badgeEl.hidden = true;
        badgeEl.textContent = '';
        badgeEl.className = 'ges-membership-badge';
        return;
    }

    const hasExplicitMemberships = Boolean(
        account.project_memberships &&
        typeof account.project_memberships === 'object' &&
        Object.keys(account.project_memberships).length > 0
    );
    const shouldShow = (
        membershipRole === 'kb_reader' ||
        membershipRole === 'doc_reader' ||
        membershipRole === 'lead' ||
        hasExplicitMemberships
    );
    if (!shouldShow) {
        badgeEl.hidden = true;
        badgeEl.textContent = '';
        badgeEl.className = 'ges-membership-badge';
        return;
    }

    const meta = getMembershipBadgeMeta(membershipRole);
    if (!meta) {
        badgeEl.hidden = true;
        return;
    }
    badgeEl.hidden = false;
    badgeEl.className = `ges-membership-badge ${meta.badgeClass}`;
    badgeEl.setAttribute('title', meta.description);
    badgeEl.innerHTML = `<i class="fa-solid ${PBWorkbench.escapeHTML(meta.icon)}" aria-hidden="true"></i><span>${PBWorkbench.escapeHTML(meta.label)}</span>`;
}

function canShowNavLink(linkId, account, effectiveRole, membershipRole = '') {
    const isPortalOnly = PBWorkbench.isPortalOnly() || effectiveRole === 'client';
    if (isPortalOnly) {
        return linkId === 'btnTabClientPortal';
    }

    const isAdmin = String(account?.role || '').trim().toLowerCase() === 'admin';
    const isEffectiveAdmin = isAdmin && effectiveRole === 'admin';
    const isAuditor = effectiveRole === 'auditor';
    const isTrainee = effectiveRole === 'trainee';
    const caps = Array.isArray(account?.capabilities) ? account.capabilities : [];

    // Strict per-project read-only membership clamping (INV-MEM-02)
    if (!isAdmin) {
        if (membershipRole === 'doc_reader') {
            return DOC_READER_ALLOWED_IDS.has(linkId);
        }
        if (membershipRole === 'kb_reader') {
            return KB_READER_ALLOWED_IDS.has(linkId);
        }
    }

    // Strict allow-lists for specialized restricted roles (INV-CLEAN-03)
    if (isAuditor) {
        if (!AUDITOR_ALLOWED_IDS.has(linkId)) return false;
        if (linkId === 'btnTabAuditConsole') {
            return (
                isAdmin ||
                PBWorkbench.hasCapability('audit:read') ||
                PBWorkbench.hasCapability('audit:read_global') ||
                PBWorkbench.hasCapability('audit:read_project')
            );
        }
        return true;
    }

    if (isTrainee) {
        return TRAINEE_ALLOWED_IDS.has(linkId);
    }

    // Admin-only routes are NEVER visible to non-admin accounts or non-admin role previews
    if (linkId === 'btnTabAdminGateway') {
        return isEffectiveAdmin;
    }

    if (linkId === 'btnTabPmTeam') {
        return (
            isEffectiveAdmin ||
            PBWorkbench.hasCapability('iam:manage_team') ||
            membershipRole === 'lead' ||
            (isAdmin && effectiveRole === 'pm')
        );
    }

    if (linkId === 'btnTabAuditConsole') {
        return (
            isEffectiveAdmin ||
            PBWorkbench.hasCapability('audit:read') ||
            PBWorkbench.hasCapability('audit:read_global') ||
            PBWorkbench.hasCapability('audit:read_project')
        );
    }

    if (linkId === 'btnTabWorkflows') {
        const deniedWorkflowRoles = ['developer', 'dev_fe', 'dev_be', 'trainee', 'auditor', 'client'];
        if (deniedWorkflowRoles.includes(effectiveRole)) return false;
        if (isEffectiveAdmin) return true;
        if (PBWorkbench.hasCapability('workflow:design') || PBWorkbench.hasCapability('workflow:run')) return true;
        return ['pm', 'tech_lead', 'ba', 'qc'].includes(effectiveRole) && (caps.length === 0 || isAdmin);
    }

    if (linkId === 'btnTabOnboarding') {
        if (isEffectiveAdmin) return true;
        if (PBWorkbench.hasCapability('onboarding:read')) return true;
        return ['developer', 'dev_fe', 'dev_be', 'ba', 'pm', 'qc', 'tech_lead', 'trainee'].includes(effectiveRole) && (caps.length === 0 || isAdmin);
    }

    if (linkId === 'btnTabClientPortal') {
        return isEffectiveAdmin || effectiveRole === 'pm';
    }

    return true;
}

function setLinkLabel(linkEl, labelText) {
    if (!linkEl || !labelText) return;
    const labelSpan = linkEl.querySelector('.nav-label');
    if (labelSpan) {
        labelSpan.textContent = labelText;
    }
}

function setMoreNavExpanded(expanded) {
    moreNavExpanded = Boolean(expanded);
    const toggleBtn = document.getElementById('gesMoreNavToggle');
    const listEl = document.getElementById('gesMoreNavList');
    if (toggleBtn) {
        toggleBtn.setAttribute('aria-expanded', moreNavExpanded ? 'true' : 'false');
    }
    if (listEl) {
        listEl.hidden = !moreNavExpanded;
    }
}

function bindMoreNavToggleOnce() {
    if (moreToggleBound) return;
    const toggleBtn = document.getElementById('gesMoreNavToggle');
    if (!toggleBtn) return;
    moreToggleBound = true;
    toggleBtn.addEventListener('click', () => {
        const nextExpanded = !moreNavExpanded;
        writeMoreNavExpanded(nextExpanded);
        setMoreNavExpanded(nextExpanded);
    });
}

function renderAdminPreviewBanner(account, effectiveRole) {
    const banner = document.getElementById('gesAdminPreviewBanner');
    if (!banner) return;

    const baseRole = String(account?.role || '').trim().toLowerCase();
    const show = Boolean(account && baseRole === 'admin' && effectiveRole && effectiveRole !== 'admin');
    banner.hidden = !show;
    if (!show) return;

    const isEn = getUiLang() === 'en';
    const textEl = document.getElementById('gesAdminPreviewBannerText');
    const exitBtn = document.getElementById('btnExitAdminPreview');
    if (textEl) {
        const label = getPersonaLabel(effectiveRole);
        textEl.textContent = isEn
            ? `Previewing role: ${label}`
            : `Đang xem thử vai trò: ${label}`;
    }
    if (exitBtn) {
        exitBtn.textContent = isEn ? 'Return to Admin' : 'Quay lại Quản trị';
        if (!previewBannerBound) {
            previewBannerBound = true;
            exitBtn.addEventListener('click', () => {
                const currentAcct = PBWorkbench.getAccount();
                writeAdminPreviewPersona('');
                syncPersonaNav(currentAcct);
                window.dispatchEvent(new CustomEvent('pb:persona-preview-changed', { detail: { persona: 'admin' } }));
                PBWorkbench.showToast(
                    getUiLang() === 'en' ? 'Returned to Admin view.' : 'Đã quay lại vai trò Quản trị.',
                    'success',
                    2200
                );
                PBWorkbench.navigateTo(getPersonaDefaultRoute('admin'), { replace: false });
            });
        }
    }
}

function updateQuickConnectAction(effectiveRole) {
    const btn = document.getElementById('gesQuickConnectBtn');
    if (!btn) return;
    const isEn = getUiLang() === 'en';

    if (effectiveRole === 'client' || effectiveRole === 'auditor') {
        btn.hidden = true;
        return;
    }

    btn.hidden = false;
    btn.classList.add('ges-quick-connect-pill');
    const labelEl = btn.querySelector('.ges-quick-connect-label');
    const iconEl = btn.querySelector('i');

    if (effectiveRole === 'admin') {
        btn.setAttribute('href', '/app/admin/gateway');
        btn.setAttribute('data-route', '/app/admin/gateway');
        btn.setAttribute('title', isEn ? 'Open AI Gateway & Mac Mini' : 'Mở AI Gateway & Mac Mini');
        if (labelEl) labelEl.textContent = 'AI Gateway';
        if (iconEl) iconEl.className = 'fa-solid fa-server';
    } else {
        btn.setAttribute('href', '/app/onboarding');
        btn.setAttribute('data-route', '/app/onboarding');
        btn.setAttribute('title', isEn ? 'Connect CodeVista IDE' : 'Kết nối CodeVista IDE');
        if (labelEl) labelEl.textContent = 'CodeVista';
        if (iconEl) iconEl.className = 'fa-solid fa-plug';
    }
}

function updateLocalizedShellChrome() {
    const isEn = getUiLang() === 'en';
    const toggleText = document.getElementById('gesMoreNavToggleLabel');
    if (toggleText) {
        toggleText.textContent = isEn ? 'More (Unused)' : 'Mở rộng / Chưa dùng tới';
    }
    const searchLabel = document.getElementById('globalSearchLabel');
    if (searchLabel) {
        searchLabel.textContent = isEn ? 'Quick search...' : 'Tìm nhanh...';
    }
    const btnCmd = document.getElementById('btnOpenCommandPalette');
    if (btnCmd) {
        btnCmd.setAttribute('title', `${isEn ? 'Quick search' : 'Tìm nhanh'} (⌘K)`);
    }
    const btnToggleSidebar = document.getElementById('btnToggleSidebar');
    if (btnToggleSidebar) {
        const label = t('shell.toggleSidebar', 'Thu gọn / mở rộng thanh điều hướng');
        btnToggleSidebar.setAttribute('aria-label', label);
        btnToggleSidebar.setAttribute('title', label);
    }
    const projLabel = document.getElementById('gesProjectLabel');
    if (projLabel) {
        projLabel.textContent = t('shell.selectedProject', 'Dự án đang chọn');
    }
    const addProjWord = document.querySelector('#btnAddProject .btn-add-proj-word');
    if (addProjWord) {
        addProjWord.textContent = t('shell.newProject', 'Mới');
    }
    const ctxBar = document.getElementById('gesContextBar');
    if (ctxBar) {
        ctxBar.setAttribute('aria-label', t('shell.contextLabel', 'Ngữ cảnh Nguồn, Nhánh & Phạm vi tài liệu'));
    }
    const srcLabel = document.querySelector('label[for="currentSource"] .context-label-text');
    if (srcLabel) srcLabel.textContent = t('shell.source', 'Nguồn');
    const brLabel = document.querySelector('label[for="currentBranch"] .context-label-text');
    if (brLabel) brLabel.textContent = t('shell.branch', 'Nhánh');

    const previewLabel = document.getElementById('gesAvatarPreviewLabel');
    if (previewLabel) previewLabel.textContent = t('shell.previewRole', 'Xem thử theo Vai trò');
    const profileMenuLabel = document.getElementById('gesAvatarProfileLabel');
    if (profileMenuLabel) profileMenuLabel.textContent = t('shell.profileKeys', 'Tài khoản & API Keys');
    const guideMenuLabel = document.getElementById('gesAvatarGuideLabel');
    if (guideMenuLabel) guideMenuLabel.textContent = t('shell.quickGuide', 'Hướng dẫn nhanh');
    const logoutMenuLabel = document.getElementById('gesAvatarLogoutLabel');
    if (logoutMenuLabel) logoutMenuLabel.textContent = t('shell.signOut', 'Đăng xuất');

    const legacySummary = document.getElementById('gesLegacyOverviewSummaryText');
    if (legacySummary) {
        legacySummary.textContent = t('shell.legacyOverviewSummary', 'Thông tin kỹ thuật hệ thống (CLI, Phần cứng & Memory Sectors)');
    }

    const locale = String(getLocale() || 'vi').toLowerCase();
    document.querySelectorAll('#globalLocaleSwitch .ges-locale-btn').forEach(btn => {
        const target = btn.getAttribute('data-set-locale');
        const active = target === locale || (locale !== 'en' && target === 'vi');
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.classList.toggle('is-active', active);
    });
}

/**
 * Rebuild role-first sidebar ordering (`#gesCoreNavList` vs `#gesMoreNavList` vs `#gesHiddenNavPool`)
 * while preserving exact original DOM link nodes and IDs.
 */
export function applyPersonaNavVisibility(accountInput = null) {
    const account = accountInput ?? PBWorkbench.getAccount();
    const isPortalOnly = PBWorkbench.isPortalOnly();
    const effectiveRole = resolveEffectiveRole(account);
    const activeProjectId = resolveActiveProjectId();
    const membershipRole = getEffectiveProjectMembershipRole(account, activeProjectId);
    const isReadOnlyMember = !isPortalOnly && (membershipRole === 'kb_reader' || membershipRole === 'doc_reader');
    const isDocReaderMember = !isPortalOnly && membershipRole === 'doc_reader';
    const lang = getUiLang();

    bindMoreNavToggleOnce();
    updateLocalizedShellChrome();
    updateQuickConnectAction(effectiveRole);
    renderAdminPreviewBanner(account, effectiveRole);
    updateProjectMembershipBadge(account, membershipRole, activeProjectId);

    const roleBadgeEl = document.getElementById('userProfileRole');
    const avatarMenuRoleEl = document.getElementById('gesAvatarRoleBadge');
    const sidebarRoleBadge = document.getElementById('gesSidebarRoleBadge');
    const sidebarRoleBadgeText = document.getElementById('gesSidebarRoleBadgeText');
    const sidebarRoleBadgeIcon = document.getElementById('gesSidebarRoleBadgeIcon');
    const roleLabelText = account ? getPersonaLabel(effectiveRole) : '';
    if (roleBadgeEl && account) roleBadgeEl.textContent = roleLabelText;
    if (avatarMenuRoleEl && account) avatarMenuRoleEl.textContent = roleLabelText;
    if (sidebarRoleBadge) {
        sidebarRoleBadge.hidden = !account;
        if (account) {
            if (sidebarRoleBadgeText) {
                sidebarRoleBadgeText.textContent = `${lang === 'en' ? 'Role' : 'Vai trò'}: ${getShortRoleLabel(effectiveRole)}`;
            }
            if (sidebarRoleBadgeIcon) {
                sidebarRoleBadgeIcon.className = `fa-solid ${PERSONA_META[effectiveRole]?.icon || 'fa-user-tag'}`;
            }
            sidebarRoleBadge.setAttribute('title', roleLabelText);
        }
    }

    const coreList = document.getElementById('gesCoreNavList');
    const moreWrap = document.getElementById('gesMoreNavWrap');
    const moreList = document.getElementById('gesMoreNavList');
    const hiddenPool = document.getElementById('gesHiddenNavPool');

    if (coreList && moreList && hiddenPool) {
        const linkById = new Map();
        ALL_NAV_LINK_IDS.forEach(id => {
            const el = document.getElementById(id);
            if (el) {
                linkById.set(id, el);
                // Evacuate link nodes before clearing dynamic section containers
                hiddenPool.appendChild(el);
            }
        });

        coreList.textContent = '';

        const placedIds = new Set();
        const isClient = isPortalOnly || effectiveRole === 'client';
        const hideSecondaryDrawer = isClient || effectiveRole === 'trainee' || effectiveRole === 'auditor' || isReadOnlyMember;

        // 1. Client (portal:only) sees standalone Client Portal link in core; zero secondary drawer
        if (isClient) {
            const portalEl = linkById.get(CLIENT_STANDALONE_ITEM.id);
            if (portalEl) {
                portalEl.hidden = false;
                portalEl.style.display = '';
                setLinkLabel(portalEl, CLIENT_STANDALONE_ITEM[lang] || CLIENT_STANDALONE_ITEM.vi);
                coreList.appendChild(portalEl);
                placedIds.add(CLIENT_STANDALONE_ITEM.id);
            }
        } else {
            // 1b. Place permitted core items grouped into 3 labeled sections (auto-hiding empty sections)
            CORE_NAV_SECTIONS.forEach(section => {
                const sectionEls = [];
                section.items.forEach(item => {
                    const el = linkById.get(item.id);
                    if (!el) return;
                    if (!canShowNavLink(item.id, account, effectiveRole, membershipRole)) {
                        return;
                    }
                    el.hidden = false;
                    el.style.display = '';
                    setLinkLabel(el, item[lang] || item.vi);
                    sectionEls.push(el);
                    placedIds.add(item.id);
                });

                if (sectionEls.length === 0) return;

                const headingId = `gesNavSectionHeading_${section.key}`;
                const sectionWrap = document.createElement('div');
                sectionWrap.className = 'ges-nav-section';
                sectionWrap.setAttribute('role', 'group');
                sectionWrap.setAttribute('aria-labelledby', headingId);
                sectionWrap.dataset.navSection = section.key;

                const headingEl = document.createElement('div');
                headingEl.id = headingId;
                headingEl.className = 'ges-nav-section-header';
                headingEl.textContent = section[lang] || section.vi;
                sectionWrap.appendChild(headingEl);

                sectionEls.forEach(el => sectionWrap.appendChild(el));
                coreList.appendChild(sectionWrap);
            });
        }

        // 2. Place secondary items inside collapsed `#gesMoreNavList` (hidden for client/trainee/auditor)
        let moreCount = 0;
        let activeInMore = false;

        if (!hideSecondaryDrawer) {
            SECONDARY_NAV_ORDER.forEach(item => {
                if (placedIds.has(item.id)) return;
                const el = linkById.get(item.id);
                if (!el) return;
                if (!canShowNavLink(item.id, account, effectiveRole, membershipRole)) {
                    return;
                }
                el.hidden = false;
                el.style.display = '';
                setLinkLabel(el, item[lang] || item.vi);
                moreList.appendChild(el);
                placedIds.add(item.id);
                moreCount += 1;
                if (isLinkMatchingCurrentPath(el)) {
                    activeInMore = true;
                }
            });
        }

        // 3. Move all remaining disallowed links to hiddenPool
        linkById.forEach((el, id) => {
            if (!placedIds.has(id)) {
                el.hidden = true;
                el.style.display = 'none';
                hiddenPool.appendChild(el);
            }
        });

        if (moreWrap) {
            const showMore = !hideSecondaryDrawer && moreCount > 0;
            moreWrap.hidden = !showMore;
            if (!showMore) {
                setMoreNavExpanded(false);
            } else if (activeInMore) {
                setMoreNavExpanded(true);
            } else {
                setMoreNavExpanded(readMoreNavExpanded());
            }
        }
    }

    // Hide technical context controls when portal:only
    const portalHiddenIds = [
        'sourceSelectorContainer',
        'branchSelectorContainer',
        'btnAddProject',
        'btnOpenCommandPalette',
        'gesQuickConnectBtn',
        'btnQuickProfile'
    ];
    portalHiddenIds.forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        if (isPortalOnly) {
            el.hidden = true;
            el.dataset.hiddenByPortal = 'true';
        } else if (el.dataset.hiddenByPortal === 'true') {
            el.hidden = false;
            delete el.dataset.hiddenByPortal;
        }
    });

    if (isPortalOnly) {
        const ctxBar = document.getElementById('gesContextBar');
        if (ctxBar) ctxBar.hidden = true;
    }

    // Hide write/project-creation and non-doc context controls for read-only memberships
    const btnAddProjEl = document.getElementById('btnAddProject');
    if (btnAddProjEl && !isPortalOnly) {
        if (isReadOnlyMember) {
            btnAddProjEl.hidden = true;
            btnAddProjEl.dataset.hiddenByMembership = 'true';
        } else if (btnAddProjEl.dataset.hiddenByMembership === 'true') {
            btnAddProjEl.hidden = false;
            delete btnAddProjEl.dataset.hiddenByMembership;
        }
    }
    ['sourceSelectorContainer', 'branchSelectorContainer'].forEach(id => {
        const el = document.getElementById(id);
        if (!el || isPortalOnly) return;
        if (isDocReaderMember) {
            el.hidden = true;
            el.dataset.hiddenByMembership = 'true';
        } else if (el.dataset.hiddenByMembership === 'true') {
            el.hidden = false;
            delete el.dataset.hiddenByMembership;
        }
    });

    // If portal:only user is currently on a non-portal route, immediately redirect to /app/portal
    if (isPortalOnly && account) {
        const curPath = window.location.pathname;
        if (curPath.startsWith('/app/') && curPath !== '/app/portal') {
            PBWorkbench.navigateTo('/app/portal', { replace: true, skipTransition: true });
        }
    }
}

/**
 * Render the Persona Preview Switcher inside `#personaSwitcherSlot` (hosted in Avatar menu).
 */
function renderPersonaSwitcher(account) {
    const slot = document.getElementById('personaSwitcherSlot');
    const previewRow = document.getElementById('gesAvatarPreviewRow');
    if (!slot) return;

    if (!account) {
        slot.hidden = true;
        slot.innerHTML = '';
        if (previewRow) previewRow.hidden = true;
        return;
    }

    const baseRole = String(account.role || '').trim().toLowerCase();
    const rawAllowed = Array.isArray(account.allowed_personas) && account.allowed_personas.length > 0
        ? account.allowed_personas.map(p => String(p || '').trim().toLowerCase()).filter(Boolean)
        : [resolveEffectiveRole(account)];
    const allowed = baseRole === 'admin'
        ? [...ALL_ODC_PREVIEW_ROLES]
        : Array.from(new Set(rawAllowed));
    const current = resolveEffectiveRole(account);
    const esc = PBWorkbench.escapeHTML;
    const isEn = getUiLang() === 'en';

    slot.hidden = false;
    if (previewRow) previewRow.hidden = false;

    if (allowed.length <= 1) {
        const icon = PERSONA_META[current]?.icon || 'fa-user-tag';
        slot.innerHTML = `
            <span class="persona-badge-pill ges-role-pill">
                <i class="fa-solid ${esc(icon)}" aria-hidden="true"></i>
                <span>${esc(getPersonaLabel(current))}</span>
            </span>
        `;
        return;
    }

    const optionsHtml = allowed.map(key => {
        const selected = key === current ? ' selected' : '';
        return `<option value="${esc(key)}"${selected}>${esc(getPersonaLabel(key))}</option>`;
    }).join('');

    slot.innerHTML = `
        <div class="persona-switcher-control ges-persona-select-wrap">
            <i class="fa-solid ${esc(PERSONA_META[current]?.icon || 'fa-user-tag')}" aria-hidden="true"></i>
            <label for="headerPersonaSelect" class="visually-hidden">${esc(t('shell.previewRole', 'Xem thử theo Vai trò'))}</label>
            <select id="headerPersonaSelect" aria-label="${esc(t('shell.previewRole', 'Xem thử theo Vai trò'))}">
                ${optionsHtml}
            </select>
        </div>
    `;

    const selectEl = slot.querySelector('#headerPersonaSelect');
    if (selectEl) {
        selectEl.addEventListener('change', async (e) => {
            const nextPersona = String(e.target.value || '').trim().toLowerCase();
            if (!nextPersona || nextPersona === current) return;

            selectEl.disabled = true;
            try {
                // Admin UI preview persists to localStorage without mutating/stripping backend Admin session role
                if (baseRole === 'admin') {
                    writeAdminPreviewPersona(nextPersona === 'admin' ? '' : nextPersona);
                    syncPersonaNav(account);
                    window.dispatchEvent(new CustomEvent('pb:persona-preview-changed', { detail: { persona: nextPersona } }));
                    PBWorkbench.showToast(
                        isEn
                            ? (nextPersona === 'admin' ? 'Returned to Admin view.' : `Previewing role: ${getPersonaLabel(nextPersona)}`)
                            : (nextPersona === 'admin' ? 'Đã quay lại vai trò Quản trị.' : `Đang xem thử vai trò: ${getPersonaLabel(nextPersona)}`),
                        'success',
                        2600
                    );
                    const dest = getPersonaDefaultRoute(nextPersona);
                    if (dest) {
                        PBWorkbench.navigateTo(dest, { replace: false });
                    }
                    return;
                }

                const res = await PBWorkbench.apiFetch('/auth/me/active-persona', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ persona: nextPersona })
                });

                if (!res.ok) {
                    const errMsg = await PBWorkbench.extractApiError(res, isEn ? 'Failed to switch role preview.' : 'Không thể chuyển vai trò.');
                    throw new Error(errMsg);
                }

                await PBWorkbench.refreshAccount();
                PBWorkbench.showToast(
                    isEn ? `Switched view to ${getPersonaLabel(nextPersona)}` : `Đang xem theo vai trò ${getPersonaLabel(nextPersona)}`,
                    'success',
                    2600
                );

                const dest = getPersonaDefaultRoute(nextPersona);
                if (dest) {
                    PBWorkbench.navigateTo(dest, { replace: false });
                }
            } catch (err) {
                selectEl.value = current;
                PBWorkbench.showToast(err.message || (isEn ? 'Could not switch role.' : 'Không thể chuyển vai trò.'), 'warning');
            } finally {
                selectEl.disabled = false;
            }
        });
    }
}

/**
 * Render the subtle Notification Bell & dropdown feed in `#notificationBellSlot`.
 */
function renderNotificationBellShell(account) {
    const slot = document.getElementById('notificationBellSlot');
    if (!slot) return;

    if (!account) {
        slot.hidden = true;
        slot.innerHTML = '';
        notificationsOpen = false;
        return;
    }

    slot.hidden = false;
    const isEn = getUiLang() === 'en';
    const existingBtn = slot.querySelector('#btnNotificationBell');
    if (existingBtn) {
        const bellLabel = t('shell.notifications', 'Thông báo');
        existingBtn.setAttribute('aria-label', bellLabel);
        existingBtn.setAttribute('title', bellLabel);
        return;
    }

    slot.innerHTML = `
        <button type="button" id="btnNotificationBell" class="btn-icon-only ges-bell-btn" aria-label="${PBWorkbench.escapeHTML(t('shell.notifications', 'Thông báo'))}" aria-expanded="false" aria-controls="notificationFeedDropdown" title="${PBWorkbench.escapeHTML(t('shell.notifications', 'Thông báo'))}">
            <i class="fa-regular fa-bell" aria-hidden="true"></i>
            <span id="notificationUnreadBadge" class="notification-unread-badge mono-num" hidden>0</span>
        </button>
        <div id="notificationFeedDropdown" class="ges-bell-dropdown" role="region" aria-label="${PBWorkbench.escapeHTML(t('shell.notifications', 'Thông báo'))}" hidden>
            <div class="ges-bell-dropdown-head">
                <strong><i class="fa-regular fa-bell" aria-hidden="true"></i> ${PBWorkbench.escapeHTML(t('shell.notifications', 'Thông báo'))}</strong>
                <button type="button" id="btnRefreshNotifications" class="btn btn-secondary btn-sm">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${isEn ? 'Refresh' : 'Làm mới'}
                </button>
            </div>
            <div id="notificationFeedList" class="ges-bell-dropdown-list">
                <div class="placeholder-item">${isEn ? 'No unread notifications.' : 'Không có thông báo chưa đọc.'}</div>
            </div>
        </div>
    `;

    const btnBell = slot.querySelector('#btnNotificationBell');
    const dropdown = slot.querySelector('#notificationFeedDropdown');
    const btnRefresh = slot.querySelector('#btnRefreshNotifications');

    const closeDropdown = () => {
        notificationsOpen = false;
        if (dropdown) dropdown.hidden = true;
        if (btnBell) btnBell.setAttribute('aria-expanded', 'false');
    };

    if (btnBell) {
        btnBell.addEventListener('click', (e) => {
            e.stopPropagation();
            notificationsOpen = !notificationsOpen;
            if (dropdown) dropdown.hidden = !notificationsOpen;
            btnBell.setAttribute('aria-expanded', notificationsOpen ? 'true' : 'false');
            if (notificationsOpen) {
                fetchNotificationsFeed();
            }
        });
    }

    if (btnRefresh) {
        btnRefresh.addEventListener('click', (e) => {
            e.stopPropagation();
            fetchNotificationsFeed();
        });
    }

    if (!bellDocumentClickBound) {
        bellDocumentClickBound = true;
        document.addEventListener('click', (e) => {
            if (!notificationsOpen) return;
            const hostSlot = document.getElementById('notificationBellSlot');
            if (hostSlot && !hostSlot.contains(e.target)) {
                closeDropdown();
            }
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && notificationsOpen) {
                closeDropdown();
                const bellTrigger = document.getElementById('btnNotificationBell');
                if (bellTrigger) bellTrigger.focus();
            }
        });
    }
}

function updateNotificationUI(items = [], unreadCount = null) {
    const badge = document.getElementById('notificationUnreadBadge');
    const listEl = document.getElementById('notificationFeedList');
    const slot = document.getElementById('notificationBellSlot');
    const esc = PBWorkbench.escapeHTML;
    const isEn = getUiLang() === 'en';

    const count = unreadCount !== null && unreadCount !== undefined
        ? Number(unreadCount)
        : items.filter(it => it && it.unread !== false && it.read !== true).length;

    if (badge) {
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : String(count);
            badge.hidden = false;
            badge.style.display = 'inline-flex';
        } else {
            badge.hidden = true;
            badge.style.display = 'none';
        }
    }
    if (slot) {
        slot.dataset.unread = String(Math.max(0, count || 0));
    }

    if (!listEl) return;
    if (!items || items.length === 0) {
        listEl.innerHTML = `<div class="placeholder-item">${isEn ? 'All caught up — no pending notifications.' : 'Không có thông báo mới.'}</div>`;
        return;
    }

    listEl.innerHTML = items.map(item => {
        const title = item.title || item.summary || item.message || (isEn ? 'Notification' : 'Thông báo');
        const body = item.body || item.detail || '';
        const category = item.category || item.type || 'info';
        const ts = formatRelativeTime(item.created_at || item.updated_at || item.timestamp);
        const route = typeof item.route === 'string' && item.route.startsWith('/app/') ? item.route : '';
        const severityClass = category === 'alert' || category === 'waiver_expiring' ? 'warning' : 'info';

        const inner = `
            <div class="ges-bell-item-head">
                <span class="status-tag ${esc(severityClass)}">${esc(category)}</span>
                <span class="ges-bell-item-time">${esc(ts)}</span>
            </div>
            <div class="ges-bell-item-title">${esc(title)}</div>
            ${body ? `<div class="ges-bell-item-body">${esc(body)}</div>` : ''}
        `;

        if (route) {
            return `<a href="${esc(route)}" data-route="${esc(route)}" data-route-link class="ges-bell-item">${inner}</a>`;
        }
        return `<div class="ges-bell-item">${inner}</div>`;
    }).join('');
}

export async function fetchNotificationsFeed() {
    if (notificationsLoading) return;
    const account = PBWorkbench.getAccount();
    if (!account) return;

    const { projectId } = PBWorkbench.getContext();
    const listEl = document.getElementById('notificationFeedList');
    if (notificationsOpen && listEl && lastNotifications.length === 0) {
        listEl.innerHTML = `<div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${getUiLang() === 'en' ? 'Loading...' : 'Đang tải...'}</div>`;
    }

    notificationsLoading = true;
    try {
        let effectiveProjectId = String(projectId || '').trim();
        const acctRole = String(account.role || '').trim().toLowerCase();
        const rawAllowed = Array.isArray(account.allowed_projects)
            ? account.allowed_projects.join(',')
            : String(account.allowed_projects || '').trim();
        if (acctRole !== 'admin' && rawAllowed && rawAllowed !== '*' && rawAllowed !== '__none__') {
            const parsed = rawAllowed.split(',').map(s => s.trim()).filter(Boolean);
            const primary = String(account.primary_project_id || '').trim();
            const allowedList = primary && parsed.includes(primary)
                ? [primary, ...parsed.filter(p => p !== primary)]
                : parsed;
            if (allowedList.length > 0 && !allowedList.includes(effectiveProjectId)) {
                effectiveProjectId = allowedList[0];
            }
        }
        const params = new URLSearchParams({ project_id: effectiveProjectId || 'default', limit: '20' });
        const res = await PBWorkbench.apiFetch(`/notifications/feed?${params.toString()}`, { silentAuth: true });
        if (!res.ok) {
            updateNotificationUI([], 0);
            return;
        }
        const data = await res.json();
        const items = Array.isArray(data?.notifications)
            ? data.notifications
            : (Array.isArray(data?.items) ? data.items : (Array.isArray(data) ? data : []));
        lastNotifications = items;
        const unreadCount = typeof data?.unread_count === 'number' ? data.unread_count : null;
        updateNotificationUI(items, unreadCount);
    } catch (_) {
        updateNotificationUI([], 0);
    } finally {
        notificationsLoading = false;
    }
}

/**
 * Expand `#gesMoreNavList` if the active link resides inside it (called on route change).
 */
export function expandMoreNavIfContainsActive() {
    const moreWrap = document.getElementById('gesMoreNavWrap');
    const moreList = document.getElementById('gesMoreNavList');
    if (!moreList || (moreWrap && moreWrap.hidden)) {
        setMoreNavExpanded(false);
        return;
    }
    const hasActiveRouteInMore = Array.from(moreList.querySelectorAll('.menu-link')).some(el => isLinkMatchingCurrentPath(el));
    if (hasActiveRouteInMore) {
        setMoreNavExpanded(true);
    } else {
        setMoreNavExpanded(readMoreNavExpanded());
    }
}

/**
 * Sync Persona Preview Switcher, Role-First Sidebar, Quick Action Pill & Notification Bell.
 */
export function syncPersonaNav(accountInput = null) {
    const account = accountInput ?? PBWorkbench.getAccount();
    renderPersonaSwitcher(account);
    renderNotificationBellShell(account);
    applyPersonaNavVisibility(account);
    if (account) {
        fetchNotificationsFeed();
    }
}

/**
 * Initialize persona navigation subscribers once.
 */
export function initPersonaNav() {
    if (initialized) return;
    initialized = true;

    PBWorkbench.subscribeAccount((account) => {
        syncPersonaNav(account);
    });

    PBWorkbench.subscribeContext(() => {
        const account = PBWorkbench.getAccount();
        if (account) {
            applyPersonaNavVisibility(account);
            fetchNotificationsFeed();
        }
    });

    if (!localeListenerBound) {
        localeListenerBound = true;
        window.addEventListener('pb:locale-changed', () => {
            const account = PBWorkbench.getAccount();
            renderPersonaSwitcher(account);
            renderNotificationBellShell(account);
            applyPersonaNavVisibility(account);
            updateNotificationUI(lastNotifications);
        });
    }

    if (typeof window !== 'undefined') {
        window.PBPersonaNav = {
            initPersonaNav,
            syncPersonaNav,
            applyPersonaNavVisibility,
            enforcePortalRouteGuard,
            fetchNotificationsFeed,
            resolveEffectiveRole,
            getPersonaDefaultRoute,
            getPersonaLabel,
            resolveActiveProjectId,
            getEffectiveProjectMembershipRole,
            getMembershipBadgeMeta,
            expandMoreNavIfContainsActive
        };
        window.getEffectiveProjectMembershipRole = (projectId = '', account = null) => (
            getEffectiveProjectMembershipRole(account ?? PBWorkbench.getAccount(), projectId)
        );
    }

    void (async () => {
        try {
            const mod = await import('./doc_scope_picker.js?v=3.2.5');
            mod.initDocScopePicker();
        } catch {}
    })();
}

export default {
    initPersonaNav,
    syncPersonaNav,
    applyPersonaNavVisibility,
    enforcePortalRouteGuard,
    fetchNotificationsFeed,
    resolveEffectiveRole,
    getPersonaDefaultRoute,
    getPersonaLabel,
    resolveActiveProjectId,
    getEffectiveProjectMembershipRole,
    getMembershipBadgeMeta,
    expandMoreNavIfContainsActive
};
