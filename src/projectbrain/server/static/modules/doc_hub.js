/**
 * ProjectBrain v3.1 — Enterprise Document Hub (`doc_hub.js`)
 *
 * Implements `/app/docs` (and `/app/docs?view=approvals` Tech Lead Approval Queue):
 * - Left sidebar folder tree (`folder_path`), faceted filters (`doc_role`, `scope`, `status`,
 *   `source_id`, `language` + stale-translation badge), and full-text History Search toggle.
 * - Document detail & safe Markdown reader (`PBWorkbench.renderSafeMarkdown` / DOMPurify) with
 *   paginated unit navigation, version dropdown, pinning selector (`resolution_mode`), and direct
 *   downloads (`Original`, `Markdown`, `DOCX with Cover Page`).
 * - Capability-gated lifecycle actions (Upload New Version with prefill + 409 Conflict handling,
 *   Batch Upload, Submit/Approve/Request Changes/Reject/Publish/Deprecate/Archive/Restore/Rollback,
 *   Edit Metadata), Unit Comments drawer (`internal` vs `client_visible`, Resolve, 1-click Promote
 *   to AI Learning Rule), Release Baselines & CR Compare drawer, Audit Log drawer, Governance Policy
 *   modal, and Side-by-Side Diff Viewer launch (`doc_diff_viewer.js`).
 */

import { PBWorkbench } from './workbench_bridge.js';
import { openDocDiffViewer } from './doc_diff_viewer.js';
import {
    openServerDocPickerModal,
    openFolderScaffoldModal,
    DEFAULT_TAXONOMY,
    buildRoleSelectOptionsHtml,
    resolveDocGroupFromTaxonomy
} from './doc_server_picker.js';
import {
    ensureDocBuildPanelStyles,
    canImportServerDocs,
    getEffectiveProjectMembershipRole as getDocPanelMembershipRole,
    renderDocBuildToolbarStrip,
    openDocBuildModal,
    triggerQuickDocSync
} from './doc_build_panel.js';

const FIXED_ROOT_FOLDER_IDS = [
    '01-requirements', '02-design', '03-architecture', '04-development',
    '05-testing-qa', '06-user-guide', '07-operations', '08-security-compliance',
    '09-project-management', '10-client-qa', '11-general'
];
const FIXED_ROOT_FOLDER_SET = new Set(FIXED_ROOT_FOLDER_IDS);
const SAFE_SUBFOLDER_SEG_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
const BIDI_CTRL_RE = /[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/;
const INVALID_FIXED_FOLDER_MSG_VI = 'Thư mục không hợp lệ: Vui lòng chọn 1 trong 11 thư mục Taxonomy cố định (/01-requirements .. /11-general).';
const UNBOUND_DISK_NOTICE_VI = 'Đã lưu vào KB (chưa đồng bộ ổ đĩa vì dự án chưa gắn Workspace).';
const UNCONFIGURED_DISK_NOTICE_VI = 'Đã lưu vào KB (chưa đồng bộ ổ đĩa vì server chưa cấu hình PB_PROJECT_WORKSPACE_ROOT).';

let docBuildStripEl = null;
let docBuildStripController = null;
let docBuildStripKey = '';

const MODAL_ID = 'docHubActionDialog';
const CROSS_PROJECT_DIALOG_ID = 'dhCrossProjectImportDialog';
const TECH_LEAD_PRIORITY_ROLES = new Set(['adr', 'architecture', 'api_contract', 'tech_spec', 'spec', 'srs', 'prd']);
const LANGUAGES = [
    { value: '', label: 'All Languages' },
    { value: 'en', label: 'English (en)' },
    { value: 'vi', label: 'Vietnamese (vi)' },
    { value: 'ja', label: 'Japanese (ja)' }
];

const esc = (v) => PBWorkbench.escapeHTML(v);
const DH_STYLE_ID = 'docHubUxStyles';

function getBridgeActiveProject() {
    try {
        if (typeof window !== 'undefined' && window.PBWorkbench && typeof window.PBWorkbench.getActiveProject === 'function') {
            const raw = window.PBWorkbench.getActiveProject();
            if (typeof raw === 'string') return raw.trim();
            if (raw && typeof raw === 'object') {
                const pid = raw.projectId || raw.baseProject || raw.id || '';
                return String(pid || '').trim();
            }
        }
    } catch (_) {
        // Ignore bridge errors.
    }
    return '';
}

function resolveDocHubProjectId(ctx = {}, searchParams = null) {
    let params = searchParams;
    if (!params && typeof window !== 'undefined' && window.location) {
        try {
            params = new URLSearchParams(window.location.search);
        } catch (_) {
            params = null;
        }
    }
    let urlProject = '';
    try {
        urlProject = String(params?.get?.('project') || '').trim();
    } catch (_) {
        urlProject = '';
    }
    let selectVal = '';
    try {
        const selectEl = typeof document !== 'undefined' ? document.getElementById('currentProject') : null;
        selectVal = selectEl ? String(selectEl.value || '').trim() : '';
    } catch (_) {
        selectVal = '';
    }
    const bridgeProject = getBridgeActiveProject();
    const ctxProject = String(ctx?.projectId || '').trim();
    const candidates = [urlProject, selectVal, bridgeProject, ctxProject].filter(Boolean);
    const nonDefault = candidates.find((pid) => pid.toLowerCase() !== 'default');
    return nonDefault || candidates[0] || 'default';
}

async function copyDocTextSafe(text, containerEl = null) {
    const str = String(text ?? '');
    try {
        if (typeof window !== 'undefined' && window.PBWorkbench && typeof window.PBWorkbench.copyText === 'function') {
            const ok = await window.PBWorkbench.copyText(str, containerEl);
            if (ok) return true;
        }
    } catch (_) {
        // Fall through to the local top-layer-safe copy fallback.
    }
    if (typeof document === 'undefined') return false;
    const host = (containerEl && containerEl.isConnected ? containerEl : null)
        || document.querySelector('dialog[open]')
        || document.body;
    if (!host) return false;
    const previousFocus = document.activeElement;
    const field = document.createElement('textarea');
    field.value = str;
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0;';
    host.appendChild(field);
    let ok = false;
    try {
        field.focus({ preventScroll: true });
        field.select();
        field.setSelectionRange(0, str.length);
        ok = document.execCommand('copy');
    } catch (_) {
        ok = false;
    } finally {
        field.remove();
        if (previousFocus && typeof previousFocus.focus === 'function' && previousFocus.isConnected) {
            try { previousFocus.focus({ preventScroll: true }); } catch (_) {}
        }
    }
    return Boolean(ok);
}

function getDocLocale() {
    const i18nLoc = (typeof window !== 'undefined' && window.PB_I18N && typeof window.PB_I18N.getLocale === 'function')
        ? window.PB_I18N.getLocale()
        : '';
    const stored = (typeof localStorage !== 'undefined') ? localStorage.getItem('pb_locale') : '';
    const raw = i18nLoc || stored || 'vi';
    return String(raw || 'vi').toLowerCase().startsWith('en') ? 'en' : 'vi';
}

const DOC_LABELS = {
    title: { vi: 'Tài liệu dự án', en: 'Project Documents' },
    segmentDocs: { vi: 'Tài liệu', en: 'Documents' },
    segmentCode: { vi: 'Mã nguồn', en: 'Codebase' },
    subtitle: { vi: 'Tài liệu có quản lý phiên bản (Spec, PRD, ADR, Runbook) cho dự án', en: 'Versioned documents (Specs, PRDs, ADRs, Runbooks) for project' },
    allSources: { vi: 'Tất cả nguồn', en: 'All Sources' },
    sourceLabel: { vi: 'Nguồn', en: 'Source' },
    branchLabel: { vi: 'Nhánh', en: 'Branch' },
    sharedDocs: { vi: 'Tài liệu dùng chung', en: 'Shared Project Docs' },
    sourceDocs: { vi: 'Tài liệu theo nguồn', en: 'Source-Scoped Docs' },
    intakeCta: { vi: '+ Nạp tri thức', en: '+ Add Knowledge' },
    refresh: { vi: 'Làm mới', en: 'Refresh' },
    governancePolicy: { vi: 'Chính sách quản trị', en: 'Governance Policy' },
    tabExplorer: { vi: 'Cây tài liệu', en: 'Repository Tree' },
    tabApprovals: { vi: 'Chờ duyệt', en: 'Approvals' },
    tabBaselines: { vi: 'Bản chuẩn', en: 'Baselines' },
    tabTrash: { vi: 'Thùng rác', en: 'Trash' },
    layerDocs: { vi: 'Tài liệu dự án (Documents)', en: 'Project Documents (Documents)' },
    layerCode: { vi: 'Mã nguồn (Codebase AST)', en: 'Codebase AST (Source Code)' },
    layerHint: { vi: 'Tài liệu nghiệp vụ & hướng dẫn nằm tại đây; Mã nguồn AST của các repo được tách riêng tại mục Mã nguồn', en: 'Business documentation & guides live here; repository Codebase AST is separated under Codebase AST.' },
    docsCount: { vi: 'tài liệu', en: 'docs' },
    intakeTitle: { vi: 'Nạp tri thức vào dự án', en: 'Add Knowledge to Project' },
    intakeSubtitle: { vi: 'Chọn cách nạp tài liệu dự án hoặc đồng bộ mã nguồn AST cho repo.', en: 'Choose how to add project documents or sync Codebase AST for a repository.' },
    intakeClose: { vi: 'Đóng', en: 'Close' },
    intakeDocTitle: { vi: 'Nạp Tài liệu dự án', en: 'Add Project Documents' },
    intakeDocDesc: { vi: 'Tài liệu nghiệp vụ, đặc tả, hướng dẫn sẽ được lập chỉ mục RAG và quản lý phiên bản trong kho tài liệu.', en: 'Business docs, specs, and guides are RAG-indexed and version-managed in the document hub.' },
    intakeUpload: { vi: 'Tải 1 tài liệu (có quản lý phiên bản)', en: 'Upload 1 document (versioned)' },
    intakeRag: { vi: 'Quét thư mục / Nhiều file RAG', en: 'Scan folder / Multi-file RAG' },
    intakeCodeTitle: { vi: 'Đồng bộ Source Code (AST)', en: 'Sync Source Code (AST)' },
    intakeCodeDesc: { vi: 'Mã nguồn được phân tích thành đồ thị AST, tách riêng khỏi tài liệu. Chạy lệnh CLI sau trên máy có repo:', en: 'Source code is parsed into an AST graph, separate from documents. Run this CLI command on the machine with the repo:' },
    intakeCopyCli: { vi: 'Sao chép lệnh CLI', en: 'Copy CLI command' },
    intakeCopied: { vi: 'Đã sao chép lệnh CLI.', en: 'CLI command copied.' },
    intakeCopyFailed: { vi: 'Không thể sao chép lệnh CLI.', en: 'Unable to copy CLI command.' },
    intakeGoSources: { vi: 'Mở Nguồn & Liên kết (Sources & Relations)', en: 'Open Sources & Relations' },
    emptySelectTitle: { vi: 'Chọn tài liệu từ cây thư mục bên trái', en: 'Select a document from the tree on the left' },
    emptyHubTitle: { vi: 'Kho tài liệu dự án đang trống', en: 'Project document hub is empty' },
    emptySelectDesc: { vi: 'Xem nội dung Markdown, so sánh phiên bản, quản lý phê duyệt hoặc trao đổi ghi chú theo từng phần.', en: 'Read Markdown, compare versions, manage approvals, or discuss section comments.' },
    emptyHubDesc: { vi: "Chưa có tài liệu nào trong dự án này. Hãy nhấn '+ Nạp tri thức' để nạp README, đặc tả hoặc PDF hướng dẫn vào kho phân tích ngầm.", en: "No documents in this project yet. Click '+ Add Knowledge' to load README, specs, or guide PDFs into the background analysis store." },
    searchPlaceholderFilter: { vi: 'Lọc theo mã, tiêu đề, người sở hữu...', en: 'Filter by key, title, owner...' },
    searchPlaceholderHistory: { vi: 'Tìm toàn văn trong mọi phiên bản...', en: 'Full-text search all versions...' },
    searchHistory: { vi: 'Tìm trong toàn bộ lịch sử phiên bản', en: 'Search full version history' },
    filterAllScopes: { vi: 'Tất cả phạm vi', en: 'All Scopes' },
    filterAllRoles: { vi: 'Tất cả loại tài liệu', en: 'All Roles' },
    filterStatusAll: { vi: 'Tất cả đang hoạt động & nháp', en: 'All Active & Draft' },
    quickAll: { vi: 'Tất cả', en: 'All' },
    quickActive: { vi: 'Đang hoạt động', en: 'Active' },
    quickDraft: { vi: 'Nháp', en: 'Draft' },
    quickInReview: { vi: 'Chờ duyệt', en: 'In Review' },
    sourceChipAll: { vi: 'Tất cả', en: 'All' },
    sourceChipShared: { vi: 'Dùng chung', en: 'Shared' },
    historyShort: { vi: 'Lịch sử', en: 'History' },
    emptyNoMatch: { vi: 'Không có tài liệu nào khớp bộ lọc hiện tại.', en: 'No documents match the active filters.' },
    emptySidebarHub: { vi: "Chưa có tài liệu nào trong dự án này. Hãy nhấn '+ Nạp tri thức' để nạp README, đặc tả hoặc PDF hướng dẫn vào kho phân tích ngầm.", en: "No documents in this project yet. Click '+ Add Knowledge' to load README, specs, or guide PDFs into the background analysis store." },
    emptyNoHistory: { vi: 'Không có kết quả lịch sử cho "{q}".', en: 'No historical unit matches for "{q}".' },
    optionalUploaders: { vi: 'Tệp tài liệu', en: 'Document file' }
};

function tr(key, vars = null) {
    const entry = DOC_LABELS[key];
    if (!entry) return key;
    const locale = getDocLocale();
    let text = locale === 'vi' ? entry.vi : entry.en;
    if (vars && typeof vars === 'object') {
        text = text.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, token) => {
            return Object.prototype.hasOwnProperty.call(vars, token) ? String(vars[token]) : match;
        });
    }
    return text;
}

function navigateToKnowledgeLayer(target) {
    if (typeof window === 'undefined') return;
    if (target === 'codebase') {
        if (typeof window.switchTab === 'function') {
            try { window.switchTab('graph'); return; } catch (_) {}
        }
        const navLink = document.querySelector('#btnTabCodeGraph, a[data-tab="codeGraphTab"], a[href^="/app/graph"]');
        if (navLink && typeof navLink.click === 'function') {
            navLink.click();
            return;
        }
        if (typeof PBWorkbench.navigateTo === 'function') {
            PBWorkbench.navigateTo('/app/graph/explorer');
            return;
        }
        if (window.history && typeof window.history.pushState === 'function') {
            window.history.pushState({}, '', '/app/graph/explorer');
            window.dispatchEvent(new Event('popstate'));
            return;
        }
        window.location.href = '/app/graph/explorer';
        return;
    }
    if (target === 'sources') {
        const navLink = document.querySelector('#btnTabSources, a[data-tab="sourcesHubTab"], a[href="/app/workspace/sources"]');
        if (navLink && typeof navLink.click === 'function') {
            navLink.click();
            return;
        }
        if (typeof PBWorkbench.navigateTo === 'function') {
            PBWorkbench.navigateTo('/app/workspace/sources');
            return;
        }
        if (window.history && typeof window.history.pushState === 'function') {
            window.history.pushState({}, '', '/app/workspace/sources');
            window.dispatchEvent(new Event('popstate'));
            return;
        }
        window.location.href = '/app/workspace/sources';
    }
}

function injectDocHubStyles() {
    if (typeof document === 'undefined' || document.getElementById(DH_STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = DH_STYLE_ID;
    style.textContent = `
        .dh-meta-card { padding: 0.8rem 1rem; gap: 0.55rem; }
        .dh-meta-facts-grid { padding: 0.45rem 0.7rem; gap: 0.45rem; }
        .dh-action-bar { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; padding-top: 0.45rem; }
        .dh-action-group { display: inline-flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }
        .dh-action-group + .dh-action-group {
            padding-left: 0.55rem;
            border-left: 1px solid var(--border-subtle);
        }
        .pb-advanced-disclosure {
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-sm);
            background: var(--bg-canvas);
            padding: 0.5rem 0.78rem;
        }
        .pb-advanced-disclosure > summary {
            cursor: pointer;
            font-size: 0.82rem;
            font-weight: 600;
            color: var(--text-muted);
            display: flex;
            align-items: center;
            justify-content: flex-start;
            gap: 0.45rem;
            list-style: none;
            user-select: none;
        }
        .pb-advanced-disclosure > summary::-webkit-details-marker { display: none; }
        .pb-advanced-disclosure > summary::before {
            content: '▸';
            display: inline-block;
            flex-shrink: 0;
            font-size: 0.85rem;
            color: var(--text-muted);
            transition: transform 0.15s ease;
        }
        .pb-advanced-disclosure[open] > summary::before { transform: rotate(90deg); color: var(--brand); }
        .pb-advanced-disclosure[open] > summary {
            color: var(--text-primary);
            margin-bottom: 0.65rem;
            padding-bottom: 0.5rem;
            border-bottom: 1px solid var(--border-subtle);
        }
        .pb-disclosure-title {
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            flex-wrap: wrap;
            min-width: 0;
        }
        .pb-disclosure-hint {
            margin-left: auto;
            font-size: 0.73rem;
            font-weight: 500;
            color: var(--text-muted);
            white-space: nowrap;
            flex-shrink: 0;
        }
        .dh-pinning-help {
            margin: 0 0 0.65rem;
            font-size: 0.78rem;
            color: var(--text-muted);
            line-height: 1.45;
        }
        .dh-pinning-disclosure .dh-pinning-grid {
            display: grid;
            grid-template-columns: minmax(210px, 1.45fr) minmax(140px, 1fr) minmax(150px, 1fr) auto;
            gap: 0.65rem;
            align-items: end;
        }
        @media (max-width: 960px) {
            .dh-pinning-disclosure .dh-pinning-grid {
                grid-template-columns: repeat(2, minmax(0, 1fr));
            }
        }
        @media (max-width: 600px) {
            .dh-pinning-disclosure .dh-pinning-grid {
                grid-template-columns: 1fr;
            }
        }
        .dh-pinning-field {
            display: flex;
            flex-direction: column;
            gap: 0.25rem;
            min-width: 0;
        }
        .dh-pinning-field label {
            font-size: 0.73rem;
            font-weight: 600;
            color: var(--text-muted);
            margin: 0;
        }
        .dh-pinning-field select,
        .dh-pinning-field input {
            width: 100%;
            height: 34px;
            padding: 0.32rem 0.55rem;
            font-size: 0.8rem;
            border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle);
            background: var(--bg-surface);
            color: var(--text-primary);
        }
        .dh-pinning-field input:disabled {
            opacity: 0.58;
            background: var(--bg-elevated);
            cursor: not-allowed;
        }
        .dh-pinning-submit-wrap {
            display: flex;
            align-items: flex-end;
        }
        .dh-pinning-submit-wrap .btn {
            height: 34px;
            white-space: nowrap;
        }
        .dh-dropzone {
            position: relative;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 0.35rem;
            padding: 1.15rem 1rem;
            border: 2px dashed var(--border-strong);
            border-radius: var(--radius-md);
            background: var(--bg-elevated);
            text-align: center;
            cursor: pointer;
            transition: border-color var(--transition), background var(--transition);
        }
        .dh-dropzone:hover,
        .dh-dropzone:focus-visible,
        .dh-dropzone.is-dragover {
            border-color: var(--brand);
            background: var(--brand-tint);
            outline: none;
        }
        .dh-dropzone.is-has-file {
            border-style: solid;
            border-color: var(--brand);
            background: var(--bg-surface);
        }
        .dh-dropzone-input {
            position: absolute;
            width: 1px;
            height: 1px;
            opacity: 0;
            overflow: hidden;
            pointer-events: none;
        }
        .dh-dropzone-icon { font-size: 1.5rem; color: var(--brand); }
        .dh-dropzone-title { font-weight: 600; font-size: 0.9rem; color: var(--text-primary); }
        .dh-dropzone-hint { font-size: 0.76rem; color: var(--text-muted); }
        .dh-dropzone-file-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            margin-top: 0.25rem;
            padding: 0.3rem 0.65rem;
            border-radius: 999px;
            background: var(--brand-tint);
            border: 1px solid var(--brand);
            font-size: 0.8rem;
            font-weight: 600;
            color: var(--text-primary);
            max-width: 100%;
        }
        .dh-dropzone-file-name {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            max-width: 320px;
        }
        .dh-onboarding-empty {
            line-height: 1.55;
            padding: 1rem 0.85rem;
            border: 1px dashed var(--border-strong);
            border-radius: var(--radius-md);
            background: var(--bg-elevated);
        }
        .dh-origin-badge {
            display: inline-flex;
            align-items: center;
            gap: 0.25rem;
            padding: 0.1rem 0.45rem;
            border-radius: 999px;
            font-size: 0.69rem;
            font-weight: 600;
            line-height: 1.3;
            white-space: nowrap;
        }
        .dh-origin-shared {
            background: rgba(99, 102, 241, 0.14);
            color: #4f46e5;
            border: 1px solid rgba(99, 102, 241, 0.32);
        }
        .dh-origin-source {
            background: rgba(13, 148, 136, 0.12);
            color: #0f766e;
            border: 1px solid rgba(13, 148, 136, 0.3);
        }
        @media (prefers-color-scheme: dark) {
            .dh-origin-shared { color: #a5b4fc; background: rgba(99, 102, 241, 0.22); }
            .dh-origin-source { color: #5eead4; background: rgba(13, 148, 136, 0.22); }
        }
        .dh-status-chips {
            display: flex;
            flex-wrap: wrap;
            gap: 0.3rem;
            margin: 0.45rem 0 0.35rem;
        }
        .dh-status-chip {
            display: inline-flex;
            align-items: center;
            gap: 0.3rem;
            padding: 0.2rem 0.5rem;
            border-radius: 999px;
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            color: var(--text-muted);
            font-size: 0.72rem;
            font-weight: 600;
            cursor: pointer;
            transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease;
        }
        .dh-status-chip:hover {
            border-color: var(--brand);
            color: var(--text-primary);
        }
        .dh-status-chip.is-active {
            background: var(--brand-tint);
            border-color: var(--brand);
            color: var(--text-primary);
        }
        .dh-draft-hint-banner {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.5rem;
            flex-wrap: wrap;
            padding: 0.45rem 0.65rem;
            margin: 0.35rem 0 0.45rem;
            border-radius: var(--radius-sm);
            background: rgba(245, 158, 11, 0.12);
            border: 1px solid rgba(245, 158, 11, 0.35);
            font-size: 0.74rem;
            color: var(--text-primary);
        }
        .dh-domain-hint {
            display: flex;
            align-items: center;
            gap: 0.5rem;
            flex-wrap: wrap;
            margin-top: 0.35rem;
            font-size: 0.77rem;
            color: var(--text-muted);
        }
        .dh-domain-hint a {
            color: var(--brand);
            font-weight: 600;
            text-decoration: none;
        }
        .dh-domain-hint a:hover { text-decoration: underline; }
        .ges-knowledge-switch {
            display: flex;
            flex-direction: column;
            gap: 0.55rem;
            padding: 0.75rem 0.95rem;
        }
        .ges-knowledge-switch-tabs {
            display: flex;
            align-items: center;
            gap: 0.45rem;
            flex-wrap: wrap;
        }
        .ges-knowledge-layer {
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            padding: 0.42rem 0.8rem;
            border-radius: var(--radius-sm, 8px);
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            color: var(--text-muted);
            font: inherit;
            font-size: 0.84rem;
            font-weight: 600;
            cursor: pointer;
        }
        .ges-knowledge-layer.is-active {
            background: var(--brand-tint);
            border-color: var(--brand);
            color: var(--text-primary);
            cursor: default;
        }
        .ges-knowledge-layer:hover {
            border-color: var(--brand);
            color: var(--text-primary);
        }
        .ges-knowledge-switch-hint {
            margin: 0;
            font-size: 0.79rem;
            color: var(--text-muted);
            line-height: 1.45;
        }
        .dh-intake-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
            gap: 0.9rem;
            margin-top: 0.75rem;
        }
        .dh-intake-card {
            display: flex;
            flex-direction: column;
            gap: 0.65rem;
            padding: 0.9rem;
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-md, 10px);
            background: var(--bg-elevated);
        }
        .dh-intake-card h4 {
            margin: 0;
            display: flex;
            align-items: center;
            gap: 0.45rem;
            font-size: 0.95rem;
        }
        .dh-intake-card .description-text {
            margin: 0;
            font-size: 0.82rem;
            line-height: 1.5;
        }
        .dh-intake-actions {
            display: flex;
            flex-direction: column;
            gap: 0.45rem;
        }
        .dh-intake-cli {
            margin: 0;
            padding: 0.65rem 0.75rem;
            border-radius: var(--radius-sm, 8px);
            border: 1px solid var(--border-subtle);
            background: var(--bg-surface);
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.76rem;
            line-height: 1.5;
            overflow-x: auto;
            white-space: pre-wrap;
            word-break: break-word;
        }
        .ges-doc-toolbar {
            display: flex;
            flex-direction: column;
            gap: 0.32rem;
            padding: 0.42rem 0.68rem;
            margin-bottom: 0.5rem;
        }
        .ges-doc-toolbar-row {
            display: flex;
            align-items: center;
            gap: 0.4rem;
            flex-wrap: wrap;
            min-width: 0;
        }
        .ges-doc-toolbar-main {
            justify-content: space-between;
        }
        .ges-doc-toolbar-left {
            display: flex;
            align-items: center;
            gap: 0.42rem;
            flex-wrap: wrap;
            min-width: 0;
        }
        .ges-doc-toolbar-title {
            margin: 0;
            font-size: 1.02rem;
            font-weight: 700;
            line-height: 1.25;
            white-space: nowrap;
        }
        .ges-doc-project-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.28rem;
            padding: 0.1rem 0.46rem;
            border-radius: 999px;
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            color: var(--text-muted);
            font-size: 0.71rem;
            font-weight: 600;
            max-width: 180px;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }
        .ges-doc-segment {
            display: inline-flex;
            align-items: center;
            padding: 2px;
            gap: 2px;
            border-radius: 8px;
            border: 1px solid var(--border-subtle);
            background: var(--bg-canvas);
        }
        .ges-doc-seg-btn {
            display: inline-flex;
            align-items: center;
            gap: 0.3rem;
            border: 0;
            background: transparent;
            color: var(--text-muted);
            font: inherit;
            font-size: 0.78rem;
            font-weight: 600;
            padding: 0.24rem 0.52rem;
            border-radius: 6px;
            cursor: pointer;
            white-space: nowrap;
        }
        .ges-doc-seg-btn:hover {
            color: var(--text-primary);
            background: var(--bg-elevated);
        }
        .ges-doc-seg-btn.is-active {
            background: var(--bg-surface);
            color: var(--text-primary);
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
            cursor: default;
        }
        .ges-doc-toolbar-actions {
            display: inline-flex;
            align-items: center;
            gap: 0.32rem;
            margin-inline-start: auto;
        }
        .ges-doc-icon-btn {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 32px;
            height: 32px;
            padding: 0;
            border-radius: 8px;
            border: 1px solid var(--border-subtle);
            background: var(--bg-elevated);
            color: var(--text-muted);
            text-decoration: none;
            cursor: pointer;
            font: inherit;
        }
        .ges-doc-icon-btn:hover {
            border-color: var(--brand);
            color: var(--brand);
            background: var(--brand-tint);
        }
        .ges-doc-toolbar-filters {
            padding-top: 0.3rem;
            border-top: 1px solid var(--border-subtle);
            gap: 0.3rem 0.45rem;
        }
        .ges-doc-toolbar-filters .ges-doc-view-tabs {
            margin: 0;
            padding: 0;
            border: 0;
            flex-wrap: nowrap;
            gap: 0.18rem;
        }
        .ges-doc-toolbar-filters .dh-view-tab {
            padding: 0.26rem 0.56rem;
            font-size: 0.78rem;
            gap: 0.3rem;
            white-space: nowrap;
        }
        .ges-doc-toolbar-filters .dh-source-filter-chips {
            margin: 0;
            flex-wrap: nowrap;
            overflow-x: auto;
            max-width: 100%;
            scrollbar-width: thin;
        }
        .ges-doc-toolbar-filters .dh-status-chip {
            padding: 0.15rem 0.46rem;
            font-size: 0.7rem;
            white-space: nowrap;
        }
        .ges-doc-strip-search {
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            margin-inline-start: auto;
            flex: 1 1 220px;
            max-width: 340px;
            min-width: 180px;
        }
        .ges-doc-strip-search .dh-search-input-wrap {
            flex: 1 1 auto;
            min-width: 0;
        }
        .ges-doc-strip-search .dh-search-input-wrap input {
            min-height: 32px;
            font-size: 0.8rem;
            padding-top: 0.25rem;
            padding-bottom: 0.25rem;
        }
        .ges-doc-strip-search .dh-history-toggle {
            white-space: nowrap;
            font-size: 0.72rem;
            margin: 0;
        }
        .ges-doc-toolbar-actions {
            flex-wrap: wrap;
        }
        .dh-group-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.24rem;
            padding: 0.1rem 0.44rem;
            border-radius: 999px;
            font-size: 0.68rem;
            font-weight: 600;
            line-height: 1.3;
            white-space: nowrap;
            background: var(--brand-tint);
            color: var(--brand);
            border: 1px solid var(--border-subtle);
        }
        .dh-group-pill[data-doc-group="10-client-qa"] {
            background: rgba(245, 158, 11, 0.14);
            color: #b45309;
            border-color: rgba(245, 158, 11, 0.35);
        }
        .dh-group-pill[data-doc-group="05-testing-qa"] {
            background: rgba(16, 185, 129, 0.14);
            color: #047857;
            border-color: rgba(16, 185, 129, 0.35);
        }
        .dh-group-pill[data-doc-group="08-security-compliance"] {
            background: rgba(239, 68, 68, 0.12);
            color: #b91c1c;
            border-color: rgba(239, 68, 68, 0.32);
        }
        @media (prefers-color-scheme: dark) {
            .dh-group-pill[data-doc-group="10-client-qa"] { color: #fbbf24; }
            .dh-group-pill[data-doc-group="05-testing-qa"] { color: #6ee7b7; }
            .dh-group-pill[data-doc-group="08-security-compliance"] { color: #fca5a5; }
        }
        .dh-folder-tree-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.4rem;
            padding: 0.3rem 0.15rem 0.25rem;
            border-bottom: 1px solid var(--border-subtle);
            margin-bottom: 0.25rem;
        }
        .dh-folder-tree-title {
            font-size: 0.72rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.03em;
            color: var(--text-muted);
        }
        .dh-folder-header-actions {
            display: inline-flex;
            align-items: center;
            gap: 0.25rem;
        }
        .dh-tree-folder-row {
            display: flex;
            align-items: center;
            gap: 0.1rem;
            border-radius: var(--radius-sm);
            min-width: 0;
        }
        .dh-tree-folder-row:hover {
            background: var(--bg-elevated);
        }
        .dh-tree-folder-row.is-active-filter {
            background: var(--brand-tint);
        }
        .dh-tree-folder-row .dh-tree-folder-btn {
            flex: 1 1 auto;
            min-width: 0;
            padding-left: 0.2rem;
            padding-right: 0.35rem;
        }
        .dh-tree-folder-row .dh-tree-folder-btn:hover {
            background: transparent;
        }
        .dh-tree-folder-row.is-active-filter .dh-tree-folder-btn {
            color: var(--brand);
            font-weight: 700;
        }
        .dh-tree-folder-label {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            min-width: 0;
        }
        .dh-tree-chevron-btn {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 20px;
            height: 24px;
            flex-shrink: 0;
            border: 0;
            background: transparent;
            color: var(--text-muted);
            cursor: pointer;
            padding: 0;
            border-radius: 4px;
        }
        .dh-tree-chevron-btn:hover {
            color: var(--text-primary);
            background: var(--bg-surface);
        }
        .dh-tree-root-btn {
            display: flex;
            align-items: center;
            gap: 0.4rem;
            width: 100%;
            border: 0;
            background: transparent;
            color: inherit;
            font: inherit;
            font-size: 0.8rem;
            font-weight: 600;
            cursor: pointer;
            text-align: left;
            padding: 0.3rem 0.45rem;
            border-radius: var(--radius-sm);
        }
        .dh-tree-root-btn:hover {
            background: var(--bg-elevated);
        }
        .dh-tree-root-btn.is-active-filter {
            background: var(--brand-tint);
            color: var(--brand);
        }
        .dh-folder-phys-badge {
            display: inline-flex;
            align-items: center;
            font-size: 0.65rem;
            color: var(--text-muted);
            opacity: 0.85;
            flex-shrink: 0;
        }
        .dh-folder-del-btn {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 22px;
            height: 22px;
            flex-shrink: 0;
            border: 0;
            background: transparent;
            color: var(--text-muted);
            border-radius: 4px;
            cursor: pointer;
            opacity: 0.65;
            margin-right: 0.15rem;
        }
        .dh-folder-del-btn:hover {
            color: var(--danger);
            background: rgba(239, 68, 68, 0.12);
            opacity: 1;
        }
        .dh-active-folder-bar {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.4rem;
            padding: 0.28rem 0.5rem;
            margin-bottom: 0.35rem;
            border-radius: var(--radius-sm);
            background: var(--brand-tint);
            border: 1px solid var(--brand);
            font-size: 0.73rem;
            color: var(--text-primary);
        }
        .dh-active-folder-path {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            min-width: 0;
        }
        .dh-create-folder-preview {
            padding: 0.45rem 0.65rem;
            border-radius: var(--radius-sm);
            background: var(--bg-elevated);
            border: 1px solid var(--border-subtle);
            font-size: 0.8rem;
        }
        .dh-phys-warn-box {
            padding: 0.5rem 0.7rem;
            border-radius: var(--radius-sm);
            background: rgba(245, 158, 11, 0.12);
            border: 1px solid rgba(245, 158, 11, 0.35);
            font-size: 0.78rem;
            line-height: 1.45;
        }
    `;
    document.head.appendChild(style);
}

function formatFileSize(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return '0 B';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function deriveTitleFromFilename(filename) {
    const raw = String(filename || '').trim();
    if (!raw) return '';
    return raw.replace(/\.[^.]+$/, '').replace(/[_]+/g, ' ').trim();
}

function notifyDocsChanged() {
    if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('pb:docs-changed'));
    }
}

let hostContainer = null;
let initialized = false;
let contextDirty = false;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    taxonomy: DEFAULT_TAXONOMY,
    taxonomyLoaded: false,
    folders: [],
    foldersLoaded: false,
    docFetchSeq: 0,
    viewMode: 'explorer', // explorer | approvals | baselines | trash
    filters: {
        scope: '',
        docGroup: '',
        docRole: '',
        status: 'all',
        sourceId: '',
        language: '',
        folderPath: '',
        q: '',
        historySearch: false
    },
    documents: [],
    historyHits: [],
    sources: [],
    branches: [],
    sharedBindings: [],
    baselines: [],
    crCompareData: null,
    selectedDocKey: null,
    selectedDocMeta: null,
    selectedSourceId: null,
    selectedBranch: null,
    selectedVersion: null,
    versions: [],
    contentData: null,
    unitOffset: 0,
    unitLimit: 50,
    readerMode: 'markdown', // markdown | units
    drawer: null, // null | comments | audit | impact | baselines
    comments: [],
    commentUnitFilter: '',
    replyToCommentId: null,
    auditData: null,
    impactData: null,
    expandedFolders: new Set(['/']),
    loadingList: false,
    loadingDetail: false,
    loadingDrawer: false,
    listError: '',
    detailError: '',
    downloadMenuOpen: false
};

