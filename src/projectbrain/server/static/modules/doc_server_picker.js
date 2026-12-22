/**
 * ProjectBrain — Server Document Picker & Dual Folder Scaffold Modals (`doc_server_picker.js`)
 *
 * Air-gap ES module (zero external URLs, no dynamic code evaluation, strict XSS escaping via PBWorkbench.escapeHTML).
 * Exports:
 * - `openServerDocPickerModal({ projectId, sourceId, branch, taxonomy, onComplete })`
 * - `openFolderScaffoldModal({ projectId, sourceId, branch, taxonomy, onComplete })`
 * - `openScaffoldFoldersModal` (alias of `openFolderScaffoldModal`)
 * - `ensureDocServerPickerStyles()`
 * - `DEFAULT_TAXONOMY`, `buildRoleSelectOptionsHtml`, `resolveDocGroupFromTaxonomy`
 */

import { PBWorkbench } from './workbench_bridge.js';
import {
    ensureDocBuildPanelStyles,
    canImportServerDocs,
    openDocBuildModal,
    attachDocBuildJobStream
} from './doc_build_panel.js';

const STYLE_LINK_ID = 'docServerPickerStyles';
const STYLE_HREF = '/static/modules/doc_server_picker.css';
const PICKER_DIALOG_ID = 'docServerPickerModal';
const SCAFFOLD_DIALOG_ID = 'docFolderScaffoldModal';
const SUB_MODULE_SLUG_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
const UNBOUND_BANNER_VI = 'Dự án chưa được Admin gắn thư mục Workspace trên server (Fail-Closed). Vui lòng liên hệ Admin vào Quản lý Dự án (/app/workspace/projects) để gắn thư mục.';
const DOC_LIVE_STEPS = [
    { key: 'scanning', label_vi: 'Quét file', label_en: 'Scanning', num: '1' },
    { key: 'classifying', label_vi: 'Phân loại', label_en: 'Classifying', num: '2' },
    { key: 'parsing', label_vi: 'Phân tích', label_en: 'Parsing', num: '3' },
    { key: 'indexing', label_vi: 'Lập chỉ mục', label_en: 'Indexing', num: '4' },
    { key: 'done', label_vi: 'Hoàn tất', label_en: 'Done', num: '5' }
];
const DOC_PHASE_INDEX = {
    queued: 0, scan: 0, scanning: 0,
    classify: 1, classifying: 1,
    parse: 2, parsing: 2,
    index: 3, indexing: 3, persisting: 3,
    done: 4, completed: 4
};
const DOC_ACTIVE_STATUSES = new Set(['queued', 'running', 'cancelling']);

const esc = (val) => PBWorkbench.escapeHTML(val);

// ---------------------------------------------------------------------------
// Built-in 11-Group / 36-Type (+ `spec` Legacy Alias) Fallback Taxonomy
// Mirrors `src/projectbrain/graphify_engine/doc_taxonomy.py` verbatim.
// ---------------------------------------------------------------------------