function can(capability, { allowLegacyCollaborator = false } = {}) {
    const account = PBWorkbench.getAccount();
    if (!account) return false;
    if (PBWorkbench.isPortalOnly()) {
        return PBWorkbench.hasCapability(capability);
    }
    if (PBWorkbench.hasCapability(capability)) {
        return true;
    }
    if (
        allowLegacyCollaborator &&
        account.role === 'collaborator' &&
        (!Array.isArray(account.capabilities) || account.capabilities.length === 0)
    ) {
        return true;
    }
    return false;
}

function formatTs(epochOrIso) {
    if (!epochOrIso) return '—';
    const num = Number(epochOrIso);
    const dt = Number.isFinite(num) && num > 0
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(epochOrIso);
    if (Number.isNaN(dt.getTime())) return '—';
    return dt.toLocaleString();
}

function parseSupersedes(doc) {
    if (!doc) return [];
    const raw = doc.supersedes_doc_keys ?? doc.supersedes_doc_keys_json;
    if (Array.isArray(raw)) return raw.map(x => String(x || '').trim()).filter(Boolean);
    if (typeof raw === 'string' && raw.trim()) {
        try {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) return parsed.map(x => String(x || '').trim()).filter(Boolean);
        } catch (_) {
            return raw.split(',').map(x => x.trim()).filter(Boolean);
        }
    }
    return [];
}

function getCanonicalStatusInfo(doc) {
    const status = String(doc?.status || 'active').toLowerCase();
    const approval = String(doc?.approval_status || 'auto_approved').toLowerCase();

    if (status === 'archived') {
        return { label: 'Archived', cls: 'danger', approvalLabel: approval, approvalCls: 'muted' };
    }
    if (status === 'deprecated') {
        return { label: 'Deprecated', cls: 'warning', approvalLabel: approval, approvalCls: 'muted' };
    }
    if (status === 'superseded') {
        return { label: 'Superseded', cls: 'muted', approvalLabel: approval, approvalCls: 'muted' };
    }
    if (status === 'active') {
        return {
            label: 'Active',
            cls: 'success',
            approvalLabel: approval === 'auto_approved' ? 'Auto-Approved' : 'Approved',
            approvalCls: 'success'
        };
    }
    if (status === 'approved') {
        return { label: 'Approved (Unpublished)', cls: 'info', approvalLabel: 'Approved', approvalCls: 'success' };
    }
    // status === 'draft' or other
    if (approval === 'in_review') {
        return { label: 'Draft', cls: 'warning', approvalLabel: 'In Review', approvalCls: 'info' };
    }
    if (approval === 'changes_requested') {
        return { label: 'Draft', cls: 'warning', approvalLabel: 'Changes Requested', approvalCls: 'warning' };
    }
    if (approval === 'rejected') {
        return { label: 'Draft', cls: 'danger', approvalLabel: 'Rejected', approvalCls: 'danger' };
    }
    return { label: 'Draft', cls: 'warning', approvalLabel: 'Draft', approvalCls: 'muted' };
}

function normalizeFolderPath(raw) {
    let f = String(raw || '/').trim().replace(/\\/g, '/').replace(/\/+/g, '/');
    if (!f.startsWith('/')) f = '/' + f;
    if (f.length > 1 && f.endsWith('/')) f = f.slice(0, -1);
    return f || '/';
}

function matchesFolderPrefix(folderPath, prefix) {
    const rawPrefix = String(prefix || '').trim();
    if (!rawPrefix) return true;
    const p = normalizeFolderPath(rawPrefix);
    if (p === '/') return true;
    const f = normalizeFolderPath(folderPath);
    return f === p || f.startsWith(`${p}/`);
}

function getTaxonomyGroups() {
    const src = (state.taxonomy && Array.isArray(state.taxonomy.groups) && state.taxonomy.groups.length > 0)
        ? state.taxonomy
        : DEFAULT_TAXONOMY;
    return [...src.groups].sort((a, b) => Number(a.sort_order ?? 99) - Number(b.sort_order ?? 99));
}

function getTaxonomyTypes() {
    const src = (state.taxonomy && Array.isArray(state.taxonomy.types) && state.taxonomy.types.length > 0)
        ? state.taxonomy
        : DEFAULT_TAXONOMY;
    return src.types;
}

function getDocGroupMeta(groupId) {
    const gid = String(groupId || '').trim();
    return getTaxonomyGroups().find(g => g.id === gid) || null;
}

function getDocRoleMeta(roleId) {
    const rid = String(roleId || '').trim().toLowerCase();
    return getTaxonomyTypes().find(item => item.id === rid) || null;
}

function getDocGroupForDoc(doc) {
    const explicit = String(doc?.doc_group || '').trim();
    if (explicit && getDocGroupMeta(explicit)) return explicit;
    return resolveDocGroupFromTaxonomy(doc?.doc_role, state.taxonomy);
}

function getGroupIconClass(groupId) {
    const map = {
        '01-requirements': 'fa-clipboard-list',
        '02-design': 'fa-pen-ruler',
        '03-architecture': 'fa-sitemap',
        '04-development': 'fa-code',
        '05-testing-qa': 'fa-vial-circle-check',
        '06-user-guide': 'fa-book-open',
        '07-operations': 'fa-gears',
        '08-security-compliance': 'fa-shield-halved',
        '09-project-management': 'fa-list-check',
        '10-client-qa': 'fa-comments',
        '11-general': 'fa-folder'
    };
    return map[groupId] || 'fa-folder';
}

function getGroupDisplayLabel(groupId, { withNumber = false } = {}) {
    const meta = getDocGroupMeta(groupId);
    if (!meta) return groupId || '11-general';
    const isVi = getDocLocale() === 'vi';
    const text = isVi ? (meta.label_vi || meta.label_en || meta.id) : (meta.label_en || meta.id);
    if (!withNumber) return text;
    const num = String(meta.id || '').match(/^(\d{2})-/)?.[1];
    return num ? `${num}. ${text}` : text;
}

function renderDocGroupOptionsHtml(selectedGroup, { includeBlank = true, blankLabel = '' } = {}) {
    const sel = String(selectedGroup || '').trim();
    const isVi = getDocLocale() === 'vi';
    const parts = [];
    if (includeBlank) {
        parts.push(`<option value=""${!sel ? ' selected' : ''}>${esc(blankLabel || (isVi ? 'Tất cả nhóm tài liệu' : 'All Groups'))}</option>`);
    }
    getTaxonomyGroups().forEach((g) => {
        const num = String(g.id || '').match(/^(\d{2})-/)?.[1] || '';
        const text = isVi ? (g.label_vi || g.label_en || g.id) : (g.label_en || g.id);
        const label = num ? `${num}. ${text} (${g.id})` : `${text} (${g.id})`;
        parts.push(`<option value="${esc(g.id)}"${sel === g.id ? ' selected' : ''}>${esc(label)}</option>`);
    });
    return parts.join('');
}

function renderDocRoleOptionsHtml(selectedRole, { includeBlank = false, blankLabel = '', filterGroup = '' } = {}) {
    const groups = getTaxonomyGroups();
    const types = getTaxonomyTypes();
    const aliases = (state.taxonomy && state.taxonomy.aliases && typeof state.taxonomy.aliases === 'object')
        ? state.taxonomy.aliases
        : DEFAULT_TAXONOMY.aliases;
    const fg = String(filterGroup || '').trim();
    const scopedTax = fg
        ? {
            groups: groups.filter(g => g.id === fg),
            types: types.filter(item => item.group_id === fg),
            aliases
        }
        : { groups, types, aliases };
    return buildRoleSelectOptionsHtml(selectedRole, scopedTax, {
        includeBlank,
        blankLabel: blankLabel || tr('filterAllRoles')
    });
}

function buildKnownFoldersDatalistHtml(listId = 'dhKnownFoldersList') {
    const paths = new Set([
        '/',
        ...getTaxonomyGroups().map(g => g.folder_path || `/${g.id}`),
        ...(state.folders || []).map(f => normalizeFolderPath(f?.folder_path || '/'))
    ]);
    const sorted = Array.from(paths).sort((a, b) => a.localeCompare(b));
    return `<datalist id="${esc(listId)}">${sorted.map(fp => `<option value="${esc(fp)}"></option>`).join('')}</datalist>`;
}

function hasActiveDocSubFilters() {
    return Boolean(
        state.filters.q.trim() ||
        state.filters.scope ||
        state.filters.docGroup ||
        state.filters.docRole ||
        state.filters.sourceId ||
        state.filters.language ||
        (state.filters.status && state.filters.status !== 'all') ||
        state.viewMode !== 'explorer'
    );
}

function getFilteredDocuments() {
    const list = Array.isArray(state.documents) ? state.documents : [];
    const q = state.filters.q.trim().toLowerCase();

    return list.filter((doc) => {
        const status = String(doc.status || 'active').toLowerCase();
        const approval = String(doc.approval_status || '').toLowerCase();
        const scope = String(doc.scope || 'source').toLowerCase();
        const role = String(doc.doc_role || 'general').toLowerCase();
        const docGroup = getDocGroupForDoc(doc);
        const src = String(doc.source_id || '__default__');
        const lang = String(doc.language || 'en').toLowerCase();
        const folder = normalizeFolderPath(doc.folder_path);

        if (state.viewMode === 'approvals') {
            if (approval !== 'in_review') return false;
        } else if (state.viewMode === 'trash') {
            if (status !== 'archived') return false;
        } else {
            if (state.filters.status === 'all') {
                if (status === 'archived') return false;
            } else if (state.filters.status === 'in_review') {
                if (approval !== 'in_review') return false;
            } else if (state.filters.status && status !== state.filters.status) {
                return false;
            }
        }

        if (state.filters.scope && scope !== state.filters.scope) return false;
        if (state.filters.docGroup && docGroup !== state.filters.docGroup) return false;
        if (state.filters.docRole && role !== state.filters.docRole) return false;
        if (state.filters.sourceId && src !== state.filters.sourceId) return false;
        if (state.filters.language && lang !== state.filters.language) return false;
        if (state.filters.folderPath && !matchesFolderPrefix(folder, state.filters.folderPath)) return false;

        if (q && !state.filters.historySearch) {
            const hay = `${doc.doc_key || ''} ${doc.title || ''} ${doc.change_summary || ''} ${doc.owner || ''} ${docGroup} ${role}`.toLowerCase();
            if (!hay.includes(q)) return false;
        }
        return true;
    });
}

function ensureTreePath(root, folderPath) {
    const clean = normalizeFolderPath(folderPath);
    if (clean === '/') return root;
    const parts = clean.split('/').filter(Boolean);
    let cur = root;
    let acc = '';
    parts.forEach((part) => {
        acc += '/' + part;
        if (!cur.children.has(part)) {
            cur.children.set(part, { name: part, path: acc, children: new Map(), docs: [], meta: null });
        }
        cur = cur.children.get(part);
    });
    return cur;
}

function buildFolderTree(docs, folders = state.folders) {
    const root = { name: '/', path: '/', children: new Map(), docs: [], meta: null };
    (Array.isArray(folders) ? folders : []).forEach((fld) => {
        if (!fld || !fld.folder_path) return;
        const node = ensureTreePath(root, fld.folder_path);
        node.meta = fld;
    });
    (Array.isArray(docs) ? docs : []).forEach((doc) => {
        const node = ensureTreePath(root, doc.folder_path);
        node.docs.push(doc);
    });
    return root;
}

function countTreeDocs(node) {
    let total = node.docs.length;
    node.children.forEach((child) => {
        total += countTreeDocs(child);
    });
    return total;
}

function getDocOriginInfo(doc) {
    const isVi = getDocLocale() === 'vi';
    const src = String(doc?.source_id || '__default__').trim() || '__default__';
    const scope = String(doc?.scope || '').trim().toLowerCase();
    const isShared = scope === 'project_shared' || src === '__shared__';
    if (isShared) {
        return {
            isShared: true,
            label: isVi ? 'Tài liệu dùng chung' : 'Shared Project Doc',
            cls: 'dh-origin-badge dh-origin-shared',
            icon: 'fa-globe',
            sourceId: '__shared__'
        };
    }
    const displaySrc = src === '__default__' ? (isVi ? 'Gốc dự án' : 'Project Root') : src;
    return {
        isShared: false,
        label: `${isVi ? 'Nguồn' : 'Source'}: ${displaySrc}`,
        cls: 'dh-origin-badge dh-origin-source',
        icon: 'fa-cube',
        sourceId: src
    };
}

function getDocRowStatusBadge(doc) {
    const status = String(doc?.status || 'active').toLowerCase();
    const approval = String(doc?.approval_status || 'auto_approved').toLowerCase();
    if (status === 'archived') return { label: 'Archived', cls: 'danger' };
    if (status === 'deprecated') return { label: 'Deprecated', cls: 'warning' };
    if (status === 'superseded') return { label: 'Superseded', cls: 'muted' };
    if (status === 'approved') return { label: 'Approved', cls: 'info' };
    if (status === 'active') {
        if (approval === 'approved') return { label: 'Approved · Active', cls: 'success' };
        return { label: 'Active', cls: 'success' };
    }
    if (approval === 'in_review') return { label: 'Draft · In Review', cls: 'info' };
    if (approval === 'changes_requested') return { label: 'Draft · Changes Req.', cls: 'warning' };
    if (approval === 'rejected') return { label: 'Draft · Rejected', cls: 'danger' };
    return { label: 'Draft', cls: 'warning' };
}

function renderDocRowHtml(doc) {
    const docKey = doc.doc_key || '';
    const ver = doc.version || doc.doc_version || 'v1';
    const src = doc.source_id || '__default__';
    const br = doc.branch || state.branch || 'main';
    const isSelected = (
        state.selectedDocKey === docKey &&
        (state.selectedSourceId || '__default__') === src &&
        (state.selectedBranch || br) === br
    );
    const origin = getDocOriginInfo(doc);
    const rowStatus = getDocRowStatusBadge(doc);
    const docGroup = getDocGroupForDoc(doc);
    const docRole = String(doc.doc_role || 'general');
    const roleMeta = getDocRoleMeta(docRole);
    const isVi = getDocLocale() === 'vi';
    const roleTooltip = roleMeta
        ? `${roleMeta.id} · ${isVi ? roleMeta.label_vi : roleMeta.label_en}`
        : docRole;
    const groupTooltip = `${docGroup} · ${getGroupDisplayLabel(docGroup)}`;
    const stale = Boolean(doc.is_translation_stale);
    const title = doc.title || docKey;

    return `
        <button type="button"
            class="dh-doc-item${isSelected ? ' is-selected' : ''}"
            data-dh-action="select-doc"
            data-doc-key="${esc(docKey)}"
            data-version="${esc(ver)}"
            data-source-id="${esc(src)}"
            data-branch="${esc(br)}">
            <div class="dh-doc-item-top">
                <span class="dh-doc-item-title">${esc(title)}</span>
                <span class="dh-ver-chip mono-num">${esc(ver)}</span>
            </div>
            <div class="dh-doc-item-meta">
                <span class="${esc(origin.cls)}" title="${origin.isShared ? 'Shared across all sources in this project' : `Scoped to source ${origin.sourceId}`}">
                    <i class="fa-solid ${esc(origin.icon)}" aria-hidden="true"></i> ${esc(origin.label)}
                </span>
                <span class="status-tag ${esc(rowStatus.cls)} dh-tag-xs">${esc(rowStatus.label)}</span>
                <span class="dh-group-pill" data-doc-group="${esc(docGroup)}" title="${esc(groupTooltip)}">${esc(getGroupDisplayLabel(docGroup))}</span>
                <span class="dh-role-pill" title="${esc(roleTooltip)}">${esc(docRole)}</span>
                <span class="code-font">${esc(docKey)}</span>
                ${doc.language ? `<span class="dh-lang-pill">${esc(doc.language)}</span>` : ''}
                ${stale ? `<span class="status-tag warning dh-tag-xs" title="Translation is older than source document"><i class="fa-solid fa-language" aria-hidden="true"></i> Stale</span>` : ''}
            </div>
        </button>
    `;
}

function getEffectiveProjectMembershipRole(projectId = state.projectId) {
    const account = PBWorkbench.getAccount();
    if (!account || typeof account !== 'object') return '';
    const pid = String(projectId || state.projectId || 'default').trim();
    const role = String(account.role || '').trim().toLowerCase();
    const caps = Array.isArray(account.capabilities) ? account.capabilities : [];
    if (role === 'admin' || caps.includes('*')) return 'admin';

    const memberships = account.project_memberships;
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
    if (typeof window !== 'undefined' && typeof window.getEffectiveProjectMembershipRole === 'function' && pid) {
        try {
            const winRole = window.getEffectiveProjectMembershipRole(pid);
            if (winRole) return String(winRole).trim().toLowerCase();
        } catch (_) {
            // ignore
        }
    }
    return getDocPanelMembershipRole(account, pid);
}

function getDocHubPermissions() {
    const account = PBWorkbench.getAccount();
    const isPortal = PBWorkbench.isPortalOnly();
    const membershipRole = getEffectiveProjectMembershipRole(state.projectId);
    const isReadOnlyMember = membershipRole === 'kb_reader' || membershipRole === 'doc_reader';
    const isDocReader = membershipRole === 'doc_reader';
    const isLead = membershipRole === 'lead';
    const isAdmin = membershipRole === 'admin';

    const hasWriteCap = isAdmin || isLead || can('doc:write', { allowLegacyCollaborator: true });
    const hasImportCap = isAdmin || isLead || can('docs:import_server');
    const canWrite = !isPortal && !isReadOnlyMember && hasWriteCap;
    const canImportServer = !isPortal && !isReadOnlyMember && hasImportCap && hasWriteCap;
    const canQuickSync = canImportServer && canImportServerDocs(account, state.projectId);
    const canManageFolders = !isPortal && !isReadOnlyMember && (
        isAdmin || isLead || can('docs:manage_folders')
    );
    const canApprove = !isPortal && !isReadOnlyMember && (
        isAdmin ||
        can('doc:approve') ||
        can('adr:approve') ||
        can('contract:approve')
    );
    const canPolicy = !isPortal && !isReadOnlyMember && (
        isAdmin || account?.active_persona === 'pm'
    );
    const canSeeCodeGraph = !isPortal && !isDocReader;
    return {
        isPortal,
        membershipRole,
        isReadOnlyMember,
        isDocReader,
        canWrite,
        canImportServer,
        canQuickSync,
        canManageFolders,
        canApprove,
        canPolicy,
        canSeeCodeGraph
    };
}

function destroyDocBuildStrip() {
    if (docBuildStripController && typeof docBuildStripController.destroy === 'function') {
        try { docBuildStripController.destroy(); } catch (_) { /* noop */ }
    }
    docBuildStripController = null;
    docBuildStripKey = '';
    if (docBuildStripEl && docBuildStripEl.parentNode) {
        docBuildStripEl.parentNode.removeChild(docBuildStripEl);
    }
    docBuildStripEl = null;
}

function mountDocBuildToolbarStripIfAllowed(perms) {
    if (typeof document === 'undefined' || !hostContainer) return;
    const anchor = hostContainer.querySelector('#dhDocBuildStripAnchor');
    if (!perms || !perms.canQuickSync) {
        destroyDocBuildStrip();
        if (anchor) anchor.remove();
        return;
    }
    ensureDocBuildPanelStyles();
    const account = PBWorkbench.getAccount();
    const effBranch = state.branch === '%' ? 'main' : (state.branch || 'main');
    const effSource = state.filters.sourceId || state.sourceId || '';
    const nextKey = `${state.projectId || 'default'}|${effSource}|${effBranch}|${account?.username || ''}|${perms.membershipRole}`;

    if (!docBuildStripEl) {
        docBuildStripEl = document.createElement('div');
        docBuildStripEl.id = 'dhDocBuildToolbarStrip';
    }
    if (anchor) {
        anchor.replaceWith(docBuildStripEl);
    }
    if (docBuildStripKey !== nextKey || !docBuildStripController) {
        if (docBuildStripController && typeof docBuildStripController.destroy === 'function') {
            try { docBuildStripController.destroy(); } catch (_) { /* noop */ }
        }
        docBuildStripKey = nextKey;
        docBuildStripController = renderDocBuildToolbarStrip(docBuildStripEl, {
            projectId: state.projectId || 'default',
            sourceId: effSource,
            branch: effBranch,
            account: null,
            taxonomy: state.taxonomy,
            onComplete: async () => {
                await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
                notifyDocsChanged();
            }
        });
    }
}

function getDefaultRoleForGroup(groupId) {
    const meta = getDocGroupMeta(groupId);
    if (meta && Array.isArray(meta.roles) && meta.roles.length > 0) {
        return String(meta.roles[0]);
    }
    return 'general';
}

function parseFixedFolderParts(rawFolder, fallbackRole = 'general') {
    const cleaned = normalizeFolderPath(rawFolder || '/');
    const segs = cleaned.split('/').filter(Boolean);
    if (segs.length > 0 && FIXED_ROOT_FOLDER_SET.has(segs[0])) {
        return {
            root: `/${segs[0]}`,
            groupId: segs[0],
            subfolder: segs.slice(1).join('/')
        };
    }
    const grp = resolveDocGroupFromTaxonomy(fallbackRole || 'general', state.taxonomy);
    const safeGrp = FIXED_ROOT_FOLDER_SET.has(grp) ? grp : '11-general';
    return {
        root: `/${safeGrp}`,
        groupId: safeGrp,
        subfolder: ''
    };
}

function buildFixedFolderOptionsHtml(selectedRoot) {
    const isVi = getDocLocale() === 'vi';
    const sel = String(selectedRoot || '').trim();
    const parts = [];
    getTaxonomyGroups().forEach((g) => {
        const fp = `/${g.id}`;
        const label = isVi ? (g.label_vi || g.label_en || g.id) : (g.label_en || g.id);
        parts.push(`<option value="${esc(fp)}"${sel === fp ? ' selected' : ''}>${esc(fp)} — ${esc(label)}</option>`);
    });
    return parts.join('');
}

function combineAndValidateFixedFolder(rootFolder, rawSubfolder = '') {
    const rootClean = String(rootFolder || '').trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
    if (!rootClean || !FIXED_ROOT_FOLDER_SET.has(rootClean)) {
        return { ok: false, folderPath: '', errorMessage: INVALID_FIXED_FOLDER_MSG_VI };
    }
    const subRaw = String(rawSubfolder || '').trim();
    if (!subRaw) {
        return { ok: true, folderPath: `/${rootClean}`, errorMessage: '' };
    }
    if (BIDI_CTRL_RE.test(subRaw) || subRaw.includes('\\')) {
        return { ok: false, folderPath: '', errorMessage: 'Tên thư mục con chứa ký tự điều khiển hoặc dấu phân cách không hợp lệ.' };
    }
    const segs = subRaw.replace(/^\/+|\/+$/g, '').split('/').filter((s) => s !== '');
    for (const seg of segs) {
        if (seg === '.' || seg === '..' || seg.startsWith('.') || !SAFE_SUBFOLDER_SEG_RE.test(seg)) {
            return { ok: false, folderPath: '', errorMessage: `Tên thư mục con "${seg}" không hợp lệ (chỉ cho phép chữ, số, ".", "_", "-"; không bắt đầu bằng "." hoặc "..").` };
        }
    }
    return {
        ok: true,
        folderPath: segs.length > 0 ? `/${rootClean}/${segs.join('/')}` : `/${rootClean}`,
        errorMessage: ''
    };
}

async function extractUploadErrorInfo(res, fallbackMsg = 'Upload failed.') {
    let code = '';
    let message = '';
    try {
        const cloned = typeof res.clone === 'function' ? res.clone() : res;
        const payload = await cloned.json();
        const detail = payload?.detail;
        if (typeof detail === 'object' && detail !== null) {
            code = String(detail.error || detail.code || '');
            message = String(detail.message || detail.detail || detail.error || '');
        } else if (typeof detail === 'string') {
            message = detail;
            if (detail.includes('invalid_fixed_folder')) code = 'invalid_fixed_folder';
        }
        code = code || String(payload?.error || payload?.code || '');
        message = message || String(payload?.message || '');
    } catch (_) {
        message = await PBWorkbench.extractApiError(res, fallbackMsg);
    }
    const isInvalidFixed = res.status === 400 && (code === 'invalid_fixed_folder' || message.toLowerCase().includes('invalid_fixed_folder'));
    return {
        status: res.status,
        code,
        isInvalidFixed,
        message: isInvalidFixed ? INVALID_FIXED_FOLDER_MSG_VI : (message || fallbackMsg)
    };
}

function showUploadDiskSyncToast(data, { isBatch = false } = {}) {
    if (!data || typeof data !== 'object') return;
    const alignedNote = data.doc_role_aligned === true && data.doc_role
        ? ` · Đã đồng bộ doc_role: ${data.doc_role}`
        : '';

    if (isBatch) {
        const uploadedCount = (data.uploaded || []).length;
        const skippedCount = (data.skipped_unchanged || []).length;
        const errorsCount = (data.errors || []).length;
        const syncedCount = Number(data.disk_synced_count ?? 0);
        const reason = String(data.disk_sync_reason || '');
        if (syncedCount > 0) {
            PBWorkbench.showToast(
                `Đã tải lên KB (${uploadedCount} tệp mới, ${skippedCount} giữ nguyên) & đồng bộ trực tiếp ổ đĩa server: ${syncedCount} tệp.${alignedNote}`,
                errorsCount ? 'warning' : 'success',
                5000
            );
        } else if (reason === 'project_workspace_not_bound') {
            PBWorkbench.showToast(UNBOUND_DISK_NOTICE_VI, 'info', 5500);
        } else if (reason === 'workspace_root_unconfigured') {
            PBWorkbench.showToast(UNCONFIGURED_DISK_NOTICE_VI, 'info', 5500);
        } else {
            PBWorkbench.showToast(
                `Hoàn tất phân tách RAG: ${uploadedCount} tệp mới, ${skippedCount} giữ nguyên.${alignedNote}`,
                errorsCount ? 'warning' : 'success'
            );
        }
        return;
    }

    if (data.disk_synced === true) {
        const relTarget = data.disk_rel_path || data.folder_path || '';
        PBWorkbench.showToast(
            `Đã tải lên KB & lưu trực tiếp vào ổ đĩa server: ${relTarget}${alignedNote}`,
            'success',
            5000
        );
    } else if (data.disk_synced === false && data.disk_sync_reason === 'project_workspace_not_bound') {
        PBWorkbench.showToast(UNBOUND_DISK_NOTICE_VI, 'info', 5500);
    } else if (data.disk_synced === false && data.disk_sync_reason === 'workspace_root_unconfigured') {
        PBWorkbench.showToast(UNCONFIGURED_DISK_NOTICE_VI, 'info', 5500);
    } else {
        PBWorkbench.showToast(
            `Uploaded ${data.doc_key} (${data.doc_version})${alignedNote}`,
            'success'
        );
    }
}

function buildRoleOptionsWithGroupHighlight(selectedRole, activeGroupId) {
    const groups = getTaxonomyGroups();
    const types = getTaxonomyTypes();
    const isVi = getDocLocale() === 'vi';
    const sel = String(selectedRole || 'general').trim().toLowerCase() || 'general';
    const activeGrp = String(activeGroupId || '').trim();
    const parts = [];
    let matched = false;
    groups.forEach((g) => {
        const gLabel = isVi ? (g.label_vi || g.label_en || g.id) : (g.label_en || g.id);
        const isGroupMatch = g.id === activeGrp;
        const optgroupLabel = isGroupMatch ? `★ ${g.id} · ${gLabel}` : `${g.id} · ${gLabel}`;
        const groupTypes = types.filter((item) => item.group_id === g.id);
        const roleOpts = groupTypes.map((item) => {
            const isSel = item.id === sel;
            if (isSel) matched = true;
            const lbl = isVi ? (item.label_vi || item.label_en || item.id) : (item.label_en || item.id);
            return `<option value="${esc(item.id)}"${isSel ? ' selected' : ''}>${esc(lbl)} (${esc(item.id)})</option>`;
        });
        if (roleOpts.length > 0) {
            parts.push(`<optgroup label="${esc(optgroupLabel)}"${isGroupMatch ? ' data-matched-group="true"' : ''}>${roleOpts.join('')}</optgroup>`);
        }
    });
    if (sel && !matched) {
        parts.unshift(`<option value="${esc(sel)}" selected>${esc(sel)}</option>`);
    }
    return parts.join('');
}

function renderFolderNodeHtml(node, depth = 0) {
    const isVi = getDocLocale() === 'vi';
    const { canManageFolders } = getDocHubPermissions();
    const isExpanded = state.expandedFolders.has(node.path) || depth === 0;
    const meta = node.meta || null;
    const localCount = countTreeDocs(node);
    const hasServerCount = meta && meta.subtree_doc_count !== undefined && meta.subtree_doc_count !== null;
    const showServerCount = hasServerCount && !hasActiveDocSubFilters();
    const displayCount = showServerCount ? Number(meta.subtree_doc_count) : localCount;
    const activeFolderFilter = state.filters.folderPath ? normalizeFolderPath(state.filters.folderPath) : '';
    const isSelectedFilter = node.path === '/'
        ? !activeFolderFilter
        : activeFolderFilter === node.path;

    const childEntries = Array.from(node.children.values()).sort((a, b) => a.name.localeCompare(b.name));
    const hasChildrenOrDocs = childEntries.length > 0 || node.docs.length > 0;
    const hasPhysicalLink = Boolean(meta?.has_physical_link ?? meta?.has_physical);
    const physTitle = hasPhysicalLink
        ? (isVi
            ? `Đã liên kết thư mục Server: ${meta?.physical_root_id || 'primary'}:${meta?.physical_rel_path || ''}`
            : `Linked to server folder: ${meta?.physical_root_id || 'primary'}:${meta?.physical_rel_path || ''}`)
        : '';
    const docGroup = meta?.doc_group || (getDocGroupMeta(node.name) ? node.name : '');
    const iconCls = docGroup
        ? getGroupIconClass(docGroup)
        : (isExpanded ? 'fa-folder-open' : 'fa-folder');
    const folderLabel = node.name;
    const folderTooltip = docGroup
        ? `${node.path} · ${getGroupDisplayLabel(docGroup)}`
        : node.path;
    const canDeleteEmpty = canManageFolders
        && node.path !== '/'
        && Boolean(meta?.persisted)
        && childEntries.length === 0
        && localCount === 0
        && Number(meta?.subtree_doc_count ?? 0) === 0;

    const folderHeader = node.path === '/'
        ? `
            <button type="button" class="dh-tree-root-btn${isSelectedFilter ? ' is-active-filter' : ''}" data-dh-action="select-folder" data-folder-path="" title="${esc(isVi ? 'Xem tất cả thư mục' : 'Show all folders')}">
                <i class="fa-solid fa-folder-tree" aria-hidden="true"></i>
                <span>/ (${esc(isVi ? 'Tất cả' : 'Root')})</span>
                <span class="mono-num dh-tree-count">${esc(displayCount)}</span>
            </button>
        `
        : `
            <div class="dh-tree-folder-row${isSelectedFilter ? ' is-active-filter' : ''}" style="padding-left:${0.15 + Math.max(0, depth - 1) * 0.7}rem;">
                <button type="button" class="dh-tree-chevron-btn" data-dh-action="toggle-folder" data-folder-path="${esc(node.path)}" aria-expanded="${isExpanded ? 'true' : 'false'}" aria-label="${esc(isExpanded ? (isVi ? 'Thu gọn thư mục' : 'Collapse folder') : (isVi ? 'Mở rộng thư mục' : 'Expand folder'))}">
                    <i class="fa-solid ${isExpanded ? 'fa-chevron-down' : 'fa-chevron-right'}" aria-hidden="true" style="font-size:0.62rem;opacity:${hasChildrenOrDocs ? '0.85' : '0.28'};"></i>
                </button>
                <button type="button" class="dh-tree-folder-btn" data-dh-action="select-folder" data-folder-path="${esc(node.path)}" title="${esc(folderTooltip)}">
                    <i class="fa-solid ${esc(iconCls)}" aria-hidden="true"></i>
                    <span class="dh-tree-folder-label">${esc(folderLabel)}</span>
                    ${hasPhysicalLink ? `<span class="dh-folder-phys-badge" title="${esc(physTitle)}"><i class="fa-solid fa-hard-drive" aria-hidden="true"></i></span>` : ''}
                    <span class="mono-num dh-tree-count">${esc(displayCount)}</span>
                </button>
                ${canDeleteEmpty ? `
                    <button type="button" class="dh-folder-del-btn" data-dh-action="delete-folder" data-folder-path="${esc(node.path)}" title="${esc(isVi ? 'Xóa thư mục ảo rỗng (không xóa ổ đĩa Server)' : 'Delete empty virtual folder (never deletes server disk)')}" aria-label="${esc(isVi ? `Xóa thư mục ảo ${node.path}` : `Delete virtual folder ${node.path}`)}">
                        <i class="fa-regular fa-trash-can" aria-hidden="true" style="font-size:0.7rem;"></i>
                    </button>
                ` : ''}
            </div>
        `;

    if (!isExpanded && node.path !== '/') {
        return `<div class="dh-tree-branch">${folderHeader}</div>`;
    }

    const childrenHtml = childEntries.map(c => renderFolderNodeHtml(c, depth + 1)).join('');
    const docsHtml = node.docs.map(d => renderDocRowHtml(d)).join('');

    return `
        <div class="dh-tree-branch">
            ${folderHeader}
            <div class="dh-tree-children">
                ${childrenHtml}
                ${docsHtml}
            </div>
        </div>
    `;
}

function getActiveVersionRecord() {
    if (!state.selectedDocKey) return null;
    if (Array.isArray(state.versions) && state.versions.length > 0) {
        const match = state.versions.find(v => (v.version || v.doc_version) === state.selectedVersion);
        if (match) return match;
        return state.versions[0];
    }
    return state.selectedDocMeta;
}

function renderApprovalQueueBanner(filteredDocs) {
    if (state.viewMode !== 'approvals') return '';
    const priorityDocs = filteredDocs.filter(d => TECH_LEAD_PRIORITY_ROLES.has(String(d.doc_role || '').toLowerCase()));
    return `
        <div class="dh-approval-banner card">
            <div class="card-title-row">
                <div>
                    <h3><i class="fa-solid fa-shield-halved" aria-hidden="true"></i> Tech Lead Architecture &amp; Contract Approval Queue</h3>
                    <p class="field-hint">Focused queue for <code>in_review</code> specifications, ADRs, architecture docs, and OpenAPI contracts.</p>
                </div>
                <div class="dh-approval-counts">
                    <span class="status-tag info">Pending Review: ${esc(filteredDocs.length)}</span>
                    <span class="status-tag warning">Priority ADR / Spec / API: ${esc(priorityDocs.length)}</span>
                </div>
            </div>
        </div>
    `;
}

function renderDetailPaneHtml() {
    if (state.viewMode === 'baselines') {
        return renderBaselinesFullViewHtml();
    }

    if (!state.selectedDocKey) {
        const { canWrite: canUpload } = getDocHubPermissions();
        const hasAnyDocs = Array.isArray(state.documents) && state.documents.length > 0;
        const isVi = getDocLocale() === 'vi';
        return `
            <div class="dh-empty-state card">
                <i class="fa-regular fa-folder-open dh-empty-icon" aria-hidden="true"></i>
                <h3>${hasAnyDocs ? esc(tr('emptySelectTitle')) : esc(tr('emptyHubTitle'))}</h3>
                <p class="description-text">${hasAnyDocs
                    ? esc(tr('emptySelectDesc'))
                    : esc(tr('emptyHubDesc'))
                }</p>
                ${canUpload ? `
                    <div class="dh-empty-actions">
                        <button type="button" class="btn btn-primary" data-dh-action="open-knowledge-intake">
                            <i class="fa-solid fa-circle-plus" aria-hidden="true"></i> ${esc(tr('intakeCta'))}
                        </button>
                        <button type="button" class="btn btn-secondary" data-dh-action="open-import-from-project">
                            <i class="fa-solid fa-file-import" aria-hidden="true"></i> ${esc(isVi ? 'Lấy tài liệu từ Project khác' : 'Import Docs from Another Project')}
                        </button>
                    </div>
                ` : ''}
            </div>
        `;
    }

    if (state.loadingDetail) {
        return '<div class="card"><div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading document version details...</div></div>';
    }

    if (state.detailError) {
        return `<div class="card"><div class="alert-banner alert-warning"><div class="alert-banner-body"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i><span>${esc(state.detailError)}</span></div></div></div>`;
    }

    const doc = getActiveVersionRecord() || state.selectedDocMeta || {};
    const content = state.contentData || {};
    const version = state.selectedVersion || doc.version || doc.doc_version || 'v1';
    const docStatus = String(content.status || doc.status || 'active').toLowerCase();
    const approvalStatus = String(content.approval_status || doc.approval_status || 'auto_approved').toLowerCase();
    const stInfo = getCanonicalStatusInfo({ status: docStatus, approval_status: approvalStatus });
    const title = content.title || doc.title || state.selectedDocKey;
    const { isPortal, canWrite, canApprove } = getDocHubPermissions();
    const canExport = isPortal ? PBWorkbench.hasCapability('export:download') : true;
    const supersedes = parseSupersedes(doc);

    const versionsList = Array.isArray(state.versions) ? state.versions : [];
    const versionOptionsHtml = versionsList.length > 0
        ? versionsList.map((v) => {
            const ver = v.version || v.doc_version || '';
            const vStatus = v.status || 'active';
            const vApp = v.approval_status || '';
            const sel = ver === version ? ' selected' : '';
            return `<option value="${esc(ver)}"${sel}>${esc(ver)} — ${esc(vStatus)}${vApp ? ` (${esc(vApp)})` : ''}</option>`;
        }).join('')
        : `<option value="${esc(version)}" selected>${esc(version)}</option>`;

    // Pinning info from master_shared_doc_bindings
    const existingBinding = (state.sharedBindings || []).find(b => b.doc_key === state.selectedDocKey) || {};
    const curResMode = existingBinding.resolution_mode || 'latest_active';
    const curTargetSrc = existingBinding.target_source_id || '*';
    const curPinnedVer = existingBinding.pinned_version || version;
    const curBaselineTag = existingBinding.baseline_tag || '';

    // Pagination math
    const totalUnits = Number(content.total_units ?? doc.total_units ?? 0);
    const units = Array.isArray(content.units) ? content.units : [];
    const offset = Number(content.unit_offset ?? state.unitOffset ?? 0);
    const limit = Number(content.unit_limit ?? state.unitLimit ?? 50);
    const hasPrev = offset > 0;
    const hasNext = totalUnits > offset + limit;
    const showStart = totalUnits > 0 ? offset + 1 : 0;
    const showEnd = Math.min(totalUnits, offset + Math.max(units.length, 0));

    return `
        <div class="dh-detail-stack">
            <div class="card dh-meta-card">
                <div class="dh-meta-top-row">
                    <div class="dh-meta-title-block">
                        <div class="dh-meta-badges">
                            ${(() => {
                                const detailOrigin = getDocOriginInfo({
                                    scope: doc.scope,
                                    source_id: doc.source_id || state.selectedSourceId || '__default__'
                                });
                                return `<span class="${esc(detailOrigin.cls)}"><i class="fa-solid ${esc(detailOrigin.icon)}" aria-hidden="true"></i> ${esc(detailOrigin.label)}</span>`;
                            })()}
                            <span class="status-tag ${esc(stInfo.cls)}">${esc(stInfo.label)}</span>
                            <span class="status-tag ${esc(stInfo.approvalCls)}">${esc(stInfo.approvalLabel)}</span>
                            ${(() => {
                                const detailGroup = getDocGroupForDoc(doc);
                                const detailRole = String(doc.doc_role || 'general');
                                const detailRoleMeta = getDocRoleMeta(detailRole);
                                const isVi = getDocLocale() === 'vi';
                                const roleTip = detailRoleMeta
                                    ? `${detailRoleMeta.id} · ${isVi ? detailRoleMeta.label_vi : detailRoleMeta.label_en}`
                                    : detailRole;
                                return `
                                    <span class="dh-group-pill" data-doc-group="${esc(detailGroup)}" title="${esc(`${detailGroup} · ${getGroupDisplayLabel(detailGroup)}`)}">
                                        <i class="fa-solid ${esc(getGroupIconClass(detailGroup))}" aria-hidden="true"></i> ${esc(getGroupDisplayLabel(detailGroup, { withNumber: true }))}
                                    </span>
                                    <span class="dh-role-pill" title="${esc(roleTip)}">${esc(detailRole)}</span>
                                `;
                            })()}
                            ${doc.language ? `<span class="dh-lang-pill"><i class="fa-solid fa-globe" aria-hidden="true"></i> ${esc(doc.language)}</span>` : ''}
                            ${doc.is_translation_stale ? `<span class="status-tag warning"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> Translation Stale</span>` : ''}
                        </div>
                        <h3 class="dh-doc-title">${esc(title)}</h3>
                        <div class="dh-doc-submeta">
                            <span>Key: <code class="code-font">${esc(state.selectedDocKey)}</code></span>
                            <span>Folder: <code class="code-font">${esc(normalizeFolderPath(doc.folder_path))}</code></span>
                            <span>Branch: <code class="code-font">${esc(doc.branch || state.selectedBranch || 'main')}</code></span>
                        </div>
                    </div>

                    <div class="dh-meta-controls">
                        <div class="dh-version-picker">
                            <label for="dhVersionSelect" class="field-group-label">Version</label>
                            <select id="dhVersionSelect" aria-label="Document version">
                                ${versionOptionsHtml}
                            </select>
                        </div>

                        ${canExport ? `
                            <div class="dh-download-wrap">
                                <button type="button" class="btn btn-secondary btn-sm" data-dh-action="toggle-download-menu" aria-expanded="${state.downloadMenuOpen ? 'true' : 'false'}">
                                    <i class="fa-solid fa-download" aria-hidden="true"></i> Download <i class="fa-solid fa-caret-down" aria-hidden="true"></i>
                                </button>
                                <div class="dh-dropdown-menu" ${state.downloadMenuOpen ? '' : 'hidden'}>
                                    <button type="button" class="dh-dropdown-item" data-dh-action="download" data-format="original">
                                        <i class="fa-regular fa-file" aria-hidden="true"></i> Original File
                                    </button>
                                    <button type="button" class="dh-dropdown-item" data-dh-action="download" data-format="md">
                                        <i class="fa-brands fa-markdown" aria-hidden="true"></i> Markdown (.md)
                                    </button>
                                    <button type="button" class="dh-dropdown-item" data-dh-action="download" data-format="docx">
                                        <i class="fa-regular fa-file-word" aria-hidden="true"></i> DOCX with Cover Page
                                    </button>
                                </div>
                            </div>
                        ` : ''}
                    </div>
                </div>

                <div class="dh-meta-facts-grid">
                    <div><span class="telemetry-k">Created By</span> <span class="telemetry-v code-font">${esc(doc.created_by_username || doc.author || 'system')}</span></div>
                    <div><span class="telemetry-k">Owner</span> <span class="telemetry-v code-font">${esc(doc.owner || '—')}</span></div>
                    <div><span class="telemetry-k">Approved By</span> <span class="telemetry-v code-font">${esc(doc.approved_by || '—')}</span></div>
                    <div><span class="telemetry-k">Updated</span> <span class="telemetry-v mono-num">${esc(formatTs(doc.updated_at || doc.created_at))}</span></div>
                </div>

                ${doc.change_summary ? `
                    <div class="dh-change-summary">
                        <strong>Change Summary:</strong> <span>${esc(doc.change_summary)}</span>
                    </div>
                ` : ''}

                ${doc.rollback_from_version ? `
                    <div class="dh-change-summary">
                        <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i>
                        <span>Rolled back from version <code class="code-font">${esc(doc.rollback_from_version)}</code></span>
                    </div>
                ` : ''}

                ${supersedes.length > 0 ? `
                    <div class="dh-supersedes-row">
                        <span class="telemetry-k">Supersedes:</span>
                        ${supersedes.map(sk => `<button type="button" class="tag dh-supersede-chip" data-dh-action="jump-doc" data-doc-key="${esc(sk)}">${esc(sk)}</button>`).join('')}
                    </div>
                ` : ''}

                ${!isPortal ? (() => {
                    const modeSummaryMap = {
                        latest_approved: 'Luôn dùng bản đã duyệt mới nhất',
                        latest_active: 'Luôn dùng bản Active mới nhất',
                        pinned_version: `Ghim cố định bản ${curPinnedVer || state.selectedVersion || 'v1'}`,
                        baseline: `Ghim theo Baseline ${curBaselineTag || '—'}`
                    };
                    const needsPinVal = curResMode === 'pinned_version' || curResMode === 'baseline';
                    const targetLabel = curTargetSrc === '*' ? 'Tất cả source' : curTargetSrc;
                    const pinValLabel = curResMode === 'baseline' ? 'Tag Release Baseline' : 'Phiên bản ghim';
                    const pinValPlaceholder = curResMode === 'baseline'
                        ? 'VD: release-2026-q4'
                        : (curResMode === 'pinned_version' ? `VD: ${state.selectedVersion || 'v1.0.0'}` : 'Tự động theo chế độ mới nhất');
                    const pinValDisplay = needsPinVal ? (curResMode === 'baseline' ? curBaselineTag : (curPinnedVer || state.selectedVersion || '')) : '';
                    return `
                    <details class="pb-advanced-disclosure dh-pinning-disclosure">
                        <summary>
                            <span class="pb-disclosure-title">
                                <i class="fa-solid fa-thumbtack" aria-hidden="true"></i>
                                <span>Quy tắc phiên bản cho AI &amp; Source khác:</span>
                                <span class="status-tag info">${esc(modeSummaryMap[curResMode] || curResMode)}</span>
                                <span class="field-hint">· Áp dụng: <code class="code-font">${esc(targetLabel)}</code></span>
                            </span>
                            <span class="pb-disclosure-hint">Cấu hình</span>
                        </summary>
                        <p class="dh-pinning-help">
                            Chọn phiên bản tài liệu mà AI Copilot và các source/repo khác sẽ tự động đọc khi tham chiếu <code class="code-font">${esc(state.selectedDocKey)}</code>.
                        </p>
                        <div class="dh-pinning-grid">
                            <div class="dh-pinning-field">
                                <label for="dhResolutionMode">Chế độ chọn phiên bản</label>
                                <select id="dhResolutionMode" aria-label="Chế độ chọn phiên bản">
                                    <option value="latest_approved"${curResMode === 'latest_approved' ? ' selected' : ''}>Bản đã duyệt mới nhất (latest_approved)</option>
                                    <option value="latest_active"${curResMode === 'latest_active' ? ' selected' : ''}>Bản đang hoạt động mới nhất (latest_active)</option>
                                    <option value="pinned_version"${curResMode === 'pinned_version' ? ' selected' : ''}>Ghim cố định 1 phiên bản (pinned_version)</option>
                                    <option value="baseline"${curResMode === 'baseline' ? ' selected' : ''}>Ghim theo Release Baseline (baseline)</option>
                                </select>
                            </div>
                            <div class="dh-pinning-field">
                                <label for="dhPinTargetSource" title="Nhập * để áp dụng cho mọi source, hoặc điền Source ID cụ thể">Áp dụng cho Source / Repo</label>
                                <input type="text" id="dhPinTargetSource" value="${esc(curTargetSrc)}" placeholder="* (Tất cả source)" aria-label="Áp dụng cho Source">
                            </div>
                            <div class="dh-pinning-field" id="dhPinValueGroup">
                                <label for="dhPinValue" id="dhPinValueLabel">${esc(pinValLabel)}</label>
                                <input type="text" id="dhPinValue" value="${esc(pinValDisplay)}" placeholder="${esc(pinValPlaceholder)}" aria-label="${esc(pinValLabel)}" ${needsPinVal ? '' : 'disabled'}>
                            </div>
                            ${canWrite ? `
                                <div class="dh-pinning-submit-wrap">
                                    <button type="button" class="btn btn-primary btn-sm" data-dh-action="save-pinning">
                                        <i class="fa-solid fa-thumbtack" aria-hidden="true"></i> Lưu quy tắc
                                    </button>
                                </div>
                            ` : ''}
                        </div>
                    </details>`;
                })() : ''}

                <div class="dh-action-bar">
                    <div class="dh-action-group" role="group" aria-label="Primary document actions">
                        <button type="button" class="btn btn-primary btn-sm" data-dh-action="open-diff">
                            <i class="fa-solid fa-code-compare" aria-hidden="true"></i> Compare Versions
                        </button>

                        ${canWrite ? `
                            <button type="button" class="btn btn-secondary btn-sm" data-dh-action="open-upload-version">
                                <i class="fa-solid fa-file-arrow-up" aria-hidden="true"></i> Upload New Version
                            </button>
                        ` : ''}

                        ${canWrite && docStatus === 'draft' && (approvalStatus === 'draft' || approvalStatus === 'changes_requested' || approvalStatus === 'rejected') ? `
                            <button type="button" class="btn btn-primary btn-sm" data-dh-action="transition" data-transition-action="submit_review">
                                <i class="fa-solid fa-paper-plane" aria-hidden="true"></i> Submit for Review
                            </button>
                        ` : ''}

                        ${canApprove && approvalStatus === 'in_review' ? `
                            <button type="button" class="btn btn-primary btn-sm" data-dh-action="transition" data-transition-action="approve">
                                <i class="fa-solid fa-check" aria-hidden="true"></i> Approve
                            </button>
                            <button type="button" class="btn btn-amber btn-sm" data-dh-action="open-review-note" data-transition-action="request_changes">
                                <i class="fa-solid fa-comment-dots" aria-hidden="true"></i> Request Changes
                            </button>
                            <button type="button" class="btn btn-danger btn-sm" data-dh-action="open-review-note" data-transition-action="reject">
                                <i class="fa-solid fa-ban" aria-hidden="true"></i> Reject
                            </button>
                        ` : ''}

                        ${(canApprove || canWrite) && docStatus === 'approved' ? `
                            <button type="button" class="btn btn-primary btn-sm" data-dh-action="transition" data-transition-action="publish">
                                <i class="fa-solid fa-rocket" aria-hidden="true"></i> Publish Active
                            </button>
                        ` : ''}
                    </div>

                    <div class="dh-action-group" role="group" aria-label="Inspection and lifecycle actions">
                        ${!isPortal ? `
                            <button type="button" class="btn btn-secondary btn-sm" data-dh-action="toggle-drawer" data-drawer="impact">
                                <i class="fa-solid fa-burst" aria-hidden="true"></i> Impact
                            </button>
                        ` : ''}

                        <button type="button" class="btn btn-secondary btn-sm" data-dh-action="toggle-drawer" data-drawer="comments">
                            <i class="fa-regular fa-comments" aria-hidden="true"></i> Comments
                        </button>

                        ${!isPortal ? `
                            <button type="button" class="btn btn-secondary btn-sm" data-dh-action="toggle-drawer" data-drawer="audit">
                                <i class="fa-solid fa-shield-check" aria-hidden="true"></i> Audit
                            </button>
                        ` : ''}

                        ${canWrite ? `
                            <button type="button" class="btn btn-secondary btn-sm" data-dh-action="open-edit-metadata">
                                <i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> Metadata
                            </button>
                        ` : ''}

                        ${canWrite && docStatus !== 'archived' && versionsList.length > 1 ? `
                            <button type="button" class="btn btn-secondary btn-sm" data-dh-action="open-rollback">
                                <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i> Rollback
                            </button>
                        ` : ''}

                        ${(canApprove || canWrite) && docStatus === 'active' ? `
                            <button type="button" class="btn btn-secondary btn-sm" data-dh-action="transition" data-transition-action="deprecate">
                                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> Deprecate
                            </button>
                        ` : ''}

                        ${canWrite && docStatus !== 'archived' ? `
                            <button type="button" class="btn btn-danger btn-sm" data-dh-action="archive-doc">
                                <i class="fa-solid fa-box-archive" aria-hidden="true"></i> Archive
                            </button>
                        ` : ''}

                        ${canWrite && docStatus === 'archived' ? `
                            <button type="button" class="btn btn-primary btn-sm" data-dh-action="restore-doc">
                                <i class="fa-solid fa-trash-arrow-up" aria-hidden="true"></i> Restore to Draft
                            </button>
                        ` : ''}
                    </div>
                </div>
            </div>

            ${state.drawer ? renderDrawerPanelHtml() : ''}

            <div class="card dh-reader-card">
                <div class="dh-reader-toolbar">
                    <div class="dh-segmented" role="group" aria-label="Document preview mode">
                        <button type="button" class="btn btn-sm ${state.readerMode === 'markdown' ? 'btn-primary' : 'btn-secondary'}" data-dh-action="reader-mode" data-mode="markdown">
                            <i class="fa-brands fa-markdown" aria-hidden="true"></i> Rendered Preview
                        </button>
                        <button type="button" class="btn btn-sm ${state.readerMode === 'units' ? 'btn-primary' : 'btn-secondary'}" data-dh-action="reader-mode" data-mode="units">
                            <i class="fa-solid fa-cubes" aria-hidden="true"></i> Units (${esc(totalUnits)})
                        </button>
                    </div>

                    <div class="dh-pagination-bar">
                        <span class="field-hint mono-num">Units ${esc(showStart)}–${esc(showEnd)} of ${esc(totalUnits)}</span>
                        <select id="dhUnitLimitSelect" class="dh-select-sm" aria-label="Units per page">
                            <option value="25"${limit === 25 ? ' selected' : ''}>25 / page</option>
                            <option value="50"${limit === 50 ? ' selected' : ''}>50 / page</option>
                            <option value="100"${limit === 100 ? ' selected' : ''}>100 / page</option>
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" data-dh-action="page-units" data-dir="prev" ${hasPrev ? '' : 'disabled'}>
                            <i class="fa-solid fa-chevron-left" aria-hidden="true"></i> Prev
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" data-dh-action="page-units" data-dir="next" ${hasNext ? '' : 'disabled'}>
                            Next <i class="fa-solid fa-chevron-right" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>

                <div class="dh-reader-body">
                    ${renderReaderBodyHtml(content, units)}
                </div>
            </div>
        </div>
    `;
}

function renderReaderBodyHtml(content, units) {
    if (state.readerMode === 'units') {
        if (!units || units.length === 0) {
            return '<div class="placeholder-item">No document units found in this page slice.</div>';
        }
        return `
            <div class="dh-units-list">
                ${units.map((u) => {
                    const uIdx = u.unit_index ?? 0;
                    const uTitle = u.unit_title || `Unit #${uIdx}`;
                    const uHash = (u.unit_sha256 || '').slice(0, 10);
                    const uMd = u.markdown_text || u.content || '';
                    return `
                        <article class="dh-unit-card">
                            <header class="dh-unit-card-header">
                                <div>
                                    <span class="dh-ver-chip mono-num">#${esc(uIdx)}</span>
                                    <strong>${esc(uTitle)}</strong>
                                    <span class="dh-role-pill">${esc(u.unit_type || 'section')}</span>
                                    ${uHash ? `<code class="code-font field-hint">${esc(uHash)}</code>` : ''}
                                </div>
                                <button type="button" class="btn btn-secondary btn-sm" data-dh-action="comment-on-unit" data-unit-index="${esc(uIdx)}">
                                    <i class="fa-regular fa-comment" aria-hidden="true"></i> Comment
                                </button>
                            </header>
                            <div class="dh-markdown-body">${PBWorkbench.renderSafeMarkdown(uMd)}</div>
                        </article>
                    `;
                }).join('')}
            </div>
        `;
    }

    const md = content.markdown_content || (units || []).map(u => u.markdown_text || u.content || '').join('\n\n');
    if (!md || !String(md).trim()) {
        return '<div class="placeholder-item">No Markdown preview available for this document version.</div>';
    }
    return `<div class="dh-markdown-body">${PBWorkbench.renderSafeMarkdown(md)}</div>`;
}

function renderDrawerPanelHtml() {
    if (state.drawer === 'comments') return renderCommentsDrawerHtml();
    if (state.drawer === 'audit') return renderAuditDrawerHtml();
    if (state.drawer === 'impact') return renderImpactDrawerHtml();
    if (state.drawer === 'baselines') return renderBaselinesDrawerHtml();
    return '';
}

function renderCommentsDrawerHtml() {
    const isPortal = PBWorkbench.isPortalOnly();
    const canComment = isPortal
        ? PBWorkbench.hasCapability('doc:comment')
        : can('doc:comment', { allowLegacyCollaborator: true });
    const comments = Array.isArray(state.comments) ? state.comments : [];
    const filtered = state.commentUnitFilter !== ''
        ? comments.filter(c => String(c.unit_index ?? '') === String(state.commentUnitFilter))
        : comments;

    return `
        <div class="card dh-drawer-card">
            <div class="card-title-row">
                <h4><i class="fa-regular fa-comments" aria-hidden="true"></i> Unit Comments (${esc(filtered.length)})</h4>
                <div class="dh-drawer-header-actions">
                    <input type="number" id="dhCommentUnitFilterInput" class="dh-input-xs" min="0" value="${esc(state.commentUnitFilter)}" placeholder="Filter unit #" aria-label="Filter comments by unit index">
                    <button type="button" class="btn btn-secondary btn-sm" data-dh-action="close-drawer">Close</button>
                </div>
            </div>

            ${state.loadingDrawer ? '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading comments...</div>' : `
                <div class="dh-comments-list">
                    ${filtered.length === 0 ? '<div class="placeholder-item">No comments on this version yet.</div>' : filtered.map((c) => {
                        const vis = String(c.visibility || 'internal');
                        const status = String(c.status || 'open');
                        const isReply = Boolean(c.parent_comment_id);
                        return `
                            <div class="dh-comment-item${isReply ? ' is-reply' : ''}${status === 'resolved' ? ' is-resolved' : ''}">
                                <div class="dh-comment-head">
                                    <div class="dh-comment-author">
                                        <strong>${esc(c.author_username || 'user')}</strong>
                                        <span class="dh-role-pill">${esc(c.author_persona || 'member')}</span>
                                        <span class="status-tag ${vis === 'client_visible' ? 'info' : 'warning'} dh-tag-xs">${esc(vis)}</span>
                                        <span class="status-tag ${status === 'resolved' ? 'success' : 'muted'} dh-tag-xs">${esc(status)}</span>
                                        ${c.unit_index !== null && c.unit_index !== undefined ? `<span class="dh-ver-chip mono-num">Unit #${esc(c.unit_index)}</span>` : ''}
                                    </div>
                                    <span class="field-hint mono-num">${esc(formatTs(c.created_at))}</span>
                                </div>
                                <div class="dh-comment-body">${esc(c.body || '')}</div>
                                <div class="dh-comment-actions">
                                    ${canComment ? `
                                        <button type="button" class="btn btn-secondary btn-sm" data-dh-action="reply-comment" data-comment-id="${esc(c.id)}">
                                            <i class="fa-solid fa-reply" aria-hidden="true"></i> Reply
                                        </button>
                                    ` : ''}
                                    ${!isPortal && canComment ? `
                                        <button type="button" class="btn btn-secondary btn-sm" data-dh-action="toggle-resolve-comment" data-comment-id="${esc(c.id)}" data-next-status="${status === 'resolved' ? 'open' : 'resolved'}">
                                            <i class="fa-solid ${status === 'resolved' ? 'fa-rotate-left' : 'fa-check'}" aria-hidden="true"></i> ${status === 'resolved' ? 'Reopen' : 'Resolve'}
                                        </button>
                                        <button type="button" class="btn btn-secondary btn-sm" data-dh-action="promote-comment-learning" data-comment-id="${esc(c.id)}">
                                            <i class="fa-solid fa-brain" aria-hidden="true"></i> Promote to AI Learning Rule
                                        </button>
                                    ` : ''}
                                </div>
                            </div>
                        `;
                    }).join('')}
                </div>

                ${canComment ? `
                    <form id="dhCommentForm" class="dh-comment-form stack-form">
                        ${state.replyToCommentId ? `
                            <div class="dh-reply-banner">
                                <span>Replying to comment <code class="code-font">${esc(state.replyToCommentId)}</code></span>
                                <button type="button" class="btn btn-secondary btn-sm" data-dh-action="cancel-reply">Cancel</button>
                            </div>
                        ` : ''}
                        <div class="form-row">
                            <div class="form-group" style="max-width:140px;">
                                <label for="dhCommentUnitIdx">Unit # (Optional)</label>
                                <input type="number" id="dhCommentUnitIdx" min="0" value="${esc(state.commentUnitFilter)}" placeholder="e.g. 2">
                            </div>
                            ${!isPortal ? `
                                <div class="form-group" style="max-width:200px;">
                                    <label for="dhCommentVisibility">Visibility</label>
                                    <select id="dhCommentVisibility">
                                        <option value="internal">internal (Team Only)</option>
                                        <option value="client_visible">client_visible (Shared)</option>
                                    </select>
                                </div>
                            ` : `
                                <input type="hidden" id="dhCommentVisibility" value="client_visible">
                            `}
                        </div>
                        <div class="form-group">
                            <label for="dhCommentBody">Comment</label>
                            <textarea id="dhCommentBody" rows="3" maxlength="4000" required placeholder="Add review feedback, clarification, or decision note..."></textarea>
                        </div>
                        <div class="form-actions-end">
                            <button type="submit" class="btn btn-primary btn-sm">
                                <i class="fa-solid fa-paper-plane" aria-hidden="true"></i> Post Comment
                            </button>
                        </div>
                    </form>
                ` : ''}
            `}
        </div>
    `;
}

function renderAuditDrawerHtml() {
    const data = state.auditData;
    const logs = Array.isArray(data?.logs) ? data.logs : [];
    const chainValid = data?.chain_valid !== false;
    return `
        <div class="card dh-drawer-card">
            <div class="card-title-row">
                <div style="display:flex;align-items:center;gap:0.6rem;">
                    <h4><i class="fa-solid fa-shield-check" aria-hidden="true"></i> Hash-Chained Governance Audit Log</h4>
                    ${data ? `<span class="status-tag ${chainValid ? 'success' : 'danger'}">${chainValid ? 'Chain Verified' : 'Chain Mismatch'}</span>` : ''}
                </div>
                <button type="button" class="btn btn-secondary btn-sm" data-dh-action="close-drawer">Close</button>
            </div>
            ${state.loadingDrawer ? '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Verifying audit chain...</div>' : `
                ${logs.length === 0 ? '<div class="placeholder-item">No governance audit records found for this document.</div>' : `
                    <div class="dh-table-wrap">
                        <table class="data-table">
                            <thead>
                                <tr>
                                    <th>Timestamp</th>
                                    <th>Action</th>
                                    <th>Version</th>
                                    <th>Actor</th>
                                    <th>Status</th>
                                    <th>Summary</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${logs.map(l => `
                                    <tr>
                                        <td class="mono-num">${esc(formatTs(l.created_at))}</td>
                                        <td><span class="status-tag info">${esc(l.action || '')}</span></td>
                                        <td class="code-font">${esc(l.version || '—')}</td>
                                        <td class="code-font">${esc(l.actor_username || 'system')} (${esc(l.actor_persona || '')})</td>
                                        <td><span class="status-tag ${l.status === 'success' ? 'success' : 'danger'}">${esc(l.status || '')}</span></td>
                                        <td>${esc(l.summary || '')}</td>
                                    </tr>
                                `).join('')}
                            </tbody>
                        </table>
                    </div>
                `}
            `}
        </div>
    `;
}

function renderImpactDrawerHtml() {
    const data = state.impactData;
    const risk = String(data?.risk_level || 'low').toLowerCase();
    const riskCls = risk === 'critical' || risk === 'high' ? 'danger' : (risk === 'medium' ? 'warning' : 'success');
    return `
        <div class="card dh-drawer-card">
            <div class="card-title-row">
                <div style="display:flex;align-items:center;gap:0.6rem;">
                    <h4><i class="fa-solid fa-burst" aria-hidden="true"></i> Document Change Impact Preview</h4>
                    ${data ? `<span class="status-tag ${riskCls}">Risk: ${esc(risk.toUpperCase())}</span>` : ''}
                </div>
                <button type="button" class="btn btn-secondary btn-sm" data-dh-action="close-drawer">Close</button>
            </div>
            ${state.loadingDrawer ? '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Computing cross-source &amp; requirement impact...</div>' : (
                !data ? '<div class="placeholder-item">Impact analysis requires at least two versions or an active document comparison.</div>' : `
                    <div class="dh-impact-grid">
                        <div class="dh-impact-stat"><span class="telemetry-k">Changed Units</span><span class="telemetry-v mono-num">${esc((data.changed_units || []).length)}</span></div>
                        <div class="dh-impact-stat"><span class="telemetry-k">OpenAPI Breaking</span><span class="telemetry-v mono-num">${esc((data.openapi_breaking_changes || []).length)}</span></div>
                        <div class="dh-impact-stat"><span class="telemetry-k">Requirements</span><span class="telemetry-v mono-num">${esc((data.impacted_requirements || []).length)}</span></div>
                        <div class="dh-impact-stat"><span class="telemetry-k">Code Symbols</span><span class="telemetry-v mono-num">${esc((data.impacted_code_symbols || []).length)}</span></div>
                        <div class="dh-impact-stat"><span class="telemetry-k">Cross-Source</span><span class="telemetry-v mono-num">${esc((data.impacted_cross_source_contracts || []).length)}</span></div>
                        <div class="dh-impact-stat"><span class="telemetry-k">Test Intents</span><span class="telemetry-v mono-num">${esc((data.impacted_test_intents || []).length)}</span></div>
                    </div>
                    ${(data.openapi_breaking_changes || []).length > 0 ? `
                        <div class="dh-impact-list">
                            <strong>OpenAPI Breaking Changes:</strong>
                            <ul>${data.openapi_breaking_changes.map(c => `<li><code>${esc(typeof c === 'string' ? c : (c.summary || c.path || JSON.stringify(c)))}</code></li>`).join('')}</ul>
                        </div>
                    ` : ''}
                    ${(data.impacted_requirements || []).length > 0 ? `
                        <div class="dh-impact-list">
                            <strong>Impacted / Drifted Requirements:</strong>
                            <ul>${data.impacted_requirements.slice(0, 10).map(r => `<li><code class="code-font">${esc(r.req_code || r.id || '')}</code> — ${esc(r.title || '')}</li>`).join('')}</ul>
                        </div>
                    ` : ''}
                `
            )}
        </div>
    `;
}

function renderBaselinesDrawerHtml() {
    return renderBaselinesFullViewHtml(true);
}

function renderBaselinesFullViewHtml(compact = false) {
    const baselines = Array.isArray(state.baselines) ? state.baselines : [];
    const canBaseline = !PBWorkbench.isPortalOnly() && can('doc:baseline', { allowLegacyCollaborator: true });
    const cmp = state.crCompareData;

    const tagOptions = baselines.map(b => `<option value="${esc(b.release_tag)}">${esc(b.release_tag)} (${esc(b.status)})</option>`).join('');

    return `
        <div class="card dh-baselines-card">
            <div class="card-title-row">
                <div>
                    <h3><i class="fa-solid fa-bookmark" aria-hidden="true"></i> Release Baselines &amp; Scope Creep CR Compare</h3>
                    <p class="field-hint">Snapshot approved document versions into immutable release baselines and compare scope changes between tags.</p>
                </div>
                <div style="display:flex;gap:0.5rem;">
                    ${canBaseline ? `
                        <button type="button" class="btn btn-primary btn-sm" data-dh-action="open-create-baseline">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> Create Baseline
                        </button>
                    ` : ''}
                    ${compact ? `<button type="button" class="btn btn-secondary btn-sm" data-dh-action="close-drawer">Close</button>` : ''}
                </div>
            </div>

            <div class="dh-baselines-grid">
                <div>
                    <h4 class="dh-section-sub">Registered Baselines (${esc(baselines.length)})</h4>
                    ${baselines.length === 0 ? '<div class="placeholder-item">No release baselines created for this project yet.</div>' : `
                        <div class="dh-baseline-list">
                            ${baselines.map((b) => {
                                const bStatus = String(b.status || 'draft').toLowerCase();
                                const bCls = bStatus === 'frozen' || bStatus === 'released' ? 'success' : 'warning';
                                return `
                                    <div class="dh-baseline-row">
                                        <div>
                                            <div style="display:flex;align-items:center;gap:0.5rem;">
                                                <strong class="code-font">${esc(b.release_tag)}</strong>
                                                <span class="status-tag ${bCls}">${esc(bStatus)}</span>
                                                <span class="field-hint">branch: ${esc(b.branch || 'main')}</span>
                                            </div>
                                            <div>${esc(b.title || '')}</div>
                                            ${b.description ? `<div class="field-hint">${esc(b.description)}</div>` : ''}
                                        </div>
                                        <div>
                                            ${canBaseline && bStatus === 'draft' ? `
                                                <button type="button" class="btn btn-amber btn-sm" data-dh-action="freeze-baseline" data-release-tag="${esc(b.release_tag)}">
                                                    <i class="fa-solid fa-snowflake" aria-hidden="true"></i> Freeze
                                                </button>
                                            ` : `<span class="field-hint mono-num">${esc(b.frozen_at ? `Frozen ${formatTs(b.frozen_at)}` : '')}</span>`}
                                        </div>
                                    </div>
                                `;
                            }).join('')}
                        </div>
                    `}
                </div>

                <div>
                    <h4 class="dh-section-sub">Scope Creep / CR Compare</h4>
                    <form id="dhCrCompareForm" class="form-row dh-cr-form">
                        <div class="form-group flex-1">
                            <label for="dhCrBaseTag">Base Tag</label>
                            <select id="dhCrBaseTag" required>
                                <option value="">Select base tag...</option>
                                ${tagOptions}
                            </select>
                        </div>
                        <div class="form-group flex-1">
                            <label for="dhCrTargetTag">Target Tag</label>
                            <select id="dhCrTargetTag" required>
                                <option value="">Select target tag...</option>
                                ${tagOptions}
                            </select>
                        </div>
                        <button type="submit" class="btn btn-primary btn-sm">
                            <i class="fa-solid fa-code-compare" aria-hidden="true"></i> Compare CR
                        </button>
                    </form>

                    ${cmp ? `
                        <div class="dh-cr-result">
                            <div class="doc-diff-summary-strip">
                                <span class="diff-badge added">Added: ${esc((cmp.added_docs || []).length)}</span>
                                <span class="diff-badge modified">Changed: ${esc((cmp.changed_docs || []).length)}</span>
                                <span class="diff-badge deleted">Removed: ${esc((cmp.removed_docs || []).length)}</span>
                            </div>
                            ${(cmp.changed_docs || []).map(cd => `
                                <div class="diff-item">
                                    <div class="diff-item-header">
                                        <span class="diff-item-title code-font">${esc(cd.doc_key)}</span>
                                        <div style="display:flex;align-items:center;gap:0.4rem;">
                                            <span class="mono-num">${esc(cd.from_ver || cd.from_version || '')} → ${esc(cd.to_ver || cd.to_version || '')}</span>
                                            <button type="button" class="btn btn-secondary btn-sm"
                                                data-dh-action="open-cr-diff"
                                                data-doc-key="${esc(cd.doc_key)}"
                                                data-from-version="${esc(cd.from_ver || cd.from_version || '')}"
                                                data-to-version="${esc(cd.to_ver || cd.to_version || '')}">
                                                Diff
                                            </button>
                                        </div>
                                    </div>
                                    ${cd.diff_summary ? `<div class="field-hint">${esc(cd.diff_summary)}</div>` : ''}
                                </div>
                            `).join('')}
                            ${(cmp.added_docs || []).map(ad => `
                                <div class="diff-item"><span class="diff-change-badge added">added</span> <code class="code-font">${esc(ad.doc_key || ad)}</code> (${esc(ad.version || '')})</div>
                            `).join('')}
                            ${(cmp.removed_docs || []).map(rd => `
                                <div class="diff-item"><span class="diff-change-badge deleted">removed</span> <code class="code-font">${esc(rd.doc_key || rd)}</code> (${esc(rd.version || '')})</div>
                            `).join('')}
                        </div>
                    ` : '<div class="placeholder-item">Select two baseline tags to generate a Change Request (CR) delta report.</div>'}
                </div>
            </div>
        </div>
    `;
}

function renderSidebarListHtml(filteredDocs) {
    if (state.loadingList) {
        return '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading documents...</div>';
    }
    if (state.listError) {
        return `<div class="alert-banner alert-warning"><div class="alert-banner-body"><span>${esc(state.listError)}</span></div></div>`;
    }

    if (state.filters.historySearch && state.filters.q.trim()) {
        const hits = Array.isArray(state.historyHits) ? state.historyHits : [];
        if (hits.length === 0) {
            return `<div class="placeholder-item">${esc(tr('emptyNoHistory', { q: state.filters.q }))}</div>`;
        }
        return `
            <div class="dh-history-hits">
                <div class="field-hint" style="margin-bottom:0.4rem;">History Search Hits (${esc(hits.length)})</div>
                ${hits.map(h => `
                    <button type="button" class="dh-doc-item" data-dh-action="select-doc" data-doc-key="${esc(h.doc_key)}" data-version="${esc(h.version)}" data-source-id="${esc(h.source_id || '__default__')}" data-branch="${esc(h.branch || state.branch)}">
                        <div class="dh-doc-item-top">
                            <span class="dh-doc-item-title code-font">${esc(h.doc_key)}</span>
                            <span class="dh-ver-chip mono-num">${esc(h.version)}</span>
                        </div>
                        <div class="dh-doc-item-meta">
                            <span class="status-tag info dh-tag-xs">${esc(h.status || 'active')}</span>
                            <span>${esc(h.unit_title || `Unit #${h.unit_index ?? 0}`)}</span>
                        </div>
                        ${h.snippet ? `<div class="dh-hit-snippet">${esc(h.snippet)}</div>` : ''}
                    </button>
                `).join('')}
            </div>
        `;
    }

    const isVi = getDocLocale() === 'vi';
    const hasVirtualFolders = state.viewMode === 'explorer' && Array.isArray(state.folders) && state.folders.length > 0;
    const activeFolderBarHtml = state.filters.folderPath
        ? `
            <div class="dh-active-folder-bar">
                <span class="dh-active-folder-path code-font" title="${esc(state.filters.folderPath)}">
                    <i class="fa-solid fa-folder-open" aria-hidden="true"></i> ${esc(state.filters.folderPath)}
                </span>
                <button type="button" class="btn btn-secondary btn-xs" data-dh-action="clear-folder-filter" aria-label="${esc(isVi ? 'Bỏ lọc thư mục' : 'Clear folder filter')}">
                    × ${esc(isVi ? 'Tất cả' : 'All')}
                </button>
            </div>
        `
        : '';

    if (filteredDocs.length === 0) {
        if (hasVirtualFolders) {
            const tree = buildFolderTree([], state.folders);
            return `
                ${activeFolderBarHtml}
                <div class="dh-folder-tree">${renderFolderNodeHtml(tree, 0)}</div>
                <div class="placeholder-item" style="margin-top:0.5rem;">${esc(
                    state.filters.folderPath
                        ? (isVi ? `Chưa có tài liệu nào trong "${state.filters.folderPath}".` : `No documents in "${state.filters.folderPath}".`)
                        : tr('emptyNoMatch')
                )}</div>
            `;
        }
        const allDocs = Array.isArray(state.documents) ? state.documents : [];
        const totalDocs = allDocs.length;
        const hiddenDrafts = allDocs.filter(d => String(d.status || '').toLowerCase() === 'draft').length;
        const hasActiveFilters = Boolean(
            state.filters.q.trim() ||
            state.filters.scope ||
            state.filters.docGroup ||
            state.filters.docRole ||
            state.filters.sourceId ||
            state.filters.language ||
            state.filters.folderPath ||
            (state.filters.status && state.filters.status !== 'all') ||
            state.viewMode !== 'explorer'
        );
        if (totalDocs === 0 && !hasActiveFilters) {
            return `<div class="placeholder-item dh-onboarding-empty">${esc(tr('emptySidebarHub'))}</div>`;
        }
        if (state.viewMode === 'explorer' && state.filters.status === 'active' && hiddenDrafts > 0) {
            return `
                <div class="dh-draft-hint-banner">
                    <span><i class="fa-solid fa-circle-info" aria-hidden="true"></i> No <strong>Active</strong> docs here, but <strong>${esc(hiddenDrafts)} Draft</strong> document(s) exist.</span>
                    <button type="button" class="btn btn-secondary btn-xs" data-dh-action="quick-status" data-status="draft">Show Drafts (${esc(hiddenDrafts)})</button>
                </div>
            `;
        }
        return `${activeFolderBarHtml}<div class="placeholder-item">${esc(tr('emptyNoMatch'))}</div>`;
    }

    if (state.viewMode === 'approvals') {
        return `${activeFolderBarHtml}<div class="dh-tree-children">${filteredDocs.map(renderDocRowHtml).join('')}</div>`;
    }

    const tree = buildFolderTree(filteredDocs, state.folders);
    return `${activeFolderBarHtml}<div class="dh-folder-tree">${renderFolderNodeHtml(tree, 0)}</div>`;
}