export const DEFAULT_TAXONOMY = Object.freeze({
    groups: [
        {
            id: '01-requirements',
            folder_path: '/01-requirements',
            label_en: 'Requirements',
            label_vi: 'Yêu cầu nghiệp vụ',
            sort_order: 1,
            roles: ['brd', 'prd', 'srs', 'user_story', 'change_request']
        },
        {
            id: '02-design',
            folder_path: '/02-design',
            label_en: 'Design',
            label_vi: 'Thiết kế',
            sort_order: 2,
            roles: ['ui_ux_design', 'screen_spec', 'system_design', 'db_design']
        },
        {
            id: '03-architecture',
            folder_path: '/03-architecture',
            label_en: 'Architecture',
            label_vi: 'Kiến trúc',
            sort_order: 3,
            roles: ['architecture', 'adr', 'api_contract', 'tech_spec']
        },
        {
            id: '04-development',
            folder_path: '/04-development',
            label_en: 'Development',
            label_vi: 'Phát triển',
            sort_order: 4,
            roles: ['coding_guideline', 'setup_guide', 'module_doc']
        },
        {
            id: '05-testing-qa',
            folder_path: '/05-testing-qa',
            label_en: 'Testing & QA',
            label_vi: 'Kiểm thử & QA',
            sort_order: 5,
            roles: ['test_plan', 'test_case', 'checklist', 'uat_report']
        },
        {
            id: '06-user-guide',
            folder_path: '/06-user-guide',
            label_en: 'User Guide',
            label_vi: 'Hướng dẫn sử dụng',
            sort_order: 6,
            roles: ['user_guide', 'admin_guide', 'onboarding_guide', 'faq']
        },
        {
            id: '07-operations',
            folder_path: '/07-operations',
            label_en: 'Operations',
            label_vi: 'Vận hành',
            sort_order: 7,
            roles: ['runbook', 'deployment_guide', 'release_notes']
        },
        {
            id: '08-security-compliance',
            folder_path: '/08-security-compliance',
            label_en: 'Security & Compliance',
            label_vi: 'Bảo mật & Tuân thủ',
            sort_order: 8,
            roles: ['security_policy', 'audit_report']
        },
        {
            id: '09-project-management',
            folder_path: '/09-project-management',
            label_en: 'Project Management',
            label_vi: 'Quản lý dự án',
            sort_order: 9,
            roles: ['project_plan', 'meeting_notes', 'handover']
        },
        {
            id: '10-client-qa',
            folder_path: '/10-client-qa',
            label_en: 'Client Q&A',
            label_vi: 'Hỏi đáp khách hàng',
            sort_order: 10,
            roles: ['qa_log', 'clarification', 'client_decision']
        },
        {
            id: '11-general',
            folder_path: '/11-general',
            label_en: 'General',
            label_vi: 'Tài liệu chung',
            sort_order: 11,
            roles: ['general']
        }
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

let cachedTaxonomy = null;

// ---------------------------------------------------------------------------
// Inline Air-Gap SVG Icons (Zero External Assets)
// ---------------------------------------------------------------------------

const ICONS = {
    folder: '<svg class="dsp-dir-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M2 5.5A1.5 1.5 0 0 1 3.5 4h4.17a1.5 1.5 0 0 1 1.06.44l1.12 1.12c.28.28.66.44 1.06.44H16.5A1.5 1.5 0 0 1 18 7.5v7A1.5 1.5 0 0 1 16.5 16h-13A1.5 1.5 0 0 1 2 14.5v-9Z"/></svg>',
    folderUp: '<svg class="dsp-dir-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M10 15a.75.75 0 0 1-.75-.75V7.612L6.29 10.77a.75.75 0 0 1-1.08-1.04l4.25-4.5a.75.75 0 0 1 1.08 0l4.25 4.5a.75.75 0 1 1-1.08 1.04l-2.96-3.158v6.638A.75.75 0 0 1 10 15Z" clip-rule="evenodd"/></svg>',
    server: '<svg class="dsp-title-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M3.5 3A1.5 1.5 0 0 0 2 4.5v3A1.5 1.5 0 0 0 3.5 9h13A1.5 1.5 0 0 0 18 7.5v-3A1.5 1.5 0 0 0 16.5 3h-13ZM5 6.75a.75.75 0 1 1 0-1.5.75.75 0 0 1 0 1.5ZM3.5 11A1.5 1.5 0 0 0 2 12.5v3A1.5 1.5 0 0 0 3.5 17h13a1.5 1.5 0 0 0 1.5-1.5v-3A1.5 1.5 0 0 0 16.5 11h-13ZM5 14.75a.75.75 0 1 1 0-1.5.75.75 0 0 1 0 1.5Z"/></svg>',
    tree: '<svg class="dsp-title-icon" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M3 4.5A1.5 1.5 0 0 1 4.5 3h3A1.5 1.5 0 0 1 9 4.5V6h2.25A1.75 1.75 0 0 1 13 7.75V9h2.5A1.5 1.5 0 0 1 17 10.5v2A1.5 1.5 0 0 1 15.5 14h-3A1.5 1.5 0 0 1 11 12.5v-2a1.5 1.5 0 0 1 .5-1.12V7.75a.25.25 0 0 0-.25-.25H9v6.25c0 .14.11.25.25.25H11v1.5H9.25A1.75 1.75 0 0 1 7.5 13.75V7.5h-3A1.5 1.5 0 0 1 3 6V4.5Z"/></svg>',
    close: '<svg width="16" height="16" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/></svg>',
    warn: '<svg width="16" height="16" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" d="M8.485 2.495c.673-1.167 2.357-1.167 3.03 0l6.28 10.875c.673 1.167-.17 2.625-1.516 2.625H3.72c-1.347 0-2.189-1.458-1.515-2.625L8.485 2.495ZM10 6a.75.75 0 0 1 .75.75v3.5a.75.75 0 0 1-1.5 0v-3.5A.75.75 0 0 1 10 6Zm0 9a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clip-rule="evenodd"/></svg>'
};

// ---------------------------------------------------------------------------
// Locale & Formatting Helpers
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

function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return '0 B';
    if (n < 1024) return `${Math.round(n)} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function normalizeVirtualFolderPath(raw) {
    let val = String(raw || '').trim().replace(/\\/g, '/');
    if (!val || val === '/') return '/';
    val = val.replace(/\/+/g, '/');
    if (!val.startsWith('/')) val = `/${val}`;
    if (val.length > 1 && val.endsWith('/')) val = val.slice(0, -1);
    // Guard against traversal segments client-side before sending to server
    const parts = val.split('/').filter(Boolean);
    if (parts.some((seg) => seg === '..' || seg === '.' || /[\u0000-\u001f\u007f]/.test(seg))) {
        return '/';
    }
    return parts.length ? `/${parts.join('/')}` : '/';
}

function joinVirtualFolder(baseFolder, subFolder) {
    const cleanBase = normalizeVirtualFolderPath(baseFolder);
    const cleanSub = String(subFolder || '').trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
    if (!cleanSub) return cleanBase;
    if (cleanBase === '/') return normalizeVirtualFolderPath(`/${cleanSub}`);
    return normalizeVirtualFolderPath(`${cleanBase}/${cleanSub}`);
}

function normalizeTaxonomy(raw) {
    const src = raw && Array.isArray(raw.groups) && raw.groups.length > 0 ? raw : DEFAULT_TAXONOMY;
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
        : DEFAULT_TAXONOMY.types.slice();

    const aliases = (src.aliases && typeof src.aliases === 'object')
        ? { ...src.aliases }
        : { ...DEFAULT_TAXONOMY.aliases };

    const groupById = new Map();
    groups.forEach((g) => groupById.set(g.id, g));

    const typeById = new Map();
    types.forEach((item) => typeById.set(item.id, item));

    const roleToGroup = new Map();
    types.forEach((item) => roleToGroup.set(item.id, item.group_id));
    groups.forEach((g) => {
        g.roles.forEach((r) => {
            if (!roleToGroup.has(r)) roleToGroup.set(r, g.id);
        });
    });
    Object.entries(aliases).forEach(([alias, target]) => {
        const targetGroup = roleToGroup.get(target) || '03-architecture';
        roleToGroup.set(alias, targetGroup);
    });

    return { groups, types, aliases, groupById, typeById, roleToGroup };
}

export function resolveDocGroupFromTaxonomy(docRole, taxonomyObj = null) {
    const tax = taxonomyObj?.roleToGroup ? taxonomyObj : normalizeTaxonomy(taxonomyObj || cachedTaxonomy);
    const key = String(docRole || '').trim().toLowerCase();
    if (!key) return '11-general';
    return tax.roleToGroup.get(key) || '11-general';
}

export function buildRoleSelectOptionsHtml(selectedRole, taxonomyObj = null, options = {}) {
    const tax = taxonomyObj?.groupById ? taxonomyObj : normalizeTaxonomy(taxonomyObj || cachedTaxonomy);
    const locale = getLocale();
    const sel = String(selectedRole || '').trim().toLowerCase();
    const includeBlank = Boolean(options.includeBlank);
    const blankLabel = options.blankLabel || t('-- Chọn loại tài liệu --', '-- Select doc_role --');

    const parts = [];
    if (includeBlank) {
        parts.push(`<option value=""${sel === '' ? ' selected' : ''}>${esc(blankLabel)}</option>`);
    }

    let matched = false;
    tax.groups.forEach((group) => {
        const gLabel = locale === 'en' ? group.label_en : group.label_vi;
        const optgroupLabel = `${group.id} · ${gLabel}`;
        const groupRoles = tax.types.filter((item) => item.group_id === group.id);
        const roleOpts = groupRoles.map((item) => {
            const isSel = item.id === sel;
            if (isSel) matched = true;
            const label = locale === 'en' ? item.label_en : item.label_vi;
            return `<option value="${esc(item.id)}"${isSel ? ' selected' : ''}>${esc(label)} (${esc(item.id)})</option>`;
        });

        // Include legacy `spec` alias inside its mapped group if currently selected
        if (sel === 'spec' && group.id === resolveDocGroupFromTaxonomy('spec', tax)) {
            matched = true;
            roleOpts.push(`<option value="spec" selected>${esc(t('Đặc tả (legacy: spec)', 'Spec (legacy: spec)'))}</option>`);
        }

        if (roleOpts.length > 0) {
            parts.push(`<optgroup label="${esc(optgroupLabel)}">${roleOpts.join('')}</optgroup>`);
        }
    });

    if (sel && !matched) {
        parts.unshift(`<option value="${esc(sel)}" selected>${esc(sel)}</option>`);
    }

    return parts.join('');
}

async function resolveTaxonomy(passedTaxonomy = null) {
    if (passedTaxonomy && Array.isArray(passedTaxonomy.groups) && passedTaxonomy.groups.length > 0) {
        const normalized = normalizeTaxonomy(passedTaxonomy);
        cachedTaxonomy = normalized;
        return normalized;
    }
    if (cachedTaxonomy) return cachedTaxonomy;
    try {
        const data = await PBWorkbench.apiJson('/sources/taxonomy');
        if (data && Array.isArray(data.groups) && data.groups.length > 0) {
            cachedTaxonomy = normalizeTaxonomy(data);
            return cachedTaxonomy;
        }
    } catch (_) {
        // Fallback silently to built-in 11-group taxonomy
    }
    cachedTaxonomy = normalizeTaxonomy(DEFAULT_TAXONOMY);
    return cachedTaxonomy;
}

// ---------------------------------------------------------------------------
// Idempotent Dynamic Stylesheet Injection
// ---------------------------------------------------------------------------

export function ensureDocServerPickerStyles() {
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
// Dialog Light-Dismiss Fallback & Error Parsing
// ---------------------------------------------------------------------------

function attachClosedByFallback(dialog) {
    if (typeof HTMLDialogElement === 'undefined') return;
    if ('closedBy' in HTMLDialogElement.prototype) return;
    if (dialog.dataset.dspClosedByFallback) return;
    dialog.dataset.dspClosedByFallback = '1';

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

async function parseApiError(errOrRes) {
    let status = 0;
    let code = '';
    let message = '';
    let activeJobId = '';

    let responseObj = null;
    if (errOrRes && typeof errOrRes.status === 'number' && typeof errOrRes.json === 'function') {
        responseObj = errOrRes;
        status = errOrRes.status;
    } else {
        status = Number(errOrRes?.status || errOrRes?.response?.status || 0);
        message = errOrRes?.message ? String(errOrRes.message) : '';
        responseObj = errOrRes?.response || null;
    }

    if (responseObj && typeof responseObj.clone === 'function') {
        try {
            const payload = await responseObj.clone().json();
            if (payload && typeof payload === 'object') {
                const detail = payload.detail;
                activeJobId = String(payload.active_job_id || '');
                if (typeof detail === 'object' && detail !== null) {
                    code = String(detail.error || detail.code || detail.error_code || '');
                    message = String(detail.message || detail.detail || detail.error || message);
                    activeJobId = activeJobId || String(detail.active_job_id || '');
                } else if (typeof detail === 'string') {
                    if (!code && (detail === 'workspace_root_unconfigured' || detail === 'workspace_root_not_configured' || detail === 'project_workspace_not_bound')) {
                        code = detail;
                    }
                    message = message || detail;
                }
                code = code || String(payload.error || payload.code || payload.error_code || '');
                message = message || String(payload.message || '');
            }
        } catch (_) {
            // Non-JSON response body
        }
    }

    const msgLower = `${code} ${message}`.toLowerCase();
    const isUnconfigured = status === 503
        || msgLower.includes('workspace_root_unconfigured')
        || msgLower.includes('workspace_root_not_configured');
    const isUnbound = (status === 403 && msgLower.includes('project_workspace_not_bound'))
        || code === 'project_workspace_not_bound';
    const isConflict = status === 409 || msgLower.includes('build_lock_conflict');

    return {
        status,
        code,
        activeJobId,
        message: isUnbound ? t(UNBOUND_BANNER_VI, 'Project workspace is not bound (Fail-Closed). Ask an Admin to bind it in /app/workspace/projects.') : (message || `HTTP ${status || 'Error'}`),
        isUnconfigured,
        isUnbound,
        isConflict
    };
}

function renderUnboundNoticeHtml(detailMsg = '') {
    return `
        <div class="dsp-empty" role="status">
            <div class="dsp-banner dsp-banner-warn" style="max-width:480px; text-align:left;">
                <div style="display:flex; align-items:center; gap:0.45rem; font-weight:700;">
                    ${ICONS.warn}
                    <span>${esc(t('Dự án chưa được gắn thư mục Workspace (403)', 'Project Workspace Not Bound (403)'))}</span>
                </div>
                <p style="margin:0; color:var(--dsp-text); line-height:1.45;">
                    ${esc(t(
                        UNBOUND_BANNER_VI,
                        'Per-project workspace isolation is active (Fail-Closed). Please ask an Administrator to bind a folder for this project in /app/workspace/projects.'
                    ))}
                </p>
                ${detailMsg && detailMsg !== UNBOUND_BANNER_VI && detailMsg !== 'project_workspace_not_bound'
                    ? `<div class="dsp-hint">${esc(detailMsg)}</div>`
                    : ''}
            </div>
        </div>
    `;
}

function renderUnconfiguredNoticeHtml(detailMsg = '') {
    return `
        <div class="dsp-empty" role="status">
            <div class="dsp-banner dsp-banner-warn" style="max-width:460px; text-align:left;">
                <div style="display:flex; align-items:center; gap:0.45rem; font-weight:700;">
                    ${ICONS.warn}
                    <span>${esc(t('Chưa cấu hình Workspace Root trên Server (503)', 'Server Workspace Root Not Configured (503)'))}</span>
                </div>
                <p style="margin:0; color:var(--dsp-text);">
                    ${esc(t(
                        'Chế độ bảo mật fail-closed đang chặn truy cập ổ đĩa máy chủ. Quản trị viên cần cấu hình biến môi trường',
                        'Fail-closed security blocks server disk access until an Admin sets'
                    ))}
                    <code>PB_PROJECT_WORKSPACE_ROOT</code>
                    ${esc(t('trong tệp', 'in'))}
                    <code>.env</code>
                    ${esc(t('và khởi động lại dịch vụ ProjectBrain.', 'and restarts ProjectBrain.'))}
                </p>
                ${detailMsg ? `<div class="dsp-hint">${esc(detailMsg)}</div>` : ''}
            </div>
        </div>
    `;
}

function checkCapabilityWarning(capability, projectId = '') {
    const account = typeof PBWorkbench.getAccount === 'function' ? PBWorkbench.getAccount() : null;
    if (!account) return true; // Unauthenticated/open dev mode: let backend enforce
    if (capability === 'docs:import_server' && !canImportServerDocs(account, projectId)) {
        PBWorkbench.showToast(
            t(
                'Tài khoản hiện tại không có quyền duyệt hoặc đồng bộ tài liệu Server cho dự án này.',
                'Current account lacks permission to browse or import server documents for this project.'
            ),
            'warning'
        );
        return false;
    }
    if (typeof PBWorkbench.hasCapability === 'function' && !PBWorkbench.hasCapability(capability)) {
        PBWorkbench.showToast(
            t(
                `Tài khoản hiện tại chưa được cấp quyền "${capability}".`,
                `Current account lacks required capability "${capability}".`
            ),
            'warning'
        );
        return false;
    }
    return true;
}

// ===========================================================================
// MODAL 1: 2-Column Server Document Picker Modal
// ===========================================================================

const pickerState = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    scope: 'source',
    taxonomy: null,
    onComplete: null,

    roots: [],
    activeRootId: '',
    activeRootLabel: '',
    unconfigured: false,
    unconfiguredMessage: '',
    unbound: false,
    unboundMessage: '',
    rootsError: '',
    loadingRoots: false,

    currentRelPath: '',
    parentRelPath: null,
    breadcrumbs: [],
    directories: [],
    dirTruncated: false,
    dirFilter: '',
    loadingBrowse: false,
    browseError: '',

    recursive: true,
    scanning: false,
    scanError: '',
    scannedRelPath: '',
    scannedRootLabel: '',
    hasScanned: false,
    scanStats: {
        totalScanned: 0,
        supportedCount: 0,
        skippedSensitive: 0,
        skippedSymlinks: 0,
        truncated: false,
        extensionCounts: {},
        groupCounts: {}
    },

    files: [], // Normalized scan entries with local UI selection & overrides
    searchQuery: '',
    extFilter: '',
    groupFilter: '',
    syncFilter: '',
    subfolderSelectValue: '',

    folderMode: 'taxonomy', // 'taxonomy' | 'preserve' | 'flat'
    targetFolderPath: '/',
    batchRole: '',
    batchFolder: '',

    importing: false,
    importError: '',
    importResult: null,

    saveTarget: true,
    targetName: '',
    dryRunLoading: false,
    dryRunPreview: null,
    dryRunError: '',
    submittingLive: false,
    liveSnapshot: null,
    liveError: ''
};

function resetPickerState(opts, taxonomy) {
    const ctx = typeof PBWorkbench.getContext === 'function' ? PBWorkbench.getContext() : {};
    pickerState.projectId = String(opts.projectId || ctx.projectId || 'default').trim() || 'default';
    pickerState.sourceId = opts.sourceId !== undefined && opts.sourceId !== null ? String(opts.sourceId).trim() : String(ctx.sourceId || '').trim();
    pickerState.branch = String(opts.branch || ctx.branch || 'main').trim() || 'main';
    pickerState.scope = pickerState.sourceId === '__shared__' ? 'project_shared' : 'source';
    pickerState.taxonomy = taxonomy;
    pickerState.onComplete = typeof opts.onComplete === 'function' ? opts.onComplete : null;

    pickerState.roots = [];
    pickerState.activeRootId = '';
    pickerState.activeRootLabel = '';
    pickerState.unconfigured = false;
    pickerState.unconfiguredMessage = '';
    pickerState.unbound = false;
    pickerState.unboundMessage = '';
    pickerState.rootsError = '';
    pickerState.loadingRoots = false;

    pickerState.currentRelPath = '';
    pickerState.parentRelPath = null;
    pickerState.breadcrumbs = [];
    pickerState.directories = [];
    pickerState.dirTruncated = false;
    pickerState.dirFilter = '';
    pickerState.loadingBrowse = false;
    pickerState.browseError = '';

    pickerState.recursive = true;
    pickerState.scanning = false;
    pickerState.scanError = '';
    pickerState.scannedRelPath = '';
    pickerState.scannedRootLabel = '';
    pickerState.hasScanned = false;
    pickerState.scanStats = {
        totalScanned: 0,
        supportedCount: 0,
        skippedSensitive: 0,
        skippedSymlinks: 0,
        truncated: false,
        extensionCounts: {},
        groupCounts: {}
    };

    pickerState.files = [];
    pickerState.searchQuery = '';
    pickerState.extFilter = '';
    pickerState.groupFilter = '';
    pickerState.syncFilter = '';
    pickerState.subfolderSelectValue = '';

    pickerState.folderMode = 'taxonomy';
    pickerState.targetFolderPath = '/';
    pickerState.batchRole = '';
    pickerState.batchFolder = '';

    pickerState.importing = false;
    pickerState.importError = '';
    pickerState.importResult = null;

    pickerState.saveTarget = true;
    pickerState.targetName = '';
    pickerState.dryRunLoading = false;
    pickerState.dryRunPreview = null;
    pickerState.dryRunError = '';
    pickerState.submittingLive = false;
    pickerState.liveSnapshot = null;
    pickerState.liveError = '';
}

function normalizeScanFile(raw, idx) {
    const relativePath = String(raw.relative_path || raw.rel_path || raw.filename || '').replace(/\\/g, '/');
    const filename = String(raw.filename || relativePath.split('/').pop() || relativePath);
    const subFolder = raw.sub_folder !== undefined && raw.sub_folder !== null
        ? String(raw.sub_folder).replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
        : (relativePath.includes('/') ? relativePath.slice(0, relativePath.lastIndexOf('/')) : '');
    const ext = String(raw.ext || (filename.includes('.') ? `.${filename.split('.').pop().toLowerCase()}` : '')).toLowerCase();
    const supported = raw.supported !== false;
    const exceedsLimit = Boolean(raw.exceeds_limit);
    const isEmpty = Boolean(raw.is_empty);
    const selectable = supported && !exceedsLimit && !isEmpty;

    const suggestedRole = String(raw.suggested_doc_role || raw.doc_role || 'general').trim().toLowerCase() || 'general';
    const suggestedGroup = String(raw.suggested_doc_group || raw.doc_group || resolveDocGroupFromTaxonomy(suggestedRole, pickerState.taxonomy));
    const suggestedFolder = normalizeVirtualFolderPath(raw.suggested_folder_path || `/${suggestedGroup}`);
    const syncStatus = String(raw.sync_status || 'new').trim().toLowerCase();
    const confidence = Number.isFinite(Number(raw.confidence)) ? Number(raw.confidence) : 0;

    return {
        idx,
        relativePath,
        filename,
        subFolder,
        ext,
        sizeBytes: Number(raw.size_bytes || 0),
        supported,
        exceedsLimit,
        isEmpty,
        selectable,
        selected: selectable && (raw.selected_default !== undefined ? Boolean(raw.selected_default) : syncStatus !== 'unchanged'),
        suggestedDocGroup: suggestedGroup,
        suggestedDocRole: suggestedRole,
        suggestedFolderPath: suggestedFolder,
        docKey: String(raw.suggested_doc_key || raw.doc_key || '').trim(),
        confidence,
        matchedRule: String(raw.matched_rule || ''),
        syncStatus,
        overrideRole: '',
        overrideFolder: ''
    };
}

function computeEffectiveRole(row) {
    return row.overrideRole || row.suggestedDocRole || 'general';
}

function computeEffectiveGroup(row) {
    if (row.overrideRole) {
        return resolveDocGroupFromTaxonomy(row.overrideRole, pickerState.taxonomy);
    }
    return row.suggestedDocGroup || resolveDocGroupFromTaxonomy(row.suggestedDocRole, pickerState.taxonomy);
}

function computeEffectiveFolder(row) {
    if (row.overrideFolder) {
        return normalizeVirtualFolderPath(row.overrideFolder);
    }
    const mode = pickerState.folderMode;
    const baseTarget = normalizeVirtualFolderPath(pickerState.targetFolderPath || '/');
    if (mode === 'preserve') {
        return joinVirtualFolder(baseTarget, row.subFolder);
    }
    if (mode === 'flat') {
        return baseTarget;
    }
    // Default: 'taxonomy' route_by_group into /01-requirements../11-general
    const group = computeEffectiveGroup(row);
    if (!row.overrideRole && row.suggestedFolderPath && row.suggestedFolderPath !== '/') {
        return normalizeVirtualFolderPath(row.suggestedFolderPath);
    }
    return normalizeVirtualFolderPath(`/${group}`);
}

function getFilteredFiles() {
    const q = pickerState.searchQuery.trim().toLowerCase();
    const ext = pickerState.extFilter.trim().toLowerCase();
    const grp = pickerState.groupFilter.trim();
    const sync = pickerState.syncFilter.trim().toLowerCase();

    return pickerState.files.filter((row) => {
        if (ext && row.ext !== ext) return false;
        if (grp && computeEffectiveGroup(row) !== grp) return false;
        if (sync && row.syncStatus !== sync) return false;
        if (q) {
            const haystack = `${row.filename} ${row.relativePath} ${row.subFolder} ${computeEffectiveRole(row)} ${computeEffectiveGroup(row)} ${row.matchedRule}`.toLowerCase();
            if (!haystack.includes(q)) return false;
        }
        return true;
    });
}

function getUniqueSubfolders() {
    const counts = new Map();
    pickerState.files.forEach((row) => {
        if (!row.selectable) return;
        const key = row.subFolder || '__root__';
        counts.set(key, (counts.get(key) || 0) + 1);
    });
    return Array.from(counts.entries()).sort((a, b) => {
        if (a[0] === '__root__') return -1;
        if (b[0] === '__root__') return 1;
        return a[0].localeCompare(b[0]);
    });
}

function ensurePickerDialog() {
    if (typeof document === 'undefined') return null;
    ensureDocServerPickerStyles();
    ensureDocBuildPanelStyles();
    let dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = PICKER_DIALOG_ID;
        dialog.className = 'dsp-modal dsp-picker-modal';
        dialog.setAttribute('aria-labelledby', 'dspPickerTitle');
        dialog.setAttribute('closedby', 'any');
        document.body.appendChild(dialog);
    }

    if (!dialog.dataset.dspBound) {
        dialog.dataset.dspBound = '1';
        attachClosedByFallback(dialog);
        dialog.addEventListener('close', () => {
            dialog.returnValue = '';
        });
        dialog.addEventListener('click', handlePickerClick);
        dialog.addEventListener('keydown', handlePickerKeydown);
        dialog.addEventListener('change', handlePickerChange);
        dialog.addEventListener('input', handlePickerInput);
    }
    return dialog;
}

function renderPickerShell(dialog) {
    const sourceBadge = pickerState.sourceId
        ? `<span class="dsp-ctx-pill">source: ${esc(pickerState.sourceId)}</span>`
        : '';

    dialog.innerHTML = `
        <div class="dsp-header">
            <div class="dsp-title-wrap">
                <h1 id="dspPickerTitle" class="dsp-title">
                    ${ICONS.server}
                    <span>${esc(t('Nhập tài liệu từ ổ đĩa Server', 'Import Documents from Server Workspace'))}</span>
                </h1>
                <p class="dsp-subtitle">
                    <span>${esc(t('Duyệt thư mục được cấp phép, tự động phân loại 11 nhóm SDLC/ODC và đồng bộ SHA-256.', 'Browse allowlisted server folders, auto-classify into 11 SDLC/ODC groups, and sync by SHA-256.'))}</span>
                    <span class="dsp-ctx-pill">project: ${esc(pickerState.projectId)}</span>
                    <span class="dsp-ctx-pill">branch: ${esc(pickerState.branch)}</span>
                    ${sourceBadge}
                </p>
            </div>
            <button type="button" class="dsp-close-btn" data-dsp-action="close-picker" aria-label="${esc(t('Đóng', 'Close'))}">
                ${ICONS.close}
            </button>
        </div>

        <div class="dsp-picker-body">
            <aside class="dsp-left-pane" aria-label="${esc(t('Cây thư mục Server', 'Server Directory Tree'))}">
                <div class="dsp-pane-heading">
                    <span>${esc(t('1. Chọn thư mục trên Server', '1. Select Server Directory'))}</span>
                    <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-action="refresh-roots">
                        ${esc(t('Tải lại', 'Reload'))}
                    </button>
                </div>

                <div class="dsp-root-row">
                    <select id="dspRootSelect" class="dsp-select" aria-label="${esc(t('Workspace Root', 'Workspace Root'))}"></select>
                </div>

                <div class="dsp-toggle-row">
                    <label class="dsp-check-label">
                        <input type="checkbox" id="dspRecursiveCheck" class="dsp-checkbox" ${pickerState.recursive ? 'checked' : ''}>
                        <span>${esc(t('Quét đệ quy thư mục con', 'Scan subfolders recursively'))}</span>
                    </label>
                </div>

                <nav id="dspBreadcrumbs" class="dsp-breadcrumb" aria-label="${esc(t('Đường dẫn hiện tại', 'Current path breadcrumb'))}"></nav>

                <input type="search" id="dspDirFilterInput" class="dsp-input"
                    placeholder="${esc(t('Lọc nhanh thư mục con...', 'Filter subdirectories...'))}"
                    value="${esc(pickerState.dirFilter)}"
                    aria-label="${esc(t('Lọc nhanh thư mục con', 'Filter subdirectories'))}">

                <div id="dspDirListSlot" class="dsp-dir-list"></div>

                <div class="dsp-left-cta">
                    <button type="button" id="dspScanCurrentBtn" class="dsp-btn dsp-btn-primary" data-dsp-action="scan-current">
                        ${esc(t('Quét tài liệu trong thư mục này', 'Scan Documents in Current Folder'))}
                    </button>
                </div>
            </aside>

            <section class="dsp-right-pane" aria-label="${esc(t('Danh sách tài liệu đã quét', 'Scanned Documents'))}">
                <div class="dsp-pane-heading">
                    <span>${esc(t('2. Rà soát phân loại, Dry-Run 11 nhóm & Live Build', '2. Review Classification, 11-Group Dry-Run & Live Build'))}</span>
                    <div class="dsp-quick-actions">
                        <button type="button" id="dspDryRunPreviewBtn" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-action="dry-run-preview">
                            ${esc(t('Dry-Run 11 thư mục cố định', 'Dry-Run 11 Fixed Folders'))}
                        </button>
                        <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-action="open-unified-build">
                            ${esc(t('Mở Build Panel đầy đủ', 'Open Full Build Panel'))}
                        </button>
                    </div>
                </div>

                <div id="dspScanMetaSlot"></div>

                <div id="dspSaveTargetCard" class="dsp-batch-card">
                    <div class="dsp-batch-row" style="align-items:center;">
                        <label class="dsp-check-label" for="dspSaveTargetCheck">
                            <input type="checkbox" id="dspSaveTargetCheck" class="dsp-checkbox" ${pickerState.saveTarget ? 'checked' : ''}>
                            <span><strong>${esc(t('Lưu làm Target Sync nhanh', 'Save as Quick Sync Target'))}</strong></span>
                        </label>
                        <div class="dsp-field-inline" style="flex:1 1 220px;">
                            <label for="dspTargetNameInput">${esc(t('Tên Target:', 'Target name:'))}</label>
                            <input type="text" id="dspTargetNameInput" class="dsp-input dsp-input-mono"
                                maxlength="120"
                                value="${esc(pickerState.targetName)}"
                                placeholder="${esc(t('vd: child-alpha/document', 'e.g. child-alpha/document'))}"
                                ${pickerState.saveTarget ? '' : 'disabled'}>
                        </div>
                    </div>
                </div>

                <div id="dspFilterControlsSlot" class="dsp-filter-bar" hidden>
                    <div class="dsp-filter-row">
                        <input type="search" id="dspSearchInput" class="dsp-input dsp-search-box"
                            placeholder="${esc(t('Tìm tên file, đường dẫn, loại...', 'Search filename, path, role...'))}"
                            aria-label="${esc(t('Tìm tài liệu đã quét', 'Search scanned documents'))}">
                        <select id="dspGroupFilterSelect" class="dsp-select dsp-filter-select" aria-label="${esc(t('Lọc theo nhóm tài liệu', 'Filter by doc_group'))}"></select>
                        <select id="dspSyncFilterSelect" class="dsp-select dsp-filter-select" aria-label="${esc(t('Lọc theo trạng thái đồng bộ', 'Filter by sync status'))}">
                            <option value="">${esc(t('Mọi trạng thái đồng bộ', 'All sync statuses'))}</option>
                            <option value="new">${esc(t('Mới (NEW)', 'New (NEW)'))}</option>
                            <option value="modified">${esc(t('Đã sửa (MODIFIED)', 'Modified (MODIFIED)'))}</option>
                            <option value="unchanged">${esc(t('Không đổi (SYNCED)', 'Unchanged (SYNCED)'))}</option>
                        </select>
                    </div>
                    <div class="dsp-filter-row">
                        <div id="dspExtPillsSlot" class="dsp-ext-pills"></div>
                        <div class="dsp-quick-actions">
                            <select id="dspSubfolderSelect" class="dsp-select" style="height:26px; font-size:0.73rem; max-width:170px;" aria-label="${esc(t('Chọn thư mục con', 'Select subfolder'))}"></select>
                            <button type="button" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-action="select-subfolder">
                                ${esc(t('Chọn thư mục con', 'Select Subfolder'))}
                            </button>
                            <button type="button" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-action="select-all">
                                ${esc(t('Chọn tất cả', 'Select All'))}
                            </button>
                            <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-action="deselect-all">
                                ${esc(t('Bỏ chọn', 'Deselect All'))}
                            </button>
                            <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-action="select-changed">
                                ${esc(t('Chỉ Mới & Đã sửa', 'New & Modified'))}
                            </button>
                        </div>
                    </div>
                </div>

                <div id="dspBatchCardSlot" class="dsp-batch-card" hidden>
                    <div class="dsp-batch-row">
                        <div class="dsp-field-inline">
                            <label for="dspFolderModeSelect">${esc(t('Định tuyến thư mục:', 'Folder Routing:'))}</label>
                            <select id="dspFolderModeSelect" class="dsp-select" style="height:28px; font-size:0.76rem;">
                                <option value="taxonomy">${esc(t('Tự động theo 11 nhóm (/01-requirements../11-general)', 'Route by Group (/01-requirements../11-general)'))}</option>
                                <option value="preserve">${esc(t('Giữ cấu trúc thư mục con (Preserve Subfolders)', 'Preserve Subfolders under Target'))}</option>
                                <option value="flat">${esc(t('Gộp phẳng vào thư mục đích (Flat)', 'Flat into Target Folder'))}</option>
                            </select>
                        </div>
                        <div class="dsp-field-inline">
                            <label for="dspTargetFolderInput">${esc(t('Thư mục gốc đích:', 'Target Folder:'))}</label>
                            <input type="text" id="dspTargetFolderInput" class="dsp-input dsp-input-mono"
                                style="width:140px; height:28px;" value="/"
                                placeholder="/02-design">
                        </div>
                        <div class="dsp-field-inline">
                            <label for="dspScopeSelect">${esc(t('Phạm vi:', 'Scope:'))}</label>
                            <select id="dspScopeSelect" class="dsp-select" style="height:28px; font-size:0.76rem;">
                                <option value="source"${pickerState.scope === 'source' ? ' selected' : ''}>${esc(t('Theo nguồn (Source)', 'Source-scoped'))}</option>
                                <option value="project_shared"${pickerState.scope === 'project_shared' ? ' selected' : ''}>${esc(t('Dùng chung dự án (Shared)', 'Project Shared'))}</option>
                            </select>
                        </div>
                    </div>
                    <div class="dsp-batch-row">
                        <div class="dsp-field-inline" style="flex:1 1 230px;">
                            <label for="dspBatchRoleSelect">${esc(t('Ghi đè hàng loạt doc_role:', 'Batch override doc_role:'))}</label>
                            <select id="dspBatchRoleSelect" class="dsp-select" style="height:28px; font-size:0.76rem; flex:1 1 160px;"></select>
                            <button type="button" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-action="apply-batch-role">
                                ${esc(t('Áp dụng', 'Apply'))}
                            </button>
                        </div>
                        <div class="dsp-field-inline" style="flex:1 1 200px;">
                            <label for="dspBatchFolderInput">${esc(t('Ghi đè thư mục:', 'Batch folder:'))}</label>
                            <input type="text" id="dspBatchFolderInput" class="dsp-input dsp-input-mono"
                                style="width:130px; height:28px;" placeholder="/02-design/web">
                            <button type="button" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-action="apply-batch-folder">
                                ${esc(t('Áp dụng', 'Apply'))}
                            </button>
                            <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-action="reset-overrides" title="${esc(t('Khôi phục phân loại tự động cho các file đã chọn', 'Reset overrides for selected files'))}">
                                ${esc(t('Mặc định', 'Reset'))}
                            </button>
                        </div>
                    </div>
                </div>

                <div id="dspDryRunSlot"></div>
                <div id="dspLiveBuildSlot" hidden></div>
                <div id="dspResultSlot"></div>
                <div id="dspTableContainerSlot" class="dsp-table-wrap" tabindex="0" role="region" aria-label="${esc(t('Bảng tài liệu quét được', 'Scanned documents table'))}"></div>
            </section>
        </div>

        <div class="dsp-footer">
            <div id="dspFooterSummary" class="dsp-footer-summary"></div>
            <div class="dsp-footer-actions">
                <button type="button" class="dsp-btn dsp-btn-secondary" data-dsp-action="close-picker">
                    ${esc(t('Đóng', 'Close'))}
                </button>
                <button type="button" id="dspImportSubmitBtn" class="dsp-btn dsp-btn-secondary" data-dsp-action="submit-import" disabled>
                    ${esc(t('Nhập tài liệu đã chọn', 'Import Selected Documents'))}
                </button>
                <button type="button" id="dspStartLiveBuildBtn" class="dsp-btn dsp-btn-primary" data-dsp-action="start-live-build" disabled>
                    ${esc(t('Build & Sync Live (SSE)', 'Build & Sync Live (SSE)'))}
                </button>
            </div>
        </div>
    `;

    // Populate batch role select with 11 <optgroup>s
    const batchRoleSelect = dialog.querySelector('#dspBatchRoleSelect');
    if (batchRoleSelect) {
        batchRoleSelect.innerHTML = buildRoleSelectOptionsHtml(
            pickerState.batchRole,
            pickerState.taxonomy,
            { includeBlank: true, blankLabel: t('-- Chọn doc_role để áp dụng --', '-- Select doc_role to apply --') }
        );
    }
}

function renderPickerLeftPane() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;

    const rootSelect = dialog.querySelector('#dspRootSelect');
    const breadcrumbEl = dialog.querySelector('#dspBreadcrumbs');
    const dirListEl = dialog.querySelector('#dspDirListSlot');
    const scanBtn = dialog.querySelector('#dspScanCurrentBtn');
    const dirFilterInput = dialog.querySelector('#dspDirFilterInput');

    if (rootSelect) {
        if (pickerState.loadingRoots) {
            rootSelect.innerHTML = `<option value="">${esc(t('Đang tải Workspace Roots...', 'Loading workspace roots...'))}</option>`;
            rootSelect.disabled = true;
        } else if (pickerState.roots.length === 0) {
            rootSelect.innerHTML = `<option value="">${esc(t('Không có Workspace Root khả dụng', 'No workspace roots available'))}</option>`;
            rootSelect.disabled = true;
        } else {
            rootSelect.disabled = false;
            rootSelect.innerHTML = pickerState.roots.map((r) => {
                const rid = String(r.root_id || '');
                const label = String(r.label || rid);
                const suffix = r.is_primary ? ` (${t('Mặc định', 'Primary')})` : '';
                const sel = rid === pickerState.activeRootId ? ' selected' : '';
                return `<option value="${esc(rid)}"${sel}>${esc(label)}${esc(suffix)}</option>`;
            }).join('');
        }
    }

    if (scanBtn) {
        const disabled = pickerState.unconfigured || pickerState.unbound || pickerState.loadingRoots || !pickerState.activeRootId || pickerState.scanning;
        scanBtn.disabled = disabled;
        scanBtn.innerHTML = pickerState.scanning
            ? `<span>${esc(t('Đang quét tài liệu...', 'Scanning documents...'))}</span>`
            : `<span>${esc(t('Quét tài liệu trong thư mục này', 'Scan Documents in Current Folder'))}</span>`;
    }

    const dryRunBtn = dialog.querySelector('#dspDryRunPreviewBtn');
    if (dryRunBtn) {
        dryRunBtn.disabled = pickerState.unconfigured || pickerState.unbound || pickerState.loadingRoots || !pickerState.activeRootId || pickerState.dryRunLoading;
    }

    if (dirFilterInput) {
        dirFilterInput.disabled = pickerState.unconfigured || pickerState.unbound || !pickerState.activeRootId;
    }

    if (breadcrumbEl) {
        if (pickerState.unconfigured) {
            breadcrumbEl.innerHTML = `<span class="dsp-crumb is-current">${esc(t('Chưa cấu hình', 'Unconfigured'))}</span>`;
        } else if (pickerState.unbound) {
            breadcrumbEl.innerHTML = `<span class="dsp-crumb is-current">${esc(t('Chưa gắn Workspace', 'Workspace Not Bound'))}</span>`;
        } else {
            const crumbs = pickerState.breadcrumbs.length > 0
                ? pickerState.breadcrumbs
                : [{ label: pickerState.activeRootLabel || pickerState.activeRootId || 'workspace', rel_path: '' }];
            breadcrumbEl.innerHTML = crumbs.map((c, idx) => {
                const isLast = idx === crumbs.length - 1;
                const sep = idx > 0 ? '<span class="dsp-crumb-sep" aria-hidden="true">/</span>' : '';
                if (isLast) {
                    return `${sep}<span class="dsp-crumb is-current" aria-current="location">${esc(c.label || '')}</span>`;
                }
                return `${sep}<button type="button" class="dsp-crumb" data-dsp-crumb="${esc(c.rel_path || '')}">${esc(c.label || '')}</button>`;
            }).join('');
        }
    }

    if (!dirListEl) return;

    if (pickerState.unconfigured) {
        dirListEl.innerHTML = renderUnconfiguredNoticeHtml(pickerState.unconfiguredMessage);
        return;
    }

    if (pickerState.unbound) {
        dirListEl.innerHTML = renderUnboundNoticeHtml(pickerState.unboundMessage);
        return;
    }

    if (pickerState.rootsError) {
        dirListEl.innerHTML = `
            <div class="dsp-empty">
                <div class="dsp-banner dsp-banner-error">${esc(pickerState.rootsError)}</div>
            </div>
        `;
        return;
    }

    if (pickerState.loadingRoots || pickerState.loadingBrowse) {
        dirListEl.innerHTML = `
            <div class="dsp-empty">
                <span class="dsp-spinner" aria-hidden="true"></span>
                <span>${esc(t('Đang đọc cây thư mục máy chủ...', 'Reading server directory tree...'))}</span>
            </div>
        `;
        return;
    }

    if (pickerState.browseError) {
        dirListEl.innerHTML = `
            <div class="dsp-empty">
                <div class="dsp-banner dsp-banner-error">${esc(pickerState.browseError)}</div>
            </div>
        `;
        return;
    }

    const q = pickerState.dirFilter.trim().toLowerCase();
    const dirs = q
        ? pickerState.directories.filter((d) => String(d.name || '').toLowerCase().includes(q))
        : pickerState.directories;

    const rows = [];

    if (pickerState.parentRelPath !== null && pickerState.parentRelPath !== undefined && pickerState.currentRelPath !== '') {
        rows.push(`
            <div class="dsp-dir-row" data-dsp-browse="${esc(pickerState.parentRelPath)}" role="button" tabindex="0">
                ${ICONS.folderUp}
                <span class="dsp-dir-name">.. (${esc(t('Lên thư mục cha', 'Parent folder'))})</span>
            </div>
        `);
    }

    dirs.forEach((dir) => {
        const rel = String(dir.rel_path || '');
        const name = String(dir.name || rel);
        const isSymlink = Boolean(dir.is_symlink || dir.selectable === false);
        const isActive = pickerState.hasScanned && pickerState.scannedRelPath === rel;
        const docCountRaw = dir.supported_doc_count ?? dir.doc_count ?? dir.file_count;
        const hasCount = docCountRaw !== undefined && docCountRaw !== null && Number.isFinite(Number(docCountRaw));

        const countBadge = hasCount
            ? `<span class="dsp-badge dsp-badge-neutral" title="${esc(t('Số tài liệu hỗ trợ', 'Supported document count'))}">${esc(String(Number(docCountRaw)))} ${esc(t('file', 'docs'))}</span>`
            : '';

        const symlinkBadge = isSymlink
            ? `<span class="dsp-badge dsp-badge-danger">${esc(t('Symlink bị chặn', 'Symlink blocked'))}</span>`
            : '';

        const scanQuickBtn = !isSymlink
            ? `<button type="button" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-scan-dir="${esc(rel)}" title="${esc(t('Quét tài liệu trong thư mục này', 'Scan documents in this folder'))}">${esc(t('Quét', 'Scan'))}</button>`
            : '';

        rows.push(`
            <div class="dsp-dir-row${isActive ? ' is-active' : ''}${isSymlink ? ' is-disabled' : ''}"
                 ${isSymlink ? '' : `data-dsp-browse="${esc(rel)}" role="button" tabindex="0"`}>
                ${ICONS.folder}
                <span class="dsp-dir-name" title="${esc(rel)}">${esc(name)}</span>
                <span class="dsp-dir-actions">
                    ${symlinkBadge}
                    ${countBadge}
                    ${scanQuickBtn}
                </span>
            </div>
        `);
    });

    if (rows.length === 0) {
        dirListEl.innerHTML = `
            <div class="dsp-empty">
                <span>${esc(q
                    ? t('Không có thư mục nào khớp từ khóa lọc.', 'No directories match the filter.')
                    : t('Không có thư mục con. Bạn vẫn có thể nhấn "Quét tài liệu trong thư mục này" bên dưới.', 'No subdirectories here. You can still scan documents in the current folder below.'))}</span>
            </div>
        `;
        return;
    }

    const truncatedBanner = pickerState.dirTruncated
        ? `<div class="dsp-hint" style="padding:0.4rem 0.65rem; border-top:1px solid var(--dsp-border);">${esc(t('Danh sách thư mục bị giới hạn để đảm bảo hiệu năng.', 'Directory listing truncated for safety.'))}</div>`
        : '';

    dirListEl.innerHTML = rows.join('') + truncatedBanner;
}

function renderPickerRightMetaAndFilters() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;

    const metaSlot = dialog.querySelector('#dspScanMetaSlot');
    const filtersSlot = dialog.querySelector('#dspFilterControlsSlot');
    const batchSlot = dialog.querySelector('#dspBatchCardSlot');
    const extSlot = dialog.querySelector('#dspExtPillsSlot');
    const groupFilterSel = dialog.querySelector('#dspGroupFilterSelect');
    const subfolderSel = dialog.querySelector('#dspSubfolderSelect');
    const folderModeSel = dialog.querySelector('#dspFolderModeSelect');
    const targetFolderInput = dialog.querySelector('#dspTargetFolderInput');

    const showControls = pickerState.hasScanned && !pickerState.scanning && !pickerState.scanError;
    if (filtersSlot) filtersSlot.hidden = !showControls;
    if (batchSlot) batchSlot.hidden = !showControls;

    if (metaSlot) {
        if (!pickerState.hasScanned && !pickerState.scanning && !pickerState.scanError) {
            metaSlot.innerHTML = '';
        } else if (pickerState.scanning) {
            metaSlot.innerHTML = `
                <div class="dsp-scan-meta">
                    <span style="display:inline-flex; align-items:center; gap:0.45rem;">
                        <span class="dsp-spinner" aria-hidden="true"></span>
                        <span>${esc(t('Đang quét và phân loại tài liệu trên server...', 'Scanning and auto-classifying server documents...'))}</span>
                    </span>
                </div>
            `;
        } else if (pickerState.scanError) {
            metaSlot.innerHTML = `<div class="dsp-banner dsp-banner-error">${esc(pickerState.scanError)}</div>`;
        } else {
            const st = pickerState.scanStats;
            const pathDisplay = `${pickerState.scannedRootLabel || pickerState.activeRootId}/${pickerState.scannedRelPath || ''}`.replace(/\/+$/, '') || '/';
            const warnSensitive = st.skippedSensitive > 0
                ? `<span class="dsp-badge dsp-badge-danger">${esc(String(st.skippedSensitive))} ${esc(t('file nhạy cảm đã ẩn', 'sensitive skipped'))}</span>`
                : '';
            const warnSymlinks = st.skippedSymlinks > 0
                ? `<span class="dsp-badge dsp-badge-modified">${esc(String(st.skippedSymlinks))} ${esc(t('symlink đã bỏ qua', 'symlinks skipped'))}</span>`
                : '';
            const warnTruncated = st.truncated
                ? `<span class="dsp-badge dsp-badge-modified">${esc(t('Đã chạm giới hạn quét', 'Scan truncated'))}</span>`
                : '';

            metaSlot.innerHTML = `
                <div class="dsp-scan-meta">
                    <span class="dsp-scan-path" title="${esc(pathDisplay)}">${esc(pathDisplay)}</span>
                    <div class="dsp-scan-stats">
                        <span class="dsp-badge dsp-badge-neutral">${esc(String(st.totalScanned))} ${esc(t('đã quét', 'scanned'))}</span>
                        <span class="dsp-badge dsp-badge-new">${esc(String(st.supportedCount))} ${esc(t('hỗ trợ', 'supported'))}</span>
                        ${warnSensitive}
                        ${warnSymlinks}
                        ${warnTruncated}
                    </div>
                </div>
            `;
        }
    }

    if (!showControls) return;

    // Extension pills
    if (extSlot) {
        const extEntries = Object.entries(pickerState.scanStats.extensionCounts || {})
            .sort((a, b) => Number(b[1]) - Number(a[1]));
        const allActive = !pickerState.extFilter ? ' is-active' : '';
        const pills = [
            `<button type="button" class="dsp-pill-btn${allActive}" data-dsp-ext="">${esc(t('Tất cả', 'All'))} (${pickerState.files.length})</button>`
        ];
        extEntries.forEach(([ext, count]) => {
            const active = pickerState.extFilter === ext.toLowerCase() ? ' is-active' : '';
            pills.push(
                `<button type="button" class="dsp-pill-btn${active}" data-dsp-ext="${esc(ext.toLowerCase())}">${esc(ext)} (${esc(String(count))})</button>`
            );
        });
        extSlot.innerHTML = pills.join('');
    }

    // Doc group filter dropdown
    if (groupFilterSel) {
        const locale = getLocale();
        const groupCounts = new Map();
        pickerState.files.forEach((row) => {
            const g = computeEffectiveGroup(row);
            groupCounts.set(g, (groupCounts.get(g) || 0) + 1);
        });
        const opts = [`<option value="">${esc(t('Tất cả 11 nhóm tài liệu', 'All 11 doc groups'))}</option>`];
        pickerState.taxonomy.groups.forEach((g) => {
            const cnt = groupCounts.get(g.id) || 0;
            const lbl = locale === 'en' ? g.label_en : g.label_vi;
            const sel = pickerState.groupFilter === g.id ? ' selected' : '';
            opts.push(`<option value="${esc(g.id)}"${sel}>${esc(g.id)} · ${esc(lbl)} (${cnt})</option>`);
        });
        groupFilterSel.innerHTML = opts.join('');
    }

    // Subfolder selector for "Select by subfolder"
    if (subfolderSel) {
        const subs = getUniqueSubfolders();
        const opts = [`<option value="">${esc(t('-- Thư mục con --', '-- Subfolder --'))}</option>`];
        subs.forEach(([sub, cnt]) => {
            const label = sub === '__root__' ? t('(Thư mục gốc đang quét)', '(Scanned root)') : sub;
            const sel = pickerState.subfolderSelectValue === sub ? ' selected' : '';
            opts.push(`<option value="${esc(sub)}"${sel}>${esc(label)} (${cnt})</option>`);
        });
        subfolderSel.innerHTML = opts.join('');
    }

    if (folderModeSel) {
        folderModeSel.value = pickerState.folderMode;
    }
    if (targetFolderInput) {
        targetFolderInput.disabled = pickerState.folderMode === 'taxonomy';
    }
}

function renderPickerResultBanner() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;
    const slot = dialog.querySelector('#dspResultSlot');
    if (!slot) return;

    if (pickerState.importError) {
        slot.innerHTML = `<div class="dsp-banner dsp-banner-error" role="alert">${esc(pickerState.importError)}</div>`;
        return;
    }

    const res = pickerState.importResult;
    if (!res) {
        slot.innerHTML = '';
        return;
    }

    const bannerClass = res.errorCount > 0 ? 'dsp-banner-warn' : 'dsp-banner-success';
    const errorsHtml = res.errors.length > 0
        ? `
            <ul class="dsp-error-list">
                ${res.errors.map((item) => {
                    const text = typeof item === 'string'
                        ? item
                        : `${item?.relative_path || item?.rel_path || item?.filename || ''}: ${item?.error || item?.detail || item?.message || JSON.stringify(item)}`;
                    return `<li>${esc(text)}</li>`;
                }).join('')}
            </ul>
        `
        : '';

    slot.innerHTML = `
        <div class="dsp-banner ${bannerClass}" role="status">
            <strong>${esc(res.errorCount > 0
                ? t('Hoàn tất nhập tài liệu (có một số lỗi)', 'Document import completed with some errors')
                : t('Nhập tài liệu từ Server thành công!', 'Server document import completed!'))}</strong>
            <div class="dsp-result-kpis">
                <span class="dsp-kpi-chip is-success">${esc(t('Nhập mới (imported)', 'Imported'))}: ${res.imported}</span>
                <span class="dsp-kpi-chip is-info">${esc(t('Cập nhật phiên bản (updated_versions)', 'Updated Versions'))}: ${res.updatedVersions}</span>
                <span class="dsp-kpi-chip">${esc(t('Bỏ qua không đổi (skipped_unchanged)', 'Skipped Unchanged'))}: ${res.skippedUnchanged}</span>
                <span class="dsp-kpi-chip ${res.errorCount > 0 ? 'is-danger' : ''}">${esc(t('Lỗi (errors)', 'Errors'))}: ${res.errorCount}</span>
                ${res.foldersCreatedCount > 0
                    ? `<span class="dsp-kpi-chip">${esc(t('Thư mục ảo đã tạo', 'Virtual Folders Created'))}: ${res.foldersCreatedCount}</span>`
                    : ''}
            </div>
            ${errorsHtml}
        </div>
    `;
}

function renderPickerDryRunSlot() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;
    const slot = dialog.querySelector('#dspDryRunSlot');
    if (!slot) return;

    if (pickerState.dryRunLoading) {
        slot.innerHTML = `
            <div class="dsp-banner dsp-banner-neutral" role="status">
                <span>${esc(t('Đang chạy Dry-Run preview theo 11 thư mục Taxonomy cố định...', 'Running 11-folder fixed taxonomy dry-run preview...'))}</span>
            </div>
        `;
        return;
    }

    if (pickerState.dryRunError) {
        slot.innerHTML = `<div class="dsp-banner dsp-banner-error" role="alert">${esc(pickerState.dryRunError)}</div>`;
        return;
    }

    const preview = pickerState.dryRunPreview;
    if (!preview) {
        slot.innerHTML = '';
        return;
    }

    const groups = Array.isArray(preview.groups) ? preview.groups : [];
    const newTotal = Number(preview.new_count ?? 0);
    const modTotal = Number(preview.modified_count ?? 0);
    const sameTotal = Number(preview.unchanged_count ?? 0);
    const symSkip = Number(preview.skipped_symlinks ?? 0);
    const sensSkip = Number(preview.skipped_sensitive ?? 0);
    const isEn = getLocale() === 'en';

    const groupChips = groups.map((grp) => {
        const gid = String(grp.group_id || grp.id || '');
        const label = isEn ? (grp.label_en || gid) : (grp.label_vi || grp.label_en || gid);
        const total = Number(grp.total_count ?? 0);
        const nCnt = Number(grp.new_count ?? 0);
        const mCnt = Number(grp.modified_count ?? 0);
        const uCnt = Number(grp.unchanged_count ?? 0);
        const samples = Array.isArray(grp.sample_files) ? grp.sample_files.slice(0, 3) : [];
        const sampleText = samples.map((s) => (typeof s === 'string' ? s : (s.relative_path || s.filename || ''))).filter(Boolean).join(', ');
        return `
            <div class="dbp-group-card${total === 0 ? ' is-empty' : ''}" style="padding:0.42rem 0.62rem;">
                <div class="dbp-group-header" style="padding:0;">
                    <span class="dbp-group-code">${esc(gid)}</span>
                    <span class="dbp-group-name" style="font-size:0.78rem;">${esc(label)}</span>
                    <div class="dbp-group-counts">
                        <span class="dbp-badge">${total}</span>
                        ${nCnt > 0 ? `<span class="dbp-badge dbp-badge-new">${esc(t('Mới', 'New'))}: ${nCnt}</span>` : ''}
                        ${mCnt > 0 ? `<span class="dbp-badge dbp-badge-modified">${esc(t('Sửa', 'Mod'))}: ${mCnt}</span>` : ''}
                        ${uCnt > 0 ? `<span class="dbp-badge dbp-badge-synced">${esc(t('Giữ nguyên', 'Same'))}: ${uCnt}</span>` : ''}
                    </div>
                </div>
                ${sampleText ? `<div class="dsp-hint" style="margin-top:0.22rem;" title="${esc(sampleText)}">${esc(sampleText)}</div>` : ''}
            </div>
        `;
    }).join('');

    slot.innerHTML = `
        <div class="dsp-batch-card" role="region" aria-label="${esc(t('Kết quả Dry-Run 11 thư mục cố định', '11 Fixed Folders Dry-Run Preview'))}">
            <div class="dsp-scan-meta" style="margin-bottom:0.45rem;">
                <strong>${esc(t('Dry-Run 11 Thư mục Taxonomy cố định', 'Dry-Run: 11 Fixed Taxonomy Folders'))}</strong>
                <div class="dsp-scan-stats">
                    <span class="dbp-badge dbp-badge-new">${esc(t('Mới', 'New'))}: ${newTotal}</span>
                    <span class="dbp-badge dbp-badge-modified">${esc(t('Đã sửa', 'Modified'))}: ${modTotal}</span>
                    <span class="dbp-badge dbp-badge-synced">${esc(t('Giữ nguyên', 'Unchanged'))}: ${sameTotal}</span>
                    ${(symSkip > 0 || sensSkip > 0)
                        ? `<span class="dsp-badge dsp-badge-neutral">${esc(t(`Bỏ qua: ${symSkip} symlink · ${sensSkip} sensitive`, `Skipped: ${symSkip} symlink · ${sensSkip} sensitive`))}</span>`
                        : ''}
                </div>
            </div>
            <div class="dbp-taxonomy-groups" style="max-height:220px; overflow:auto; display:grid; grid-template-columns:repeat(auto-fill, minmax(220px, 1fr)); gap:0.38rem;">
                ${groupChips}
            </div>
        </div>
    `;
}

function renderPickerLiveBuildSlot() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;
    const slot = dialog.querySelector('#dspLiveBuildSlot');
    if (!slot) return;

    const snap = pickerState.liveSnapshot;
    if (!snap || !snap.jobId) {
        slot.hidden = !pickerState.liveError;
        slot.innerHTML = pickerState.liveError
            ? `<div class="dsp-banner dsp-banner-error" role="alert">${esc(pickerState.liveError)}</div>`
            : '';
        return;
    }

    const status = String(snap.status || 'queued').toLowerCase();
    const isActive = DOC_ACTIVE_STATUSES.has(status);
    const activeIdx = Object.prototype.hasOwnProperty.call(DOC_PHASE_INDEX, String(snap.phase || 'queued').toLowerCase())
        ? DOC_PHASE_INDEX[String(snap.phase || 'queued').toLowerCase()]
        : 0;
    const pct = Math.max(0, Math.min(100, Math.round(Number(snap.progressPct) || 0)));
    const isEn = getLocale() === 'en';
    const logs = Array.isArray(snap.logs) ? snap.logs.slice(-12) : [];

    const stepsHtml = DOC_LIVE_STEPS.map((step, idx) => {
        let cls = 'dbp-step';
        let dot = esc(step.num);
        if (status === 'done' || idx < activeIdx) {
            cls += ' is-done';
            dot = '✓';
        } else if (status === 'failed' && idx === activeIdx) {
            cls += ' is-error';
            dot = '✕';
        } else if (status === 'cancelled' && idx === activeIdx) {
            cls += ' is-cancelled';
            dot = '!';
        } else if (idx === activeIdx) {
            cls += ' is-active';
        }
        return `<li class="${cls}"><span class="dbp-step-dot" aria-hidden="true">${dot}</span><span class="dbp-step-label">${esc(isEn ? step.label_en : step.label_vi)}</span></li>`;
    }).join('');

    const logsHtml = logs.map((entry) => `
        <div class="dbp-log-line is-${esc(entry.level || 'info')}">
            <span class="dbp-log-level">${esc(String(entry.level || 'info').toUpperCase())}</span>
            <span class="dbp-log-msg">${esc(entry.message || '')}</span>
        </div>
    `).join('');

    slot.hidden = false;
    slot.innerHTML = `
        <section class="dbp-live-strip" aria-label="${esc(t('Tiến trình Build Tài liệu trực tiếp (5 giai đoạn)', 'Live Document Build Progress (5 phases)'))}">
            <div class="dbp-live-header">
                <div class="dbp-live-title-wrap">
                    <div class="dbp-live-title">
                        <span>${esc(t('Live Document Build (5 Phases SSE)', 'Live Document Build (5 Phases SSE)'))}</span>
                        <span class="dbp-badge dbp-badge-mono">${esc(snap.processedFiles || 0)}/${esc(snap.totalFiles || 0)}</span>
                    </div>
                    <div class="dbp-live-subtitle">${esc(snap.relPath || '.')} · ${esc(snap.jobId)}</div>
                </div>
                <div class="dbp-live-actions">
                    ${isActive ? `<button type="button" class="dbp-btn dbp-btn-danger dbp-btn-xs" data-dsp-action="cancel-live-build" ${snap.cancelling ? 'disabled' : ''}>${esc(snap.cancelling ? t('Đang dừng...', 'Stopping...') : t('Dừng Build', 'Cancel'))}</button>` : ''}
                </div>
            </div>
            <ol class="dbp-stepper">${stepsHtml}</ol>
            <div class="dbp-progress-wrap">
                <div class="dbp-progress-header">
                    <span class="dbp-progress-phase" role="status" aria-live="polite">${esc(snap.phaseLabel || snap.phase || 'queued')}</span>
                    <span class="dbp-progress-pct">${pct}%</span>
                </div>
                <progress class="dbp-progress-bar${status === 'done' ? ' is-done' : (status === 'failed' ? ' is-error' : '')}" max="100" value="${pct}"></progress>
                <div class="dbp-current-file">${snap.currentFile ? esc(snap.currentFile) : '&nbsp;'}</div>
            </div>
            <div class="dbp-kpi-row">
                <div class="dbp-kpi-pill is-new"><span class="dbp-kpi-label">${esc(t('Mới', 'Imported'))}</span><span class="dbp-kpi-value">${esc(snap.importedCount || 0)}</span></div>
                <div class="dbp-kpi-pill is-updated"><span class="dbp-kpi-label">${esc(t('Đã sửa', 'Updated'))}</span><span class="dbp-kpi-value">${esc(snap.updatedCount || 0)}</span></div>
                <div class="dbp-kpi-pill is-skipped"><span class="dbp-kpi-label">${esc(t('Giữ nguyên', 'Skipped'))}</span><span class="dbp-kpi-value">${esc(snap.skippedCount || 0)}</span></div>
                <div class="dbp-kpi-pill is-error"><span class="dbp-kpi-label">${esc(t('Lỗi', 'Errors'))}</span><span class="dbp-kpi-value">${esc(snap.errorCount || 0)}</span></div>
            </div>
            ${snap.errorDetail ? `<div class="dbp-banner dbp-banner-danger" role="alert"><div class="dbp-banner-body"><p class="dbp-banner-desc">${esc(snap.errorDetail)}</p></div></div>` : ''}
            ${logsHtml ? `<div class="dbp-console" style="max-height:140px;" role="log" aria-live="polite">${logsHtml}</div>` : ''}
        </section>
    `;
}

function renderPickerTable() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;
    const container = dialog.querySelector('#dspTableContainerSlot');
    if (!container) return;

    if (pickerState.unconfigured) {
        container.innerHTML = `
            <div class="dsp-empty">
                <strong>${esc(t('Chưa thể quét tài liệu', 'Cannot scan documents yet'))}</strong>
                <span>${esc(t('Vui lòng cấu hình PB_PROJECT_WORKSPACE_ROOT trước khi nhập tài liệu từ máy chủ.', 'Configure PB_PROJECT_WORKSPACE_ROOT before importing server documents.'))}</span>
            </div>
        `;
        return;
    }

    if (pickerState.unbound) {
        container.innerHTML = renderUnboundNoticeHtml(pickerState.unboundMessage);
        return;
    }

    if (pickerState.scanning) {
        container.innerHTML = `
            <div class="dsp-empty">
                <span class="dsp-spinner" aria-hidden="true"></span>
                <span>${esc(t('Đang phân tích cấu trúc thư mục và phân loại tài liệu...', 'Analyzing folder structure and classifying documents...'))}</span>
            </div>
        `;
        return;
    }

    if (!pickerState.hasScanned) {
        container.innerHTML = `
            <div class="dsp-empty">
                <strong>${esc(t('Chọn thư mục bên trái và nhấn "Quét tài liệu"', 'Choose a folder on the left and click "Scan Documents"'))}</strong>
                <span>${esc(t(
                    'Hệ thống sẽ tự động phân loại file vào 11 nhóm SDLC/ODC (Requirements, Design, Architecture, QA...) và so sánh mã băm SHA-256 để bỏ qua tài liệu không thay đổi.',
                    'Files will be auto-classified into the 11 SDLC/ODC groups and compared via SHA-256 to skip unchanged documents.'
                ))}</span>
            </div>
        `;
        return;
    }

    const filtered = getFilteredFiles();
    if (filtered.length === 0) {
        container.innerHTML = `
            <div class="dsp-empty">
                <strong>${esc(t('Không có tài liệu nào khớp bộ lọc', 'No documents match the current filters'))}</strong>
                <span>${esc(t('Thử xóa bộ lọc tìm kiếm, phần mở rộng hoặc nhóm tài liệu.', 'Try clearing the search query, extension pill, or group filter.'))}</span>
            </div>
        `;
        return;
    }

    const selectableVisible = filtered.filter((r) => r.selectable);
    const allVisibleSelected = selectableVisible.length > 0 && selectableVisible.every((r) => r.selected);

    const rowsHtml = filtered.map((row) => {
        const effRole = computeEffectiveRole(row);
        const effGroup = computeEffectiveGroup(row);
        const effFolder = computeEffectiveFolder(row);
        const hasOverride = Boolean(row.overrideRole || row.overrideFolder);

        let syncBadgeClass = 'dsp-badge-new';
        let syncLabel = 'NEW';
        if (row.syncStatus === 'modified') {
            syncBadgeClass = 'dsp-badge-modified';
            syncLabel = 'MODIFIED';
        } else if (row.syncStatus === 'unchanged') {
            syncBadgeClass = 'dsp-badge-synced';
            syncLabel = 'SYNCED';
        } else if (row.syncStatus === 'error') {
            syncBadgeClass = 'dsp-badge-danger';
            syncLabel = 'ERROR';
        }

        let invalidBadge = '';
        if (!row.supported) {
            invalidBadge = `<span class="dsp-badge dsp-badge-danger">${esc(t('Không hỗ trợ', 'Unsupported'))}</span>`;
        } else if (row.exceedsLimit) {
            invalidBadge = `<span class="dsp-badge dsp-badge-danger">${esc(t('Quá dung lượng', 'Too large'))}</span>`;
        } else if (row.isEmpty) {
            invalidBadge = `<span class="dsp-badge dsp-badge-danger">${esc(t('File rỗng', 'Empty file'))}</span>`;
        }

        const confPct = Math.round(row.confidence * 100);
        const confBadge = confPct > 0
            ? `<span class="dsp-badge dsp-badge-neutral" title="${esc(row.matchedRule || 'auto-classify')}">${confPct}%</span>`
            : '';
        const overrideBadge = hasOverride
            ? `<span class="dsp-badge dsp-badge-override">${esc(t('Đã ghi đè', 'Override'))}</span>`
            : '';

        const trClasses = [
            row.selected ? 'is-selected' : '',
            !row.selectable ? 'is-disabled' : ''
        ].filter(Boolean).join(' ');

        return `
            <tr class="${trClasses}" data-dsp-row-idx="${row.idx}">
                <td class="dsp-col-check">
                    <input type="checkbox" class="dsp-checkbox" data-dsp-file-check="${row.idx}"
                        ${row.selected ? 'checked' : ''}
                        ${row.selectable ? '' : 'disabled'}
                        aria-label="${esc(row.relativePath)}">
                </td>
                <td>
                    <div class="dsp-file-cell">
                        <span class="dsp-file-name" title="${esc(row.filename)}">${esc(row.filename)}</span>
                        <div class="dsp-file-meta">
                            <span class="dsp-file-relpath" title="${esc(row.relativePath)}">${esc(row.relativePath)}</span>
                            <span>·</span>
                            <span>${esc(formatBytes(row.sizeBytes))}</span>
                            ${invalidBadge}
                        </div>
                    </div>
                </td>
                <td>
                    <div class="dsp-classify-cell">
                        <div class="dsp-badge-row">
                            <span class="dsp-badge dsp-badge-group" title="${esc(row.matchedRule || effGroup)}">${esc(effGroup)}</span>
                            ${confBadge}
                        </div>
                        <div class="dsp-badge-row">
                            <span class="dsp-badge ${syncBadgeClass}">${esc(syncLabel)}</span>
                            ${overrideBadge}
                        </div>
                    </div>
                </td>
                <td>
                    <select class="dsp-select dsp-role-select" data-dsp-row-role="${row.idx}"
                        ${row.selectable ? '' : 'disabled'}
                        aria-label="${esc(`doc_role: ${row.filename}`)}">
                        ${buildRoleSelectOptionsHtml(effRole, pickerState.taxonomy)}
                    </select>
                </td>
                <td>
                    <input type="text" class="dsp-input dsp-folder-input" data-dsp-row-folder="${row.idx}"
                        value="${esc(effFolder)}"
                        ${row.selectable ? '' : 'disabled'}
                        aria-label="${esc(`folder_path: ${row.filename}`)}">
                </td>
            </tr>
        `;
    }).join('');

    container.innerHTML = `
        <table class="dsp-table">
            <thead>
                <tr>
                    <th class="dsp-col-check">
                        <input type="checkbox" id="dspSelectAllHeader" class="dsp-checkbox"
                            ${allVisibleSelected ? 'checked' : ''}
                            ${selectableVisible.length === 0 ? 'disabled' : ''}
                            aria-label="${esc(t('Chọn tất cả tài liệu hiển thị', 'Select all visible documents'))}">
                    </th>
                    <th>${esc(t('Tài liệu', 'Document'))}</th>
                    <th>${esc(t('Phân loại & Đồng bộ', 'Auto-Classify & Sync'))}</th>
                    <th>${esc(t('Loại tài liệu (doc_role)', 'Doc Role Override'))}</th>
                    <th>${esc(t('Thư mục đích', 'Target Folder'))}</th>
                </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
        </table>
    `;
}

function renderPickerFooter() {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;
    const summaryEl = dialog.querySelector('#dspFooterSummary');
    const submitBtn = dialog.querySelector('#dspImportSubmitBtn');

    let selectedCount = 0;
    let newCount = 0;
    let modCount = 0;
    let unchangedCount = 0;

    pickerState.files.forEach((row) => {
        if (!row.selected || !row.selectable) return;
        selectedCount += 1;
        if (row.syncStatus === 'modified') modCount += 1;
        else if (row.syncStatus === 'unchanged') unchangedCount += 1;
        else newCount += 1;
    });

    if (summaryEl) {
        if (!pickerState.hasScanned) {
            summaryEl.innerHTML = `<span>${esc(t('Chưa có danh sách tài liệu được quét.', 'No scanned documents yet.'))}</span>`;
        } else {
            summaryEl.innerHTML = `
                <strong>${selectedCount} ${esc(t('đã chọn', 'selected'))}</strong>
                <span>·</span>
                <span class="dsp-badge dsp-badge-new">${newCount} ${esc(t('mới', 'new'))}</span>
                <span class="dsp-badge dsp-badge-modified">${modCount} ${esc(t('cập nhật', 'modified'))}</span>
                <span class="dsp-badge dsp-badge-synced">${unchangedCount} ${esc(t('không đổi', 'unchanged'))}</span>
            `;
        }
    }

    const liveBtn = dialog.querySelector('#dspStartLiveBuildBtn');
    const isBlocked = pickerState.unconfigured || pickerState.unbound;
    const isLiveActive = Boolean(pickerState.liveSnapshot && DOC_ACTIVE_STATUSES.has(String(pickerState.liveSnapshot.status || '').toLowerCase()));

    if (submitBtn) {
        submitBtn.disabled = pickerState.importing || selectedCount === 0 || isBlocked;
        submitBtn.innerHTML = pickerState.importing
            ? `<span>${esc(t('Đang nhập tài liệu...', 'Importing documents...'))}</span>`
            : `<span>${esc(t(`Nhập ${selectedCount} tài liệu đã chọn`, `Import ${selectedCount} Selected Documents`))}</span>`;
    }
    if (liveBtn) {
        const canLaunchLive = !isBlocked && !pickerState.submittingLive && !isLiveActive && Boolean(pickerState.activeRootId);
        liveBtn.disabled = !canLaunchLive;
        liveBtn.innerHTML = pickerState.submittingLive
            ? `<span>${esc(t('Đang khởi tạo SSE...', 'Starting SSE...'))}</span>`
            : `<span>${esc(isLiveActive ? t('Đang Build Live...', 'Live Build Active...') : t('Build & Sync Live (SSE)', 'Build & Sync Live (SSE)'))}</span>`;
    }
}

async function loadPickerRoots() {
    pickerState.loadingRoots = true;
    pickerState.rootsError = '';
    pickerState.unconfigured = false;
    pickerState.unconfiguredMessage = '';
    pickerState.unbound = false;
    pickerState.unboundMessage = '';
    renderPickerLeftPane();
    renderPickerDryRunSlot();
    renderPickerLiveBuildSlot();
    renderPickerTable();
    renderPickerFooter();

    try {
        const qs = new URLSearchParams({ project_id: pickerState.projectId });
        const data = await PBWorkbench.apiJson(`/sources/workspace/roots?${qs.toString()}`);
        const roots = Array.isArray(data?.roots) ? data.roots : [];
        pickerState.roots = roots;
        if (roots.length > 0) {
            const primary = roots.find((r) => r.is_primary) || roots[0];
            pickerState.activeRootId = String(primary.root_id || '');
            pickerState.activeRootLabel = String(primary.label || primary.root_id || '');
            if (!pickerState.targetName) {
                pickerState.targetName = pickerState.activeRootLabel || 'document';
                const targetNameEl = document.getElementById('dspTargetNameInput');
                if (targetNameEl) targetNameEl.value = pickerState.targetName;
            }
            pickerState.loadingRoots = false;
            renderPickerLeftPane();
            await browsePickerDirectory('');
            return;
        }
        pickerState.unconfigured = true;
        pickerState.unconfiguredMessage = t('Không tìm thấy Workspace Root nào được cấp phép.', 'No allowlisted workspace roots configured.');
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnconfigured) {
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = info.message;
        } else if (info.isUnbound) {
            pickerState.unbound = true;
            pickerState.unboundMessage = info.message;
        } else {
            pickerState.rootsError = info.message;
        }
    } finally {
        pickerState.loadingRoots = false;
        renderPickerLeftPane();
        renderPickerTable();
        renderPickerFooter();
    }
}

async function browsePickerDirectory(relPath = '') {
    if (!pickerState.activeRootId || pickerState.unconfigured || pickerState.unbound) return;
    pickerState.loadingBrowse = true;
    pickerState.browseError = '';
    pickerState.dryRunPreview = null;
    pickerState.dryRunError = '';
    renderPickerLeftPane();
    renderPickerDryRunSlot();

    try {
        const qs = new URLSearchParams({
            root_id: pickerState.activeRootId,
            rel_path: String(relPath || ''),
            project_id: pickerState.projectId,
            scope_kind: 'docs',
            include_files: 'false'
        });
        const data = await PBWorkbench.apiJson(`/sources/workspace/browse?${qs.toString()}`);
        pickerState.currentRelPath = String(data?.rel_path || '');
        pickerState.parentRelPath = data?.parent_rel_path !== undefined ? data.parent_rel_path : null;
        pickerState.activeRootLabel = String(data?.root_label || pickerState.activeRootLabel || pickerState.activeRootId);
        pickerState.breadcrumbs = Array.isArray(data?.breadcrumbs) ? data.breadcrumbs : [];
        pickerState.directories = Array.isArray(data?.directories)
            ? data.directories
            : (Array.isArray(data?.entries) ? data.entries : []);
        pickerState.dirTruncated = Boolean(data?.truncated);
        pickerState.targetName = pickerState.currentRelPath || pickerState.activeRootLabel || 'document';
        const targetNameEl = document.getElementById('dspTargetNameInput');
        if (targetNameEl && document.activeElement !== targetNameEl) {
            targetNameEl.value = pickerState.targetName;
        }
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnconfigured) {
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = info.message;
        } else if (info.isUnbound) {
            pickerState.unbound = true;
            pickerState.unboundMessage = info.message;
        } else {
            pickerState.browseError = info.message;
        }
    } finally {
        pickerState.loadingBrowse = false;
        renderPickerLeftPane();
        renderPickerTable();
        renderPickerFooter();
    }
}

async function runPickerDryRun11Folders(relPathOverride = null) {
    if (!pickerState.activeRootId || pickerState.unconfigured || pickerState.unbound || pickerState.dryRunLoading) return;
    const targetRelPath = relPathOverride !== null ? String(relPathOverride) : pickerState.currentRelPath;
    pickerState.dryRunLoading = true;
    pickerState.dryRunError = '';
    renderPickerLeftPane();
    renderPickerDryRunSlot();

    try {
        const payload = {
            project_id: pickerState.projectId,
            root_id: pickerState.activeRootId,
            rel_path: targetRelPath,
            branch: pickerState.branch,
            source_id: pickerState.scope === 'project_shared' ? '__shared__' : (pickerState.sourceId || null),
            folder_mode: pickerState.folderMode || 'taxonomy',
            target_folder_path: normalizeVirtualFolderPath(pickerState.targetFolderPath || '/'),
            default_doc_role: pickerState.batchRole || 'general',
            recursive: Boolean(pickerState.recursive),
            max_files: 500
        };
        const res = await PBWorkbench.apiFetch('/sources/doc-build/dry-run', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (!res.ok) {
            const info = await parseApiError(res);
            if (info.isUnconfigured) {
                pickerState.unconfigured = true;
                pickerState.unconfiguredMessage = info.message;
            } else if (info.isUnbound) {
                pickerState.unbound = true;
                pickerState.unboundMessage = info.message;
            } else {
                pickerState.dryRunError = info.message;
            }
            return;
        }
        pickerState.dryRunPreview = await res.json();
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnbound) {
            pickerState.unbound = true;
            pickerState.unboundMessage = info.message;
        } else if (info.isUnconfigured) {
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = info.message;
        } else {
            pickerState.dryRunError = info.message;
        }
    } finally {
        pickerState.dryRunLoading = false;
        renderPickerLeftPane();
        renderPickerDryRunSlot();
        renderPickerTable();
        renderPickerFooter();
    }
}

async function submitPickerLiveBuild() {
    if (pickerState.submittingLive || pickerState.unconfigured || pickerState.unbound || !pickerState.activeRootId) return;
    if (!canImportServerDocs(null, pickerState.projectId)) {
        PBWorkbench.showToast(t('Bạn không có quyền khởi tạo Build Tài liệu.', 'You lack permission to start document build.'), 'warning');
        return;
    }

    const relPath = pickerState.hasScanned ? pickerState.scannedRelPath : pickerState.currentRelPath;
    const selectedRows = pickerState.files.filter((r) => r.selected && r.selectable);
    const perFileItems = selectedRows.map((row) => ({
        relative_path: row.relativePath,
        rel_path: row.relativePath,
        doc_role: computeEffectiveRole(row),
        doc_group: computeEffectiveGroup(row),
        folder_path: computeEffectiveFolder(row)
    }));
    const targetNameVal = String(document.getElementById('dspTargetNameInput')?.value ?? pickerState.targetName ?? '').trim();
    const saveTargetVal = Boolean(document.getElementById('dspSaveTargetCheck')?.checked ?? pickerState.saveTarget);
    pickerState.saveTarget = saveTargetVal;
    pickerState.targetName = targetNameVal || relPath || pickerState.activeRootLabel || 'document';

    const payload = {
        project_id: pickerState.projectId,
        source_id: pickerState.scope === 'project_shared' ? '__shared__' : (pickerState.sourceId || '__default__'),
        branch: pickerState.branch || 'main',
        root_id: pickerState.activeRootId,
        rel_path: relPath || '',
        folder_mode: pickerState.folderMode || 'taxonomy',
        target_folder_path: normalizeVirtualFolderPath(pickerState.targetFolderPath || '/'),
        default_doc_role: pickerState.batchRole || 'general',
        recursive: Boolean(pickerState.recursive),
        save_target: saveTargetVal,
        target_display_name: saveTargetVal ? pickerState.targetName : null
    };
    if (perFileItems.length > 0) {
        payload.selected_files = perFileItems;
        payload.items = perFileItems;
    }

    pickerState.submittingLive = true;
    pickerState.liveError = '';
    renderPickerLiveBuildSlot();
    renderPickerFooter();

    try {
        const res = await PBWorkbench.apiFetch('/sources/doc-build/jobs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (res.status === 409) {
            const info = await parseApiError(res);
            pickerState.submittingLive = false;
            if (info.activeJobId) {
                PBWorkbench.showToast(t('Đang gắn vào tiến trình Build tài liệu hiện tại...', 'Attaching to active document build job...'), 'info');
                attachDocBuildJobStream(info.activeJobId, {
                    projectId: pickerState.projectId,
                    relPath,
                    branch: pickerState.branch,
                    onStateChange: (snap) => {
                        pickerState.liveSnapshot = snap;
                        renderPickerLiveBuildSlot();
                        renderPickerFooter();
                    },
                    onComplete: (summary) => {
                        if (typeof pickerState.onComplete === 'function') {
                            try { pickerState.onComplete(summary); } catch (_) { /* noop */ }
                        }
                    }
                });
                return;
            }
            pickerState.liveError = info.message;
            renderPickerLiveBuildSlot();
            renderPickerFooter();
            return;
        }
        if (!res.ok) {
            const info = await parseApiError(res);
            pickerState.submittingLive = false;
            if (info.isUnbound) {
                pickerState.unbound = true;
                pickerState.unboundMessage = info.message;
            } else if (info.isUnconfigured) {
                pickerState.unconfigured = true;
                pickerState.unconfiguredMessage = info.message;
            } else {
                pickerState.liveError = info.message;
                PBWorkbench.showToast(info.message, 'error');
            }
            renderPickerLeftPane();
            renderPickerLiveBuildSlot();
            renderPickerTable();
            renderPickerFooter();
            return;
        }
        const job = await res.json();
        pickerState.submittingLive = false;
        const jobId = String(job?.job_id || '');
        if (jobId) {
            PBWorkbench.showToast(
                saveTargetVal
                    ? t(`Đã lưu target "${pickerState.targetName}" & bắt đầu Build Live 5 giai đoạn.`, `Saved target "${pickerState.targetName}" & started 5-phase live build.`)
                    : t('Đã bắt đầu Build & Sync Tài liệu Live (5 giai đoạn SSE).', 'Started 5-phase live document build.'),
                'info'
            );
            attachDocBuildJobStream(jobId, {
                projectId: pickerState.projectId,
                targetId: String(job?.target_id || ''),
                relPath,
                branch: pickerState.branch,
                status: job.status || 'queued',
                phase: job.phase || 'scanning',
                onStateChange: (snap) => {
                    pickerState.liveSnapshot = snap;
                    renderPickerLiveBuildSlot();
                    renderPickerFooter();
                },
                onComplete: (summary) => {
                    if (typeof pickerState.onComplete === 'function') {
                        try { pickerState.onComplete(summary); } catch (_) { /* noop */ }
                    }
                }
            });
        }
    } catch (err) {
        pickerState.submittingLive = false;
        const info = await parseApiError(err);
        pickerState.liveError = info.message;
        PBWorkbench.showToast(info.message, 'error');
        renderPickerLiveBuildSlot();
        renderPickerFooter();
    }
}

async function cancelPickerLiveBuild() {
    const jobId = pickerState.liveSnapshot?.jobId;
    if (!jobId) return;
    try {
        const res = await PBWorkbench.apiFetch(`/sources/doc-build/jobs/${encodeURIComponent(jobId)}/cancel`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: 'user_cancelled_from_picker' })
        });
        if (!res.ok) {
            const info = await parseApiError(res);
            PBWorkbench.showToast(info.message, 'error');
        } else {
            PBWorkbench.showToast(t('Đã gửi yêu cầu dừng an toàn.', 'Safe cancellation requested.'), 'warning');
        }
    } catch (err) {
        PBWorkbench.showToast(String(err?.message || err), 'error');
    }
}

async function scanPickerDirectory(relPathOverride = null) {
    if (!pickerState.activeRootId || pickerState.unconfigured || pickerState.unbound || pickerState.scanning) return;
    const targetRelPath = relPathOverride !== null ? String(relPathOverride) : pickerState.currentRelPath;

    pickerState.scanning = true;
    pickerState.scanError = '';
    pickerState.importError = '';
    pickerState.importResult = null;
    renderPickerLeftPane();
    renderPickerRightMetaAndFilters();
    renderPickerResultBanner();
    renderPickerTable();
    renderPickerFooter();

    try {
        const body = {
            root_id: pickerState.activeRootId,
            rel_path: targetRelPath,
            project_id: pickerState.projectId,
            branch: pickerState.branch,
            source_id: pickerState.sourceId || null,
            recursive: Boolean(pickerState.recursive),
            max_files: 500,
            ext_filter: [],
            keyword: '',
            doc_group_filter: null
        };
        const data = await PBWorkbench.apiJson('/sources/workspace/scan-docs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });

        const rawFiles = Array.isArray(data?.files) ? data.files : [];
        pickerState.files = rawFiles.map((f, idx) => normalizeScanFile(f, idx));
        pickerState.hasScanned = true;
        pickerState.scannedRelPath = String(data?.rel_path ?? targetRelPath);
        pickerState.scannedRootLabel = pickerState.activeRootLabel || pickerState.activeRootId;
        pickerState.extFilter = '';
        pickerState.groupFilter = '';
        pickerState.syncFilter = '';
        pickerState.subfolderSelectValue = '';
        pickerState.scanStats = {
            totalScanned: Number(data?.total_scanned ?? rawFiles.length),
            supportedCount: Number(data?.supported_count ?? pickerState.files.filter((f) => f.supported).length),
            skippedSensitive: Number(data?.skipped_sensitive ?? 0),
            skippedSymlinks: Number(data?.skipped_symlinks ?? 0),
            truncated: Boolean(data?.truncated),
            extensionCounts: (data?.extension_counts && typeof data.extension_counts === 'object') ? data.extension_counts : {},
            groupCounts: (data?.group_counts && typeof data.group_counts === 'object') ? data.group_counts : {}
        };
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnconfigured) {
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = info.message;
        } else if (info.isUnbound) {
            pickerState.unbound = true;
            pickerState.unboundMessage = info.message;
        } else {
            pickerState.scanError = info.message;
            pickerState.hasScanned = true;
            pickerState.files = [];
        }
    } finally {
        pickerState.scanning = false;
        renderPickerLeftPane();
        renderPickerRightMetaAndFilters();
        renderPickerTable();
        renderPickerFooter();
    }
}

async function submitPickerImport() {
    if (pickerState.importing) return;
    const selectedRows = pickerState.files.filter((r) => r.selected && r.selectable);
    if (selectedRows.length === 0) return;

    pickerState.importing = true;
    pickerState.importError = '';
    pickerState.importResult = null;
    renderPickerResultBanner();
    renderPickerFooter();

    const perFileItems = selectedRows.map((row) => ({
        relative_path: row.relativePath,
        rel_path: row.relativePath,
        doc_role: computeEffectiveRole(row),
        folder_path: computeEffectiveFolder(row)
    }));

    const payload = {
        root_id: pickerState.activeRootId,
        rel_path: pickerState.scannedRelPath,
        project_id: pickerState.projectId,
        branch: pickerState.branch,
        source_id: pickerState.scope === 'project_shared' ? '__shared__' : (pickerState.sourceId || null),
        scope: pickerState.scope || 'source',
        folder_mode: pickerState.folderMode,
        target_folder_path: normalizeVirtualFolderPath(pickerState.targetFolderPath || '/'),
        default_doc_role: pickerState.batchRole || 'general',
        initial_status: null,
        selected_files: perFileItems,
        items: perFileItems
    };

    try {
        const res = await PBWorkbench.apiJson('/sources/workspace/import-docs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        const uploadedArr = Array.isArray(res?.uploaded) ? res.uploaded : [];
        const skippedArr = Array.isArray(res?.skipped_unchanged) ? res.skipped_unchanged : [];
        const errorsArr = Array.isArray(res?.errors) ? res.errors : [];
        const foldersCreatedArr = Array.isArray(res?.folders_created) ? res.folders_created : [];

        const updatedVersions = Number.isFinite(Number(res?.updated_versions))
            ? Number(res.updated_versions)
            : (Array.isArray(res?.updated_versions)
                ? res.updated_versions.length
                : uploadedArr.filter((u) => {
                    if (!u || typeof u !== 'object') return false;
                    if (u.is_update || u.is_new_version || u.updated || u.action === 'updated' || u.status === 'updated') return true;
                    const v = String(u.version || '').trim().toLowerCase();
                    return Boolean(v && v !== 'v1' && v !== '1' && v !== 'v1.0');
                }).length);

        const imported = Number.isFinite(Number(res?.imported))
            ? Number(res.imported)
            : (Array.isArray(res?.imported)
                ? res.imported.length
                : Math.max(0, uploadedArr.length - updatedVersions));

        const skippedUnchanged = Number.isFinite(Number(res?.skipped_unchanged))
            ? Number(res.skipped_unchanged)
            : skippedArr.length;

        const errorCount = Number.isFinite(Number(res?.error_count))
            ? Number(res.error_count)
            : errorsArr.length;

        pickerState.importResult = {
            raw: res,
            imported,
            updatedVersions,
            skippedUnchanged,
            errorCount,
            errors: errorsArr,
            foldersCreatedCount: foldersCreatedArr.length
        };

        // Mark successfully imported/skipped rows as synced in UI; keep failed rows highlighted
        const erroredPaths = new Set();
        errorsArr.forEach((e) => {
            if (!e || typeof e !== 'object') return;
            [e.filename, e.rel_path, e.relative_path, e.doc_key].forEach((val) => {
                const norm = String(val || '').replace(/\\/g, '/').replace(/^(\.\/)+/, '').trim();
                if (norm) erroredPaths.add(norm);
            });
        });
        selectedRows.forEach((row) => {
            const rowRel = String(row.relativePath || '').replace(/\\/g, '/').replace(/^(\.\/)+/, '').trim();
            const rowFile = String(row.filename || (rowRel.split('/').pop() || '')).trim();
            const rowKey = String(row.docKey || '').trim();
            const hasErr = (rowRel && erroredPaths.has(rowRel))
                || (rowFile && erroredPaths.has(rowFile))
                || (rowKey && erroredPaths.has(rowKey));
            if (hasErr) {
                row.syncStatus = 'error';
            } else {
                row.syncStatus = 'unchanged';
                row.selected = false;
            }
        });

        PBWorkbench.showToast(
            t(
                `Đã nhập ${imported} mới, ${updatedVersions} phiên bản mới, bỏ qua ${skippedUnchanged} không đổi${errorCount ? `, ${errorCount} lỗi` : ''}.`,
                `Imported ${imported} new, ${updatedVersions} updated versions, ${skippedUnchanged} unchanged${errorCount ? `, ${errorCount} errors` : ''}.`
            ),
            errorCount > 0 ? 'warning' : 'success'
        );

        if (typeof pickerState.onComplete === 'function') {
            try {
                pickerState.onComplete(res);
            } catch (_) {
                // Keep modal resilient to caller callback errors
            }
        }
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnbound) {
            pickerState.unbound = true;
            pickerState.unboundMessage = info.message;
            renderPickerLeftPane();
            renderPickerTable();
        } else if (info.isUnconfigured) {
            pickerState.unconfigured = true;
            pickerState.unconfiguredMessage = info.message;
            renderPickerLeftPane();
            renderPickerTable();
        } else {
            pickerState.importError = info.message;
        }
        PBWorkbench.showToast(info.message, info.isUnbound || info.isUnconfigured ? 'warning' : 'error');
    } finally {
        pickerState.importing = false;
        renderPickerResultBanner();
        renderPickerTable();
        renderPickerFooter();
    }
}

function handlePickerClick(e) {
    const dialog = document.getElementById(PICKER_DIALOG_ID);
    if (!dialog) return;

    const actionEl = e.target.closest('[data-dsp-action]');
    if (actionEl) {
        const action = actionEl.dataset.dspAction;
        if (action === 'close-picker') {
            dialog.close('cancel');
            return;
        }
        if (action === 'refresh-roots') {
            loadPickerRoots();
            return;
        }
        if (action === 'scan-current') {
            scanPickerDirectory(null);
            runPickerDryRun11Folders(null);
            return;
        }
        if (action === 'dry-run-preview') {
            runPickerDryRun11Folders(null);
            return;
        }
        if (action === 'start-live-build') {
            submitPickerLiveBuild();
            return;
        }
        if (action === 'cancel-live-build') {
            cancelPickerLiveBuild();
            return;
        }
        if (action === 'open-unified-build') {
            const snapOpts = {
                projectId: pickerState.projectId,
                sourceId: pickerState.sourceId,
                branch: pickerState.branch,
                initialRelPath: pickerState.currentRelPath,
                taxonomy: pickerState.taxonomy,
                onComplete: pickerState.onComplete
            };
            dialog.close('switch-to-unified');
            openDocBuildModal(snapOpts);
            return;
        }
        if (action === 'select-all') {
            getFilteredFiles().forEach((r) => {
                if (r.selectable) r.selected = true;
            });
            renderPickerTable();
            renderPickerFooter();
            return;
        }
        if (action === 'deselect-all') {
            getFilteredFiles().forEach((r) => {
                r.selected = false;
            });
            renderPickerTable();
            renderPickerFooter();
            return;
        }
        if (action === 'select-changed') {
            getFilteredFiles().forEach((r) => {
                if (r.selectable) r.selected = r.syncStatus !== 'unchanged';
            });
            renderPickerTable();
            renderPickerFooter();
            return;
        }
        if (action === 'select-subfolder') {
            const subSel = dialog.querySelector('#dspSubfolderSelect');
            const targetSub = subSel ? subSel.value : pickerState.subfolderSelectValue;
            if (!targetSub) {
                PBWorkbench.showToast(t('Hãy chọn một thư mục con trước.', 'Select a subfolder first.'), 'info');
                return;
            }
            let matchedCount = 0;
            pickerState.files.forEach((r) => {
                if (!r.selectable) return;
                const rowSub = r.subFolder || '__root__';
                if (rowSub === targetSub) {
                    r.selected = true;
                    matchedCount += 1;
                }
            });
            renderPickerTable();
            renderPickerFooter();
            PBWorkbench.showToast(
                t(`Đã chọn ${matchedCount} tài liệu trong thư mục con.`, `Selected ${matchedCount} documents in subfolder.`),
                'info'
            );
            return;
        }
        if (action === 'apply-batch-role') {
            const roleSel = dialog.querySelector('#dspBatchRoleSelect');
            const roleVal = roleSel ? String(roleSel.value || '').trim().toLowerCase() : '';
            if (!roleVal) {
                PBWorkbench.showToast(t('Vui lòng chọn loại tài liệu (doc_role) cần áp dụng.', 'Select a doc_role to apply.'), 'info');
                return;
            }
            pickerState.batchRole = roleVal;
            let count = 0;
            pickerState.files.forEach((r) => {
                if (r.selected && r.selectable) {
                    r.overrideRole = roleVal;
                    count += 1;
                }
            });
            renderPickerRightMetaAndFilters();
            renderPickerTable();
            renderPickerFooter();
            PBWorkbench.showToast(
                t(`Đã áp dụng doc_role "${roleVal}" cho ${count} tài liệu đã chọn.`, `Applied doc_role "${roleVal}" to ${count} selected files.`),
                'info'
            );
            return;
        }
        if (action === 'apply-batch-folder') {
            const folderInput = dialog.querySelector('#dspBatchFolderInput');
            const rawVal = folderInput ? folderInput.value.trim() : '';
            if (!rawVal) {
                PBWorkbench.showToast(t('Nhập đường dẫn thư mục ảo (ví dụ: /02-design/web).', 'Enter a virtual folder path (e.g. /02-design/web).'), 'info');
                return;
            }
            const normalized = normalizeVirtualFolderPath(rawVal);
            pickerState.batchFolder = normalized;
            let count = 0;
            pickerState.files.forEach((r) => {
                if (r.selected && r.selectable) {
                    r.overrideFolder = normalized;
                    count += 1;
                }
            });
            renderPickerTable();
            renderPickerFooter();
            PBWorkbench.showToast(
                t(`Đã áp dụng thư mục "${normalized}" cho ${count} tài liệu đã chọn.`, `Applied folder "${normalized}" to ${count} selected files.`),
                'info'
            );
            return;
        }
        if (action === 'reset-overrides') {
            pickerState.files.forEach((r) => {
                if (r.selected && r.selectable) {
                    r.overrideRole = '';
                    r.overrideFolder = '';
                }
            });
            renderPickerRightMetaAndFilters();
            renderPickerTable();
            renderPickerFooter();
            return;
        }
        if (action === 'submit-import') {
            submitPickerImport();
            return;
        }
    }

    // Extension filter pill
    const extBtn = e.target.closest('[data-dsp-ext]');
    if (extBtn) {
        pickerState.extFilter = String(extBtn.dataset.dspExt || '');
        renderPickerRightMetaAndFilters();
        renderPickerTable();
        return;
    }

    // Quick scan button on directory row
    const scanDirBtn = e.target.closest('[data-dsp-scan-dir]');
    if (scanDirBtn) {
        e.stopPropagation();
        const rel = String(scanDirBtn.dataset.dspScanDir || '');
        scanPickerDirectory(rel);
        return;
    }

    // Breadcrumb click
    const crumbBtn = e.target.closest('[data-dsp-crumb]');
    if (crumbBtn) {
        const rel = String(crumbBtn.dataset.dspCrumb || '');
        browsePickerDirectory(rel);
        return;
    }

    // Directory row click -> navigate inside
    const dirRow = e.target.closest('[data-dsp-browse]');
    if (dirRow && !dirRow.classList.contains('is-disabled')) {
        const rel = String(dirRow.dataset.dspBrowse || '');
        browsePickerDirectory(rel);
    }
}

function handlePickerKeydown(e) {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const dirRow = e.target.closest('[data-dsp-browse]');
    if (!dirRow || dirRow.classList.contains('is-disabled')) return;
    if (e.target.closest('button, input, select')) return;
    e.preventDefault();
    browsePickerDirectory(String(dirRow.dataset.dspBrowse || ''));
}

function handlePickerChange(e) {
    const target = e.target;
    if (!target) return;

    if (target.id === 'dspRootSelect') {
        const rid = String(target.value || '');
        const found = pickerState.roots.find((r) => String(r.root_id) === rid);
        pickerState.activeRootId = rid;
        pickerState.activeRootLabel = found ? String(found.label || rid) : rid;
        pickerState.currentRelPath = '';
        pickerState.dirFilter = '';
        browsePickerDirectory('');
        return;
    }

    if (target.id === 'dspSaveTargetCheck') {
        pickerState.saveTarget = Boolean(target.checked);
        const nameInput = document.getElementById('dspTargetNameInput');
        if (nameInput) nameInput.disabled = !pickerState.saveTarget;
        return;
    }

    if (target.id === 'dspRecursiveCheck') {
        pickerState.recursive = Boolean(target.checked);
        return;
    }

    if (target.id === 'dspGroupFilterSelect') {
        pickerState.groupFilter = String(target.value || '');
        renderPickerTable();
        return;
    }

    if (target.id === 'dspSyncFilterSelect') {
        pickerState.syncFilter = String(target.value || '');
        renderPickerTable();
        return;
    }

    if (target.id === 'dspSubfolderSelect') {
        pickerState.subfolderSelectValue = String(target.value || '');
        return;
    }

    if (target.id === 'dspFolderModeSelect') {
        pickerState.folderMode = String(target.value || 'taxonomy');
        renderPickerRightMetaAndFilters();
        renderPickerTable();
        return;
    }

    if (target.id === 'dspScopeSelect') {
        pickerState.scope = String(target.value || 'source');
        return;
    }

    if (target.id === 'dspSelectAllHeader') {
        const checked = Boolean(target.checked);
        getFilteredFiles().forEach((r) => {
            if (r.selectable) r.selected = checked;
        });
        renderPickerTable();
        renderPickerFooter();
        return;
    }

    if (target.dataset.dspFileCheck !== undefined) {
        const idx = Number(target.dataset.dspFileCheck);
        const row = pickerState.files[idx];
        if (row && row.selectable) {
            row.selected = Boolean(target.checked);
            const tr = target.closest('tr');
            if (tr) tr.classList.toggle('is-selected', row.selected);
            renderPickerFooter();
        }
        return;
    }

    if (target.dataset.dspRowRole !== undefined) {
        const idx = Number(target.dataset.dspRowRole);
        const row = pickerState.files[idx];
        if (row) {
            const newRole = String(target.value || '').trim().toLowerCase();
            row.overrideRole = newRole === row.suggestedDocRole ? '' : newRole;
            renderPickerRightMetaAndFilters();
            renderPickerTable();
        }
        return;
    }

    if (target.dataset.dspRowFolder !== undefined) {
        const idx = Number(target.dataset.dspRowFolder);
        const row = pickerState.files[idx];
        if (row) {
            const normalized = normalizeVirtualFolderPath(target.value);
            target.value = normalized;
            row.overrideFolder = normalized;
            renderPickerTable();
        }
    }
}

function handlePickerInput(e) {
    const target = e.target;
    if (!target) return;

    if (target.id === 'dspTargetNameInput') {
        pickerState.targetName = String(target.value || '');
        return;
    }

    if (target.id === 'dspDirFilterInput') {
        pickerState.dirFilter = String(target.value || '');
        renderPickerLeftPane();
        return;
    }

    if (target.id === 'dspSearchInput') {
        pickerState.searchQuery = String(target.value || '');
        renderPickerTable();
        return;
    }

    if (target.id === 'dspTargetFolderInput') {
        pickerState.targetFolderPath = String(target.value || '/');
        if (pickerState.folderMode !== 'taxonomy') {
            renderPickerTable();
        }
    }
}

/**
 * Open the 2-Column Server Document Picker `<dialog>` modal.
 */
export async function openServerDocPickerModal(opts = {}) {
    const ctx = typeof PBWorkbench.getContext === 'function' ? PBWorkbench.getContext() : {};
    const targetProjectId = String(opts.projectId || ctx.projectId || 'default').trim() || 'default';
    if (!checkCapabilityWarning('docs:import_server', targetProjectId)) return null;

    const taxonomy = await resolveTaxonomy(opts.taxonomy);
    resetPickerState(opts, taxonomy);

    const dialog = ensurePickerDialog();
    if (!dialog) return null;

    renderPickerShell(dialog);
    renderPickerLeftPane();
    renderPickerRightMetaAndFilters();
    renderPickerDryRunSlot();
    renderPickerLiveBuildSlot();
    renderPickerResultBanner();
    renderPickerTable();
    renderPickerFooter();

    if (!dialog.open) {
        dialog.showModal();
    }

    await loadPickerRoots();
    return dialog;
}

// ===========================================================================
// MODAL 2: Dual Folder Scaffold Modal (Virtual + Optional Physical on Disk)
// ===========================================================================

const scaffoldState = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    taxonomy: null,
    onComplete: null,

    selectedGroups: new Set(),
    subModulesRaw: '',
    createPhysical: false,

    roots: [],
    activeRootId: '',
    activeRootLabel: '',
    currentRelPath: '',
    parentRelPath: null,
    breadcrumbs: [],
    directories: [],
    unconfigured: false,
    unconfiguredMessage: '',
    unbound: false,
    unboundMessage: '',
    loadingRoots: false,
    loadingBrowse: false,
    browseError: '',

    submitting: false,
    submitError: '',
    result: null
};

function resetScaffoldState(opts, taxonomy) {
    const ctx = typeof PBWorkbench.getContext === 'function' ? PBWorkbench.getContext() : {};
    scaffoldState.projectId = String(opts.projectId || ctx.projectId || 'default').trim() || 'default';
    scaffoldState.sourceId = opts.sourceId !== undefined && opts.sourceId !== null ? String(opts.sourceId).trim() : String(ctx.sourceId || '').trim();
    scaffoldState.branch = String(opts.branch || ctx.branch || 'main').trim() || 'main';
    scaffoldState.taxonomy = taxonomy;
    scaffoldState.onComplete = typeof opts.onComplete === 'function' ? opts.onComplete : null;

    // Default: all 11 standard groups checked
    scaffoldState.selectedGroups = new Set(taxonomy.groups.map((g) => g.id));
    scaffoldState.subModulesRaw = '';
    scaffoldState.createPhysical = false;

    scaffoldState.roots = [];
    scaffoldState.activeRootId = '';
    scaffoldState.activeRootLabel = '';
    scaffoldState.currentRelPath = '';
    scaffoldState.parentRelPath = null;
    scaffoldState.breadcrumbs = [];
    scaffoldState.directories = [];
    scaffoldState.unconfigured = false;
    scaffoldState.unconfiguredMessage = '';
    scaffoldState.unbound = false;
    scaffoldState.unboundMessage = '';
    scaffoldState.loadingRoots = false;
    scaffoldState.loadingBrowse = false;
    scaffoldState.browseError = '';

    scaffoldState.submitting = false;
    scaffoldState.submitError = '';
    scaffoldState.result = null;
}

function parseSubModules(raw) {
    const tokens = String(raw || '')
        .split(/[,\n]+/)
        .map((s) => s.trim())
        .filter(Boolean);
    const valid = [];
    const invalid = [];
    const seen = new Set();
    tokens.forEach((tok) => {
        if (SUB_MODULE_SLUG_RE.test(tok)) {
            if (!seen.has(tok)) {
                seen.add(tok);
                valid.push(tok);
            }
        } else {
            invalid.push(tok);
        }
    });
    return { valid, invalid };
}

function ensureScaffoldDialog() {
    if (typeof document === 'undefined') return null;
    ensureDocServerPickerStyles();
    let dialog = document.getElementById(SCAFFOLD_DIALOG_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = SCAFFOLD_DIALOG_ID;
        dialog.className = 'dsp-modal dsp-scaffold-modal';
        dialog.setAttribute('aria-labelledby', 'dspScaffoldTitle');
        dialog.setAttribute('closedby', 'any');
        document.body.appendChild(dialog);
    }

    if (!dialog.dataset.dspBound) {
        dialog.dataset.dspBound = '1';
        attachClosedByFallback(dialog);
        dialog.addEventListener('close', () => {
            dialog.returnValue = '';
        });
        dialog.addEventListener('click', handleScaffoldClick);
        dialog.addEventListener('keydown', handleScaffoldKeydown);
        dialog.addEventListener('change', handleScaffoldChange);
        dialog.addEventListener('input', handleScaffoldInput);
    }
    return dialog;
}

function renderScaffoldShell(dialog) {
    const sourceBadge = scaffoldState.sourceId
        ? `<span class="dsp-ctx-pill">source: ${esc(scaffoldState.sourceId)}</span>`
        : '';

    dialog.innerHTML = `
        <div class="dsp-header">
            <div class="dsp-title-wrap">
                <h1 id="dspScaffoldTitle" class="dsp-title">
                    ${ICONS.tree}
                    <span>${esc(t('Khởi tạo cây thư mục chuẩn 11 nhóm SDLC/ODC', 'Scaffold 11 Standard SDLC/ODC Folders'))}</span>
                </h1>
                <p class="dsp-subtitle">
                    <span>${esc(t('Tạo thư mục ảo trong Document Hub và tùy chọn tạo đồng thời thư mục vật lý an toàn trên ổ đĩa Server.', 'Create virtual folders in Document Hub and optionally scaffold matching physical directories inside the allowlisted workspace.'))}</span>
                    <span class="dsp-ctx-pill">project: ${esc(scaffoldState.projectId)}</span>
                    <span class="dsp-ctx-pill">branch: ${esc(scaffoldState.branch)}</span>
                    ${sourceBadge}
                </p>
            </div>
            <button type="button" class="dsp-close-btn" data-dsp-scaffold-action="close-scaffold" aria-label="${esc(t('Đóng', 'Close'))}">
                ${ICONS.close}
            </button>
        </div>

        <div class="dsp-scaffold-body">
            <section class="dsp-section">
                <div class="dsp-section-header">
                    <h2 class="dsp-section-title" id="dspScaffoldGroupHeading"></h2>
                    <div class="dsp-quick-actions">
                        <button type="button" class="dsp-btn dsp-btn-secondary dsp-btn-xs" data-dsp-scaffold-action="select-all-groups">
                            ${esc(t('Chọn tất cả (11)', 'Select All (11)'))}
                        </button>
                        <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-scaffold-action="deselect-all-groups">
                            ${esc(t('Bỏ chọn tất cả', 'Deselect All'))}
                        </button>
                    </div>
                </div>
                <div id="dspScaffoldGroupGrid" class="dsp-group-grid"></div>
            </section>

            <section class="dsp-section">
                <label for="dspSubModulesInput" class="dsp-section-title">
                    ${esc(t('Tên phân hệ con tùy chọn (Sub-module, cách nhau bởi dấu phẩy)', 'Optional Sub-module Names (comma-separated)'))}
                </label>
                <input type="text" id="dspSubModulesInput" class="dsp-input dsp-input-mono"
                    placeholder="${esc(t('Ví dụ: web-frontend, billing-api', 'e.g. web-frontend, billing-api'))}"
                    value="${esc(scaffoldState.subModulesRaw)}">
                <div id="dspSubModulesHint" class="dsp-hint"></div>
            </section>

            <section class="dsp-physical-box">
                <label class="dsp-physical-toggle">
                    <input type="checkbox" id="dspCreatePhysicalCheck" class="dsp-checkbox" ${scaffoldState.createPhysical ? 'checked' : ''}>
                    <span>${esc(t('Tạo đồng thời thư mục vật lý trên ổ đĩa Server', 'Also create physical folders on Server disk'))}</span>
                </label>
                <div class="dsp-hint">
                    ${esc(t(
                        'Chỉ được phép tạo bên trong Workspace Root đã cấp phép (workspace_guard). Không bao giờ ghi đè hay xóa tệp hiện có.',
                        'Strictly restricted inside the allowlisted Workspace Root. Never overwrites or deletes existing files.'
                    ))}
                </div>
                <div id="dspPhysicalBrowserSlot" class="dsp-physical-browser" hidden></div>
            </section>

            <section class="dsp-section">
                <div class="dsp-section-header">
                    <h2 class="dsp-section-title">${esc(t('Xem trước cây thư mục sẽ khởi tạo', 'Preview of Folders to Scaffold'))}</h2>
                    <span id="dspPreviewCount" class="dsp-badge dsp-badge-neutral"></span>
                </div>
                <div id="dspScaffoldPreviewBox" class="dsp-preview-box"></div>
            </section>

            <div id="dspScaffoldResultSlot"></div>
        </div>

        <div class="dsp-footer">
            <div id="dspScaffoldFooterSummary" class="dsp-footer-summary"></div>
            <div class="dsp-footer-actions">
                <button type="button" class="dsp-btn dsp-btn-secondary" data-dsp-scaffold-action="close-scaffold">
                    ${esc(t('Đóng', 'Close'))}
                </button>
                <button type="button" id="dspScaffoldSubmitBtn" class="dsp-btn dsp-btn-primary" data-dsp-scaffold-action="submit-scaffold">
                    ${esc(t('Khởi tạo cây thư mục', 'Scaffold Folders'))}
                </button>
            </div>
        </div>
    `;
}

function renderScaffoldGroups() {
    const dialog = document.getElementById(SCAFFOLD_DIALOG_ID);
    if (!dialog) return;
    const grid = dialog.querySelector('#dspScaffoldGroupGrid');
    const heading = dialog.querySelector('#dspScaffoldGroupHeading');
    const locale = getLocale();
    const total = scaffoldState.taxonomy.groups.length;
    const selected = scaffoldState.selectedGroups.size;

    if (heading) {
        heading.textContent = t(
            `Chọn nhóm thư mục chuẩn (${selected}/${total})`,
            `Select Standard Folder Groups (${selected}/${total})`
        );
    }

    if (!grid) return;
    grid.innerHTML = scaffoldState.taxonomy.groups.map((g) => {
        const checked = scaffoldState.selectedGroups.has(g.id);
        const label = locale === 'en' ? g.label_en : g.label_vi;
        const roleCount = g.roles.length;
        return `
            <label class="dsp-group-card${checked ? ' is-checked' : ''}">
                <input type="checkbox" class="dsp-checkbox" data-dsp-scaffold-group="${esc(g.id)}" ${checked ? 'checked' : ''}>
                <span class="dsp-group-card-info">
                    <span class="dsp-group-folder">${esc(g.folder_path)}</span>
                    <span class="dsp-group-label">${esc(label)} · ${roleCount} ${esc(t('loại', 'types'))}</span>
                </span>
            </label>
        `;
    }).join('');
}

function renderScaffoldPhysicalBrowser() {
    const dialog = document.getElementById(SCAFFOLD_DIALOG_ID);
    if (!dialog) return;
    const slot = dialog.querySelector('#dspPhysicalBrowserSlot');
    if (!slot) return;

    slot.hidden = !scaffoldState.createPhysical;
    if (!scaffoldState.createPhysical) return;

    if (scaffoldState.unconfigured) {
        slot.innerHTML = renderUnconfiguredNoticeHtml(scaffoldState.unconfiguredMessage);
        return;
    }

    if (scaffoldState.unbound) {
        slot.innerHTML = renderUnboundNoticeHtml(scaffoldState.unboundMessage);
        return;
    }

    if (scaffoldState.loadingRoots) {
        slot.innerHTML = `
            <div class="dsp-empty" style="padding:1rem;">
                <span class="dsp-spinner" aria-hidden="true"></span>
                <span>${esc(t('Đang tải Workspace Roots...', 'Loading workspace roots...'))}</span>
            </div>
        `;
        return;
    }

    const rootOptions = scaffoldState.roots.map((r) => {
        const rid = String(r.root_id || '');
        const label = String(r.label || rid);
        const sel = rid === scaffoldState.activeRootId ? ' selected' : '';
        return `<option value="${esc(rid)}"${sel}>${esc(label)}${r.is_primary ? ` (${esc(t('Mặc định', 'Primary'))})` : ''}</option>`;
    }).join('');

    const crumbs = scaffoldState.breadcrumbs.length > 0
        ? scaffoldState.breadcrumbs
        : [{ label: scaffoldState.activeRootLabel || scaffoldState.activeRootId || 'workspace', rel_path: '' }];

    const crumbsHtml = crumbs.map((c, idx) => {
        const isLast = idx === crumbs.length - 1;
        const sep = idx > 0 ? '<span class="dsp-crumb-sep" aria-hidden="true">/</span>' : '';
        if (isLast) {
            return `${sep}<span class="dsp-crumb is-current">${esc(c.label || '')}</span>`;
        }
        return `${sep}<button type="button" class="dsp-crumb" data-dsp-phys-crumb="${esc(c.rel_path || '')}">${esc(c.label || '')}</button>`;
    }).join('');

    let dirContent = '';
    if (scaffoldState.loadingBrowse) {
        dirContent = `<div class="dsp-empty" style="padding:0.8rem;"><span class="dsp-spinner" aria-hidden="true"></span><span>${esc(t('Đang đọc thư mục...', 'Loading directories...'))}</span></div>`;
    } else if (scaffoldState.browseError) {
        dirContent = `<div class="dsp-banner dsp-banner-error" style="margin:0.5rem;">${esc(scaffoldState.browseError)}</div>`;
    } else {
        const rows = [];
        if (scaffoldState.parentRelPath !== null && scaffoldState.parentRelPath !== undefined && scaffoldState.currentRelPath !== '') {
            rows.push(`
                <div class="dsp-dir-row" data-dsp-phys-browse="${esc(scaffoldState.parentRelPath)}" role="button" tabindex="0">
                    ${ICONS.folderUp}
                    <span class="dsp-dir-name">.. (${esc(t('Thư mục cha', 'Parent'))})</span>
                </div>
            `);
        }
        scaffoldState.directories.forEach((dir) => {
            const rel = String(dir.rel_path || '');
            const name = String(dir.name || rel);
            const isSymlink = Boolean(dir.is_symlink || dir.selectable === false);
            rows.push(`
                <div class="dsp-dir-row${isSymlink ? ' is-disabled' : ''}"
                     ${isSymlink ? '' : `data-dsp-phys-browse="${esc(rel)}" role="button" tabindex="0"`}>
                    ${ICONS.folder}
                    <span class="dsp-dir-name" title="${esc(rel)}">${esc(name)}</span>
                    ${isSymlink ? `<span class="dsp-badge dsp-badge-danger">${esc(t('Symlink bị chặn', 'Blocked'))}</span>` : ''}
                </div>
            `);
        });
        dirContent = rows.length > 0
            ? rows.join('')
            : `<div class="dsp-empty" style="padding:0.8rem;"><span>${esc(t('Không có thư mục con. Cây thư mục sẽ được tạo ngay trong thư mục đang chọn.', 'No subdirectories. Folders will be created directly inside the selected folder.'))}</span></div>`;
    }

    const selectedDisplay = `${scaffoldState.activeRootLabel || scaffoldState.activeRootId}/${scaffoldState.currentRelPath || ''}`.replace(/\/+$/, '') || '/';

    slot.innerHTML = `
        <div class="dsp-root-row">
            <select id="dspScaffoldRootSelect" class="dsp-select" aria-label="${esc(t('Workspace Root vật lý', 'Physical Workspace Root'))}">
                ${rootOptions || `<option value="">${esc(t('Không có Workspace Root', 'No roots'))}</option>`}
            </select>
            <button type="button" class="dsp-btn dsp-btn-ghost dsp-btn-xs" data-dsp-scaffold-action="reload-phys-roots">
                ${esc(t('Tải lại', 'Reload'))}
            </button>
        </div>
        <nav class="dsp-breadcrumb" aria-label="${esc(t('Thư mục cha trên Server', 'Server parent folder'))}">${crumbsHtml}</nav>
        <div class="dsp-dir-list dsp-physical-dir-list">${dirContent}</div>
        <div class="dsp-hint">
            ${esc(t('Thư mục cha vật lý đã chọn:', 'Selected physical parent directory:'))}
            <code>${esc(selectedDisplay)}</code>
        </div>
    `;
}

function renderScaffoldPreviewAndFooter() {
    const dialog = document.getElementById(SCAFFOLD_DIALOG_ID);
    if (!dialog) return;

    const hintEl = dialog.querySelector('#dspSubModulesHint');
    const previewBox = dialog.querySelector('#dspScaffoldPreviewBox');
    const previewCount = dialog.querySelector('#dspPreviewCount');
    const footerSummary = dialog.querySelector('#dspScaffoldFooterSummary');
    const submitBtn = dialog.querySelector('#dspScaffoldSubmitBtn');

    const { valid: subModules, invalid: invalidSubs } = parseSubModules(scaffoldState.subModulesRaw);

    if (hintEl) {
        if (invalidSubs.length > 0) {
            hintEl.className = 'dsp-hint is-error';
            hintEl.textContent = t(
                `Tên sub-module không hợp lệ (chỉ cho phép chữ, số, ".", "_", "-"): ${invalidSubs.join(', ')}`,
                `Invalid sub-module slug(s) (alphanumeric, ".", "_", "-" only): ${invalidSubs.join(', ')}`
            );
        } else {
            hintEl.className = 'dsp-hint';
            hintEl.textContent = t(
                'Để trống nếu chỉ muốn tạo thư mục cấp nhóm chuẩn (/01-requirements.. /11-general).',
                'Leave blank to scaffold only the standard top-level group folders.'
            );
        }
    }

    const orderedSelected = scaffoldState.taxonomy.groups.filter((g) => scaffoldState.selectedGroups.has(g.id));
    const virtualPaths = [];
    orderedSelected.forEach((g) => {
        virtualPaths.push(g.folder_path);
        subModules.forEach((sub) => {
            virtualPaths.push(`${g.folder_path}/${sub}`);
        });
    });

    if (previewCount) {
        previewCount.textContent = `${virtualPaths.length} ${t('thư mục', 'folders')}`;
    }

    if (previewBox) {
        if (virtualPaths.length === 0) {
            previewBox.innerHTML = `<span>${esc(t('Chưa chọn nhóm thư mục nào.', 'No folder groups selected.'))}</span>`;
        } else {
            const physPrefix = scaffoldState.createPhysical && !scaffoldState.unconfigured && scaffoldState.activeRootId
                ? `${scaffoldState.activeRootLabel || scaffoldState.activeRootId}/${scaffoldState.currentRelPath ? `${scaffoldState.currentRelPath}/` : ''}`
                : '';
            const itemsHtml = virtualPaths.map((vp) => {
                const physPart = physPrefix
                    ? ` <span style="color:var(--dsp-accent);">→ [disk] ${esc(physPrefix + vp.replace(/^\//, ''))}</span>`
                    : '';
                return `<li>${esc(vp)}${physPart}</li>`;
            }).join('');
            previewBox.innerHTML = `<ul>${itemsHtml}</ul>`;
        }
    }

    const physicalBlocked = scaffoldState.createPhysical && (scaffoldState.unconfigured || scaffoldState.unbound || !scaffoldState.activeRootId);
    const canSubmit = !scaffoldState.submitting
        && orderedSelected.length > 0
        && invalidSubs.length === 0
        && !physicalBlocked;

    if (footerSummary) {
        footerSummary.innerHTML = `
            <strong>${orderedSelected.length} ${esc(t('nhóm', 'groups'))}</strong>
            <span>·</span>
            <span>${virtualPaths.length} ${esc(t('thư mục ảo', 'virtual folders'))}</span>
            ${scaffoldState.createPhysical
                ? `<span>·</span><span class="dsp-badge ${physicalBlocked ? 'dsp-badge-danger' : 'dsp-badge-new'}">${esc(physicalBlocked
                    ? t('Thiếu Workspace Root vật lý', 'Physical root unavailable')
                    : t('Kèm thư mục vật lý trên Server', '+ Physical disk folders'))}</span>`
                : ''}
        `;
    }

    if (submitBtn) {
        submitBtn.disabled = !canSubmit;
        submitBtn.innerHTML = scaffoldState.submitting
            ? `<span class="dsp-spinner" aria-hidden="true"></span><span>${esc(t('Đang khởi tạo...', 'Scaffolding...'))}</span>`
            : `<span>${esc(t('Khởi tạo cây thư mục', 'Scaffold Folders'))}</span>`;
    }
}

function renderScaffoldResult() {
    const dialog = document.getElementById(SCAFFOLD_DIALOG_ID);
    if (!dialog) return;
    const slot = dialog.querySelector('#dspScaffoldResultSlot');
    if (!slot) return;

    if (scaffoldState.submitError) {
        slot.innerHTML = `<div class="dsp-banner dsp-banner-error" role="alert">${esc(scaffoldState.submitError)}</div>`;
        return;
    }

    const res = scaffoldState.result;
    if (!res) {
        slot.innerHTML = '';
        return;
    }

    const createdVirt = Array.isArray(res.created_virtual) ? res.created_virtual : [];
    const existingVirt = Array.isArray(res.existing_virtual) ? res.existing_virtual : [];
    const createdPhys = Array.isArray(res.created_physical) ? res.created_physical : [];
    const existingPhys = Array.isArray(res.existing_physical) ? res.existing_physical : [];

    slot.innerHTML = `
        <div class="dsp-banner dsp-banner-success" role="status">
            <strong>${esc(t('Khởi tạo cây thư mục hoàn tất!', 'Folder scaffolding completed!'))}</strong>
            <div class="dsp-result-kpis">
                <span class="dsp-kpi-chip is-success">${esc(t('Thư mục ảo mới', 'Virtual Created'))}: ${createdVirt.length}</span>
                <span class="dsp-kpi-chip">${esc(t('Thư mục ảo đã có', 'Virtual Existing'))}: ${existingVirt.length}</span>
                ${(createdPhys.length > 0 || existingPhys.length > 0 || scaffoldState.createPhysical)
                    ? `
                        <span class="dsp-kpi-chip is-info">${esc(t('Thư mục vật lý mới', 'Physical Created'))}: ${createdPhys.length}</span>
                        <span class="dsp-kpi-chip">${esc(t('Thư mục vật lý đã có', 'Physical Existing'))}: ${existingPhys.length}</span>
                    `
                    : ''}
            </div>
        </div>
    `;
}

async function loadScaffoldRoots() {
    scaffoldState.loadingRoots = true;
    scaffoldState.unconfigured = false;
    scaffoldState.unconfiguredMessage = '';
    scaffoldState.unbound = false;
    scaffoldState.unboundMessage = '';
    scaffoldState.browseError = '';
    renderScaffoldPhysicalBrowser();
    renderScaffoldPreviewAndFooter();

    try {
        const qs = new URLSearchParams({ project_id: scaffoldState.projectId });
        const data = await PBWorkbench.apiJson(`/sources/workspace/roots?${qs.toString()}`);
        const roots = Array.isArray(data?.roots) ? data.roots : [];
        scaffoldState.roots = roots;
        if (roots.length > 0) {
            const primary = roots.find((r) => r.is_primary) || roots[0];
            scaffoldState.activeRootId = String(primary.root_id || '');
            scaffoldState.activeRootLabel = String(primary.label || primary.root_id || '');
            scaffoldState.loadingRoots = false;
            await browseScaffoldDirectory('');
            return;
        }
        scaffoldState.unconfigured = true;
        scaffoldState.unconfiguredMessage = t('Không tìm thấy Workspace Root nào được cấp phép.', 'No allowlisted workspace roots configured.');
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnconfigured) {
            scaffoldState.unconfigured = true;
            scaffoldState.unconfiguredMessage = info.message;
        } else if (info.isUnbound) {
            scaffoldState.unbound = true;
            scaffoldState.unboundMessage = info.message;
        } else {
            scaffoldState.browseError = info.message;
        }
    } finally {
        scaffoldState.loadingRoots = false;
        renderScaffoldPhysicalBrowser();
        renderScaffoldPreviewAndFooter();
    }
}