function renderMainView() {
    if (!hostContainer) return;
    injectDocHubStyles();

    const perms = getDocHubPermissions();
    const {
        isPortal,
        canWrite,
        canImportServer,
        canQuickSync,
        canManageFolders,
        canPolicy,
        canSeeCodeGraph
    } = perms;
    const isVi = getDocLocale() === 'vi';

    const filteredDocs = getFilteredDocuments();
    const allDocs = Array.isArray(state.documents) ? state.documents : [];
    const nonArchivedDocs = allDocs.filter(d => String(d.status || 'active').toLowerCase() !== 'archived');
    const activeCount = nonArchivedDocs.filter(d => String(d.status || 'active').toLowerCase() === 'active').length;
    const approvedCount = nonArchivedDocs.filter(d => String(d.status || '').toLowerCase() === 'approved').length;
    const draftCount = nonArchivedDocs.filter(d => String(d.status || '').toLowerCase() === 'draft').length;
    const deprecatedCount = nonArchivedDocs.filter(d => String(d.status || '').toLowerCase() === 'deprecated').length;
    const inReviewCount = nonArchivedDocs.filter(d => String(d.approval_status || '').toLowerCase() === 'in_review').length;
    const archivedCount = allDocs.filter(d => String(d.status || '').toLowerCase() === 'archived').length;

    const sourceOptions = [
        `<option value="">${esc(tr('allSources'))}</option>`,
        `<option value="__shared__"${state.filters.sourceId === '__shared__' ? ' selected' : ''}>${esc(tr('sharedDocs'))} (__shared__)</option>`,
        `<option value="__default__"${state.filters.sourceId === '__default__' ? ' selected' : ''}>${isVi ? 'Gốc dự án' : 'Project Root'} (__default__)</option>`,
        ...(state.sources || []).map(s => {
            const sid = s.source_id || '';
            if (!sid) return '';
            const sel = state.filters.sourceId === sid ? ' selected' : '';
            return `<option value="${esc(sid)}"${sel}>${esc(tr('sourceLabel'))}: ${esc(s.display_name ? `${sid} (${s.display_name})` : sid)}</option>`;
        })
    ].join('');

    const groupOptions = renderDocGroupOptionsHtml(state.filters.docGroup, {
        includeBlank: true,
        blankLabel: isVi ? 'Tất cả nhóm tài liệu' : 'All Groups'
    });
    const roleOptions = renderDocRoleOptionsHtml(state.filters.docRole, {
        includeBlank: true,
        blankLabel: state.filters.docGroup
            ? (isVi ? 'Tất cả loại trong nhóm' : 'All Roles in Group')
            : tr('filterAllRoles'),
        filterGroup: state.filters.docGroup
    });

    const langOptions = LANGUAGES.map((l) => {
        const label = !l.value
            ? (isVi ? 'Tất cả ngôn ngữ' : 'All Languages')
            : (l.value === 'en'
                ? (isVi ? 'Tiếng Anh (en)' : 'English (en)')
                : (l.value === 'vi'
                    ? (isVi ? 'Tiếng Việt (vi)' : 'Vietnamese (vi)')
                    : (isVi ? 'Tiếng Nhật (ja)' : 'Japanese (ja)')));
        return `<option value="${esc(l.value)}"${state.filters.language === l.value ? ' selected' : ''}>${esc(label)}</option>`;
    }).join('');

    hostContainer.innerHTML = `
        <div class="card ges-doc-toolbar" role="region" aria-label="${esc(isVi ? 'Thanh công cụ tài liệu dự án' : 'Project documents toolbar')}">
            <div class="ges-doc-toolbar-row ges-doc-toolbar-main">
                <div class="ges-doc-toolbar-left">
                    <h2 class="ges-doc-toolbar-title">${esc(tr('title'))}</h2>
                    <span class="ges-doc-project-pill" title="${esc(state.projectId)} · ${esc(tr('branchLabel'))} ${esc(state.branch)}">
                        <i class="fa-regular fa-folder" aria-hidden="true"></i> ${esc(state.projectId)}
                    </span>
                    <div class="ges-doc-segment" role="group" aria-label="${esc(isVi ? 'Lớp tri thức' : 'Knowledge Layer')}">
                        <button type="button" class="ges-doc-seg-btn is-active" aria-current="page" data-knowledge-layer="documents">
                            <i class="fa-solid fa-file-lines" aria-hidden="true"></i>
                            ${esc(tr('segmentDocs'))} <span class="mono-num">(${esc(nonArchivedDocs.length)})</span>
                        </button>
                        ${canSeeCodeGraph ? `
                            <button type="button" class="ges-doc-seg-btn" data-dh-action="switch-to-codebase">
                                <i class="fa-solid fa-code" aria-hidden="true"></i> ${esc(tr('segmentCode'))}
                            </button>
                        ` : ''}
                    </div>
                </div>
                <div class="ges-doc-toolbar-actions">
                    ${canSeeCodeGraph ? `
                        <a href="/app/graph/explorer" class="ges-doc-icon-btn" data-route="/app/graph/explorer" data-route-link title="${esc(isVi ? 'Mở CodeGraph Explorer' : 'Open CodeGraph Explorer')}" aria-label="${esc(isVi ? 'Mở CodeGraph Explorer' : 'Open CodeGraph Explorer')}">
                            <i class="fa-solid fa-circle-nodes" aria-hidden="true"></i>
                        </a>
                    ` : ''}
                    ${canPolicy ? `
                        <button type="button" class="ges-doc-icon-btn" data-dh-action="open-governance-policy" title="${esc(tr('governancePolicy'))}" aria-label="${esc(tr('governancePolicy'))}">
                            <i class="fa-solid fa-sliders" aria-hidden="true"></i>
                        </button>
                    ` : ''}
                    <button type="button" class="ges-doc-icon-btn" data-dh-action="refresh" title="${esc(tr('refresh'))}" aria-label="${esc(tr('refresh'))}">
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i>
                    </button>
                    ${canManageFolders ? `
                        <button type="button" class="btn btn-secondary btn-sm" id="dhScaffoldFoldersBtn" data-dh-action="open-scaffold-folders">
                            <i class="fa-solid fa-folder-tree" aria-hidden="true"></i> ${esc(isVi ? 'Khởi tạo Cây Thư Mục Chuẩn' : 'Scaffold Standard Folders')}
                        </button>
                    ` : ''}
                    ${canQuickSync ? `
                        <button type="button" class="btn btn-secondary btn-sm" id="dhQuickSyncDocsBtn" data-dh-action="quick-sync-docs">
                            <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> ${esc(isVi ? 'Sync nhanh Tài liệu' : 'Quick Sync Docs')}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="dhBuildDocsModalBtn" data-dh-action="open-doc-build-modal">
                            <i class="fa-solid fa-server" aria-hidden="true"></i> ${esc(isVi ? 'Build & Sync Tài liệu (Server)' : 'Build & Sync Server Docs')}
                        </button>
                    ` : ''}
                    ${canImportServer ? `
                        <button type="button" class="btn btn-secondary btn-sm" id="dhServerDocPickerBtn" data-dh-action="open-server-doc-picker">
                            <i class="fa-solid fa-folder-open" aria-hidden="true"></i> ${esc(isVi ? 'Chọn Thư Mục Server' : 'Import from Server')}
                        </button>
                    ` : ''}
                    ${canWrite ? `
                        <button type="button" class="btn btn-secondary btn-sm" id="dhImportFromProjectBtn" data-dh-action="open-import-from-project" title="${esc(isVi ? 'Lấy tài liệu đã parse từ Project khác (không cần OCR / Parse lại)' : 'Import parsed documents from another project')}">
                            <i class="fa-solid fa-file-import" aria-hidden="true"></i> ${esc(isVi ? 'Từ Project khác' : 'From Project')}
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" id="dhKnowledgeIntakeBtn" data-dh-action="open-knowledge-intake">
                            <i class="fa-solid fa-circle-plus" aria-hidden="true"></i> ${esc(tr('intakeCta'))}
                        </button>
                    ` : ''}
                </div>
            </div>

            <div class="ges-doc-toolbar-row ges-doc-toolbar-filters">
                <div class="dh-view-tabs ges-doc-view-tabs" role="tablist" aria-label="${esc(isVi ? 'Các chế độ xem Kho tài liệu' : 'Document Hub Views')}">
                    <button type="button" role="tab" aria-selected="${state.viewMode === 'explorer' ? 'true' : 'false'}" class="dh-view-tab${state.viewMode === 'explorer' ? ' active' : ''}" data-dh-action="switch-view" data-view="explorer">
                        <i class="fa-solid fa-folder-tree" aria-hidden="true"></i> ${esc(tr('tabExplorer'))}
                    </button>
                    ${!isPortal ? `
                        <button type="button" role="tab" aria-selected="${state.viewMode === 'approvals' ? 'true' : 'false'}" class="dh-view-tab${state.viewMode === 'approvals' ? ' active' : ''}" data-dh-action="switch-view" data-view="approvals">
                            <i class="fa-solid fa-shield-halved" aria-hidden="true"></i> ${esc(tr('tabApprovals'))}
                            <span class="nav-badge mono-num">${esc(inReviewCount)}</span>
                        </button>
                        <button type="button" role="tab" aria-selected="${state.viewMode === 'baselines' ? 'true' : 'false'}" class="dh-view-tab${state.viewMode === 'baselines' ? ' active' : ''}" data-dh-action="switch-view" data-view="baselines">
                            <i class="fa-solid fa-bookmark" aria-hidden="true"></i> ${esc(tr('tabBaselines'))}
                        </button>
                        <button type="button" role="tab" aria-selected="${state.viewMode === 'trash' ? 'true' : 'false'}" class="dh-view-tab${state.viewMode === 'trash' ? ' active' : ''}" data-dh-action="switch-view" data-view="trash">
                            <i class="fa-solid fa-trash-can" aria-hidden="true"></i> ${esc(tr('tabTrash'))}
                            <span class="nav-badge mono-num">${esc(archivedCount)}</span>
                        </button>
                    ` : ''}
                </div>

                <div class="dh-status-chips dh-source-filter-chips ges-doc-source-chips" role="group" aria-label="${esc(isVi ? 'Lọc nhanh theo nguồn' : 'Quick source filters')}">
                    <button type="button" class="dh-status-chip${!state.filters.sourceId ? ' is-active' : ''}" data-dh-action="quick-source" data-source-id="">${esc(tr('sourceChipAll'))}</button>
                    <button type="button" class="dh-status-chip${state.filters.sourceId === '__shared__' ? ' is-active' : ''}" data-dh-action="quick-source" data-source-id="__shared__">${esc(tr('sourceChipShared'))}</button>
                    ${(state.sources || []).map((s) => {
                        const sid = String(s.source_id || '').trim();
                        if (!sid) return '';
                        return `<button type="button" class="dh-status-chip${state.filters.sourceId === sid ? ' is-active' : ''}" data-dh-action="quick-source" data-source-id="${esc(sid)}">${esc(s.display_name ? `${sid} · ${s.display_name}` : sid)}</button>`;
                    }).join('')}
                </div>

                <div class="ges-doc-strip-search">
                    <div class="dh-search-input-wrap">
                        <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i>
                        <input type="search" id="dhSearchInput" value="${esc(state.filters.q)}" placeholder="${esc(state.filters.historySearch ? tr('searchPlaceholderHistory') : tr('searchPlaceholderFilter'))}" aria-label="${esc(isVi ? 'Tìm kiếm tài liệu' : 'Search documents')}">
                    </div>
                    ${!isPortal ? `
                        <label class="checkbox-row dh-history-toggle" for="dhHistorySearchToggle" title="${esc(tr('searchHistory'))}">
                            <input type="checkbox" id="dhHistorySearchToggle" ${state.filters.historySearch ? 'checked' : ''}>
                            <span>${esc(tr('historyShort'))}</span>
                        </label>
                    ` : ''}
                </div>
            </div>
        </div>

        <div id="dhDocBuildStripAnchor"></div>

        ${renderApprovalQueueBanner(filteredDocs)}

        <div class="dh-shell${state.viewMode === 'baselines' ? ' is-single-pane' : ''}">
            ${state.viewMode !== 'baselines' ? `
                <aside class="card dh-sidebar" aria-label="${esc(isVi ? 'Bộ lọc và cây tài liệu' : 'Document filters and tree')}">
                    <div class="dh-filter-grid">
                        <select id="dhFilterScope" aria-label="${esc(isVi ? 'Lọc theo phạm vi' : 'Filter by scope')}">
                            <option value="">${esc(tr('filterAllScopes'))}</option>
                            <option value="project_shared"${state.filters.scope === 'project_shared' ? ' selected' : ''}>project_shared</option>
                            <option value="source"${state.filters.scope === 'source' ? ' selected' : ''}>source</option>
                        </select>
                        <select id="dhFilterGroup" aria-label="${esc(isVi ? 'Lọc theo nhóm tài liệu' : 'Filter by doc group')}">${groupOptions}</select>
                        <select id="dhFilterRole" aria-label="${esc(isVi ? 'Lọc theo loại tài liệu' : 'Filter by doc role')}">${roleOptions}</select>
                        <select id="dhFilterStatus" aria-label="${esc(isVi ? 'Lọc theo trạng thái' : 'Filter by status')}" ${state.viewMode === 'approvals' || state.viewMode === 'trash' ? 'disabled' : ''}>
                            <option value="all"${state.filters.status === 'all' ? ' selected' : ''}>${esc(tr('filterStatusAll'))} (${esc(nonArchivedDocs.length)})</option>
                            <option value="active"${state.filters.status === 'active' ? ' selected' : ''}>${isVi ? 'Đang hoạt động' : 'Active'} (${esc(activeCount)})</option>
                            <option value="draft"${state.filters.status === 'draft' ? ' selected' : ''}>${isVi ? 'Nháp' : 'Draft'} (${esc(draftCount)})</option>
                            <option value="in_review"${state.filters.status === 'in_review' ? ' selected' : ''}>${isVi ? 'Chờ duyệt' : 'In Review'} (${esc(inReviewCount)})</option>
                            <option value="approved"${state.filters.status === 'approved' ? ' selected' : ''}>${isVi ? 'Đã duyệt' : 'Approved'} (${esc(approvedCount)})</option>
                            <option value="deprecated"${state.filters.status === 'deprecated' ? ' selected' : ''}>${isVi ? 'Ngừng dùng' : 'Deprecated'} (${esc(deprecatedCount)})</option>
                            <option value="archived"${state.filters.status === 'archived' ? ' selected' : ''}>${isVi ? 'Đã lưu trữ' : 'Archived'} (${esc(archivedCount)})</option>
                        </select>
                        <select id="dhFilterSource" aria-label="${esc(isVi ? 'Lọc theo nguồn' : 'Filter by source')}">${sourceOptions}</select>
                        <select id="dhFilterLanguage" aria-label="${esc(isVi ? 'Lọc theo ngôn ngữ' : 'Filter by language')}">${langOptions}</select>
                    </div>

                    ${state.viewMode === 'explorer' && !isPortal ? `
                        <div class="dh-status-chips" role="group" aria-label="${esc(isVi ? 'Lọc nhanh theo trạng thái' : 'Quick status filters')}">
                            <button type="button" class="dh-status-chip${state.filters.status === 'all' ? ' is-active' : ''}" data-dh-action="quick-status" data-status="all">${esc(tr('quickAll'))} <span class="mono-num">${esc(nonArchivedDocs.length)}</span></button>
                            <button type="button" class="dh-status-chip${state.filters.status === 'active' ? ' is-active' : ''}" data-dh-action="quick-status" data-status="active">${esc(tr('quickActive'))} <span class="mono-num">${esc(activeCount)}</span></button>
                            <button type="button" class="dh-status-chip${state.filters.status === 'draft' ? ' is-active' : ''}" data-dh-action="quick-status" data-status="draft">${esc(tr('quickDraft'))} <span class="mono-num">${esc(draftCount)}</span></button>
                            ${inReviewCount > 0 ? `<button type="button" class="dh-status-chip${state.filters.status === 'in_review' ? ' is-active' : ''}" data-dh-action="quick-status" data-status="in_review">${esc(tr('quickInReview'))} <span class="mono-num">${esc(inReviewCount)}</span></button>` : ''}
                        </div>
                        ${draftCount > 0 && state.filters.status === 'active' && filteredDocs.length > 0 ? `
                            <div class="dh-draft-hint-banner">
                                <span><i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> <strong>${esc(draftCount)}</strong> ${isVi ? 'tài liệu Nháp bị ẩn bởi bộ lọc Đang hoạt động.' : 'Draft doc(s) hidden by Active filter.'}</span>
                                <button type="button" class="btn btn-secondary btn-xs" data-dh-action="quick-status" data-status="all">${isVi ? 'Xem tất cả' : 'Show All'}</button>
                            </div>
                        ` : ''}
                    ` : ''}

                    ${state.viewMode === 'explorer' ? `
                        <div class="dh-folder-tree-header">
                            <span class="dh-folder-tree-title">${esc(isVi ? 'Cây thư mục' : 'Folders')}</span>
                            <div class="dh-folder-header-actions">
                                ${canManageFolders ? `
                                    <button type="button" class="btn btn-secondary btn-xs" id="dhCreateFolderBtn" data-dh-action="open-create-folder">
                                        <i class="fa-solid fa-folder-plus" aria-hidden="true"></i> ${esc(isVi ? '+ Thư mục mới' : '+ New Folder')}
                                    </button>
                                ` : ''}
                            </div>
                        </div>
                    ` : ''}

                    <div class="dh-tree-container">
                        ${renderSidebarListHtml(filteredDocs)}
                    </div>
                </aside>
            ` : ''}

            <div class="dh-main-pane">
                ${renderDetailPaneHtml()}
            </div>
        </div>
    `;

    mountDocBuildToolbarStripIfAllowed(perms);
}

// =========================================================================
// Data Fetching
// =========================================================================

async function loadTaxonomy({ force = false } = {}) {
    if (state.taxonomyLoaded && !force) return state.taxonomy;
    try {
        const data = await PBWorkbench.apiJson('/sources/taxonomy');
        if (data && Array.isArray(data.groups) && data.groups.length > 0) {
            state.taxonomy = data;
            state.taxonomyLoaded = true;
            return state.taxonomy;
        }
    } catch (_) {
        // Fallback silently to DEFAULT_TAXONOMY
    }
    state.taxonomy = DEFAULT_TAXONOMY;
    return state.taxonomy;
}

async function loadFolders() {
    const targetProject = state.projectId || 'default';
    const effBranch = state.branch && state.branch !== '%' ? state.branch : 'main';
    const params = new URLSearchParams({
        project_id: targetProject,
        branch: effBranch,
        include_shared: 'true'
    });
    const effSrc = state.filters.sourceId || state.sourceId;
    if (effSrc) params.set('source_id', effSrc);
    try {
        const data = await PBWorkbench.apiJson(`/sources/folders?${params.toString()}`);
        if ((state.projectId || 'default') !== targetProject) return;
        state.folders = Array.isArray(data?.folders) ? data.folders : [];
        state.foldersLoaded = true;
    } catch (_) {
        if ((state.projectId || 'default') !== targetProject) return;
        state.folders = [];
        state.foldersLoaded = false;
    }
}

async function loadWorkspaceMetadata() {
    const targetProject = state.projectId || 'default';
    const proj = encodeURIComponent(targetProject);
    const [sourcesRes, topoRes, bindingsRes] = await Promise.allSettled([
        PBWorkbench.apiJson(`/master/sources?project_id=${proj}`),
        PBWorkbench.apiJson(`/master/topology?project_id=${proj}`),
        PBWorkbench.apiJson(`/sources/shared-bindings?project_id=${proj}&include_wildcard=true`),
        loadTaxonomy(),
        loadFolders()
    ]);
    if ((state.projectId || 'default') !== targetProject) return;

    if (sourcesRes.status === 'fulfilled') {
        state.sources = Array.isArray(sourcesRes.value?.sources) ? sourcesRes.value.sources : [];
    }
    if (topoRes.status === 'fulfilled') {
        const projItem = (topoRes.value?.projects || []).find(p => p.project_id === state.projectId) || topoRes.value?.projects?.[0];
        state.branches = Array.isArray(projItem?.branches) ? projItem.branches : [];
    }
    if (bindingsRes.status === 'fulfilled') {
        state.sharedBindings = Array.isArray(bindingsRes.value?.bindings) ? bindingsRes.value.bindings : [];
    }
}

async function loadDocuments({ preserveSelection = true } = {}) {
    const seq = (state.docFetchSeq = (state.docFetchSeq || 0) + 1);
    const requestedProject = state.projectId || 'default';
    state.loadingList = true;
    state.listError = '';
    renderMainView();

    try {
        const params = new URLSearchParams({
            project_id: requestedProject,
            status: 'all',
            include_shared: 'true'
        });
        if (state.branch && state.branch !== '%') params.set('branch', state.branch);
        if (state.filters.sourceId) params.set('source_id', state.filters.sourceId);
        else if (state.sourceId) params.set('source_id', state.sourceId);
        if (state.filters.docGroup) params.set('doc_group', state.filters.docGroup);
        if (state.filters.docRole) params.set('doc_role', state.filters.docRole);
        if (state.filters.folderPath && state.filters.folderPath !== '/') {
            params.set('folder_prefix', state.filters.folderPath);
        }

        const data = await PBWorkbench.apiJson(`/sources/documents?${params.toString()}`);
        if (seq !== state.docFetchSeq || requestedProject !== (state.projectId || 'default')) return;

        state.documents = Array.isArray(data?.documents) ? data.documents : [];
        const visible = getFilteredDocuments();

        if (!preserveSelection || !state.selectedDocKey) {
            if (visible.length > 0) {
                const first = visible[0];
                state.selectedDocKey = first.doc_key;
                state.selectedVersion = first.version || first.doc_version;
                state.selectedSourceId = first.source_id || '__default__';
                state.selectedBranch = first.branch || state.branch || 'main';
                state.selectedDocMeta = first;
            }
        } else {
            const match = state.documents.find(d => d.doc_key === state.selectedDocKey);
            if (match) state.selectedDocMeta = match;
        }
    } catch (err) {
        if (seq !== state.docFetchSeq || requestedProject !== (state.projectId || 'default')) return;
        state.listError = err?.message || 'Failed to load documents.';
    } finally {
        if (seq === state.docFetchSeq && requestedProject === (state.projectId || 'default')) {
            state.loadingList = false;
            renderMainView();
            if (state.selectedDocKey && state.viewMode !== 'baselines') {
                await loadSelectedDocumentDetails();
            }
        }
    }
}

async function runHistorySearch() {
    const q = state.filters.q.trim();
    if (!q || !state.filters.historySearch || PBWorkbench.isPortalOnly()) {
        state.historyHits = [];
        renderMainView();
        return;
    }
    state.loadingList = true;
    state.listError = '';
    renderMainView();

    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            q,
            include_superseded: 'true',
            limit: '30'
        });
        if (state.branch && state.branch !== '%') params.set('branch', state.branch);
        const effSrc = state.filters.sourceId || state.sourceId;
        if (effSrc) params.set('source_id', effSrc);

        const data = await PBWorkbench.apiJson(`/sources/documents/search-history?${params.toString()}`);
        state.historyHits = Array.isArray(data?.hits) ? data.hits : [];
    } catch (err) {
        state.historyHits = [];
        state.listError = err?.message || 'History search failed.';
    } finally {
        state.loadingList = false;
        renderMainView();
    }
}

async function loadSelectedDocumentDetails() {
    if (!state.selectedDocKey) return;
    state.loadingDetail = true;
    state.detailError = '';
    renderMainView();

    const docKeyEnc = encodeURIComponent(state.selectedDocKey);
    const effBranch = state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main';
    const effSource = state.selectedSourceId || state.sourceId || '';

    try {
        const verParams = new URLSearchParams({
            project_id: state.projectId || 'default',
            include_archived: 'true'
        });
        if (effBranch) verParams.set('branch', effBranch);
        if (effSource) verParams.set('source_id', effSource);

        const verRes = await PBWorkbench.apiJson(`/sources/documents/${docKeyEnc}/versions?${verParams.toString()}`);
        state.versions = Array.isArray(verRes?.versions) ? verRes.versions : [];

        if (!state.selectedVersion || !state.versions.some(v => (v.version || v.doc_version) === state.selectedVersion)) {
            if (state.versions.length > 0) {
                state.selectedVersion = state.versions[0].version || state.versions[0].doc_version;
            }
        }

        const activeVer = state.selectedVersion || 'v1';
        const contentParams = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: effBranch,
            format: 'both',
            unit_offset: String(state.unitOffset),
            unit_limit: String(state.unitLimit)
        });
        if (effSource) contentParams.set('source_id', effSource);

        state.contentData = await PBWorkbench.apiJson(
            `/sources/documents/${docKeyEnc}/versions/${encodeURIComponent(activeVer)}/content?${contentParams.toString()}`
        );
    } catch (err) {
        state.detailError = err?.message || 'Failed to load document version content.';
        state.contentData = null;
    } finally {
        state.loadingDetail = false;
        renderMainView();
        if (state.drawer) {
            await loadActiveDrawerData();
        }
    }
}

async function loadActiveDrawerData() {
    if (!state.drawer) return;
    if (state.drawer === 'baselines') {
        await loadBaselines();
        return;
    }
    if (!state.selectedDocKey) return;

    state.loadingDrawer = true;
    renderMainView();

    const docKeyEnc = encodeURIComponent(state.selectedDocKey);
    const verEnc = encodeURIComponent(state.selectedVersion || 'v1');
    const effBranch = state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main';
    const effSource = state.selectedSourceId || state.sourceId || '';

    try {
        if (state.drawer === 'comments') {
            const p = new URLSearchParams({ project_id: state.projectId || 'default', branch: effBranch });
            if (effSource) p.set('source_id', effSource);
            const data = await PBWorkbench.apiJson(`/sources/documents/${docKeyEnc}/versions/${verEnc}/comments?${p.toString()}`);
            state.comments = Array.isArray(data?.comments) ? data.comments : (Array.isArray(data) ? data : []);
        } else if (state.drawer === 'audit') {
            const p = new URLSearchParams({ project_id: state.projectId || 'default', branch: effBranch, limit: '50' });
            if (effSource) p.set('source_id', effSource);
            state.auditData = await PBWorkbench.apiJson(`/sources/documents/${docKeyEnc}/audit?${p.toString()}`);
        } else if (state.drawer === 'impact') {
            const versions = state.versions || [];
            const toVer = state.selectedVersion || versions[0]?.version || 'v1';
            const fromVer = versions.find(v => (v.version || v.doc_version) !== toVer)?.version || toVer;
            const p = new URLSearchParams({
                project_id: state.projectId || 'default',
                from_version: fromVer,
                to_version: toVer,
                branch: effBranch
            });
            if (effSource) p.set('source_id', effSource);
            state.impactData = await PBWorkbench.apiJson(`/sources/documents/${docKeyEnc}/impact?${p.toString()}`);
        }
    } catch (err) {
        PBWorkbench.showToast(err?.message || `Failed to load ${state.drawer}.`, 'warning');
    } finally {
        state.loadingDrawer = false;
        renderMainView();
    }
}

async function loadBaselines() {
    try {
        const p = new URLSearchParams({ project_id: state.projectId || 'default' });
        if (state.branch && state.branch !== '%') p.set('branch', state.branch);
        const data = await PBWorkbench.apiJson(`/dms/baselines?${p.toString()}`);
        state.baselines = Array.isArray(data?.baselines) ? data.baselines : (Array.isArray(data) ? data : []);
    } catch (_) {
        state.baselines = [];
    }
    renderMainView();
}

// =========================================================================
// Actions & Modals
// =========================================================================

function getActionDialog() {
    let dialog = document.getElementById(MODAL_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = MODAL_ID;
        dialog.className = 'wb-dialog wb-dialog-lg';
        dialog.setAttribute('aria-label', 'Document Hub Action');
        document.body.appendChild(dialog);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) dialog.close();
        });
    }
    return dialog;
}

function openKnowledgeIntakeModal() {
    injectDocHubStyles();
    const { canWrite, canImportServer } = getDocHubPermissions();
    if (!canWrite) {
        PBWorkbench.showToast('Vai trò hiện tại chỉ có quyền xem tài liệu trên dự án này.', 'warning');
        return;
    }
    const dialog = getActionDialog();
    const isVi = getDocLocale() === 'vi';
    const projectId = state.projectId || 'default';
    const repoLabel = state.sourceId || '<repo>';
    const cliCommand = `projectbrain graphify-sync --project ${projectId} --source-id ${repoLabel} --no-docs <path>`;

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                <h3><i class="fa-solid fa-circle-plus" aria-hidden="true"></i> ${esc(tr('intakeTitle'))}</h3>
            </div>
            <button type="button" class="btn btn-secondary btn-sm" id="dhIntakeCloseBtn">${esc(tr('intakeClose'))}</button>
        </div>
        <p class="field-hint">${esc(tr('intakeSubtitle'))}</p>
        <div class="dh-intake-grid">
            <section class="dh-intake-card">
                <h4><i class="fa-solid fa-file-lines" aria-hidden="true"></i> ${esc(tr('intakeDocTitle'))}</h4>
                <p class="description-text">${esc(tr('intakeDocDesc'))}</p>
                <div class="dh-intake-actions">
                    <button type="button" class="btn btn-primary btn-sm" id="dhIntakeUploadBtn">
                        <i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> ${esc(tr('intakeUpload'))}
                    </button>
                    ${canImportServer ? `
                        <button type="button" class="btn btn-secondary btn-sm" id="dhIntakeServerPickerBtn">
                            <i class="fa-solid fa-server" aria-hidden="true"></i> ${esc(isVi ? 'Chọn Thư Mục Server (Auto-classify 11 nhóm)' : 'Import from Server Folder (Auto-classify)')}
                        </button>
                    ` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" id="dhIntakeRagBtn">
                        <i class="fa-solid fa-folder-plus" aria-hidden="true"></i> ${esc(isVi ? 'Upload nhiều file / ZIP từ trình duyệt' : 'Upload local files / ZIP / folder')}
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" id="dhIntakeImportProjectBtn">
                        <i class="fa-solid fa-file-import" aria-hidden="true"></i> ${esc(isVi ? 'Lấy tài liệu đã parse từ Project khác (Không cần OCR / Parse lại)' : 'Import Parsed Docs from Another Project (No Re-OCR / Parse)')}
                    </button>
                </div>
            </section>
            <section class="dh-intake-card">
                <h4><i class="fa-solid fa-code" aria-hidden="true"></i> ${esc(tr('intakeCodeTitle'))}</h4>
                <p class="description-text">${esc(tr('intakeCodeDesc'))}</p>
                <pre id="dhIntakeCliCmd" class="dh-intake-cli" tabindex="0"><code>${esc(cliCommand)}</code></pre>
                <div class="dh-intake-actions">
                    <button type="button" class="btn btn-secondary btn-sm" id="dhIntakeCopyCliBtn">
                        <i class="fa-regular fa-copy" aria-hidden="true"></i> ${esc(tr('intakeCopyCli'))}
                    </button>
                    <button type="button" class="btn btn-primary btn-sm" id="dhIntakeSourcesBtn">
                        <i class="fa-solid fa-sitemap" aria-hidden="true"></i> ${esc(tr('intakeGoSources'))}
                    </button>
                </div>
            </section>
        </div>
    `;

    dialog.querySelector('#dhIntakeCloseBtn')?.addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhIntakeUploadBtn')?.addEventListener('click', () => {
        dialog.close();
        openUploadModal({ isNewVersion: false });
    });
    dialog.querySelector('#dhIntakeServerPickerBtn')?.addEventListener('click', async () => {
        dialog.close();
        await launchServerDocPicker();
    });
    dialog.querySelector('#dhIntakeRagBtn')?.addEventListener('click', () => {
        dialog.close();
        openBatchUploadModal();
    });
    dialog.querySelector('#dhIntakeImportProjectBtn')?.addEventListener('click', () => {
        dialog.close();
        openCrossProjectImportModal();
    });
    dialog.querySelector('#dhIntakeCopyCliBtn')?.addEventListener('click', async () => {
        const ok = await copyDocTextSafe(cliCommand, dialog);
        PBWorkbench.showToast(ok ? tr('intakeCopied') : tr('intakeCopyFailed'), ok ? 'success' : 'error', ok ? 2200 : 4200);
    });
    dialog.querySelector('#dhIntakeSourcesBtn')?.addEventListener('click', () => {
        dialog.close();
        navigateToKnowledgeLayer('sources');
    });

    dialog.showModal();
}

function getCrossProjectImportDialog() {
    let dialog = document.getElementById(CROSS_PROJECT_DIALOG_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = CROSS_PROJECT_DIALOG_ID;
        dialog.className = 'wb-dialog wb-dialog-lg dh-cross-import-dialog';
        dialog.setAttribute('aria-labelledby', 'dhCpDialogTitle');
        document.body.appendChild(dialog);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog && dialog.dataset.submitting !== 'true') dialog.close('cancel');
        });
    }
    return dialog;
}

function formatCrossProjectRoleBadge(roleRaw, isVi) {
    const role = String(roleRaw || '').trim().toLowerCase();
    if (!role) return isVi ? 'Thành viên' : 'Member';
    const labels = {
        admin: 'Admin',
        owner: isVi ? 'Chủ sở hữu' : 'Owner',
        maintainer: 'Maintainer',
        pm: 'PM',
        tech_lead: 'Tech Lead',
        ba: 'BA',
        qc: 'QC',
        developer: 'Developer',
        member: isVi ? 'Thành viên' : 'Member',
        kb_reader: 'KB Reader',
        doc_reader: 'Doc Reader',
        reader: isVi ? 'Chỉ đọc' : 'Reader'
    };
    return labels[role] || role;
}

export async function openCrossProjectImportModal(options = {}) {
    injectDocHubStyles();
    const isVi = getDocLocale() === 'vi';
    const targetProjectId = String(
        options?.targetProjectId || resolveDocHubProjectId({}, null) || state.projectId || 'default'
    ).trim() || 'default';
    if (options?.targetProjectId && state.projectId !== targetProjectId) {
        state.projectId = targetProjectId;
    }
    const { canWrite } = getDocHubPermissions();
    if (!canWrite) {
        PBWorkbench.showToast(
            isVi ? 'Vai trò hiện tại chỉ có quyền xem tài liệu trên dự án này.' : 'Current role has read-only document permissions on this project.',
            'warning'
        );
        return;
    }

    const dialog = getCrossProjectImportDialog();
    dialog.dataset.submitting = 'false';
    const targetBranch = String(
        options?.targetBranch || (state.branch && state.branch !== '%' ? state.branch : 'main')
    ).trim() || 'main';

    const cpState = {
        targetProjectId,
        targetBranch,
        targetSourceId: '__default__',
        loadingProjects: true,
        projectsError: '',
        projects: [],
        sourceProjectId: '',
        sourceBranch: 'main',
        sourceId: '',
        q: '',
        docRole: '',
        folderPath: '',
        loadingDocs: false,
        docsError: '',
        total: 0,
        documents: [],
        selectedDocKeys: new Set(),
        importAllFiltered: false,
        onConflict: 'skip',
        preserveFolders: true,
        copyRawBlobs: true,
        submitting: false,
        statusText: '',
        statusTone: 'muted',
        docsRequestSeq: 0
    };

    const roleOptionsHtml = renderDocRoleOptionsHtml('', {
        includeBlank: true,
        blankLabel: isVi ? 'Tất cả nhóm / loại tài liệu' : 'All Groups / Roles'
    });

    dialog.innerHTML = `
        <div class="dh-cp-header">
            <div class="dh-cp-header-text">
                <h3 id="dhCpDialogTitle">
                    <i class="fa-solid fa-file-import" aria-hidden="true"></i>
                    ${esc(isVi ? 'Lấy tài liệu đã parse từ Project khác' : 'Import Parsed Documents from Another Project')}
                </h3>
                <div class="dh-cp-banner">
                    <i class="fa-solid fa-bolt" aria-hidden="true"></i>
                    <span>${esc(isVi
                        ? 'Sao chép trực tiếp nội dung đã parse & vector — không cần OCR hay embedding lại'
                        : 'Directly copies parsed units & embeddings — no OCR or re-embedding required')}</span>
                </div>
            </div>
            <button type="button" class="btn-icon-only dh-cp-close-btn" id="dhCpCloseBtn" aria-label="${esc(isVi ? 'Đóng hộp thoại' : 'Close dialog')}">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
            </button>
        </div>

        <section class="dh-cp-section dh-cp-controls" aria-label="${esc(isVi ? 'Bước 1: Chọn dự án nguồn và bộ lọc' : 'Step 1: Source Project and Filters')}">
            <div class="dh-cp-step-label">
                <span class="dh-cp-step-num">1</span>
                <span>${esc(isVi ? 'Chọn Project nguồn & bộ lọc' : 'Source Project & Scope')}</span>
                <span class="dh-cp-source-meta" id="dhCpSourceMeta"></span>
            </div>
            <div class="dh-cp-controls-grid">
                <div class="dh-cp-field dh-cp-field-project">
                    <label for="dhCpSourceProject">${esc(isVi ? 'Project nguồn' : 'Source Project')}</label>
                    <select id="dhCpSourceProject" disabled>
                        <option value="">${esc(isVi ? 'Đang tải danh sách project...' : 'Loading projects...')}</option>
                    </select>
                </div>
                <div class="dh-cp-field dh-cp-field-branch">
                    <label for="dhCpSourceBranch">${esc(isVi ? 'Nhánh nguồn' : 'Source Branch')}</label>
                    <select id="dhCpSourceBranch" disabled>
                        <option value="main">main</option>
                    </select>
                </div>
                <div class="dh-cp-field dh-cp-field-search">
                    <label for="dhCpSearchInput">${esc(isVi ? 'Tìm kiếm' : 'Search')}</label>
                    <input type="search" id="dhCpSearchInput" placeholder="${esc(isVi ? 'Tìm tiêu đề, tên file, thư mục...' : 'Search title, filename, folder...')}">
                </div>
                <div class="dh-cp-field dh-cp-field-role">
                    <label for="dhCpRoleFilter">${esc(isVi ? 'Nhóm / Loại tài liệu' : 'Group / Doc Role')}</label>
                    <select id="dhCpRoleFilter">${roleOptionsHtml}</select>
                </div>
                <div class="dh-cp-field dh-cp-field-refresh">
                    <button type="button" class="btn btn-secondary btn-sm" id="dhCpRefreshBtn" title="${esc(isVi ? 'Làm mới danh sách tài liệu' : 'Refresh documents')}">
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(isVi ? 'Làm mới' : 'Refresh')}
                    </button>
                </div>
            </div>
        </section>

        <section class="dh-cp-section dh-cp-list-section" aria-label="${esc(isVi ? 'Bước 2: Chọn tài liệu đã parse' : 'Step 2: Select Parsed Documents')}">
            <div class="dh-cp-bulk-bar">
                <div class="dh-cp-bulk-actions">
                    <button type="button" class="btn btn-secondary btn-sm" id="dhCpSelectNewBtn">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(isVi ? 'Chọn tất cả tài liệu mới' : 'Select All New')}
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" id="dhCpSelectAllBtn">
                        ${esc(isVi ? 'Chọn tất cả' : 'Select All')}
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" id="dhCpClearSelectionBtn">
                        ${esc(isVi ? 'Bỏ chọn' : 'Clear')}
                    </button>
                </div>
                <div class="dh-cp-bulk-right">
                    <label class="checkbox-row dh-cp-import-all-wrap" id="dhCpImportAllWrap" hidden for="dhCpImportAllFiltered">
                        <input type="checkbox" id="dhCpImportAllFiltered">
                        <span id="dhCpImportAllLabel">${esc(isVi ? 'Import toàn bộ kết quả đang lọc' : 'Import all filtered results')}</span>
                    </label>
                    <span class="dh-cp-counter mono-num" id="dhCpSelectionCounter"></span>
                </div>
            </div>
            <div class="dh-cp-list" id="dhCpDocsList" role="list"></div>
        </section>

        <section class="dh-cp-section dh-cp-options" aria-label="${esc(isVi ? 'Bước 3: Tùy chọn lưu vào dự án đích' : 'Step 3: Target Options')}">
            <div class="dh-cp-options-grid">
                <div class="dh-cp-field">
                    <label for="dhCpConflictMode">${esc(isVi ? 'Xử lý trùng lặp' : 'On Conflict')}</label>
                    <select id="dhCpConflictMode">
                        <option value="skip" selected>${esc(isVi ? 'Bỏ qua nếu đã có' : 'Skip if already exists')}</option>
                        <option value="new_version">${esc(isVi ? 'Tạo phiên bản mới' : 'Create new version')}</option>
                        <option value="rename">${esc(isVi ? 'Đổi mã tài liệu' : 'Rename document key')}</option>
                    </select>
                </div>
                <div class="dh-cp-field">
                    <label for="dhCpTargetScope">${esc(isVi ? 'Phạm vi đích' : 'Target Scope')}</label>
                    <select id="dhCpTargetScope">
                        <option value="__default__" selected>${esc(isVi ? 'Tài liệu dự án (__default__)' : 'Project Documents (__default__)')}</option>
                        <option value="__shared__">${esc(isVi ? 'Dùng chung toàn dự án (__shared__)' : 'Project-Wide Shared (__shared__)')}</option>
                    </select>
                </div>
                <div class="dh-cp-checks">
                    <label class="checkbox-row" for="dhCpPreserveFolders">
                        <input type="checkbox" id="dhCpPreserveFolders" checked>
                        <span>${esc(isVi ? 'Giữ cấu trúc thư mục' : 'Preserve folder structure')}</span>
                    </label>
                    <label class="checkbox-row" for="dhCpCopyRawBlobs">
                        <input type="checkbox" id="dhCpCopyRawBlobs" checked>
                        <span id="dhCpCopyRawLabel">${esc(isVi ? 'Sao chép cả file gốc (nếu có quyền)' : 'Copy original raw files (if permitted)')}</span>
                    </label>
                </div>
            </div>
        </section>

        <div class="dh-cp-footer">
            <div class="dh-cp-status" id="dhCpStatusLine" role="status" aria-live="polite"></div>
            <div class="dh-cp-footer-actions">
                <button type="button" class="btn btn-secondary" id="dhCpCancelBtn">${esc(isVi ? 'Hủy' : 'Cancel')}</button>
                <button type="button" class="btn btn-primary" id="dhCpSubmitBtn" disabled>
                    <i class="fa-solid fa-file-import" aria-hidden="true"></i> ${esc(isVi ? 'Lấy 0 tài liệu đã chọn' : 'Import 0 Selected Docs')}
                </button>
            </div>
        </div>
    `;

    const sourceProjectEl = dialog.querySelector('#dhCpSourceProject');
    const sourceBranchEl = dialog.querySelector('#dhCpSourceBranch');
    const sourceMetaEl = dialog.querySelector('#dhCpSourceMeta');
    const searchInputEl = dialog.querySelector('#dhCpSearchInput');
    const roleFilterEl = dialog.querySelector('#dhCpRoleFilter');
    const refreshBtn = dialog.querySelector('#dhCpRefreshBtn');
    const selectNewBtn = dialog.querySelector('#dhCpSelectNewBtn');
    const selectAllBtn = dialog.querySelector('#dhCpSelectAllBtn');
    const clearSelBtn = dialog.querySelector('#dhCpClearSelectionBtn');
    const importAllWrapEl = dialog.querySelector('#dhCpImportAllWrap');
    const importAllCheckEl = dialog.querySelector('#dhCpImportAllFiltered');
    const importAllLabelEl = dialog.querySelector('#dhCpImportAllLabel');
    const counterEl = dialog.querySelector('#dhCpSelectionCounter');
    const docsListEl = dialog.querySelector('#dhCpDocsList');
    const conflictModeEl = dialog.querySelector('#dhCpConflictMode');
    const targetScopeEl = dialog.querySelector('#dhCpTargetScope');
    const preserveFoldersEl = dialog.querySelector('#dhCpPreserveFolders');
    const copyRawBlobsEl = dialog.querySelector('#dhCpCopyRawBlobs');
    const copyRawLabelEl = dialog.querySelector('#dhCpCopyRawLabel');
    const statusLineEl = dialog.querySelector('#dhCpStatusLine');
    const cancelBtn = dialog.querySelector('#dhCpCancelBtn');
    const closeBtn = dialog.querySelector('#dhCpCloseBtn');
    const submitBtn = dialog.querySelector('#dhCpSubmitBtn');

    let searchDebounceTimer = null;

    function getSelectedProjectObj() {
        return cpState.projects.find((p) => String(p.project_id) === String(cpState.sourceProjectId)) || null;
    }

    function renderSourceSelects() {
        if (cpState.loadingProjects) {
            sourceProjectEl.disabled = true;
            sourceProjectEl.innerHTML = `<option value="">${esc(isVi ? 'Đang tải danh sách project...' : 'Loading projects...')}</option>`;
            sourceBranchEl.disabled = true;
            sourceBranchEl.innerHTML = '<option value="main">main</option>';
            sourceMetaEl.innerHTML = '';
            return;
        }

        if (cpState.projectsError || cpState.projects.length === 0) {
            sourceProjectEl.disabled = true;
            sourceProjectEl.innerHTML = `<option value="">${esc(isVi ? 'Không có project nguồn khả dụng' : 'No readable source projects')}</option>`;
            sourceBranchEl.disabled = true;
            sourceBranchEl.innerHTML = '<option value="main">main</option>';
            sourceMetaEl.innerHTML = '';
            return;
        }

        sourceProjectEl.disabled = cpState.submitting;
        sourceProjectEl.innerHTML = cpState.projects.map((p) => {
            const pid = String(p.project_id || '');
            const labelName = p.name && p.name !== pid ? `${p.name} (${pid})` : pid;
            const docCount = Number(p.active_doc_count ?? 0);
            const roleLabel = formatCrossProjectRoleBadge(p.membership_role, isVi);
            const text = `${labelName} · ${docCount} ${isVi ? 'tài liệu' : 'docs'} · ${roleLabel}`;
            return `<option value="${esc(pid)}"${pid === cpState.sourceProjectId ? ' selected' : ''}>${esc(text)}</option>`;
        }).join('');

        const activeProj = getSelectedProjectObj();
        const branches = (Array.isArray(activeProj?.branches) && activeProj.branches.length > 0)
            ? activeProj.branches
            : ['main'];
        if (!branches.includes(cpState.sourceBranch)) {
            cpState.sourceBranch = branches.includes('main') ? 'main' : String(branches[0] || 'main');
        }
        sourceBranchEl.disabled = cpState.submitting;
        sourceBranchEl.innerHTML = branches.map((b) => {
            const br = String(b || 'main');
            return `<option value="${esc(br)}"${br === cpState.sourceBranch ? ' selected' : ''}>${esc(br)}</option>`;
        }).join('');

        if (activeProj) {
            const docCount = Number(activeProj.active_doc_count ?? 0);
            const roleLabel = formatCrossProjectRoleBadge(activeProj.membership_role, isVi);
            sourceMetaEl.innerHTML = `
                <span class="dh-cp-meta-pill">${esc(roleLabel)}</span>
                <span class="dh-cp-meta-pill mono-num">${esc(docCount)} ${esc(isVi ? 'tài liệu hoạt động' : 'active docs')}</span>
            `;
            if (copyRawLabelEl) {
                copyRawLabelEl.textContent = activeProj.can_download_raw === false
                    ? (isVi ? 'Sao chép cả file gốc (project nguồn không cấp quyền tải file gốc)' : 'Copy raw files (source project restricts raw download)')
                    : (isVi ? 'Sao chép cả file gốc (nếu có quyền)' : 'Copy original raw files (if permitted)');
            }
        } else {
            sourceMetaEl.innerHTML = '';
        }
    }

    function renderBulkBar() {
        const docs = cpState.documents || [];
        const totalDisplay = Math.max(Number(cpState.total || 0), docs.length);
        const selectedCount = cpState.importAllFiltered ? totalDisplay : cpState.selectedDocKeys.size;
        const hasNewDocs = docs.some((d) => String(d.target_status || 'new') === 'new');
        const controlsDisabled = cpState.submitting || cpState.loadingProjects || cpState.loadingDocs || docs.length === 0;

        selectNewBtn.disabled = controlsDisabled || !hasNewDocs;
        selectAllBtn.disabled = controlsDisabled;
        clearSelBtn.disabled = cpState.submitting || (cpState.selectedDocKeys.size === 0 && !cpState.importAllFiltered);

        const showImportAll = totalDisplay > 500 || (cpState.total > docs.length && docs.length > 0);
        if (importAllWrapEl) {
            importAllWrapEl.hidden = !showImportAll;
        }
        if (importAllCheckEl) {
            importAllCheckEl.checked = Boolean(cpState.importAllFiltered && showImportAll);
            importAllCheckEl.disabled = cpState.submitting || cpState.loadingDocs;
        }
        if (importAllLabelEl && showImportAll) {
            importAllLabelEl.textContent = isVi
                ? `Import toàn bộ kết quả đang lọc (${totalDisplay})`
                : `Import all filtered results (${totalDisplay})`;
        }

        if (counterEl) {
            counterEl.textContent = isVi
                ? `Đã chọn ${selectedCount} / ${totalDisplay} tài liệu`
                : `Selected ${selectedCount} / ${totalDisplay} docs`;
        }
    }

    function renderDocsList() {
        if (cpState.loadingProjects) {
            docsListEl.innerHTML = `
                <div class="dh-cp-empty">
                    <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                    <span>${esc(isVi ? 'Đang tải danh sách project bạn có quyền đọc...' : 'Loading readable projects...')}</span>
                </div>
            `;
            return;
        }

        if (cpState.projectsError) {
            docsListEl.innerHTML = `
                <div class="dh-cp-empty is-error">
                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                    <span>${esc(cpState.projectsError)}</span>
                </div>
            `;
            return;
        }

        if (cpState.projects.length === 0) {
            docsListEl.innerHTML = `
                <div class="dh-cp-empty">
                    <i class="fa-regular fa-folder-open" aria-hidden="true"></i>
                    <div>
                        <strong>${esc(isVi ? 'Chưa có Project nguồn nào khả dụng' : 'No readable source projects available')}</strong>
                        <p>${esc(isVi
                            ? 'Tài khoản của bạn chưa có quyền đọc trên project khác ngoài project hiện tại, hoặc chưa có project nào khác trong hệ thống.'
                            : 'Your account has no read access to other projects besides the current project.')}</p>
                    </div>
                </div>
            `;
            return;
        }

        if (cpState.loadingDocs) {
            docsListEl.innerHTML = `
                <div class="dh-cp-empty">
                    <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                    <span>${esc(isVi ? 'Đang tải danh sách tài liệu đã parse...' : 'Loading parsed documents...')}</span>
                </div>
            `;
            return;
        }

        if (cpState.docsError) {
            docsListEl.innerHTML = `
                <div class="dh-cp-empty is-error">
                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                    <span>${esc(cpState.docsError)}</span>
                </div>
            `;
            return;
        }

        if (!cpState.documents || cpState.documents.length === 0) {
            docsListEl.innerHTML = `
                <div class="dh-cp-empty">
                    <i class="fa-regular fa-file-lines" aria-hidden="true"></i>
                    <div>
                        <strong>${esc(isVi ? 'Không tìm thấy tài liệu phù hợp' : 'No matching parsed documents')}</strong>
                        <p>${esc(isVi
                            ? 'Hãy thử chọn project nguồn / nhánh khác hoặc xóa bớt bộ lọc tìm kiếm.'
                            : 'Try choosing another source project / branch or clearing the search filters.')}</p>
                    </div>
                </div>
            `;
            return;
        }

        docsListEl.innerHTML = cpState.documents.map((doc) => {
            const docKey = String(doc.doc_key || '');
            const title = String(doc.title || doc.filename || docKey);
            const filename = String(doc.filename || docKey);
            const folderPath = normalizeFolderPath(doc.folder_path || '/');
            const version = String(doc.version || 'v1');
            const totalUnits = Number(doc.total_units ?? 0);
            const targetStatus = String(doc.target_status || 'new').toLowerCase();
            const isChecked = cpState.importAllFiltered || cpState.selectedDocKeys.has(docKey);

            let badgeClass = 'is-new';
            let badgeText = isVi ? 'Mới' : 'New';
            let badgeTitle = isVi ? 'Chưa tồn tại trong dự án đích' : 'Not yet present in target project';
            if (targetStatus === 'unchanged') {
                badgeClass = 'is-unchanged';
                badgeText = isVi ? 'Đã có (trùng nội dung)' : 'Exists (identical)';
                badgeTitle = isVi
                    ? `Nội dung trùng khớp với dự án đích${doc.target_version ? ` (${doc.target_version})` : ''}`
                    : `Identical content exists in target${doc.target_version ? ` (${doc.target_version})` : ''}`;
            } else if (targetStatus === 'conflict') {
                badgeClass = 'is-conflict';
                badgeText = isVi ? 'Khác phiên bản' : 'Different version';
                badgeTitle = isVi
                    ? `Đã có mã tài liệu này ở dự án đích${doc.target_version ? ` (${doc.target_version})` : ''} với nội dung khác`
                    : `Document key exists in target${doc.target_version ? ` (${doc.target_version})` : ''} with different content`;
            }

            const roleMeta = doc.doc_role ? getDocRoleMeta(doc.doc_role) : null;
            const roleText = roleMeta
                ? (isVi ? (roleMeta.label_vi || roleMeta.label_en || doc.doc_role) : (roleMeta.label_en || doc.doc_role))
                : String(doc.doc_role || '');

            return `
                <label class="dh-cp-row${isChecked ? ' is-selected' : ''}" role="listitem">
                    <input type="checkbox" class="dh-cp-row-check" data-doc-key="${esc(docKey)}" ${isChecked ? 'checked' : ''} ${cpState.importAllFiltered || cpState.submitting ? 'disabled' : ''}>
                    <div class="dh-cp-row-main">
                        <div class="dh-cp-row-headline">
                            <span class="dh-cp-row-title" title="${esc(title)}">${esc(title)}</span>
                            ${filename && filename !== title ? `<span class="dh-cp-row-filename" title="${esc(filename)}">${esc(filename)}</span>` : ''}
                        </div>
                        <div class="dh-cp-row-meta">
                            <span class="dh-cp-chip" title="${esc(folderPath)}">
                                <i class="fa-regular fa-folder" aria-hidden="true"></i> ${esc(folderPath)}
                            </span>
                            ${roleText ? `<span class="dh-cp-chip">${esc(roleText)}</span>` : ''}
                            <span class="dh-cp-chip mono-num">${esc(version)}</span>
                            <span class="dh-cp-chip mono-num">${esc(totalUnits)} ${esc(isVi ? 'đoạn' : 'units')}</span>
                        </div>
                    </div>
                    <span class="dh-cp-status-badge ${badgeClass}" title="${esc(badgeTitle)}">${esc(badgeText)}</span>
                </label>
            `;
        }).join('');
    }

    function renderFooter() {
        const totalDisplay = Math.max(Number(cpState.total || 0), (cpState.documents || []).length);
        const count = cpState.importAllFiltered ? totalDisplay : cpState.selectedDocKeys.size;
        const canSubmit = !cpState.submitting
            && !cpState.loadingProjects
            && !cpState.loadingDocs
            && Boolean(cpState.sourceProjectId)
            && (cpState.importAllFiltered ? totalDisplay > 0 : cpState.selectedDocKeys.size > 0);

        submitBtn.disabled = !canSubmit;
        cancelBtn.disabled = cpState.submitting;
        refreshBtn.disabled = cpState.submitting || cpState.loadingProjects || !cpState.sourceProjectId;

        if (cpState.submitting) {
            submitBtn.innerHTML = `<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(isVi ? 'Đang sao chép tài liệu...' : 'Importing documents...')}`;
        } else if (cpState.importAllFiltered) {
            submitBtn.innerHTML = `<i class="fa-solid fa-file-import" aria-hidden="true"></i> ${esc(isVi ? `Lấy toàn bộ ${count} tài liệu đang lọc` : `Import All ${count} Filtered Docs`)}`;
        } else {
            submitBtn.innerHTML = `<i class="fa-solid fa-file-import" aria-hidden="true"></i> ${esc(isVi ? `Lấy ${count} tài liệu đã chọn` : `Import ${count} Selected Docs`)}`;
        }

        if (statusLineEl) {
            const defaultInfo = isVi
                ? `Đích: ${cpState.targetProjectId} · nhánh ${cpState.targetBranch}`
                : `Target: ${cpState.targetProjectId} · branch ${cpState.targetBranch}`;
            const text = cpState.statusText || defaultInfo;
            statusLineEl.textContent = text;
            statusLineEl.className = `dh-cp-status is-${cpState.statusTone || 'muted'}`;
        }
    }

    function renderAllParts() {
        renderSourceSelects();
        renderBulkBar();
        renderDocsList();
        renderFooter();
    }

    async function fetchSourceDocuments() {
        if (!cpState.sourceProjectId) {
            cpState.documents = [];
            cpState.total = 0;
            cpState.selectedDocKeys.clear();
            cpState.importAllFiltered = false;
            renderAllParts();
            return;
        }
        const seq = ++cpState.docsRequestSeq;
        cpState.loadingDocs = true;
        cpState.docsError = '';
        cpState.selectedDocKeys.clear();
        cpState.importAllFiltered = false;
        renderBulkBar();
        renderDocsList();
        renderFooter();

        try {
            const params = new URLSearchParams({
                source_project_id: cpState.sourceProjectId,
                target_project_id: cpState.targetProjectId,
                source_branch: cpState.sourceBranch || 'main',
                source_id: cpState.sourceId || '',
                target_branch: cpState.targetBranch || 'main',
                target_source_id: cpState.targetSourceId || '__default__',
                q: cpState.q.trim(),
                doc_role: cpState.docRole || '',
                folder_path: cpState.folderPath || '',
                limit: '500'
            });
            const data = await PBWorkbench.apiJson(`/sources/cross-project/documents?${params.toString()}`);
            if (seq !== cpState.docsRequestSeq) return;
            cpState.documents = Array.isArray(data?.documents) ? data.documents : [];
            cpState.total = Number(data?.total ?? cpState.documents.length);
            cpState.docsError = '';
        } catch (err) {
            if (seq !== cpState.docsRequestSeq) return;
            cpState.documents = [];
            cpState.total = 0;
            cpState.docsError = err?.message || (isVi ? 'Không thể tải danh sách tài liệu từ project nguồn.' : 'Failed to load documents from source project.');
        } finally {
            if (seq === cpState.docsRequestSeq) {
                cpState.loadingDocs = false;
                renderBulkBar();
                renderDocsList();
                renderFooter();
            }
        }
    }

    async function fetchReadableProjects() {
        cpState.loadingProjects = true;
        cpState.projectsError = '';
        renderAllParts();

        try {
            const params = new URLSearchParams({
                exclude_project_id: cpState.targetProjectId
            });
            const data = await PBWorkbench.apiJson(`/sources/cross-project/readable-projects?${params.toString()}`);
            const projects = Array.isArray(data?.projects) ? data.projects : [];
            cpState.projects = projects;
            if (projects.length > 0) {
                const preferred = projects.find((p) => Number(p.active_doc_count ?? 0) > 0) || projects[0];
                cpState.sourceProjectId = String(preferred.project_id || '');
                const branches = Array.isArray(preferred.branches) && preferred.branches.length > 0
                    ? preferred.branches
                    : ['main'];
                cpState.sourceBranch = branches.includes('main') ? 'main' : String(branches[0] || 'main');
            } else {
                cpState.sourceProjectId = '';
            }
        } catch (err) {
            cpState.projects = [];
            cpState.sourceProjectId = '';
            cpState.projectsError = err?.message || (isVi ? 'Không thể tải danh sách project nguồn.' : 'Failed to load readable projects.');
        } finally {
            cpState.loadingProjects = false;
            renderAllParts();
            if (cpState.sourceProjectId) {
                await fetchSourceDocuments();
            }
        }
    }

    closeBtn?.addEventListener('click', () => {
        if (!cpState.submitting) dialog.close('cancel');
    });
    cancelBtn?.addEventListener('click', () => {
        if (!cpState.submitting) dialog.close('cancel');
    });

    sourceProjectEl?.addEventListener('change', () => {
        cpState.sourceProjectId = sourceProjectEl.value;
        const projObj = getSelectedProjectObj();
        const branches = Array.isArray(projObj?.branches) && projObj.branches.length > 0
            ? projObj.branches
            : ['main'];
        cpState.sourceBranch = branches.includes('main') ? 'main' : String(branches[0] || 'main');
        renderSourceSelects();
        fetchSourceDocuments();
    });

    sourceBranchEl?.addEventListener('change', () => {
        cpState.sourceBranch = sourceBranchEl.value || 'main';
        fetchSourceDocuments();
    });

    searchInputEl?.addEventListener('input', () => {
        cpState.q = searchInputEl.value || '';
        clearTimeout(searchDebounceTimer);
        searchDebounceTimer = setTimeout(() => {
            fetchSourceDocuments();
        }, 260);
    });

    searchInputEl?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            clearTimeout(searchDebounceTimer);
            cpState.q = searchInputEl.value || '';
            fetchSourceDocuments();
        }
    });

    roleFilterEl?.addEventListener('change', () => {
        cpState.docRole = roleFilterEl.value || '';
        fetchSourceDocuments();
    });

    refreshBtn?.addEventListener('click', () => {
        fetchSourceDocuments();
    });

    selectNewBtn?.addEventListener('click', () => {
        cpState.importAllFiltered = false;
        cpState.selectedDocKeys.clear();
        (cpState.documents || []).forEach((d) => {
            if (String(d.target_status || 'new').toLowerCase() === 'new' && d.doc_key) {
                cpState.selectedDocKeys.add(String(d.doc_key));
            }
        });
        renderBulkBar();
        renderDocsList();
        renderFooter();
    });

    selectAllBtn?.addEventListener('click', () => {
        cpState.importAllFiltered = false;
        cpState.selectedDocKeys.clear();
        (cpState.documents || []).forEach((d) => {
            if (d.doc_key) cpState.selectedDocKeys.add(String(d.doc_key));
        });
        renderBulkBar();
        renderDocsList();
        renderFooter();
    });

    clearSelBtn?.addEventListener('click', () => {
        cpState.importAllFiltered = false;
        cpState.selectedDocKeys.clear();
        renderBulkBar();
        renderDocsList();
        renderFooter();
    });

    importAllCheckEl?.addEventListener('change', () => {
        cpState.importAllFiltered = Boolean(importAllCheckEl.checked);
        renderBulkBar();
        renderDocsList();
        renderFooter();
    });

    docsListEl?.addEventListener('change', (e) => {
        const cb = e.target.closest('.dh-cp-row-check');
        if (!cb || cpState.importAllFiltered || cpState.submitting) return;
        const dk = cb.getAttribute('data-doc-key');
        if (!dk) return;
        if (cb.checked) {
            cpState.selectedDocKeys.add(dk);
        } else {
            cpState.selectedDocKeys.delete(dk);
        }
        const row = cb.closest('.dh-cp-row');
        if (row) row.classList.toggle('is-selected', cb.checked);
        renderBulkBar();
        renderFooter();
    });

    conflictModeEl?.addEventListener('change', () => {
        cpState.onConflict = conflictModeEl.value || 'skip';
    });

    targetScopeEl?.addEventListener('change', () => {
        cpState.targetSourceId = targetScopeEl.value || '__default__';
        fetchSourceDocuments();
    });

    preserveFoldersEl?.addEventListener('change', () => {
        cpState.preserveFolders = Boolean(preserveFoldersEl.checked);
    });

    copyRawBlobsEl?.addEventListener('change', () => {
        cpState.copyRawBlobs = Boolean(copyRawBlobsEl.checked);
    });

    submitBtn?.addEventListener('click', async () => {
        if (cpState.submitting || !cpState.sourceProjectId) return;
        if (!cpState.importAllFiltered && cpState.selectedDocKeys.size === 0) return;

        cpState.submitting = true;
        dialog.dataset.submitting = 'true';
        cpState.statusText = isVi
            ? 'Đang sao chép tài liệu đã parse và tái sử dụng vector...'
            : 'Copying parsed documents and reusing vectors...';
        cpState.statusTone = 'info';
        renderSourceSelects();
        renderBulkBar();
        renderDocsList();
        renderFooter();

        try {
            const payload = {
                source_project_id: cpState.sourceProjectId,
                source_branch: cpState.sourceBranch || 'main',
                source_id: cpState.sourceId || '',
                target_project_id: cpState.targetProjectId,
                target_branch: cpState.targetBranch || 'main',
                target_source_id: cpState.targetSourceId || '__default__',
                doc_keys: cpState.importAllFiltered ? [] : Array.from(cpState.selectedDocKeys),
                import_all_filtered: Boolean(cpState.importAllFiltered),
                q: cpState.q.trim(),
                doc_role: cpState.docRole || '',
                folder_path: cpState.folderPath || '',
                on_conflict: cpState.onConflict || 'skip',
                preserve_folders: Boolean(cpState.preserveFolders),
                target_folder_path: null,
                copy_raw_blobs: Boolean(cpState.copyRawBlobs)
            };

            const res = await PBWorkbench.apiJson('/sources/cross-project/import', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });

            const imported = Number(res?.imported_count ?? 0);
            const reused = Number(res?.reused_vectors_count ?? 0);
            const skipped = Number(res?.skipped_count ?? 0);
            const failed = Number(res?.failed_count ?? 0);

            const baseMsg = isVi
                ? `Đã lấy ${imported} tài liệu (${reused} vector tái sử dụng), bỏ qua ${skipped} trùng lặp`
                : `Imported ${imported} docs (${reused} vectors reused), skipped ${skipped} duplicates`;
            const toastMsg = failed > 0
                ? `${baseMsg}${isVi ? `, ${failed} lỗi` : `, ${failed} failed`}`
                : baseMsg;
            const toastTone = (imported === 0 && failed > 0) ? 'warning' : 'success';

            dialog.dataset.submitting = 'false';
            PBWorkbench.showToast(toastMsg, toastTone, 5200);
            dialog.close('imported');

            state.projectId = cpState.targetProjectId;
            state.foldersLoaded = false;
            await Promise.all([
                loadWorkspaceMetadata(),
                loadDocuments({ preserveSelection: false })
            ]);
        } catch (err) {
            cpState.submitting = false;
            dialog.dataset.submitting = 'false';
            cpState.statusText = err?.message || (isVi ? 'Lỗi khi lấy tài liệu từ project nguồn.' : 'Failed to import documents.');
            cpState.statusTone = 'error';
            renderSourceSelects();
            renderBulkBar();
            renderDocsList();
            renderFooter();
            PBWorkbench.showToast(cpState.statusText, 'error');
        }
    });

    if (!dialog.open) {
        dialog.showModal();
    }
    await fetchReadableProjects();
}

function openUploadModal({ isNewVersion = false } = {}) {
    injectDocHubStyles();
    const { canWrite } = getDocHubPermissions();
    if (!canWrite) {
        PBWorkbench.showToast('Vai trò hiện tại chỉ có quyền xem tài liệu trên dự án này.', 'warning');
        return;
    }
    const dialog = getActionDialog();
    const doc = isNewVersion ? (getActiveVersionRecord() || state.selectedDocMeta || {}) : {};
    const curVersion = isNewVersion ? (state.selectedVersion || doc.version || 'v1') : '';
    const effSource = (isNewVersion ? doc.source_id : state.sourceId) || '__default__';
    const effScope = isNewVersion ? (doc.scope || 'source') : (effSource === '__shared__' ? 'project_shared' : 'source');
    const initialRawFolder = isNewVersion ? doc.folder_path : (state.filters.folderPath || '');
    const initialParts = parseFixedFolderParts(initialRawFolder, isNewVersion ? (doc.doc_role || 'general') : 'general');
    const effRole = isNewVersion
        ? (doc.doc_role || getDefaultRoleForGroup(initialParts.groupId))
        : (initialRawFolder && FIXED_ROOT_FOLDER_SET.has(initialParts.groupId) ? getDefaultRoleForGroup(initialParts.groupId) : 'general');
    const effLang = isNewVersion ? (doc.language || 'en') : 'en';
    const effFolder = initialParts.subfolder ? `${initialParts.root}/${initialParts.subfolder}` : initialParts.root;
    const effTitle = isNewVersion ? (doc.title || '') : '';
    const versionBadgeText = isNewVersion ? `${state.selectedDocKey} @ ${curVersion || 'v1'}` : '';

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                <h3><i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> ${isNewVersion ? `Tải phiên bản mới cho ${esc(state.selectedDocKey)}` : 'Tải tài liệu lên (Upload Versioned Document)'}</h3>
                ${versionBadgeText ? `<span class="status-tag info code-font">${esc(versionBadgeText)}</span>` : ''}
            </div>
            <button type="button" class="btn btn-secondary btn-sm" id="dhCloseModalBtn">Đóng</button>
        </div>
        <div id="dhUploadErrorBanner" class="alert-banner alert-warning" hidden role="alert">
            <div class="alert-banner-body">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                <div id="dhUploadErrorMsg"></div>
            </div>
        </div>
        <div id="dhUploadConflictBanner" class="alert-banner alert-warning" hidden>
            <div class="alert-banner-body">
                <i class="fa-solid fa-code-branch" aria-hidden="true"></i>
                <div id="dhUploadConflictMsg">409 Conflict detected.</div>
            </div>
            <div style="display:flex;gap:0.4rem;">
                <button type="button" class="btn btn-secondary btn-sm" id="dhConflictDiffBtn">View Diff</button>
                <button type="button" class="btn btn-primary btn-sm" id="dhConflictRetryBtn">Reload &amp; Retry</button>
            </div>
        </div>
        <form id="dhUploadForm" class="stack-form">
            <div class="form-group">
                <label for="dhUpFile">Tệp tài liệu (PDF, DOCX, XLSX, PPTX, MD, TXT)</label>
                <div id="dhUpDropzone" class="dh-dropzone" role="button" tabindex="0" aria-label="Kéo thả tệp vào đây hoặc nhấn để chọn tệp">
                    <input type="file" id="dhUpFile" class="dh-dropzone-input" accept=".pdf,.docx,.xlsx,.xls,.pptx,.csv,.txt,.md,.png,.jpg,.jpeg">
                    <i class="fa-solid fa-cloud-arrow-up dh-dropzone-icon" aria-hidden="true"></i>
                    <div class="dh-dropzone-title" id="dhUpDropzoneTitle">Kéo &amp; thả tệp vào đây, hoặc nhấn để chọn từ máy</div>
                    <div class="dh-dropzone-hint">Hỗ trợ PDF, DOCX, XLSX, PPTX, MD, TXT</div>
                    <div id="dhUpFilePreview" class="dh-dropzone-file-pill" hidden>
                        <i class="fa-regular fa-file-lines" aria-hidden="true"></i>
                        <span class="dh-dropzone-file-name" id="dhUpFileName"></span>
                        <span class="mono-num field-hint" id="dhUpFileSize"></span>
                    </div>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhUpFolderRoot">Thư mục Taxonomy cố định (Bắt buộc) *</label>
                    <select id="dhUpFolderRoot" required aria-label="Thư mục Taxonomy cố định">
                        ${buildFixedFolderOptionsHtml(initialParts.root)}
                    </select>
                </div>
                <div class="form-group">
                    <label for="dhUpSubfolder">Thư mục con tùy chọn (slug an toàn)</label>
                    <input type="text" id="dhUpSubfolder" value="${esc(initialParts.subfolder)}" placeholder="VD: api-v2 (tùy chọn)" autocomplete="off">
                </div>
            </div>
            <div class="dh-create-folder-preview" style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
                <div>
                    <span class="field-hint">Đường dẫn lưu trữ chuẩn:</span>
                    <code id="dhUpFolderPreview" class="code-font">${esc(effFolder)}</code>
                </div>
                <span id="dhUpSyncHint" class="field-hint">Đồng bộ 2 chiều với Doc Role</span>
                <input type="hidden" id="dhUpFolder" value="${esc(effFolder)}">
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhUpTitle">Tên tài liệu (Title)</label>
                    <input type="text" id="dhUpTitle" value="${esc(effTitle)}" placeholder="VD: Đặc tả nghiệp vụ (tự điền theo tên tệp)">
                </div>
                <div class="form-group">
                    <label for="dhUpRole">Loại tài liệu (Doc Role)</label>
                    <select id="dhUpRole">
                        ${buildRoleOptionsWithGroupHighlight(effRole, initialParts.groupId)}
                    </select>
                </div>
            </div>
            <div class="form-group">
                <label for="dhUpSummary">Ghi chú thay đổi (Change Summary)</label>
                <input type="text" id="dhUpSummary" value="" placeholder="Mô tả ngắn gọn nội dung hoặc thay đổi ở phiên bản này">
            </div>

            <details class="pb-advanced-disclosure" id="dhUpAdvancedDetails">
                <summary>
                    <span class="pb-disclosure-title">Tùy chọn nâng cao (Doc Key, Versioning &amp; Multi-Source)</span>
                    ${versionBadgeText ? `<span class="status-tag info code-font pb-disclosure-hint">${esc(versionBadgeText)}</span>` : '<span class="pb-disclosure-hint">Mặc định tự động</span>'}
                </summary>
                <div class="stack-form">
                    <div class="ai-settings-row">
                        <div class="form-group">
                            <label for="dhUpDocKey">Document Key (doc_key)</label>
                            <input type="text" id="dhUpDocKey" value="${esc(isNewVersion ? state.selectedDocKey : '')}" placeholder="e.g. payment-srs (auto if blank)" pattern="[a-z0-9][a-z0-9_-]{0,127}">
                        </div>
                        <div class="form-group">
                            <label for="dhUpDocVersion">Explicit Version (Optional)</label>
                            <input type="text" id="dhUpDocVersion" placeholder="Auto-increment (or e.g. v2)">
                        </div>
                    </div>
                    <div class="ai-settings-row">
                        <div class="form-group">
                            <label for="dhUpBaseVersion">Base Version</label>
                            <input type="text" id="dhUpBaseVersion" value="${esc(curVersion)}" placeholder="e.g. v1">
                        </div>
                        <div class="form-group">
                            <label for="dhUpExpectedParent">Expected Parent Version (Optimistic Lock)</label>
                            <input type="text" id="dhUpExpectedParent" value="${esc(curVersion)}" placeholder="Prevents stale overwrite">
                        </div>
                    </div>
                    <div class="ai-settings-row">
                        <div class="form-group">
                            <label for="dhUpScope">Scope</label>
                            <select id="dhUpScope">
                                <option value="source"${effScope === 'source' ? ' selected' : ''}>source</option>
                                <option value="project_shared"${effScope === 'project_shared' ? ' selected' : ''}>project_shared</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label for="dhUpSourceId">Source ID</label>
                            <input type="text" id="dhUpSourceId" value="${esc(effSource)}" placeholder="__default__ or __shared__">
                        </div>
                    </div>
                    <div class="ai-settings-row">
                        <div class="form-group">
                            <label for="dhUpLang">Language</label>
                            <select id="dhUpLang">
                                <option value="en"${effLang === 'en' ? ' selected' : ''}>en</option>
                                <option value="vi"${effLang === 'vi' ? ' selected' : ''}>vi</option>
                                <option value="ja"${effLang === 'ja' ? ' selected' : ''}>ja</option>
                            </select>
                        </div>
                    </div>
                </div>
            </details>

            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhCancelUploadBtn">Hủy</button>
                <button type="submit" class="btn btn-primary" id="dhSubmitUploadBtn">
                    <i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> Tải lên &amp; Lưu phiên bản
                </button>
            </div>
        </form>
    `;

    dialog.querySelector('#dhCloseModalBtn').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhCancelUploadBtn').addEventListener('click', () => dialog.close());

    const dropzone = dialog.querySelector('#dhUpDropzone');
    const fileInput = dialog.querySelector('#dhUpFile');
    const filePreview = dialog.querySelector('#dhUpFilePreview');
    const fileNameEl = dialog.querySelector('#dhUpFileName');
    const fileSizeEl = dialog.querySelector('#dhUpFileSize');
    const dropTitleEl = dialog.querySelector('#dhUpDropzoneTitle');
    const titleInput = dialog.querySelector('#dhUpTitle');
    const errBanner = dialog.querySelector('#dhUploadErrorBanner');
    const errMsgEl = dialog.querySelector('#dhUploadErrorMsg');

    let selectedFile = null;
    let titleManuallyEdited = Boolean(effTitle.trim());

    titleInput?.addEventListener('input', (e) => {
        titleManuallyEdited = e.target.value.trim().length > 0;
    });
    const folderRootEl = dialog.querySelector('#dhUpFolderRoot');
    const subfolderEl = dialog.querySelector('#dhUpSubfolder');
    const folderInputEl = dialog.querySelector('#dhUpFolder');
    const folderPreviewEl = dialog.querySelector('#dhUpFolderPreview');
    const syncHintEl = dialog.querySelector('#dhUpSyncHint');
    const roleSelectEl = dialog.querySelector('#dhUpRole');

    const showInlineUploadErr = (msg) => {
        if (errBanner && errMsgEl) {
            errMsgEl.textContent = msg;
            errBanner.hidden = false;
        }
    };
    const clearInlineUploadErr = () => {
        if (errBanner) errBanner.hidden = true;
    };

    const syncDerivedFolder = () => {
        const res = combineAndValidateFixedFolder(folderRootEl?.value, subfolderEl?.value);
        if (res.ok) {
            if (folderInputEl) folderInputEl.value = res.folderPath;
            if (folderPreviewEl) folderPreviewEl.textContent = res.folderPath;
            clearInlineUploadErr();
        } else {
            if (folderInputEl) folderInputEl.value = '';
            if (folderPreviewEl) folderPreviewEl.textContent = 'Không hợp lệ';
        }
        return res;
    };

    folderRootEl?.addEventListener('change', () => {
        const rootVal = String(folderRootEl.value || '').replace(/^\/+/, '');
        const check = syncDerivedFolder();
        if (check.ok && roleSelectEl) {
            const curRoleGroup = resolveDocGroupFromTaxonomy(roleSelectEl.value, state.taxonomy);
            const nextRole = curRoleGroup === rootVal ? roleSelectEl.value : getDefaultRoleForGroup(rootVal);
            roleSelectEl.innerHTML = buildRoleOptionsWithGroupHighlight(nextRole, rootVal);
            roleSelectEl.value = nextRole;
            if (syncHintEl) {
                syncHintEl.textContent = curRoleGroup === rootVal
                    ? `Nhóm khớp: ${rootVal}`
                    : `Đã đồng bộ Doc Role → ${nextRole} (${rootVal})`;
            }
        }
    });

    subfolderEl?.addEventListener('input', syncDerivedFolder);

    roleSelectEl?.addEventListener('change', (e) => {
        const selectedRole = String(e.target.value || 'general').trim().toLowerCase();
        const grp = resolveDocGroupFromTaxonomy(selectedRole, state.taxonomy);
        const safeGrp = FIXED_ROOT_FOLDER_SET.has(grp) ? grp : '11-general';
        if (folderRootEl && folderRootEl.value !== `/${safeGrp}`) {
            folderRootEl.value = `/${safeGrp}`;
            roleSelectEl.innerHTML = buildRoleOptionsWithGroupHighlight(selectedRole, safeGrp);
            roleSelectEl.value = selectedRole;
            if (syncHintEl) {
                syncHintEl.textContent = `Đã đồng bộ Thư mục cố định → /${safeGrp}`;
            }
        }
        syncDerivedFolder();
    });

    const applySelectedFile = (file) => {
        if (!file) return;
        selectedFile = file;
        dropzone?.classList.add('is-has-file');
        if (dropTitleEl) dropTitleEl.textContent = 'Đã chọn tệp — nhấn hoặc kéo tệp khác để thay đổi';
        if (fileNameEl) fileNameEl.textContent = file.name;
        if (fileSizeEl) fileSizeEl.textContent = `(${formatFileSize(file.size)})`;
        if (filePreview) filePreview.hidden = false;
        if (titleInput && (!titleInput.value.trim() || !titleManuallyEdited)) {
            const derived = deriveTitleFromFilename(file.name);
            if (derived) titleInput.value = derived;
        }
    };

    dropzone?.addEventListener('click', (e) => {
        if (e.target === fileInput) return;
        fileInput?.click();
    });
    dropzone?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            fileInput?.click();
        }
    });
    ['dragenter', 'dragover'].forEach((evtName) => {
        dropzone?.addEventListener(evtName, (e) => {
            e.preventDefault();
            e.stopPropagation();
            dropzone.classList.add('is-dragover');
        });
    });
    dropzone?.addEventListener('dragleave', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!dropzone.contains(e.relatedTarget)) {
            dropzone.classList.remove('is-dragover');
        }
    });
    dropzone?.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzone.classList.remove('is-dragover');
        const f = e.dataTransfer?.files?.[0];
        if (!f) return;
        try {
            if (typeof DataTransfer !== 'undefined' && fileInput) {
                const dt = new DataTransfer();
                dt.items.add(f);
                fileInput.files = dt.files;
            }
        } catch (_) {
            // Fallback uses selectedFile closure
        }
        applySelectedFile(f);
    });
    fileInput?.addEventListener('change', () => {
        const f = fileInput.files?.[0];
        if (f) applySelectedFile(f);
    });

    const form = dialog.querySelector('#dhUploadForm');
    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const file = fileInput?.files?.[0] || selectedFile;
        if (!file) {
            PBWorkbench.showToast('Vui lòng chọn hoặc kéo thả tệp cần tải lên.', 'warning');
            return;
        }

        const folderCheck = syncDerivedFolder();
        if (!folderCheck.ok || folderCheck.folderPath === '/') {
            showInlineUploadErr(folderCheck.errorMessage || INVALID_FIXED_FOLDER_MSG_VI);
            PBWorkbench.showToast(folderCheck.errorMessage || INVALID_FIXED_FOLDER_MSG_VI, 'warning');
            return;
        }

        const submitBtn = dialog.querySelector('#dhSubmitUploadBtn');
        submitBtn.disabled = true;
        clearInlineUploadErr();
        const fd = new FormData();
        fd.append('file', file);
        fd.append('project_id', state.projectId || 'default');
        fd.append('branch', state.branch === '%' ? 'main' : (state.branch || 'main'));

        const setOpt = (name, id) => {
            const v = dialog.querySelector(`#${id}`)?.value?.trim();
            if (v) fd.append(name, v);
        };
        setOpt('title', 'dhUpTitle');
        setOpt('doc_key', 'dhUpDocKey');
        setOpt('doc_version', 'dhUpDocVersion');
        setOpt('base_version', 'dhUpBaseVersion');
        setOpt('expected_parent_version', 'dhUpExpectedParent');
        setOpt('scope', 'dhUpScope');
        setOpt('doc_role', 'dhUpRole');
        setOpt('source_id', 'dhUpSourceId');
        fd.append('folder_path', folderCheck.folderPath);
        setOpt('language', 'dhUpLang');
        setOpt('change_summary', 'dhUpSummary');

        try {
            const res = await PBWorkbench.apiFetch('/sources/upload', { method: 'POST', body: fd });
            if (res.status === 409) {
                const msg = await PBWorkbench.extractApiError(res, 'Version conflict: a newer version exists.');
                const banner = dialog.querySelector('#dhUploadConflictBanner');
                dialog.querySelector('#dhUploadConflictMsg').textContent = msg;
                banner.hidden = false;
                const advDetails = dialog.querySelector('#dhUpAdvancedDetails');
                if (advDetails) advDetails.open = true;
                dialog.querySelector('#dhConflictDiffBtn').onclick = () => {
                    const dk = dialog.querySelector('#dhUpDocKey').value.trim() || state.selectedDocKey;
                    if (dk) {
                        openDocDiffViewer({
                            projectId: state.projectId,
                            docKey: dk,
                            versions: state.versions,
                            branches: state.branches,
                            sources: state.sources,
                            branch: state.selectedBranch || state.branch,
                            sourceId: dialog.querySelector('#dhUpSourceId').value.trim()
                        });
                    }
                };
                dialog.querySelector('#dhConflictRetryBtn').onclick = async () => {
                    banner.hidden = true;
                    await loadDocuments({ preserveSelection: true });
                    const latest = (state.versions || [])[0]?.version || '';
                    if (latest) {
                        dialog.querySelector('#dhUpBaseVersion').value = latest;
                        dialog.querySelector('#dhUpExpectedParent').value = latest;
                    }
                };
                submitBtn.disabled = false;
                return;
            }
            if (!res.ok) {
                const errInfo = await extractUploadErrorInfo(res, 'Upload failed.');
                showInlineUploadErr(errInfo.message);
                PBWorkbench.showToast(errInfo.message, errInfo.isInvalidFixed ? 'warning' : 'error', errInfo.isInvalidFixed ? 5500 : 4000);
                submitBtn.disabled = false;
                return;
            }
            const data = await res.json();
            dialog.close();
            showUploadDiskSyncToast(data, { isBatch: false });
            state.selectedDocKey = data.doc_key;
            state.selectedVersion = data.doc_version;
            state.selectedSourceId = data.source_id || dialog.querySelector('#dhUpSourceId').value.trim() || '__default__';
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
            notifyDocsChanged();
        } catch (err) {
            const msg = err?.message || 'Upload failed.';
            showInlineUploadErr(msg);
            PBWorkbench.showToast(msg, 'error');
            submitBtn.disabled = false;
        }
    });

    dialog.showModal();
}