async function browseScaffoldDirectory(relPath = '') {
    if (!scaffoldState.activeRootId || scaffoldState.unconfigured || scaffoldState.unbound) return;
    scaffoldState.loadingBrowse = true;
    scaffoldState.browseError = '';
    renderScaffoldPhysicalBrowser();

    try {
        const qs = new URLSearchParams({
            root_id: scaffoldState.activeRootId,
            rel_path: String(relPath || ''),
            project_id: scaffoldState.projectId,
            include_files: 'false'
        });
        const data = await PBWorkbench.apiJson(`/sources/workspace/browse?${qs.toString()}`);
        scaffoldState.currentRelPath = String(data?.rel_path || '');
        scaffoldState.parentRelPath = data?.parent_rel_path !== undefined ? data.parent_rel_path : null;
        scaffoldState.activeRootLabel = String(data?.root_label || scaffoldState.activeRootLabel || scaffoldState.activeRootId);
        scaffoldState.breadcrumbs = Array.isArray(data?.breadcrumbs) ? data.breadcrumbs : [];
        scaffoldState.directories = Array.isArray(data?.directories)
            ? data.directories
            : (Array.isArray(data?.entries) ? data.entries : []);
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnconfigured) {
            scaffoldState.unconfigured = true;
            scaffoldState.unconfiguredMessage = info.message;
        } else if (info.isUnbound) {
            scaffoldState.unbound = true;
            scaffoldState.unboundMessage = info.message;
        } else {
            scaffoldState.browseError = info.message;
        }
    } finally {
        scaffoldState.loadingBrowse = false;
        renderScaffoldPhysicalBrowser();
        renderScaffoldPreviewAndFooter();
    }
}