const _RAG_ALLOWED_EXTS = new Set([
    '.md', '.txt', '.csv', '.json', '.yaml', '.yml',
    '.pdf', '.docx', '.xlsx', '.pptx',
    '.png', '.jpg', '.jpeg', '.webp', '.xml', '.zip'
]);
const _RAG_DOC_EXTS = new Set(['.md', '.txt', '.pdf', '.docx', '.pptx', '.xlsx']);
const _RAG_DATA_EXTS = new Set(['.json', '.yaml', '.yml', '.csv', '.xml']);
const _RAG_SKIP_SEGMENTS = new Set([
    '.git', '.svn', '.hg', 'node_modules', '.venv', 'venv', '__pycache__',
    'dist', 'build', 'bin', 'obj', '.projectbrain', '.pytest_cache',
    '.mypy_cache', '.ruff_cache', '.next', '.nuxt', 'target', 'coverage'
]);

function _formatFileBytes(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function _getFileExtLower(name) {
    const str = String(name || '');
    const idx = str.lastIndexOf('.');
    return idx >= 0 ? str.slice(idx).toLowerCase() : '(none)';
}

function _shouldSkipBrowserRelPath(relPath) {
    const parts = String(relPath || '').replace(/\\/g, '/').split('/').filter(Boolean);
    for (let i = 0; i < parts.length; i++) {
        const seg = parts[i];
        if (seg.startsWith('.')) return true;
        if (i < parts.length - 1 && _RAG_SKIP_SEGMENTS.has(seg)) return true;
    }
    return false;
}

function openBatchUploadModal(options = {}) {
    injectDocHubStyles();
    if (options?.defaultTab === 'folder' || options?.defaultTab === 'server') {
        const existingDialog = document.getElementById(MODAL_ID);
        if (existingDialog && existingDialog.open) existingDialog.close();
        launchServerDocPicker();
        return;
    }

    const dialog = getActionDialog();
    const isVi = getDocLocale() === 'vi';
    const { canWrite, canImportServer } = getDocHubPermissions();
    if (!canWrite) {
        PBWorkbench.showToast('Vai trò hiện tại chỉ có quyền xem tài liệu trên dự án này.', 'warning');
        return;
    }
    const batchInitialParts = parseFixedFolderParts(state.filters.folderPath || '', 'general');
    const batchInitialFolder = batchInitialParts.subfolder ? `${batchInitialParts.root}/${batchInitialParts.subfolder}` : batchInitialParts.root;
    const batchInitialRole = state.filters.folderPath ? getDefaultRoleForGroup(batchInitialParts.groupId) : 'general';
    const modalState = {
        uploadItems: [],   // { id, file, relative_path, filename, ext, size_bytes, supported, selected }
        filterText: ''
    };

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-layer-group" aria-hidden="true"></i> ${esc(isVi ? 'Upload nhiều file & Tạo RAG (Browser / Server Workspace)' : 'Batch Upload & RAG Ingest')}</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhBatchClose">${esc(isVi ? 'Đóng' : 'Close')}</button>
        </div>
        <div class="dh-rag-tabs" role="tablist" aria-label="${esc(isVi ? 'Chế độ nạp dữ liệu RAG' : 'RAG ingest mode')}">
            <button type="button" role="tab" class="dh-rag-tab active" aria-selected="true" data-rag-mode="upload">
                <i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> ${esc(isVi ? '1. Upload trực tiếp (Files / ZIP / Thư mục máy)' : '1. Browser Upload (Files / ZIP / Folder)')}
            </button>
            ${canImportServer ? `
            <button type="button" role="tab" class="dh-rag-tab" aria-selected="false" data-rag-mode="server">
                <i class="fa-solid fa-server" aria-hidden="true"></i> ${esc(isVi ? '2. Chọn Thư Mục Server (Auto-classify 11 nhóm)' : '2. Server Folder Picker (11-Group Auto-Classify)')}
            </button>` : ''}
        </div>

        <form id="dhBatchForm" class="stack-form">
            <div id="dhRagUploadPane" class="dh-rag-pane">
                <div class="dh-rag-pick-row">
                    <label class="btn btn-secondary btn-sm dh-file-trigger">
                        <i class="fa-solid fa-file-circle-plus" aria-hidden="true"></i> ${esc(isVi ? 'Chọn nhiều file / .zip' : 'Select files / .zip')}
                        <input type="file" id="dhBatchFiles" multiple hidden accept=".zip,.pdf,.docx,.xlsx,.xls,.pptx,.csv,.txt,.md,.json,.yaml,.yml,.xml,.png,.jpg,.jpeg,.webp">
                    </label>
                    <label class="btn btn-secondary btn-sm dh-file-trigger">
                        <i class="fa-solid fa-folder-tree" aria-hidden="true"></i> ${esc(isVi ? 'Chọn thư mục từ máy' : 'Select local folder')}
                        <input type="file" id="dhBatchDirFiles" webkitdirectory directory multiple hidden>
                    </label>
                    <span class="description-text" style="margin:0;font-size:0.8rem;">
                        ${esc(isVi ? 'Sau khi chọn, tick bỏ bớt file không cần thiết trước khi phân tách tạo RAG.' : 'Review and untick unwanted files before ingesting.')}
                    </span>
                </div>
            </div>

            <div class="dh-rag-selector-box">
                <div class="dh-rag-selector-toolbar">
                    <input type="search" id="dhRagFilterInput" placeholder="${esc(isVi ? 'Lọc theo tên hoặc đường dẫn file...' : 'Filter by filename or path...')}" value="">
                    <div class="dh-rag-quick-ticks">
                        <button type="button" class="btn btn-secondary btn-xs" id="dhTickAllValid">${esc(isVi ? 'Tick tất cả hợp lệ' : 'All valid')}</button>
                        <button type="button" class="btn btn-secondary btn-xs" id="dhTickDocsOnly">Docs (.md/.pdf/.docx)</button>
                        <button type="button" class="btn btn-secondary btn-xs" id="dhTickDataOnly">Data (.json/.yaml/.csv)</button>
                        <button type="button" class="btn btn-secondary btn-xs" id="dhUntickAll">${esc(isVi ? 'Bỏ chọn hết' : 'None')}</button>
                    </div>
                </div>
                <div id="dhRagSelectorSummary" class="dh-rag-selector-summary"></div>
                <div id="dhRagFileList" class="dh-rag-file-list"></div>
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhBatchScope">Scope</label>
                    <select id="dhBatchScope">
                        <option value="source">source</option>
                        <option value="project_shared">project_shared</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="dhBatchSource">Source ID</label>
                    <input type="text" id="dhBatchSource" value="${esc(state.sourceId || '__default__')}">
                </div>
                <div class="form-group">
                    <label for="dhBatchDocRole">${esc(isVi ? 'Loại tài liệu (Doc Role)' : 'Doc Role')}</label>
                    <select id="dhBatchDocRole">
                        ${buildRoleOptionsWithGroupHighlight(batchInitialRole, batchInitialParts.groupId)}
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhBatchFolderRoot">${esc(isVi ? 'Thư mục Taxonomy cố định (Bắt buộc) *' : 'Fixed Taxonomy Root Folder *')}</label>
                    <select id="dhBatchFolderRoot" required>
                        ${buildFixedFolderOptionsHtml(batchInitialParts.root)}
                    </select>
                </div>
                <div class="form-group">
                    <label for="dhBatchSubfolder">${esc(isVi ? 'Thư mục con tùy chọn' : 'Optional Subfolder Slug')}</label>
                    <input type="text" id="dhBatchSubfolder" value="${esc(batchInitialParts.subfolder)}" placeholder="vd: specs-v2">
                    <input type="hidden" id="dhBatchFolder" value="${esc(batchInitialFolder)}">
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhBatchInitialStatus">${esc(isVi ? 'Trạng thái ban đầu' : 'Initial Status')}</label>
                    <select id="dhBatchInitialStatus">
                        <option value="">Policy Default (Recommended)</option>
                        <option value="draft">draft</option>
                        <option value="active">active</option>
                    </select>
                </div>
            </div>
            <label class="pcop-check-label">
                <input type="checkbox" id="dhPreserveSubfolders" checked>
                <span>${isVi
                    ? 'Giữ nguyên cấu trúc thư mục con vào Document Hub (VD: <code class="code-font">/02-design/billing/...</code>)'
                    : 'Preserve subfolder hierarchy in Document Hub (e.g. <code class="code-font">/02-design/billing/...</code>)'}</span>
            </label>

            <div id="dhBatchResults" class="dh-batch-results" hidden></div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhBatchCancel">${esc(isVi ? 'Hủy' : 'Cancel')}</button>
                <button type="submit" class="btn btn-primary" id="dhBatchSubmit" disabled>
                    <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(isVi ? 'Phân tách & Tạo RAG' : 'Upload & Ingest RAG')} (<span id="dhBatchSubmitCount">0</span>)
                </button>
            </div>
        </form>
    `;

    const summaryEl = dialog.querySelector('#dhRagSelectorSummary');
    const listEl = dialog.querySelector('#dhRagFileList');
    const submitBtn = dialog.querySelector('#dhBatchSubmit');
    const submitCountEl = dialog.querySelector('#dhBatchSubmitCount');

    function renderSelector() {
        const items = modalState.uploadItems;
        const needle = modalState.filterText.trim().toLowerCase();
        const visible = needle
            ? items.filter((it) => it.relative_path.toLowerCase().includes(needle) || it.ext.includes(needle))
            : items;
        const selectedValid = items.filter((it) => it.selected && it.supported && !it.exceeds_limit);
        const validCount = items.filter((it) => it.supported && !it.exceeds_limit).length;

        submitCountEl.textContent = String(selectedValid.length);
        submitBtn.disabled = selectedValid.length === 0;

        if (items.length === 0) {
            summaryEl.innerHTML = `<span class="description-text" style="margin:0;font-size:0.8rem;">${isVi
                ? 'Chọn nhiều tệp, file <code>.zip</code>, hoặc một thư mục từ máy của bạn để tick chọn phân tách RAG.'
                : 'Pick multiple files, a <code>.zip</code>, or a local folder to selectively ingest.'}</span>`;
            listEl.innerHTML = `<div class="placeholder-item" style="padding:1rem;">${esc(isVi ? 'Chưa có tệp nào được nạp vào danh sách chọn.' : 'No local files selected yet.')}</div>`;
            return;
        }

        summaryEl.innerHTML = `
            <span class="status-tag info mono-num">${esc(isVi ? 'Đã tick' : 'Selected')}: ${esc(selectedValid.length)} / ${esc(validCount)} (${esc(isVi ? 'Tổng' : 'Total')} ${esc(items.length)})</span>
        `;

        listEl.innerHTML = visible.map((it) => {
            const disabledAttr = (!it.supported || it.exceeds_limit) ? 'disabled' : '';
            const statusHtml = it.exceeds_limit
                ? `<span class="status-tag danger">${esc(isVi ? 'Quá giới hạn MB' : 'Too large')}</span>`
                : (it.is_empty
                    ? `<span class="status-tag warning">${esc(isVi ? 'Tệp rỗng' : 'Empty')}</span>`
                    : (it.supported
                        ? `<span class="status-tag success">${esc(isVi ? 'Hỗ trợ RAG' : 'Supported')}</span>`
                        : `<span class="status-tag muted">${esc(isVi ? 'Không hỗ trợ' : 'Unsupported')}</span>`));
            return `
                <label class="dh-rag-file-row${(!it.supported || it.exceeds_limit) ? ' is-disabled' : ''}">
                    <input type="checkbox" class="dh-rag-file-cb" data-item-id="${esc(it.id)}" ${it.selected && !disabledAttr ? 'checked' : ''} ${disabledAttr}>
                    <span class="dh-rag-file-path code-font" title="${esc(it.relative_path)}">${esc(it.relative_path)}</span>
                    <span class="status-tag muted mono-num">${esc(it.ext)}</span>
                    <span class="dh-rag-file-size mono-num">${esc(_formatFileBytes(it.size_bytes))}</span>
                    ${statusHtml}
                </label>
            `;
        }).join('');
    }

    dialog.querySelector('[data-rag-mode="server"]')?.addEventListener('click', async () => {
        dialog.close();
        await launchServerDocPicker();
    });

    function appendBrowserFiles(fileList) {
        const added = Array.from(fileList || []);
        const byKey = new Map(modalState.uploadItems.map((it) => [it.relative_path, it]));
        added.forEach((f, i) => {
            const rel = (f.webkitRelativePath && f.webkitRelativePath.trim()) ? f.webkitRelativePath.trim() : f.name;
            if (_shouldSkipBrowserRelPath(rel)) return;
            const ext = _getFileExtLower(f.name);
            const supported = _RAG_ALLOWED_EXTS.has(ext);
            const isEmpty = Number(f.size || 0) === 0;
            byKey.set(rel, {
                id: `up_${byKey.size}_${i}`,
                file: f,
                relative_path: rel,
                filename: f.name,
                ext,
                size_bytes: f.size || 0,
                supported,
                exceeds_limit: false,
                is_empty: isEmpty,
                selected: supported && !isEmpty
            });
        });
        modalState.uploadItems = Array.from(byKey.values());
        renderSelector();
    }

    dialog.querySelector('#dhBatchFiles')?.addEventListener('change', (e) => {
        appendBrowserFiles(e.target.files);
        e.target.value = '';
    });
    dialog.querySelector('#dhBatchDirFiles')?.addEventListener('change', (e) => {
        appendBrowserFiles(e.target.files);
        e.target.value = '';
    });

    dialog.querySelector('#dhRagFilterInput')?.addEventListener('input', (e) => {
        modalState.filterText = e.target.value || '';
        renderSelector();
    });
    listEl?.addEventListener('change', (e) => {
        const cb = e.target.closest('.dh-rag-file-cb');
        if (!cb) return;
        const id = cb.getAttribute('data-item-id');
        const target = modalState.uploadItems.find((it) => it.id === id);
        if (target) {
            target.selected = cb.checked;
            renderSelector();
        }
    });

    dialog.querySelector('#dhTickAllValid')?.addEventListener('click', () => {
        modalState.uploadItems.forEach((it) => { it.selected = Boolean(it.supported && !it.exceeds_limit && !it.is_empty); });
        renderSelector();
    });
    dialog.querySelector('#dhTickDocsOnly')?.addEventListener('click', () => {
        modalState.uploadItems.forEach((it) => { it.selected = Boolean(it.supported && !it.exceeds_limit && !it.is_empty && _RAG_DOC_EXTS.has(it.ext)); });
        renderSelector();
    });
    dialog.querySelector('#dhTickDataOnly')?.addEventListener('click', () => {
        modalState.uploadItems.forEach((it) => { it.selected = Boolean(it.supported && !it.exceeds_limit && !it.is_empty && _RAG_DATA_EXTS.has(it.ext)); });
        renderSelector();
    });
    dialog.querySelector('#dhUntickAll')?.addEventListener('click', () => {
        modalState.uploadItems.forEach((it) => { it.selected = false; });
        renderSelector();
    });

    dialog.querySelector('#dhBatchClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhBatchCancel').addEventListener('click', () => dialog.close());

    const batchFolderRootEl = dialog.querySelector('#dhBatchFolderRoot');
    const batchSubfolderEl = dialog.querySelector('#dhBatchSubfolder');
    const batchFolderHiddenEl = dialog.querySelector('#dhBatchFolder');
    const batchRoleEl = dialog.querySelector('#dhBatchDocRole');

    const syncBatchFolder = () => {
        const check = combineAndValidateFixedFolder(batchFolderRootEl?.value, batchSubfolderEl?.value);
        if (batchFolderHiddenEl) batchFolderHiddenEl.value = check.ok ? check.folderPath : '';
        return check;
    };

    batchFolderRootEl?.addEventListener('change', () => {
        const rootVal = String(batchFolderRootEl.value || '').replace(/^\/+/, '');
        const check = syncBatchFolder();
        if (check.ok && batchRoleEl) {
            const curGrp = resolveDocGroupFromTaxonomy(batchRoleEl.value, state.taxonomy);
            const nextRole = curGrp === rootVal ? batchRoleEl.value : getDefaultRoleForGroup(rootVal);
            batchRoleEl.innerHTML = buildRoleOptionsWithGroupHighlight(nextRole, rootVal);
            batchRoleEl.value = nextRole;
        }
    });
    batchSubfolderEl?.addEventListener('input', syncBatchFolder);
    batchRoleEl?.addEventListener('change', (e) => {
        const roleVal = String(e.target.value || 'general').trim().toLowerCase();
        const grp = resolveDocGroupFromTaxonomy(roleVal, state.taxonomy);
        const safeGrp = FIXED_ROOT_FOLDER_SET.has(grp) ? grp : '11-general';
        if (batchFolderRootEl && batchFolderRootEl.value !== `/${safeGrp}`) {
            batchFolderRootEl.value = `/${safeGrp}`;
            batchRoleEl.innerHTML = buildRoleOptionsWithGroupHighlight(roleVal, safeGrp);
            batchRoleEl.value = roleVal;
        }
        syncBatchFolder();
    });

    dialog.querySelector('#dhBatchForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const items = modalState.uploadItems.filter((it) => it.selected && it.supported && !it.exceeds_limit);
        if (items.length === 0) {
            PBWorkbench.showToast(isVi ? 'Vui lòng tick chọn ít nhất 1 tệp hợp lệ.' : 'Please select at least 1 valid file.', 'warning');
            return;
        }

        const folderCheck = syncBatchFolder();
        if (!folderCheck.ok || folderCheck.folderPath === '/') {
            PBWorkbench.showToast(folderCheck.errorMessage || INVALID_FIXED_FOLDER_MSG_VI, 'warning');
            return;
        }

        submitBtn.disabled = true;
        const scopeVal = dialog.querySelector('#dhBatchScope').value;
        const srcVal = dialog.querySelector('#dhBatchSource').value.trim();
        const roleVal = batchRoleEl?.value || 'general';
        const folderVal = folderCheck.folderPath;
        const preserveSub = Boolean(dialog.querySelector('#dhPreserveSubfolders')?.checked);
        const initSt = dialog.querySelector('#dhBatchInitialStatus').value;

        try {
            const fd = new FormData();
            items.forEach((it) => fd.append('files', it.file));
            fd.append('relative_paths', JSON.stringify(items.map((it) => it.relative_path)));
            fd.append('preserve_subfolders', preserveSub ? 'true' : 'false');
            fd.append('project_id', state.projectId || 'default');
            fd.append('branch', state.branch === '%' ? 'main' : (state.branch || 'main'));
            fd.append('scope', scopeVal);
            fd.append('doc_role', roleVal);
            if (srcVal) fd.append('source_id', srcVal);
            fd.append('folder_path', folderVal);
            if (initSt) fd.append('initial_status', initSt);
            const res = await PBWorkbench.apiFetch('/sources/upload-batch', { method: 'POST', body: fd });
            if (!res.ok) {
                const errInfo = await extractUploadErrorInfo(res, isVi ? 'Phân tách tài liệu RAG thất bại.' : 'Batch upload failed.');
                PBWorkbench.showToast(errInfo.message, errInfo.isInvalidFixed ? 'warning' : 'error', errInfo.isInvalidFixed ? 5500 : 4000);
                return;
            }
            const data = await res.json();

            const uploaded = (data?.uploaded || []).length;
            const skipped = (data?.skipped_unchanged || []).length;
            const errors = data?.errors || [];
            const diskSyncedCnt = Number(data?.disk_synced_count ?? 0);
            const diskReason = String(data?.disk_sync_reason || '');
            const diskBadgeHtml = diskSyncedCnt > 0
                ? `<span class="diff-badge added">${esc(isVi ? `Đã đồng bộ ổ đĩa: ${diskSyncedCnt}` : `Disk synced: ${diskSyncedCnt}`)}</span>`
                : (diskReason === 'project_workspace_not_bound'
                    ? `<span class="diff-badge modified">${esc(isVi ? 'Chưa gắn Workspace (chỉ lưu KB)' : 'Unbound Workspace (KB only)')}</span>`
                    : '');
            const box = dialog.querySelector('#dhBatchResults');
            box.hidden = false;
            box.innerHTML = `
                <div class="doc-diff-summary-strip">
                    <span class="diff-badge added">${esc(isVi ? 'Đã nạp & tạo RAG' : 'Uploaded')}: ${esc(uploaded)}</span>
                    <span class="diff-badge">${esc(isVi ? 'Giữ nguyên (SHA khớp)' : 'Unchanged')}: ${esc(skipped)}</span>
                    <span class="diff-badge deleted">${esc(isVi ? 'Lỗi' : 'Errors')}: ${esc(errors.length)}</span>
                    ${diskBadgeHtml}
                </div>
                ${errors.length > 0 ? `<ul>${errors.map(er => `<li>${esc(typeof er === 'string' ? er : (er.filename ? `${er.filename}: ${er.error}` : JSON.stringify(er)))}</li>`).join('')}</ul>` : ''}
            `;
            showUploadDiskSyncToast(data, { isBatch: true });
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
            notifyDocsChanged();
        } catch (err) {
            PBWorkbench.showToast(err?.message || (isVi ? 'Phân tách tài liệu RAG thất bại.' : 'Batch upload failed.'), 'error');
        } finally {
            renderSelector();
        }
    });

    renderSelector();
    dialog.showModal();
}

function openRollbackModal() {
    const dialog = getActionDialog();
    const curVer = state.selectedVersion || '';
    const options = (state.versions || [])
        .filter(v => (v.version || v.doc_version) !== curVer)
        .map(v => {
            const ver = v.version || v.doc_version;
            return `<option value="${esc(ver)}">${esc(ver)} (${esc(v.status || '')} · ${esc(formatTs(v.created_at))})</option>`;
        }).join('');

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i> Non-Destructive Rollback: <span class="code-font">${esc(state.selectedDocKey)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhRbClose">Close</button>
        </div>
        <p class="field-hint">Clones the selected historical version into a new forward version (<code>vN+1</code>) with zero OCR calls and smart vector reuse.</p>
        <form id="dhRollbackForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhRbTarget">Target Version to Restore</label>
                    <select id="dhRbTarget" required>${options}</select>
                </div>
                <div class="form-group">
                    <label for="dhRbNewVer">New Version Label (Optional)</label>
                    <input type="text" id="dhRbNewVer" placeholder="Auto next version (vN+1)">
                </div>
            </div>
            <div class="form-group">
                <label for="dhRbReason">Rollback Reason</label>
                <input type="text" id="dhRbReason" required placeholder="e.g. Revert breaking API schema change">
            </div>
            <label class="checkbox-row" for="dhRbActivate">
                <input type="checkbox" id="dhRbActivate" checked>
                <span>Activate immediately (if project approval policy permits)</span>
            </label>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhRbCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="dhRbSubmit">Execute Rollback</button>
            </div>
        </form>
    `;

    dialog.querySelector('#dhRbClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhRbCancel').addEventListener('click', () => dialog.close());

    dialog.querySelector('#dhRollbackForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#dhRbSubmit');
        btn.disabled = true;
        const payload = {
            project_id: state.projectId || 'default',
            branch: state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main',
            source_id: state.selectedSourceId || state.sourceId || undefined,
            target_version: dialog.querySelector('#dhRbTarget').value,
            new_version: dialog.querySelector('#dhRbNewVer').value.trim() || undefined,
            expected_parent_version: state.selectedVersion || undefined,
            reason: dialog.querySelector('#dhRbReason').value.trim(),
            activate: dialog.querySelector('#dhRbActivate').checked
        };
        try {
            const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(state.selectedDocKey)}/rollback`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            dialog.close();
            PBWorkbench.showToast(
                `Rolled back to ${data.new_version} (OCR calls: ${data.ocr_calls ?? 0}, reused vectors: ${data.reused_vectors ?? 0})`,
                'success'
            );
            state.selectedVersion = data.new_version;
            await loadDocuments({ preserveSelection: true });
            notifyDocsChanged();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Rollback failed.', 'error');
            btn.disabled = false;
        }
    });

    dialog.showModal();
}

function openEditMetadataModal() {
    const dialog = getActionDialog();
    const doc = getActiveVersionRecord() || state.selectedDocMeta || {};
    const supersedes = parseSupersedes(doc).join(', ');

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> Edit Document Metadata: <span class="code-font">${esc(state.selectedDocKey)}</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhMetaClose">Close</button>
        </div>
        <form id="dhMetaForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhMetaTitle">Title</label>
                    <input type="text" id="dhMetaTitle" value="${esc(doc.title || '')}">
                </div>
                <div class="form-group">
                    <label for="dhMetaOwner">Owner</label>
                    <input type="text" id="dhMetaOwner" value="${esc(doc.owner || '')}">
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhMetaFolder">Folder Path</label>
                    <input type="text" id="dhMetaFolder" list="dhMetaKnownFoldersList" value="${esc(normalizeFolderPath(doc.folder_path))}">
                    ${buildKnownFoldersDatalistHtml('dhMetaKnownFoldersList')}
                </div>
                <div class="form-group">
                    <label for="dhMetaRole">Document Role</label>
                    <select id="dhMetaRole">
                        ${renderDocRoleOptionsHtml(doc.doc_role || 'general')}
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhMetaScope">Scope</label>
                    <select id="dhMetaScope">
                        <option value="source"${(doc.scope || 'source') === 'source' ? ' selected' : ''}>source</option>
                        <option value="project_shared"${doc.scope === 'project_shared' ? ' selected' : ''}>project_shared</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="dhMetaLang">Language</label>
                    <select id="dhMetaLang">
                        <option value="en"${(doc.language || 'en') === 'en' ? ' selected' : ''}>en</option>
                        <option value="vi"${doc.language === 'vi' ? ' selected' : ''}>vi</option>
                        <option value="ja"${doc.language === 'ja' ? ' selected' : ''}>ja</option>
                    </select>
                </div>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhMetaTransRef">Translation Source Ref (Optional)</label>
                    <input type="text" id="dhMetaTransRef" value="${esc(doc.translation_source_ref || '')}" placeholder="doc_key@v2">
                </div>
                <div class="form-group">
                    <label for="dhMetaSupersedes">Supersedes Doc Keys (comma-separated)</label>
                    <input type="text" id="dhMetaSupersedes" value="${esc(supersedes)}" placeholder="adr-002, adr-003">
                </div>
            </div>
            <div class="form-group">
                <label for="dhMetaSummary">Change Summary</label>
                <input type="text" id="dhMetaSummary" value="${esc(doc.change_summary || '')}">
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhMetaCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="dhMetaSubmit">Save Metadata</button>
            </div>
        </form>
    `;

    dialog.querySelector('#dhMetaClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhMetaCancel').addEventListener('click', () => dialog.close());

    dialog.querySelector('#dhMetaForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#dhMetaSubmit');
        btn.disabled = true;
        const supersedesList = dialog.querySelector('#dhMetaSupersedes').value
            .split(',').map(s => s.trim()).filter(Boolean);

        const payload = {
            project_id: state.projectId || 'default',
            branch: state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main',
            source_id: state.selectedSourceId || state.sourceId || undefined,
            version: state.selectedVersion || undefined,
            title: dialog.querySelector('#dhMetaTitle').value.trim(),
            owner: dialog.querySelector('#dhMetaOwner').value.trim(),
            folder_path: dialog.querySelector('#dhMetaFolder').value.trim() || '/',
            doc_role: dialog.querySelector('#dhMetaRole').value,
            scope: dialog.querySelector('#dhMetaScope').value,
            language: dialog.querySelector('#dhMetaLang').value,
            translation_source_ref: dialog.querySelector('#dhMetaTransRef').value.trim() || null,
            supersedes_doc_keys: supersedesList,
            change_summary: dialog.querySelector('#dhMetaSummary').value.trim()
        };

        try {
            const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(state.selectedDocKey)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            dialog.close();
            PBWorkbench.showToast(
                data?.approval_reset ? 'Metadata updated (approval status reset to draft).' : 'Document metadata updated.',
                data?.approval_reset ? 'warning' : 'success'
            );
            await loadDocuments({ preserveSelection: true });
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to update metadata.', 'error');
            btn.disabled = false;
        }
    });

    dialog.showModal();
}