async function submitScaffoldRequest() {
    if (scaffoldState.submitting) return;
    const { valid: subModules, invalid: invalidSubs } = parseSubModules(scaffoldState.subModulesRaw);
    if (invalidSubs.length > 0 || scaffoldState.selectedGroups.size === 0) return;

    scaffoldState.submitting = true;
    scaffoldState.submitError = '';
    scaffoldState.result = null;
    renderScaffoldResult();
    renderScaffoldPreviewAndFooter();

    const groups = scaffoldState.taxonomy.groups
        .filter((g) => scaffoldState.selectedGroups.has(g.id))
        .map((g) => g.id);

    const payload = {
        project_id: scaffoldState.projectId,
        branch: scaffoldState.branch,
        source_id: scaffoldState.sourceId || null,
        groups,
        sub_modules: subModules,
        create_physical: Boolean(scaffoldState.createPhysical),
        root_id: scaffoldState.createPhysical ? (scaffoldState.activeRootId || null) : null,
        rel_path: scaffoldState.createPhysical ? scaffoldState.currentRelPath : null
    };

    try {
        const res = await PBWorkbench.apiJson('/sources/folders/scaffold', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        scaffoldState.result = res;

        const virtCreated = Array.isArray(res?.created_virtual) ? res.created_virtual.length : 0;
        const physCreated = Array.isArray(res?.created_physical) ? res.created_physical.length : 0;
        PBWorkbench.showToast(
            t(
                `Đã tạo ${virtCreated} thư mục ảo${scaffoldState.createPhysical ? ` và ${physCreated} thư mục vật lý` : ''}.`,
                `Created ${virtCreated} virtual folder(s)${scaffoldState.createPhysical ? ` and ${physCreated} physical folder(s)` : ''}.`
            ),
            'success'
        );

        if (typeof scaffoldState.onComplete === 'function') {
            try {
                scaffoldState.onComplete(res);
            } catch (_) {
                // Keep modal resilient
            }
        }
    } catch (err) {
        const info = await parseApiError(err);
        if (info.isUnbound) {
            scaffoldState.unbound = true;
            scaffoldState.unboundMessage = info.message;
            renderScaffoldPhysicalBrowser();
        }
        scaffoldState.submitError = info.message;
        PBWorkbench.showToast(info.message, info.isUnbound ? 'warning' : 'error');
    } finally {
        scaffoldState.submitting = false;
        renderScaffoldResult();
        renderScaffoldPreviewAndFooter();
    }
}

function handleScaffoldClick(e) {
    const dialog = document.getElementById(SCAFFOLD_DIALOG_ID);
    if (!dialog) return;

    const actionEl = e.target.closest('[data-dsp-scaffold-action]');
    if (actionEl) {
        const action = actionEl.dataset.dspScaffoldAction;
        if (action === 'close-scaffold') {
            dialog.close('cancel');
            return;
        }
        if (action === 'select-all-groups') {
            scaffoldState.selectedGroups = new Set(scaffoldState.taxonomy.groups.map((g) => g.id));
            renderScaffoldGroups();
            renderScaffoldPreviewAndFooter();
            return;
        }
        if (action === 'deselect-all-groups') {
            scaffoldState.selectedGroups.clear();
            renderScaffoldGroups();
            renderScaffoldPreviewAndFooter();
            return;
        }
        if (action === 'reload-phys-roots') {
            loadScaffoldRoots();
            return;
        }
        if (action === 'submit-scaffold') {
            submitScaffoldRequest();
            return;
        }
    }

    const physCrumb = e.target.closest('[data-dsp-phys-crumb]');
    if (physCrumb) {
        browseScaffoldDirectory(String(physCrumb.dataset.dspPhysCrumb || ''));
        return;
    }

    const physDir = e.target.closest('[data-dsp-phys-browse]');
    if (physDir && !physDir.classList.contains('is-disabled')) {
        browseScaffoldDirectory(String(physDir.dataset.dspPhysBrowse || ''));
    }
}

function handleScaffoldKeydown(e) {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const physDir = e.target.closest('[data-dsp-phys-browse]');
    if (!physDir || physDir.classList.contains('is-disabled')) return;
    if (e.target.closest('button, input, select')) return;
    e.preventDefault();
    browseScaffoldDirectory(String(physDir.dataset.dspPhysBrowse || ''));
}

function handleScaffoldChange(e) {
    const target = e.target;
    if (!target) return;

    if (target.dataset.dspScaffoldGroup !== undefined) {
        const gid = String(target.dataset.dspScaffoldGroup);
        if (target.checked) scaffoldState.selectedGroups.add(gid);
        else scaffoldState.selectedGroups.delete(gid);
        const card = target.closest('.dsp-group-card');
        if (card) card.classList.toggle('is-checked', target.checked);
        const heading = document.getElementById('dspScaffoldGroupHeading');
        if (heading) {
            heading.textContent = t(
                `Chọn nhóm thư mục chuẩn (${scaffoldState.selectedGroups.size}/${scaffoldState.taxonomy.groups.length})`,
                `Select Standard Folder Groups (${scaffoldState.selectedGroups.size}/${scaffoldState.taxonomy.groups.length})`
            );
        }
        renderScaffoldPreviewAndFooter();
        return;
    }

    if (target.id === 'dspCreatePhysicalCheck') {
        scaffoldState.createPhysical = Boolean(target.checked);
        renderScaffoldPhysicalBrowser();
        renderScaffoldPreviewAndFooter();
        if (scaffoldState.createPhysical && scaffoldState.roots.length === 0 && !scaffoldState.loadingRoots) {
            loadScaffoldRoots();
        }
        return;
    }

    if (target.id === 'dspScaffoldRootSelect') {
        const rid = String(target.value || '');
        const found = scaffoldState.roots.find((r) => String(r.root_id) === rid);
        scaffoldState.activeRootId = rid;
        scaffoldState.activeRootLabel = found ? String(found.label || rid) : rid;
        scaffoldState.currentRelPath = '';
        browseScaffoldDirectory('');
    }
}

function handleScaffoldInput(e) {
    const target = e.target;
    if (!target) return;
    if (target.id === 'dspSubModulesInput') {
        scaffoldState.subModulesRaw = String(target.value || '');
        renderScaffoldPreviewAndFooter();
    }
}

/**
 * Open the Dual Folder Scaffold `<dialog>` modal (Virtual + Optional Physical Disk Scaffolding).
 */
export async function openFolderScaffoldModal(opts = {}) {
    if (!checkCapabilityWarning('docs:manage_folders')) return null;

    const taxonomy = await resolveTaxonomy(opts.taxonomy);
    resetScaffoldState(opts, taxonomy);

    const dialog = ensureScaffoldDialog();
    if (!dialog) return null;

    renderScaffoldShell(dialog);
    renderScaffoldGroups();
    renderScaffoldPhysicalBrowser();
    renderScaffoldPreviewAndFooter();
    renderScaffoldResult();

    if (!dialog.open) {
        dialog.showModal();
    }
    return dialog;
}

/** Spec §6.1 alias for `openFolderScaffoldModal`. */
export const openScaffoldFoldersModal = openFolderScaffoldModal;

const PBDocServerPicker = {
    openServerDocPickerModal,
    openFolderScaffoldModal,
    openScaffoldFoldersModal,
    ensureDocServerPickerStyles,
    buildRoleSelectOptionsHtml,
    resolveDocGroupFromTaxonomy,
    DEFAULT_TAXONOMY
};

if (typeof window !== 'undefined') {
    window.PBDocServerPicker = PBDocServerPicker;
}

export default PBDocServerPicker;