function openReviewNoteModal(transitionAction) {
    const dialog = getActionDialog();
    const label = transitionAction === 'reject' ? 'Reject Version' : 'Request Changes';
    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-comment-dots" aria-hidden="true"></i> ${esc(label)}: <span class="code-font">${esc(state.selectedDocKey)} (${esc(state.selectedVersion)})</span></h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhRevClose">Close</button>
        </div>
        <form id="dhRevForm" class="stack-form">
            <div class="form-group">
                <label for="dhRevComment">Review Comment</label>
                <textarea id="dhRevComment" rows="4" required placeholder="Explain required changes or rejection reason..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhRevCancel">Cancel</button>
                <button type="submit" class="btn ${transitionAction === 'reject' ? 'btn-danger' : 'btn-amber'}">${esc(label)}</button>
            </div>
        </form>
    `;
    dialog.querySelector('#dhRevClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhRevCancel').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhRevForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const comment = dialog.querySelector('#dhRevComment').value.trim();
        dialog.close();
        await runLifecycleTransition(transitionAction, comment);
    });
    dialog.showModal();
}

function openCreateBaselineModal() {
    const dialog = getActionDialog();
    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-bookmark" aria-hidden="true"></i> Create Release Baseline</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhBlClose">Close</button>
        </div>
        <form id="dhBlForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhBlTag">Release Tag</label>
                    <input type="text" id="dhBlTag" required placeholder="e.g. rel-v3.1.0">
                </div>
                <div class="form-group">
                    <label for="dhBlBranch">Branch</label>
                    <input type="text" id="dhBlBranch" value="${esc(state.branch === '%' ? 'main' : (state.branch || 'main'))}">
                </div>
            </div>
            <div class="form-group">
                <label for="dhBlTitle">Baseline Title</label>
                <input type="text" id="dhBlTitle" required placeholder="Release v3.1.0 Spec Baseline">
            </div>
            <div class="form-group">
                <label for="dhBlDesc">Description</label>
                <textarea id="dhBlDesc" rows="2" placeholder="Scope summary for this baseline..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhBlCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="dhBlSubmit">Create Baseline</button>
            </div>
        </form>
    `;
    dialog.querySelector('#dhBlClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhBlCancel').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhBlForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#dhBlSubmit');
        btn.disabled = true;
        try {
            await PBWorkbench.apiJson('/dms/baselines', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    release_tag: dialog.querySelector('#dhBlTag').value.trim(),
                    branch: dialog.querySelector('#dhBlBranch').value.trim() || 'main',
                    title: dialog.querySelector('#dhBlTitle').value.trim(),
                    description: dialog.querySelector('#dhBlDesc').value.trim()
                })
            });
            dialog.close();
            PBWorkbench.showToast('Release baseline created.', 'success');
            await loadBaselines();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to create baseline.', 'error');
            btn.disabled = false;
        }
    });
    dialog.showModal();
}

async function openGovernancePolicyModal() {
    const dialog = getActionDialog();
    let policy = { require_doc_approval: true, prevent_self_approval: true, require_learning_approval: true };
    try {
        const data = await PBWorkbench.apiJson(`/dms/governance-policy?project_id=${encodeURIComponent(state.projectId || 'default')}`);
        if (data?.policy) policy = data.policy;
    } catch (_) {
        // Fallback defaults if policy route unavailable
    }

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-sliders" aria-hidden="true"></i> Project Governance Policy</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhPolClose">Close</button>
        </div>
        <form id="dhPolForm" class="stack-form">
            <label class="checkbox-row" for="dhPolDocApp">
                <input type="checkbox" id="dhPolDocApp" ${policy.require_doc_approval !== false && policy.require_doc_approval !== 0 ? 'checked' : ''}>
                <span>Require mandatory approval workflow for governed/shared documents</span>
            </label>
            <label class="checkbox-row" for="dhPolSelfApp">
                <input type="checkbox" id="dhPolSelfApp" ${policy.prevent_self_approval !== false && policy.prevent_self_approval !== 0 ? 'checked' : ''}>
                <span>Prevent self-approval (creator cannot approve own document)</span>
            </label>
            <label class="checkbox-row" for="dhPolLearnApp">
                <input type="checkbox" id="dhPolLearnApp" ${policy.require_learning_approval !== false && policy.require_learning_approval !== 0 ? 'checked' : ''}>
                <span>Require mandatory approval for AI self-learning feedback rules</span>
            </label>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhPolCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="dhPolSubmit">Save Policy</button>
            </div>
        </form>
    `;
    dialog.querySelector('#dhPolClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhPolCancel').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhPolForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#dhPolSubmit');
        btn.disabled = true;
        try {
            await PBWorkbench.apiJson('/dms/governance-policy', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    require_doc_approval: dialog.querySelector('#dhPolDocApp').checked,
                    prevent_self_approval: dialog.querySelector('#dhPolSelfApp').checked,
                    require_learning_approval: dialog.querySelector('#dhPolLearnApp').checked
                })
            });
            dialog.close();
            PBWorkbench.showToast('Governance policy updated.', 'success');
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to update governance policy.', 'error');
            btn.disabled = false;
        }
    });
    dialog.showModal();
}

function openPromoteCommentModal(commentId) {
    const dialog = getActionDialog();
    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-brain" aria-hidden="true"></i> Promote Comment to AI Learning Rule</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhPromClose">Close</button>
        </div>
        <p class="field-hint">Creates a governed AI feedback record inheriting the comment's original author and visibility scope.</p>
        <form id="dhPromForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhPromType">Feedback Type</label>
                    <select id="dhPromType">
                        <option value="domain_rule">domain_rule</option>
                        <option value="wrong_fact">wrong_fact</option>
                        <option value="outdated_doc">outdated_doc</option>
                        <option value="missing_context">missing_context</option>
                        <option value="stakeholder_decision">stakeholder_decision</option>
                    </select>
                </div>
                <div class="form-group">
                    <label for="dhPromOwner">Responsible Owner (Optional)</label>
                    <input type="text" id="dhPromOwner" placeholder="e.g. @dev_lead">
                </div>
            </div>
            <div class="form-group">
                <label for="dhPromRationale">Rationale (Optional)</label>
                <textarea id="dhPromRationale" rows="3" placeholder="Context for reviewer when approving this learned rule..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhPromCancel">Cancel</button>
                <button type="submit" class="btn btn-primary" id="dhPromSubmit">Promote to Learning Queue</button>
            </div>
        </form>
    `;
    dialog.querySelector('#dhPromClose').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhPromCancel').addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhPromForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = dialog.querySelector('#dhPromSubmit');
        btn.disabled = true;
        try {
            const data = await PBWorkbench.apiJson('/learning/feedback/from-comment', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    comment_id: commentId,
                    feedback_type: dialog.querySelector('#dhPromType').value,
                    responsible_owner: dialog.querySelector('#dhPromOwner').value.trim() || undefined,
                    rationale: dialog.querySelector('#dhPromRationale').value.trim() || undefined
                })
            });
            dialog.close();
            PBWorkbench.showToast(`Promoted comment to AI Learning Queue (${data?.feedback?.id || 'pending review'}).`, 'success');
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Failed to promote comment.', 'error');
            btn.disabled = false;
        }
    });
    dialog.showModal();
}

async function runLifecycleTransition(action, comment = '') {
    if (!state.selectedDocKey || !state.selectedVersion) return;
    const doc = getActiveVersionRecord() || {};
    const effBranch = state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main';
    const effSource = state.selectedSourceId || state.sourceId || undefined;

    try {
        const res = await PBWorkbench.apiJson(
            `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedVersion)}/transition`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    branch: effBranch,
                    source_id: effSource,
                    expected_state: doc.status || undefined,
                    action,
                    comment: comment || undefined
                })
            }
        );
        PBWorkbench.showToast(`Transition "${action}" succeeded → ${res.new_state || res.approval_status || 'updated'}.`, 'success');
        await loadDocuments({ preserveSelection: true });
    } catch (err) {
        PBWorkbench.showToast(err?.message || `Transition "${action}" failed.`, err?.status === 403 || err?.status === 409 ? 'warning' : 'error');
    }
}

async function archiveCurrentDocument() {
    if (!state.selectedDocKey) return;
    const ok = await PBWorkbench.confirmAction({
        title: 'Archive Document Version',
        message: `Archive '${state.selectedDocKey}' (${state.selectedVersion})? Active RAG vectors and graph nodes for this version will be removed. Baselines frozen in a release cannot be archived.`,
        confirmLabel: 'Archive',
        danger: true
    });
    if (!ok) return;

    const p = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main',
        version: state.selectedVersion || '',
        mode: 'archive'
    });
    if (state.selectedSourceId || state.sourceId) p.set('source_id', state.selectedSourceId || state.sourceId);

    try {
        const res = await PBWorkbench.apiFetch(`/sources/documents/${encodeURIComponent(state.selectedDocKey)}?${p.toString()}`, {
            method: 'DELETE'
        });
        if (res.status === 409) {
            const msg = await PBWorkbench.extractApiError(res, 'Cannot archive: document is pinned inside a frozen/released baseline.');
            PBWorkbench.showToast(msg, 'warning', 6000);
            return;
        }
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, 'Archive failed.'));
        }
        PBWorkbench.showToast(`Archived ${state.selectedDocKey} (${state.selectedVersion}).`, 'success');
        await loadDocuments({ preserveSelection: true });
        notifyDocsChanged();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Archive failed.', 'error');
    }
}

async function restoreCurrentDocument() {
    if (!state.selectedDocKey) return;
    const effBranch = state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main';
    const effSource = state.selectedSourceId || state.sourceId || '';
    const p = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: effBranch
    });
    if (state.selectedVersion) p.set('version', state.selectedVersion);
    if (effSource) p.set('source_id', effSource);

    try {
        await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(state.selectedDocKey)}/restore?${p.toString()}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                branch: effBranch,
                source_id: effSource || undefined,
                version: state.selectedVersion || undefined
            })
        });
        PBWorkbench.showToast(`Restored ${state.selectedDocKey} to draft.`, 'success');
        state.viewMode = 'explorer';
        await loadDocuments({ preserveSelection: true });
        notifyDocsChanged();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Restore failed.', 'error');
    }
}

async function triggerDownload(format) {
    if (!state.selectedDocKey || !state.selectedVersion) return;
    state.downloadMenuOpen = false;
    renderMainView();

    const p = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main',
        format: format || 'md',
        include_cover: 'true'
    });
    if (state.selectedSourceId || state.sourceId) {
        p.set('source_id', state.selectedSourceId || state.sourceId);
    }

    const url = `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedVersion)}/download?${p.toString()}`;
    try {
        const res = await PBWorkbench.apiFetch(url);
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, 'Download failed.'));
        }
        const blob = await res.blob();
        const disp = res.headers.get('content-disposition') || '';
        const match = disp.match(/filename="?([^";\n]+)"?/i);
        const ext = format === 'docx' ? 'docx' : (format === 'original' ? 'bin' : 'md');
        const fallbackName = `${state.selectedDocKey}_${state.selectedVersion}.${ext}`;
        const filename = (match?.[1] || fallbackName).replace(/[/\\]/g, '_');

        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 2000);
        PBWorkbench.showToast(`Downloaded ${filename}`, 'success', 2500);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Download failed.', 'error');
    }
}

async function saveResolutionPinning() {
    if (!state.selectedDocKey || !hostContainer) return;
    const mode = hostContainer.querySelector('#dhResolutionMode')?.value || 'latest_active';
    const targetSrc = hostContainer.querySelector('#dhPinTargetSource')?.value?.trim() || '*';
    const pinVal = hostContainer.querySelector('#dhPinValue')?.value?.trim() || '';

    try {
        await PBWorkbench.apiJson('/sources/shared-bindings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                doc_key: state.selectedDocKey,
                target_source_id: targetSrc,
                resolution_mode: mode,
                pinned_version: mode === 'pinned_version' ? (pinVal || state.selectedVersion) : undefined,
                baseline_tag: mode === 'baseline' ? pinVal : undefined
            })
        });
        PBWorkbench.showToast(`Updated shared resolution mode to '${mode}'.`, 'success');
        await loadWorkspaceMetadata();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to update shared binding.', 'error');
    }
}

async function launchDocBuildModal() {
    await loadTaxonomy();
    await openDocBuildModal({
        projectId: state.projectId || 'default',
        sourceId: state.filters.sourceId || state.sourceId || '',
        branch: state.branch === '%' ? 'main' : (state.branch || 'main'),
        taxonomy: state.taxonomy,
        onComplete: async () => {
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
            if (docBuildStripController && typeof docBuildStripController.refresh === 'function') {
                docBuildStripController.refresh();
            }
            notifyDocsChanged();
        },
        onTargetsChanged: () => {
            if (docBuildStripController && typeof docBuildStripController.refresh === 'function') {
                docBuildStripController.refresh();
            }
        }
    });
}

async function triggerDocHubQuickSync() {
    if (docBuildStripController && typeof docBuildStripController.triggerQuickSync === 'function') {
        await docBuildStripController.triggerQuickSync();
        return;
    }
    await loadTaxonomy();
    await triggerQuickDocSync({
        projectId: state.projectId || 'default',
        sourceId: state.filters.sourceId || state.sourceId || '',
        branch: state.branch === '%' ? 'main' : (state.branch || 'main'),
        taxonomy: state.taxonomy,
        onComplete: async () => {
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
            notifyDocsChanged();
        }
    });
}

async function launchServerDocPicker() {
    await loadTaxonomy();
    await openServerDocPickerModal({
        projectId: state.projectId || 'default',
        sourceId: state.filters.sourceId || state.sourceId || null,
        branch: state.branch === '%' ? 'main' : (state.branch || 'main'),
        taxonomy: state.taxonomy,
        onComplete: async () => {
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
            notifyDocsChanged();
        }
    });
}

async function launchFolderScaffold() {
    await loadTaxonomy();
    await openFolderScaffoldModal({
        projectId: state.projectId || 'default',
        sourceId: state.filters.sourceId || state.sourceId || null,
        branch: state.branch === '%' ? 'main' : (state.branch || 'main'),
        taxonomy: state.taxonomy,
        onComplete: async () => {
            await loadFolders();
            renderMainView();
        }
    });
}

async function openCreateFolderModal() {
    injectDocHubStyles();
    await loadTaxonomy();
    const dialog = getActionDialog();
    const isVi = getDocLocale() === 'vi';
    const defaultParent = state.filters.folderPath && state.filters.folderPath !== '/'
        ? normalizeFolderPath(state.filters.folderPath)
        : '/';
    const parentPaths = Array.from(new Set([
        '/',
        ...getTaxonomyGroups().map(g => g.folder_path || `/${g.id}`),
        ...(state.folders || []).map(f => normalizeFolderPath(f?.folder_path || '/'))
    ])).sort((a, b) => a.localeCompare(b));
    const defaultGroup = getDocGroupMeta(defaultParent.split('/').filter(Boolean)[0] || '') ? defaultParent.split('/').filter(Boolean)[0] : '';

    let workspaceRoots = [];
    let rootsLoaded = false;
    let rootsUnconfigured = false;
    let rootsError = '';

    dialog.innerHTML = `
        <div class="doc-diff-header">
            <h3><i class="fa-solid fa-folder-plus" aria-hidden="true"></i> ${esc(isVi ? 'Tạo thư mục mới' : 'Create New Folder')}</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="dhCreateFldClose">${esc(isVi ? 'Đóng' : 'Close')}</button>
        </div>
        <form id="dhCreateFolderForm" class="stack-form">
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhNewFldParent">${esc(isVi ? 'Thư mục cha' : 'Parent Folder')}</label>
                    <select id="dhNewFldParent">
                        ${parentPaths.map(p => `<option value="${esc(p)}"${p === defaultParent ? ' selected' : ''}>${esc(p)}</option>`).join('')}
                    </select>
                </div>
                <div class="form-group">
                    <label for="dhNewFldName">${esc(isVi ? 'Tên thư mục con' : 'Folder Name / Sub-path')}</label>
                    <input type="text" id="dhNewFldName" required placeholder="${esc(isVi ? 'vd: billing-frontend' : 'e.g. billing-frontend')}">
                </div>
            </div>
            <div class="dh-create-folder-preview">
                <span class="field-hint">${esc(isVi ? 'Đường dẫn ảo sẽ tạo:' : 'Virtual path preview:')}</span>
                <code id="dhNewFldPreview" class="code-font">${esc(defaultParent === '/' ? '/...' : `${defaultParent}/...`)}</code>
            </div>
            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="dhNewFldLabel">${esc(isVi ? 'Tên hiển thị (tùy chọn)' : 'Display Label (optional)')}</label>
                    <input type="text" id="dhNewFldLabel" placeholder="${esc(isVi ? 'vd: Tài liệu Billing FE' : 'e.g. Billing FE Docs')}">
                </div>
                <div class="form-group">
                    <label for="dhNewFldGroup">${esc(isVi ? 'Nhóm tài liệu (doc_group)' : 'Document Group')}</label>
                    <select id="dhNewFldGroup">
                        ${renderDocGroupOptionsHtml(defaultGroup, { includeBlank: true, blankLabel: isVi ? '-- Tự động theo đường dẫn --' : '-- Auto from path --' })}
                    </select>
                </div>
            </div>

            <label class="checkbox-row" for="dhNewFldCreatePhysical">
                <input type="checkbox" id="dhNewFldCreatePhysical">
                <span>${esc(isVi ? 'Tạo đồng thời thư mục vật lý trên ổ đĩa Server (an toàn trong workspace root)' : 'Also create physical folder on server disk (bounded by workspace root)')}</span>
            </label>

            <div id="dhNewFldPhysicalSlot" hidden class="stack-form">
                <div id="dhNewFldPhysicalStatus"></div>
                <div id="dhNewFldPhysicalFields" class="ai-settings-row" hidden>
                    <div class="form-group">
                        <label for="dhNewFldRootId">${esc(isVi ? 'Workspace Root' : 'Workspace Root')}</label>
                        <select id="dhNewFldRootId"></select>
                    </div>
                    <div class="form-group">
                        <label for="dhNewFldRelPath">${esc(isVi ? 'Đường dẫn tương đối trong Root' : 'Relative Path inside Root')}</label>
                        <input type="text" id="dhNewFldRelPath" class="code-font" placeholder="${esc(isVi ? 'vd: project/docs/02-design/billing-fe' : 'e.g. project/docs/02-design/billing-fe')}">
                    </div>
                </div>
            </div>

            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="dhCreateFldCancel">${esc(isVi ? 'Hủy' : 'Cancel')}</button>
                <button type="submit" class="btn btn-primary" id="dhCreateFldSubmit">
                    <i class="fa-solid fa-folder-plus" aria-hidden="true"></i> ${esc(isVi ? 'Tạo thư mục' : 'Create Folder')}
                </button>
            </div>
        </form>
    `;

    const parentEl = dialog.querySelector('#dhNewFldParent');
    const nameEl = dialog.querySelector('#dhNewFldName');
    const groupEl = dialog.querySelector('#dhNewFldGroup');
    const previewEl = dialog.querySelector('#dhNewFldPreview');
    const physCheck = dialog.querySelector('#dhNewFldCreatePhysical');
    const physSlot = dialog.querySelector('#dhNewFldPhysicalSlot');
    const physStatus = dialog.querySelector('#dhNewFldPhysicalStatus');
    const physFields = dialog.querySelector('#dhNewFldPhysicalFields');
    const rootSel = dialog.querySelector('#dhNewFldRootId');
    const relPathEl = dialog.querySelector('#dhNewFldRelPath');
    const submitBtn = dialog.querySelector('#dhCreateFldSubmit');

    const computeCandidatePath = () => {
        const parent = normalizeFolderPath(parentEl?.value || '/');
        const sub = String(nameEl?.value || '').trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
        if (!sub) return '';
        return parent === '/' ? normalizeFolderPath(`/${sub}`) : normalizeFolderPath(`${parent}/${sub}`);
    };

    const updatePreview = () => {
        const p = computeCandidatePath();
        if (previewEl) previewEl.textContent = p || (normalizeFolderPath(parentEl?.value || '/') === '/' ? '/...' : `${normalizeFolderPath(parentEl?.value || '/')}/...`);
    };

    parentEl?.addEventListener('change', () => {
        const topSeg = normalizeFolderPath(parentEl.value).split('/').filter(Boolean)[0] || '';
        if (groupEl && !groupEl.value && getDocGroupMeta(topSeg)) {
            groupEl.value = topSeg;
        }
        updatePreview();
    });
    nameEl?.addEventListener('input', updatePreview);

    const loadRootsForCreate = async () => {
        if (rootsLoaded) return;
        physStatus.innerHTML = `<span class="field-hint"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(isVi ? 'Đang kiểm tra workspace roots...' : 'Checking workspace roots...')}</span>`;
        try {
            const res = await PBWorkbench.apiFetch(`/sources/workspace/roots?project_id=${encodeURIComponent(state.projectId || 'default')}`);
            if (res.status === 503) {
                rootsUnconfigured = true;
                rootsLoaded = true;
                physFields.hidden = true;
                physStatus.innerHTML = `<div class="dh-phys-warn-box">${esc(isVi
                    ? 'Server chưa cấu hình PB_PROJECT_WORKSPACE_ROOT (503). Hãy bỏ chọn tạo thư mục vật lý để tạo thư mục ảo.'
                    : 'Server PB_PROJECT_WORKSPACE_ROOT is not configured (503). Uncheck physical creation to create a virtual folder only.')}</div>`;
                return;
            }
            if (res.status === 403) {
                let isUnbound = false;
                try {
                    const p = await res.clone().json();
                    const hay = `${p?.error || ''} ${p?.detail?.error || ''} ${typeof p?.detail === 'string' ? p.detail : ''}`.toLowerCase();
                    isUnbound = hay.includes('project_workspace_not_bound');
                } catch (_) { /* ignore */ }
                if (isUnbound) {
                    rootsUnconfigured = true;
                    rootsLoaded = true;
                    physFields.hidden = true;
                    physStatus.innerHTML = `<div class="dh-phys-warn-box">${esc(isVi
                        ? 'Dự án chưa được Admin gắn thư mục Workspace trên server (Fail-Closed). Vui lòng liên hệ Admin vào Quản lý Dự án để gắn thư mục.'
                        : 'Project workspace is not bound (Fail-Closed). Ask an Admin to bind it in /app/workspace/projects.')}</div>`;
                    return;
                }
            }
            if (!res.ok) {
                throw new Error(await PBWorkbench.extractApiError(res, `HTTP ${res.status}`));
            }
            const data = await res.json();
            workspaceRoots = Array.isArray(data?.roots) ? data.roots : [];
            rootsLoaded = true;
            if (workspaceRoots.length === 0) {
                rootsUnconfigured = true;
                physFields.hidden = true;
                physStatus.innerHTML = `<div class="dh-phys-warn-box">${esc(isVi ? 'Không có workspace root khả dụng.' : 'No allowlisted workspace roots available.')}</div>`;
                return;
            }
            physStatus.innerHTML = '';
            physFields.hidden = false;
            rootSel.innerHTML = workspaceRoots.map(r => `<option value="${esc(r.root_id)}">${esc(r.label || r.root_id)} (${esc(r.root_id)})</option>`).join('');
        } catch (err) {
            rootsError = err?.message || 'Failed to load workspace roots.';
            physFields.hidden = true;
            physStatus.innerHTML = `<div class="dh-phys-warn-box">${esc(rootsError)}</div>`;
        }
    };

    physCheck?.addEventListener('change', async () => {
        const checked = Boolean(physCheck.checked);
        physSlot.hidden = !checked;
        if (checked) {
            await loadRootsForCreate();
        }
    });

    dialog.querySelector('#dhCreateFldClose')?.addEventListener('click', () => dialog.close());
    dialog.querySelector('#dhCreateFldCancel')?.addEventListener('click', () => dialog.close());

    dialog.querySelector('#dhCreateFolderForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const folderPath = computeCandidatePath();
        if (!folderPath || folderPath === '/') {
            PBWorkbench.showToast(isVi ? 'Vui lòng nhập tên thư mục hợp lệ.' : 'Please enter a valid folder name.', 'warning');
            return;
        }
        const segs = folderPath.split('/').filter(Boolean);
        if (segs.some(s => s === '..' || s === '.' || /[\u0000-\u001f\u007f]/.test(s))) {
            PBWorkbench.showToast(isVi ? 'Tên thư mục chứa ký tự không hợp lệ.' : 'Folder path contains invalid segments.', 'warning');
            return;
        }

        const createPhysical = Boolean(physCheck?.checked);
        if (createPhysical && (rootsUnconfigured || !rootSel?.value)) {
            PBWorkbench.showToast(isVi ? 'Chưa có workspace root để tạo thư mục vật lý.' : 'No workspace root available for physical folder creation.', 'warning');
            return;
        }

        const effBranch = state.branch === '%' ? 'main' : (state.branch || 'main');
        const effSrc = state.filters.sourceId || state.sourceId || null;
        submitBtn.disabled = true;
        try {
            await PBWorkbench.apiJson('/sources/folders', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    branch: effBranch,
                    source_id: effSrc,
                    folder_path: folderPath,
                    label: dialog.querySelector('#dhNewFldLabel')?.value?.trim() || null,
                    doc_group: groupEl?.value || null,
                    create_physical: createPhysical,
                    root_id: createPhysical ? (rootSel?.value || null) : null,
                    rel_path: createPhysical ? (relPathEl?.value?.trim() || '') : null
                })
            });
            dialog.close();
            // Expand ancestor chain
            let acc = '';
            segs.forEach((s) => {
                acc += '/' + s;
                state.expandedFolders.add(acc);
            });
            PBWorkbench.showToast(
                isVi ? `Đã tạo thư mục "${folderPath}".` : `Created folder "${folderPath}".`,
                'success'
            );
            await loadFolders();
            renderMainView();
        } catch (err) {
            PBWorkbench.showToast(err?.message || (isVi ? 'Tạo thư mục thất bại.' : 'Failed to create folder.'), 'error');
            submitBtn.disabled = false;
        }
    });

    dialog.showModal();
}

async function deleteVirtualFolder(folderPath) {
    const clean = normalizeFolderPath(folderPath);
    if (!clean || clean === '/') return;
    const isVi = getDocLocale() === 'vi';
    const ok = await PBWorkbench.confirmAction({
        title: isVi ? 'Xóa thư mục ảo rỗng' : 'Delete Empty Virtual Folder',
        message: isVi
            ? `Xóa thư mục ảo "${clean}" khỏi Document Hub? Thao tác này chỉ xóa bản ghi ảo trong CSDL, KHÔNG BAO GIỜ xóa tệp hay thư mục vật lý trên ổ đĩa Server.`
            : `Delete empty virtual folder "${clean}" from Document Hub? This removes only the virtual DB record and NEVER deletes files or folders on server disk.`,
        confirmLabel: isVi ? 'Xóa thư mục ảo' : 'Delete Virtual Folder',
        danger: true
    });
    if (!ok) return;

    const effBranch = state.branch === '%' ? 'main' : (state.branch || 'main');
    const params = new URLSearchParams({
        project_id: state.projectId || 'default',
        branch: effBranch,
        folder_path: clean
    });
    const effSrc = state.filters.sourceId || state.sourceId;
    if (effSrc) params.set('source_id', effSrc);

    try {
        await PBWorkbench.apiJson(`/sources/folders?${params.toString()}`, { method: 'DELETE' });
        state.expandedFolders.delete(clean);
        if (state.filters.folderPath && matchesFolderPrefix(state.filters.folderPath, clean)) {
            state.filters.folderPath = '';
        }
        PBWorkbench.showToast(
            isVi ? `Đã xóa thư mục ảo "${clean}".` : `Deleted virtual folder "${clean}".`,
            'success'
        );
        await Promise.all([loadFolders(), loadDocuments({ preserveSelection: true })]);
    } catch (err) {
        PBWorkbench.showToast(err?.message || (isVi ? 'Không thể xóa thư mục ảo.' : 'Failed to delete virtual folder.'), err?.status === 409 ? 'warning' : 'error');
    }
}

// =========================================================================
// Event Delegation
// =========================================================================

function bindContainerEvents(container) {
    container.addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-dh-action]');
        if (!btn) {
            if (state.downloadMenuOpen && !e.target.closest('.dh-download-wrap')) {
                state.downloadMenuOpen = false;
                renderMainView();
            }
            return;
        }

        const action = btn.getAttribute('data-dh-action');
        if (action === 'refresh') {
            await loadWorkspaceMetadata();
            await loadDocuments({ preserveSelection: true });
        } else if (action === 'switch-view') {
            const nextView = btn.getAttribute('data-view') || 'explorer';
            state.viewMode = nextView;
            state.drawer = null;
            renderMainView();
            if (nextView === 'baselines') {
                await loadBaselines();
            } else {
                await loadDocuments({ preserveSelection: false });
            }
        } else if (action === 'quick-status') {
            const nextStatus = btn.getAttribute('data-status') || 'all';
            state.viewMode = 'explorer';
            state.filters.status = nextStatus;
            renderMainView();
        } else if (action === 'quick-source') {
            state.filters.sourceId = btn.getAttribute('data-source-id') || '';
            state.historyHits = [];
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: false })]);
        } else if (action === 'toggle-folder') {
            const fp = btn.getAttribute('data-folder-path');
            if (fp) {
                if (state.expandedFolders.has(fp)) state.expandedFolders.delete(fp);
                else state.expandedFolders.add(fp);
                renderMainView();
            }
        } else if (action === 'select-folder') {
            const rawFp = btn.getAttribute('data-folder-path') || '';
            const nextFp = rawFp ? normalizeFolderPath(rawFp) : '';
            if (!nextFp) {
                state.filters.folderPath = '';
            } else if (state.filters.folderPath === nextFp) {
                state.filters.folderPath = '';
            } else {
                state.filters.folderPath = nextFp;
                state.expandedFolders.add(nextFp);
            }
            await loadDocuments({ preserveSelection: true });
        } else if (action === 'clear-folder-filter') {
            state.filters.folderPath = '';
            await loadDocuments({ preserveSelection: true });
        } else if (action === 'open-server-doc-picker') {
            await launchServerDocPicker();
        } else if (action === 'open-doc-build-modal') {
            await launchDocBuildModal();
        } else if (action === 'quick-sync-docs') {
            await triggerDocHubQuickSync();
        } else if (action === 'open-scaffold-folders') {
            await launchFolderScaffold();
        } else if (action === 'open-create-folder') {
            await openCreateFolderModal();
        } else if (action === 'delete-folder') {
            const fp = btn.getAttribute('data-folder-path');
            if (fp) await deleteVirtualFolder(fp);
        } else if (action === 'select-doc') {
            state.selectedDocKey = btn.getAttribute('data-doc-key');
            state.selectedVersion = btn.getAttribute('data-version');
            state.selectedSourceId = btn.getAttribute('data-source-id');
            state.selectedBranch = btn.getAttribute('data-branch');
            state.selectedDocMeta = state.documents.find(d => d.doc_key === state.selectedDocKey) || null;
            state.unitOffset = 0;
            state.downloadMenuOpen = false;
            await loadSelectedDocumentDetails();
        } else if (action === 'jump-doc') {
            const targetKey = btn.getAttribute('data-doc-key');
            if (targetKey) {
                state.selectedDocKey = targetKey;
                state.selectedVersion = null;
                state.unitOffset = 0;
                await loadSelectedDocumentDetails();
            }
        } else if (action === 'reader-mode') {
            state.readerMode = btn.getAttribute('data-mode') || 'markdown';
            renderMainView();
        } else if (action === 'page-units') {
            const dir = btn.getAttribute('data-dir');
            if (dir === 'prev') state.unitOffset = Math.max(0, state.unitOffset - state.unitLimit);
            else if (dir === 'next') state.unitOffset += state.unitLimit;
            await loadSelectedDocumentDetails();
        } else if (action === 'toggle-download-menu') {
            state.downloadMenuOpen = !state.downloadMenuOpen;
            renderMainView();
        } else if (action === 'download') {
            await triggerDownload(btn.getAttribute('data-format') || 'md');
        } else if (action === 'open-diff') {
            const versions = state.versions || [];
            const cur = state.selectedVersion || versions[0]?.version || '';
            const prev = versions.find(v => (v.version || v.doc_version) !== cur)?.version || cur;
            await openDocDiffViewer({
                projectId: state.projectId,
                docKey: state.selectedDocKey,
                fromVersion: prev,
                toVersion: cur,
                branch: state.selectedBranch || (state.branch === '%' ? 'main' : state.branch),
                sourceId: state.selectedSourceId || state.sourceId,
                versions,
                branches: state.branches,
                sources: state.sources
            });
        } else if (action === 'open-cr-diff') {
            await openDocDiffViewer({
                projectId: state.projectId,
                docKey: btn.getAttribute('data-doc-key'),
                fromVersion: btn.getAttribute('data-from-version'),
                toVersion: btn.getAttribute('data-to-version'),
                branch: state.branch === '%' ? 'main' : state.branch,
                branches: state.branches,
                sources: state.sources
            });
        } else if (action === 'open-knowledge-intake') {
            openKnowledgeIntakeModal();
        } else if (action === 'open-import-from-project') {
            openCrossProjectImportModal();
        } else if (action === 'switch-to-codebase') {
            navigateToKnowledgeLayer('codebase');
        } else if (action === 'open-upload-new') {
            openUploadModal({ isNewVersion: false });
        } else if (action === 'open-upload-version') {
            openUploadModal({ isNewVersion: true });
        } else if (action === 'open-batch-upload') {
            openBatchUploadModal();
        } else if (action === 'open-rollback') {
            openRollbackModal();
        } else if (action === 'open-edit-metadata') {
            openEditMetadataModal();
        } else if (action === 'open-governance-policy') {
            await openGovernancePolicyModal();
        } else if (action === 'open-create-baseline') {
            openCreateBaselineModal();
        } else if (action === 'freeze-baseline') {
            const tag = btn.getAttribute('data-release-tag');
            if (!tag) return;
            const ok = await PBWorkbench.confirmAction({
                title: 'Freeze Release Baseline',
                message: `Freeze baseline '${tag}'? Once frozen, pinned document versions cannot be archived or altered.`,
                confirmLabel: 'Freeze Baseline'
            });
            if (!ok) return;
            try {
                await PBWorkbench.apiJson(`/dms/baselines/${encodeURIComponent(tag)}/freeze?project_id=${encodeURIComponent(state.projectId || 'default')}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ project_id: state.projectId || 'default' })
                });
                PBWorkbench.showToast(`Baseline '${tag}' frozen.`, 'success');
                await loadBaselines();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to freeze baseline.', err?.status === 409 ? 'warning' : 'error');
            }
        } else if (action === 'save-pinning') {
            await saveResolutionPinning();
        } else if (action === 'transition') {
            await runLifecycleTransition(btn.getAttribute('data-transition-action'));
        } else if (action === 'open-review-note') {
            openReviewNoteModal(btn.getAttribute('data-transition-action'));
        } else if (action === 'archive-doc') {
            await archiveCurrentDocument();
        } else if (action === 'restore-doc') {
            await restoreCurrentDocument();
        } else if (action === 'toggle-drawer') {
            const target = btn.getAttribute('data-drawer');
            state.drawer = state.drawer === target ? null : target;
            if (state.drawer) await loadActiveDrawerData();
            else renderMainView();
        } else if (action === 'close-drawer') {
            state.drawer = null;
            renderMainView();
        } else if (action === 'comment-on-unit') {
            state.drawer = 'comments';
            state.commentUnitFilter = btn.getAttribute('data-unit-index') || '';
            await loadActiveDrawerData();
        } else if (action === 'reply-comment') {
            state.replyToCommentId = btn.getAttribute('data-comment-id');
            renderMainView();
        } else if (action === 'cancel-reply') {
            state.replyToCommentId = null;
            renderMainView();
        } else if (action === 'toggle-resolve-comment') {
            const cid = btn.getAttribute('data-comment-id');
            const nextSt = btn.getAttribute('data-next-status');
            if (!cid) return;
            try {
                const effBranch = state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main';
                const p = new URLSearchParams({ project_id: state.projectId || 'default', branch: effBranch });
                await PBWorkbench.apiJson(
                    `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedVersion)}/comments/${encodeURIComponent(cid)}?${p.toString()}`,
                    {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ project_id: state.projectId || 'default', status: nextSt })
                    }
                );
                await loadActiveDrawerData();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to update comment status.', 'error');
            }
        } else if (action === 'promote-comment-learning') {
            const cid = btn.getAttribute('data-comment-id');
            if (cid) openPromoteCommentModal(cid);
        }
    });

    container.addEventListener('change', async (e) => {
        const id = e.target.id;
        if (id === 'dhFilterScope') {
            state.filters.scope = e.target.value;
            renderMainView();
        } else if (id === 'dhFilterGroup') {
            state.filters.docGroup = e.target.value;
            if (state.filters.docRole && state.filters.docGroup) {
                const roleGrp = resolveDocGroupFromTaxonomy(state.filters.docRole, state.taxonomy);
                if (roleGrp !== state.filters.docGroup) {
                    state.filters.docRole = '';
                }
            }
            await loadDocuments({ preserveSelection: true });
        } else if (id === 'dhFilterRole') {
            state.filters.docRole = e.target.value;
            await loadDocuments({ preserveSelection: true });
        } else if (id === 'dhFilterStatus') {
            state.filters.status = e.target.value;
            renderMainView();
        } else if (id === 'dhFilterSource') {
            state.filters.sourceId = e.target.value;
            await Promise.all([loadFolders(), loadDocuments({ preserveSelection: false })]);
        } else if (id === 'dhFilterLanguage') {
            state.filters.language = e.target.value;
            renderMainView();
        } else if (id === 'dhHistorySearchToggle') {
            state.filters.historySearch = e.target.checked;
            if (state.filters.historySearch && state.filters.q.trim()) {
                await runHistorySearch();
            } else {
                renderMainView();
            }
        } else if (id === 'dhVersionSelect') {
            state.selectedVersion = e.target.value;
            state.unitOffset = 0;
            await loadSelectedDocumentDetails();
        } else if (id === 'dhUnitLimitSelect') {
            state.unitLimit = Number(e.target.value) || 50;
            state.unitOffset = 0;
            await loadSelectedDocumentDetails();
        } else if (id === 'dhResolutionMode') {
            const mode = e.target.value;
            const pinInput = container.querySelector('#dhPinValue');
            const pinLabel = container.querySelector('#dhPinValueLabel');
            const needsVal = mode === 'pinned_version' || mode === 'baseline';
            if (pinLabel) {
                pinLabel.textContent = mode === 'baseline' ? 'Tag Release Baseline' : 'Phiên bản ghim';
            }
            if (pinInput) {
                pinInput.disabled = !needsVal;
                if (!needsVal) {
                    pinInput.value = '';
                    pinInput.placeholder = 'Tự động theo chế độ mới nhất';
                } else if (mode === 'baseline') {
                    pinInput.placeholder = 'VD: release-2026-q4';
                } else {
                    pinInput.placeholder = `VD: ${state.selectedVersion || 'v1.0.0'}`;
                    if (!pinInput.value.trim() && state.selectedVersion) {
                        pinInput.value = state.selectedVersion;
                    }
                }
            }
        } else if (id === 'dhCommentUnitFilterInput') {
            state.commentUnitFilter = e.target.value;
            renderMainView();
        }
    });

    let searchTimer = null;
    container.addEventListener('input', (e) => {
        if (e.target.id !== 'dhSearchInput') return;
        state.filters.q = e.target.value;
        if (state.filters.historySearch) {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => {
                runHistorySearch();
            }, 320);
        } else {
            renderMainView();
        }
    });

    container.addEventListener('submit', async (e) => {
        if (e.target.id === 'dhCommentForm') {
            e.preventDefault();
            const body = container.querySelector('#dhCommentBody')?.value?.trim();
            if (!body) return;
            const unitRaw = container.querySelector('#dhCommentUnitIdx')?.value?.trim();
            const isPortal = PBWorkbench.isPortalOnly();
            const vis = isPortal ? 'client_visible' : (container.querySelector('#dhCommentVisibility')?.value || 'internal');
            const effBranch = state.selectedBranch || (state.branch === '%' ? 'main' : state.branch) || 'main';
            const effSource = state.selectedSourceId || state.sourceId || undefined;

            try {
                await PBWorkbench.apiJson(
                    `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedVersion)}/comments`,
                    {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            project_id: state.projectId || 'default',
                            branch: effBranch,
                            source_id: effSource,
                            unit_index: unitRaw !== '' && unitRaw !== undefined ? Number(unitRaw) : undefined,
                            parent_comment_id: state.replyToCommentId || undefined,
                            visibility: vis,
                            body
                        })
                    }
                );
                state.replyToCommentId = null;
                PBWorkbench.showToast('Comment posted.', 'success', 2400);
                await loadActiveDrawerData();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to post comment.', 'error');
            }
        } else if (e.target.id === 'dhCrCompareForm') {
            e.preventDefault();
            const baseTag = container.querySelector('#dhCrBaseTag')?.value;
            const targetTag = container.querySelector('#dhCrTargetTag')?.value;
            if (!baseTag || !targetTag) {
                PBWorkbench.showToast('Select both base and target baseline tags.', 'warning');
                return;
            }
            try {
                const p = new URLSearchParams({
                    project_id: state.projectId || 'default',
                    base_tag: baseTag,
                    target_tag: targetTag
                });
                state.crCompareData = await PBWorkbench.apiJson(`/dms/baselines/compare?${p.toString()}`);
                renderMainView();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to compare baselines.', 'error');
            }
        }
    });
}

// =========================================================================
// Lifecycle Hooks (`PBWorkbench.registerTabHooks` + `subscribeContext`)
// =========================================================================

async function onActivate(payload = {}) {
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindContainerEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('docHubTab');
        if (hostContainer) bindContainerEvents(hostContainer);
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const searchParams = payload.searchParams || new URLSearchParams(window.location.search);
    const nextProj = resolveDocHubProjectId(ctx, searchParams);
    const nextSrc = ctx.sourceId || '';
    const nextBr = ctx.branch || 'main';
    const ctxChanged = (
        state.projectId !== nextProj ||
        state.sourceId !== nextSrc ||
        state.branch !== nextBr
    );

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;

    const viewParam = searchParams.get('view');
    const docKeyParam = searchParams.get('doc_key');
    const verParam = searchParams.get('version');

    if (viewParam === 'approvals' && !PBWorkbench.isPortalOnly()) {
        state.viewMode = 'approvals';
    } else if (viewParam === 'baselines' && !PBWorkbench.isPortalOnly()) {
        state.viewMode = 'baselines';
    } else if (viewParam === 'trash' && !PBWorkbench.isPortalOnly()) {
        state.viewMode = 'trash';
    }

    if (docKeyParam) {
        state.selectedDocKey = docKeyParam;
        if (verParam) state.selectedVersion = verParam;
    }

    if (ctxChanged) {
        state.filters.folderPath = '';
        state.folders = [];
        state.foldersLoaded = false;
    }

    if (ctxChanged || contextDirty || state.documents.length === 0 || !state.foldersLoaded) {
        contextDirty = false;
        await loadWorkspaceMetadata();
        if (state.viewMode === 'baselines') {
            await loadBaselines();
        } else {
            await loadDocuments({ preserveSelection: Boolean(docKeyParam || state.selectedDocKey) });
        }
    } else {
        renderMainView();
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('docHubTab');
        if (hostContainer) {
            bindContainerEvents(hostContainer);
        }
    }
    const initialProj = resolveDocHubProjectId({}, null);
    if (initialProj) state.projectId = initialProj;
    ensureDocBuildPanelStyles();
    loadTaxonomy().catch(() => {});
}

PBWorkbench.registerTabHooks('docHubTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const tabEl = hostContainer || document.getElementById('docHubTab');
    const nextProj = resolveDocHubProjectId(nextCtx, null);
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';

    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) {
        return;
    }

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.selectedDocKey = null;
    state.selectedVersion = null;
    state.contentData = null;
    state.filters.folderPath = '';
    state.folders = [];
    state.foldersLoaded = false;
    destroyDocBuildStrip();

    if (tabEl && tabEl.classList.contains('active')) {
        loadWorkspaceMetadata().then(() => {
            if (state.viewMode === 'baselines') return loadBaselines();
            return loadDocuments({ preserveSelection: false });
        });
    } else {
        contextDirty = true;
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || document.getElementById('docHubTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderMainView();
    }
});

if (typeof window !== 'undefined') {
    window.addEventListener('pb:locale-changed', () => {
        if (hostContainer) renderMainView();
    });
    window.addEventListener('pb:open-cross-project-import', (evt) => {
        openCrossProjectImportModal(evt?.detail || {});
    });
}

window.PBDocHub = Object.assign(window.PBDocHub || {}, {
    openRagIngestModal: (options) => openBatchUploadModal(options || {}),
    openCrossProjectImportModal: (options) => openCrossProjectImportModal(options || {}),
    openDocBuildModal: launchDocBuildModal,
    triggerQuickDocSync: triggerDocHubQuickSync
});

export default {
    init,
    onActivate,
    openRagIngestModal: openBatchUploadModal,
    openCrossProjectImportModal
};
